"""Load time-based cycling workouts and determine their ERG target by elapsed time."""
from bisect import bisect_right
from dataclasses import dataclass, field
from itertools import accumulate
import math
from pathlib import Path
import xml.etree.ElementTree as ET


MAX_STEPS = 10000
MAX_WATTS = 32767  # FTMS target power is signed 16-bit.


@dataclass(frozen=True, slots=True)
class Step:
    label: str
    duration: float
    start_watts: float | None
    end_watts: float | None
    flat_road: bool = False

    def __post_init__(self):
        if not isinstance(self.label, str):
            raise ValueError("Invalid step label")
        if not self.label.isprintable():
            # FIT labels also appear on terminal arches, including in the native renderer.
            object.__setattr__(self, "label", "".join(c if c.isprintable() else " " for c in self.label))
        if not math.isfinite(self.duration) or self.duration <= 0:
            raise ValueError("Workout step duration must be positive and finite")
        if (self.start_watts is None) != (self.end_watts is None):
            raise ValueError("Incomplete power target")
        for value in (self.start_watts, self.end_watts):
            if value is not None and not 0 <= value <= MAX_WATTS:
                raise ValueError("Power target out of range")


@dataclass(frozen=True, slots=True)
class StepView:
    label: str
    watts: int | None
    remaining: float
    index: int | None
    flat_road: bool = False


@dataclass(frozen=True, slots=True)
class Workout:
    name: str
    steps: tuple[Step, ...]
    _ends: tuple[float, ...] = field(init=False, repr=False)

    def __post_init__(self):
        if not self.steps or len(self.steps) > MAX_STEPS:
            raise ValueError("Workout must contain between 1 and 10000 steps")
        ends = tuple(accumulate(s.duration for s in self.steps))
        if not math.isfinite(ends[-1]) or any(a >= b for a, b in zip(ends, ends[1:])):
            raise ValueError("Workout duration exceeds the supported range")
        object.__setattr__(self, "_ends", ends)

    @property
    def duration(self) -> float:
        return self._ends[-1]

    def at(self, elapsed_s: float) -> StepView:
        elapsed_s = max(0, elapsed_s)
        index = bisect_right(self._ends, elapsed_s)
        if index >= len(self.steps):
            return StepView("Complete", None, 0, None)
        step = self.steps[index]
        remaining = self._ends[index] - elapsed_s
        watts = None
        if step.start_watts is not None:
            fraction = 1 - remaining / step.duration
            watts = round(step.start_watts + fraction * (step.end_watts - step.start_watts))
        return StepView(step.label, watts, remaining, index, step.flat_road)


def _constant(label, duration, power):
    return Step(label, duration, power, power)


def _intervals(ftp):
    steps = [_constant("Warmup", 300, ftp * 0.55)]
    for _ in range(4):
        steps += [_constant("Work", 180, ftp * 0.95), _constant("Recovery", 120, ftp * 0.5)]
    steps.append(_constant("Cooldown", 300, ftp * 0.45))
    return Workout("Intervals", tuple(steps))


def _range_target(low, high):
    if not 0 <= low <= high <= MAX_WATTS:
        raise ValueError("Invalid power range")
    return (low + high) / 2


def _repeat(steps, block, count):
    if not block or not isinstance(count, int) or count < 1:
        raise ValueError("Invalid workout repeat")
    if len(steps) + len(block) * count > MAX_STEPS:
        raise ValueError("Workout has too many repeated steps")
    steps.extend(block * count)


def _zwo(path, ftp):
    root = ET.parse(path).getroot()
    if root.tag != "workout_file" or len(root.findall("workout")) != 1:
        raise ValueError("Invalid ZWO workout")
    if root.findtext("sportType", "bike").strip().lower() not in {"bike", "cycling"}:
        raise ValueError("Only cycling workouts are supported")
    if root.findtext("durationType", "time").strip().lower() != "time":
        raise ValueError("Only time-based workouts are supported")
    if root.find("ftpFemaleOverride") is not None or root.find("ftpMaleOverride") is not None:
        raise ValueError("Gender-specific ZWO FTP overrides are not supported")
    override = (root.findtext("ftpOverride") or "").strip()
    ftp = float(override) if override else float(ftp)
    if not math.isfinite(ftp) or ftp <= 0:
        raise ValueError("Invalid ZWO FTP")

    steps = []
    for element in root.find("workout"):
        attrs = element.attrib
        tag = element.tag.lower()

        def power(key):
            return float(attrs[key]) * ftp

        def target(key, low, high):
            if key in attrs:
                return power(key)
            return _range_target(power(low), power(high))

        if tag in {"textevent", "textnotification"}:
            continue
        try:
            if tag == "intervalst":
                block = [
                    _constant("Work", float(attrs["OnDuration"]),
                              target("OnPower", "PowerOnLow", "PowerOnHigh")),
                    _constant("Recovery", float(attrs["OffDuration"]),
                              target("OffPower", "PowerOffLow", "PowerOffHigh")),
                ]
                _repeat(steps, block, int(attrs["Repeat"]))
            elif tag in {"warmup", "cooldown", "ramp"}:
                # In ZWO PowerLow is the starting power, even for descending ramps.
                start = power("PowerLow") if "PowerLow" in attrs else power("Power")
                end = power("PowerHigh") if "PowerHigh" in attrs else power("Power")
                steps.append(Step(element.tag, float(attrs["Duration"]), start, end))
            elif tag in {"steadystate", "solidstate"}:
                steps.append(_constant("Steady", float(attrs["Duration"]),
                                       target("Power", "PowerLow", "PowerHigh")))
            elif tag in {"freeride", "maxeffort"}:
                flat_road = attrs.get("FlatRoad", "0")
                if flat_road not in {"0", "1"}:
                    raise ValueError("ZWO FlatRoad must be 0 or 1")
                steps.append(Step("Free ride", float(attrs["Duration"]), None, None,
                                  flat_road == "1"))
            else:
                raise ValueError(f"Unsupported ZWO step: {element.tag}")
        except KeyError as exc:
            raise ValueError(f"Missing {exc.args[0]} in ZWO {element.tag}") from exc
    return Workout(root.findtext("name") or path.stem, tuple(steps))


def _heart_rate_label(step):
    # FIT reserves 0–100 for %HRmax and offsets absolute BPM by 100.
    zone = step.get("target_hr_zone") or 0
    low = step.get("custom_target_heart_rate_low")
    high = step.get("custom_target_heart_rate_high")
    if zone > 0:
        if low not in (None, 0) or high not in (None, 0):
            raise ValueError("FIT heart-rate zone conflicts with custom range")
        return f"HR zone {zone}"
    if low is None or high is None or not 0 <= low <= high:
        raise ValueError("FIT heart-rate target needs a valid range")
    if low <= 100 < high:
        raise ValueError("Mixed FIT heart-rate %HRmax and BPM range")
    if high <= 100:
        unit = "% HRmax"
    else:
        low -= 100
        high -= 100
        unit = "bpm"
    if high == 0 or (unit == "bpm" and high > 255):
        raise ValueError("Invalid FIT heart-rate target")
    value = str(low) if low == high else f"{low}-{high}"
    return f"HR {value} {unit}"


def _fit(path, ftp):
    try:
        from garmin_fit_sdk import Decoder, Stream
    except ImportError as exc:
        raise RuntimeError("FIT workouts require garmin-fit-sdk") from exc
    messages, errors = Decoder(Stream.from_byte_array(path.read_bytes())).read()
    if errors:
        raise ValueError(f"Invalid FIT file: {errors[0]}")
    files = messages.get("file_id_mesgs", [])
    workouts = messages.get("workout_mesgs", [])
    raw = messages.get("workout_step_mesgs", [])
    if len(files) != 1 or files[0].get("type") != "workout" or len(workouts) != 1:
        raise ValueError("FIT file is not a single workout")
    workout = workouts[0]
    if workout.get("sport") != "cycling":
        raise ValueError("Only cycling FIT workouts are supported")
    if workout.get("num_valid_steps") != len(raw):
        raise ValueError("FIT workout step count does not match")
    if len(raw) > MAX_STEPS:
        raise ValueError("Too many FIT workout steps")
    raw = sorted(raw, key=lambda step: step.get("message_index", -1))
    if [step.get("message_index") for step in raw] != list(range(len(raw))):
        raise ValueError("Invalid FIT workout step indices")

    # https://developer.garmin.com/fit/cookbook/encoding-workout-files/
    # FIT custom targets reserve 0–1000 for %FTP; larger values encode watts + 1000.
    def watts(value):
        return value - 1000 if value > 1000 else ftp * value / 100

    steps = []
    starts = []
    for index, step in enumerate(raw):
        starts.append(len(steps))
        duration_type = step.get("duration_type")
        target = step.get("target_type")
        if duration_type == "repeat_until_steps_cmplt":
            start = step.get("duration_step")
            count = step.get("repeat_steps")
            if not isinstance(start, int) or not 0 <= start < index or not isinstance(count, int) or count < 1:
                raise ValueError("Invalid FIT repeat")
            if count > 1:
                _repeat(steps, steps[starts[start]:], count - 1)
            continue
        if duration_type != "time":
            raise ValueError(f"Unsupported FIT duration: {duration_type}")
        duration = step.get("duration_time")
        if duration is None:
            raise ValueError("FIT step missing duration")
        label = step.get("wkt_step_name") or str(step.get("intensity", "Steady")).capitalize()
        secondary = step.get("secondary_target_type")
        if secondary not in (None, "open", "cadence"):
            raise ValueError(f"Unsupported FIT secondary target: {secondary}")
        if target == "open":
            steps.append(_constant("Free ride", duration, None))
        elif target == "heart_rate":
            steps.append(_constant(f"{label} / {_heart_rate_label(step)}", duration, None))
        elif target == "power":
            low = step.get("custom_target_power_low")
            high = step.get("custom_target_power_high")
            if (step.get("target_power_zone") or 0) != 0 or low is None or high is None:
                raise ValueError("FIT power-zone target needs an explicit power range")
            steps.append(_constant(label, duration, _range_target(watts(low), watts(high))))
        else:
            raise ValueError(f"Unsupported FIT target: {target}")
    return Workout(workout.get("wkt_name") or path.stem, tuple(steps))


def load_workout(name_or_path: str, ftp: int) -> Workout:
    """Load the built-in intervals or a FIT/ZWO file with FTP in watts."""
    if isinstance(ftp, bool) or not isinstance(ftp, int) or not 0 < ftp <= MAX_WATTS:
        raise ValueError("FTP must be a positive number of watts")
    if name_or_path == "intervals":
        return _intervals(ftp)
    path = Path(name_or_path)
    match path.suffix.lower():
        case ".zwo":
            try:
                return _zwo(path, ftp)
            except (ET.ParseError, LookupError) as exc:
                raise ValueError(f"Invalid ZWO file: {exc}") from exc
        case ".fit":
            return _fit(path, ftp)
        case _:
            raise ValueError("Workout must be 'intervals', a .fit file or a .zwo file")
