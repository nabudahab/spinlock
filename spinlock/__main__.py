"""Launch the terminal or run a ride directly with command-line options."""
import argparse
import asyncio
from contextlib import AsyncExitStack, ExitStack
from datetime import datetime, timedelta, timezone
import math
from pathlib import Path
import secrets
import sys

from . import TAGLINE, config, journal, strava
from .bluetooth import Trainer, TrainerError, scan_devices
from .ride import DemoSensors, GpxLog, Ride
from .screen import Terminal, clean, clock
from .terrain import COURSE_KM, COURSES, make_route
from .workouts import MAX_WATTS, load_workout


def options():
    p = argparse.ArgumentParser(prog="spinlock", description=f"Spinlock: {TAGLINE}")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true", help="ride with simulated trainer and HR data")
    mode.add_argument("--trainer", metavar="NAME_OR_ADDRESS", help="connect to this FTMS smart trainer")
    mode.add_argument("--scan", action="store_true", help="list nearby Bluetooth devices and exit")
    p.add_argument("--gui", action="store_true", help="open the pixel-art cycling window")
    p.add_argument("--gui-stats", action="store_true", help="print GUI frame rate, CPU and RAM use every five seconds")
    p.add_argument("--hr", metavar="NAME_OR_ADDRESS", help="pair a separate heart-rate monitor")
    p.add_argument("--route", choices=tuple(COURSES), default="kerber", help="course (default: kerber)")
    p.add_argument("--seed", type=int, help="reproduce a generated rolling route")
    p.add_argument("--workout", metavar="INTERVALS_OR_FILE", help="intervals, a JOIN .fit file, or a .zwo file")
    p.add_argument("--ftp", type=int, help="functional threshold power in watts (default: from settings)")
    p.add_argument("--mass", type=float, help="rider plus bike mass in kg (default: from settings)")
    p.add_argument("--cda", type=float, help="drag area in m² (default: from settings or rider weight)")
    p.add_argument("--output", type=Path, help="new GPX path (default: timestamped file in exports/)")
    p.add_argument("--duration", type=float, help="finish after this many more active seconds")
    p.add_argument("--fast", action="store_true", help="run a finite demo without waiting in real time")
    p.add_argument("--resume", nargs="?", const="latest", metavar="RIDE.spin",
                   help="carry on a stopped or crashed ride (default: the latest in exports/)")
    account = p.add_mutually_exclusive_group()
    account.add_argument("--strava-link", action="store_true", help="connect your own Strava API app and exit")
    account.add_argument("--strava-unlink", action="store_true", help="disconnect Strava and exit")
    account.add_argument("--strava-upload", type=Path, metavar="RIDE.gpx", help="upload a saved ride to Strava and exit")
    return p


# Settings a resumed ride takes from its journal rather than the command line.
RESTORED = ("route", "seed", "workout", "ftp", "mass", "cda", "output", "demo")


def resumable(path="latest"):
    """Read a journal that can still be ridden, or raise ValueError saying why not."""
    if path == "latest":
        for _, candidate in journal.cached_rides():
            try:
                saved = journal.read(candidate)
                # Skip a ride another window is riding, one too old to continue, or one beside a foreign GPX.
                if (not saved.finished and not saved.expired and saved.owns_gpx()
                        and not journal.busy(candidate)):
                    return saved
            except (OSError, ValueError, KeyError, TypeError):
                continue
        raise ValueError("No saved ride to resume in exports/.")
    saved = journal.read(Path(path))
    if saved.finished:
        journal.export_saved(saved.path, completed_only=True)
        raise ValueError(f"The workout in {path} is already complete.")
    if saved.expired:
        # The only way left to keep it, wherever it lives. Checked again under the lock.
        target = journal.export_saved(saved.path, expired_only=True, expect=journal.identity(saved))
        if target is None:
            raise ValueError(f"{path} changed while Spinlock was reading it. Try again.")
        raise ValueError(f"{path} started too long ago to continue. Its GPX is finished in {target}.")
    return saved


def restore(args, saved):
    """Apply a journal's course, workout and sensors to *args* for a resumed ride."""
    settings = saved.settings
    if args.trainer and settings["demo"]:
        raise ValueError("That ride used demo sensors. Resume it without --trainer.")
    if saved.expired:
        raise ValueError(f"{saved.path.name} started too long ago to continue. "
                         "Finish it from Saved rides in the GUI to export its GPX.")
    for name in ("route", "seed", "ftp", "mass", "demo"):
        setattr(args, name, settings[name])
    args.cda = settings.get("cda", config.FALLBACK_CDA)  # journals before settings used 0.32
    resumed(args, settings)
    args.workout = settings["source"]
    if settings["demo"]:
        args.trainer = args.hr = None
    else:  # --trainer and --hr each replace only their own saved sensor
        args.trainer = args.trainer or settings["trainer"]
        args.hr = args.hr or settings["hr"]
    args.resume = saved


def resumed(args, settings):
    """The journal decides FTP, mass and CdA, even an empty FTP: the settings file is not read again.

    Which of them follow the settings file (auto CdA, say) carries over from the ride's start.
    """
    args.resolved = {"ftp", "mass", "cda"}
    args.from_settings = set(settings.get("from_settings", ()))


def claim_resume(held, selected, args):
    """Lock the chosen journal before any sensor connects and check it is still that ride.

    Returns the journal as read under the lock, whose settings the ride then uses.
    """
    path = selected.path
    held.enter_context(journal.claim(path))
    saved = journal.read(path)
    if journal.identity(saved) != journal.identity(selected):
        raise ValueError(f"{path.name} changed after it was chosen. Choose the ride again.")
    gpx = saved.gpx
    # A copied or renamed journal still names the original GPX, which another ride may be recording.
    if gpx == path or gpx.with_suffix(journal.SUFFIX) != path:
        raise ValueError(f"{path.name} was renamed. Resume a journal under its own name.")
    if saved.finished:
        raise ValueError(f"The workout in {path} is already complete.")
    if saved.expired:
        raise ValueError(f"{path.name} started too long ago to continue.")
    if not saved.owns_gpx():
        raise ValueError(f"{gpx.name} belongs to another ride. Spinlock will not replace it.")
    # A Settings edit in another window may have changed these since the ride was chosen.
    args.ftp, args.mass = saved.settings["ftp"], saved.settings["mass"]
    args.cda = saved.settings.get("cda", config.FALLBACK_CDA)
    resumed(args, saved.settings)
    return saved


def garage(args):
    import os
    color = sys.stdout.isatty() and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"
    o, c, d, r = ("\x1b[38;5;208m", "\x1b[38;5;81m", "\x1b[38;5;246m", "\x1b[0m") if color else ("", "", "", "")
    print(f"""
  {d}.--------------------------------------------------.{r}
  {d}|{r}     {o}__o{r}       {o}SPINLOCK{r}       {d}//{r}  {c}TERMINAL WORLD{r}  {d}|{r}
  {d}|{r}   {o}_ \\<_{r}       {d}=================================={r} {d}|{r}
  {d}|{r}  {o}(_)/(_){r}      {d}Indiana Roads | ERG | JOIN FIT{r}     {d}|{r}
  {d}|{r}  {TAGLINE:<46}  {d}|{r}
  {d}'--------------------------------------------------'{r}

    {o}[1]{r}  Pair a Bluetooth trainer
    {o}[2]{r}  Ride a simulated demo""")
    try:
        saved = resumable()
    except (ValueError, OSError):
        saved = None
    if saved:
        print(f"    {o}[3]{r}  Resume {clean(saved.summary())}")
    print(f"    {d}[q]{r}  Exit\n")
    choices = ("1", "2", "3") if saved else ("1", "2")
    choice = input(f"Start [{'/'.join(choices)}/q] > ").strip().lower()
    if choice in ("q", ""):
        return False
    if choice not in choices:
        raise ValueError("Choose 1 for a trainer or 2 for a demo" + (" or 3 to resume." if saved else "."))
    if choice == "3":
        restore(args, saved)
        return True
    args.demo = choice == "2"
    courses = list(COURSES)
    for number, key in enumerate(courses, 1):
        km = COURSE_KM.get(key)
        detail = f"   {km:.1f} km" if km is not None else ""
        print(f"  [{number}] {COURSES[key]}{detail}")
    course = input("Course number [1] > ").strip() or "1"
    if course not in {str(n) for n in range(1, len(courses) + 1)}:
        raise ValueError(f"Choose a course from 1 to {len(courses)}.")
    args.route = courses[int(course) - 1]
    workout = input("Workout  [Enter] Free ride   [i] Intervals   or FIT/ZWO file path > ").strip()
    args.workout = "intervals" if workout.lower() == "i" else workout or None
    return True


def device_list(devices):
    for i, dev in enumerate(devices, 1):
        role = ", ".join(dev.roles) if dev.roles else "unknown services"
        print(f"  [{i:2}]  {clean(dev.name)}  |  {role}  |  {clean(dev.address)}")


async def choose_devices(args):
    print("Scanning for trainers and heart-rate monitors...", flush=True)
    devices = await scan_devices()
    if not devices:
        raise TrainerError("No Bluetooth advertisements found. Wake the trainer and check Bluetooth is on.")
    device_list(devices)

    def select(prompt, optional=False):
        entry = input(prompt).strip()
        if optional and not entry:
            return None
        if not entry.isdecimal() or not 1 <= int(entry) <= len(devices):
            raise ValueError("Choose a device number from the list.")
        return devices[int(entry)-1].address

    args.trainer = select("Trainer number > ")
    if args.hr is None:
        args.hr = select("HR strap number [Enter for trainer HR] > ", optional=True)


def preflight(workout, trainer):
    if not trainer or not workout:
        return
    for step in workout.steps:
        if step.start_watts is None:
            continue
        if not trainer.can_erg:
            raise TrainerError(trainer.control_issue or "This trainer does not support ERG target power.")
        for endpoint in (step.start_watts, step.end_watts):
            trainer.supported_power(round(endpoint))


class RideControl:
    """Rate-limits BLE target writes to <=1 Hz while applying mode/step changes immediately."""
    __slots__ = ("trainer", "last", "last_change", "step_index")

    def __init__(self, trainer):
        self.trainer = trainer
        self.last = None
        self.last_change = -math.inf
        self.step_index = None

    async def apply(self, step, grade, elapsed):
        trainer = self.trainer
        if step and step.watts is not None:
            watts = trainer.supported_power(step.watts) if trainer else step.watts
            command = ("ERG", watts)
        elif not trainer or trainer.can_simulate:
            command = ("SLOPE", 0.0 if step and step.flat_road else round(grade, 3))
        else:
            command = ("METERS ONLY", None)

        index = step.index if step else None
        if command != self.last:
            # Ramps and the road can vary every frame. Limit BLE writes to one per
            # second, except at interval/mode boundaries which take effect immediately.
            boundary = self.last is None or self.last[0] != command[0] or self.step_index != index
            if boundary or elapsed - self.last_change >= 1:
                if trainer:
                    if command[0] == "ERG":
                        await trainer.set_power(command[1])
                    elif command[0] == "SLOPE":
                        await trainer.set_grade(command[1])
                    else:
                        await trainer.free_ride()
                self.last = command
                self.last_change = elapsed
        self.step_index = index
        return self.last


async def ride_loop(args, route, workout, trainer, log, ride, screen, journal_log=None, origin=None):
    control = RideControl(trainer)
    sensors = DemoSensors() if not trainer else None
    if sensors and ride.watts is not None:
        # Pick up a resumed demo at its last effort instead of the warm-up values.
        sensors.power = float(ride.watts)
        sensors.pulse = float(ride.hr or sensors.pulse)
    get_time = asyncio.get_running_loop().time
    paused = False
    end = min(ride.elapsed + (args.duration or math.inf), workout.duration if workout else math.inf)
    origin = origin or log.start
    resumed_at = ride.elapsed
    start_clock = get_time()
    previous_tick = start_clock
    last_sample = -math.inf
    last_time = None

    def record(now):
        nonlocal last_sample, last_time
        offset = ride.elapsed - resumed_at if args.fast else now - start_clock
        stamp = origin + timedelta(seconds=offset)
        if last_time is None or (stamp - last_time).total_seconds() >= 0.001:
            if journal_log:
                journal_log.append(stamp, ride, log.new_segment)
            log.append(stamp, route.at(ride.distance), ride)
            last_time = stamp
        last_sample = ride.elapsed

    def draw(mode, target):
        source = "DEMO" if sensors else "LIVE"
        screen.draw(route, ride, workout, f"{source} / {mode}", paused, target=target)

    try:
        while True:
            if trainer and (not trainer.connected or trainer.control_lost):
                raise TrainerError("Trainer disconnected or control was lost. Ride stopped.")
            key = screen.key().lower()
            if key in ("f", "q", "\x03"):
                return key == "f"
            settings = key == "s" and hasattr(screen, "settings")
            if key in (" ", "p") or (settings and not paused):
                if not paused:
                    # Close the segment at the last active moment, not when the pause ends.
                    if last_time is not None and ride.elapsed > last_sample + 0.001:
                        record(previous_tick)
                    if trainer:
                        await trainer.pause()
                    ride.speed = 0
                    paused = True
                else:
                    # Reapply this block's target before the device resumes.
                    control.last = None
                    paused = False
                    log.new_segment = True
                previous_tick = get_time()
            if settings:
                # Settings open over a paused ride; weight and CdA changes reach the next tick.
                def changed_ride():  # each edit reaches the journal at once, so a resume keeps it
                    if journal_log:
                        journal_log.update(mass=args.mass, cda=args.cda, ftp=args.ftp,
                                           from_settings=sorted(getattr(args, "from_settings", ())))
                await screen.settings(riding=True, changed_ride=changed_ride)
            if paused:
                draw("PAUSED", control.last[1] if control.last and control.last[0] == "ERG" else None)
                await asyncio.sleep(0.12)
                continue

            step = workout.at(ride.elapsed) if workout else None
            grade = route.at(ride.distance).grade
            mode, setting = await control.apply(step, grade, ride.elapsed)
            target = setting if mode == "ERG" else None
            if last_time is None:
                previous_tick = get_time()
                telemetry = trainer.telemetry() if trainer else sensors.read(0, 0, target, grade)
                ride.watts, ride.cadence, ride.hr = telemetry
                record(previous_tick)
            draw(mode, target)
            # Wake precisely on the next interval boundary for sub-second imports.
            until_boundary = min(end - ride.elapsed, step.remaining if step else math.inf)
            delay = min(0.25 if args.fast else 0.1, until_boundary)
            if not args.fast and hasattr(screen, "frame_period"):
                delay = max(0, min(screen.frame_period, until_boundary) - (get_time() - previous_tick))
            await asyncio.sleep(0 if args.fast else delay)
            now = get_time()
            # Cap real-time dt so OS sleep, window drags or BLE stalls never teleport the rider.
            dt = delay if args.fast else min(max(0.0, now - previous_tick), until_boundary, 1.0)
            previous_tick = now
            telemetry = trainer.telemetry() if trainer else sensors.read(ride.elapsed, dt, target, grade)
            ride.tick(route, args.mass, dt, telemetry, args.cda)
            if ride.elapsed - last_sample >= 1:
                record(now)
            if ride.elapsed >= end:
                return workout is not None and ride.elapsed >= workout.duration
    finally:
        if last_time is not None and ride.elapsed > last_sample + 0.001:
            record(previous_tick)


async def run(args, screen=None, route=None):
    if args.scan:
        devices = await scan_devices()
        device_list(devices)
        if not devices:
            print("No devices found. Wake the trainer and rescan.")
        return
    if args.demo and args.hr:
        raise ValueError("--hr is a live trainer option.")
    if args.fast and (not args.demo or not (args.duration or args.workout)):
        raise ValueError("--fast requires --demo with --duration or --workout.")
    config.apply(args)
    if not math.isfinite(args.mass) or args.mass <= 0:
        raise ValueError("--mass must be a positive, finite rider-plus-bike mass in kg.")
    if not math.isfinite(args.cda) or not 0 < args.cda <= 2:
        raise ValueError("--cda must be a drag area above 0 and at most 2 m².")
    if args.duration is not None and (not math.isfinite(args.duration) or args.duration <= 0):
        raise ValueError("--duration must be a positive, finite number of seconds.")
    if args.ftp is not None and not 0 < args.ftp <= MAX_WATTS:
        raise ValueError("--ftp must be a positive number of watts.")
    saved = getattr(args, "resume", None)  # a Journal, once main() or the garage restored it
    if args.workout and args.ftp is None and not saved:
        if args.demo:
            args.ftp = 200
        elif screen is None and sys.stdin.isatty():
            raw_ftp = input("FTP in watts (use your JOIN FTP) > ").strip()
            if not raw_ftp.isdecimal():
                raise ValueError("FTP must be a positive whole number of watts.")
            args.ftp = int(raw_ftp)
            if 0 < args.ftp <= MAX_WATTS:
                config.update(ftp=args.ftp)
        else:
            raise ValueError("Supply --ftp in watts for a live workout.")
    if saved:
        workout = saved.workout
    else:
        workout = load_workout(args.workout, args.ftp) if args.workout else None
    seed = args.seed if args.seed is not None else secrets.randbelow(1_000_000)
    if route is None:
        route = make_route(args.route, seed)
    if not args.demo and not args.trainer:
        if sys.stdin.isatty():
            await choose_devices(args)
        else:
            raise ValueError("Select --trainer NAME_OR_ADDRESS from --scan, or use --demo.")
    if not args.demo:
        print(f"Connecting to {clean(args.trainer)}...", flush=True)
    ride = Ride()
    log = None
    try:
        with ExitStack() as held:
            if saved:
                # Before Bluetooth: a second window resuming the same ride must fail before it connects,
                # since disconnecting would also drop the trainer from the ride that holds the journal.
                saved = claim_resume(held, saved, args)
            async with AsyncExitStack() as stack:
                trainer = None if args.demo else await stack.enter_async_context(Trainer(args.trainer, args.hr))
                preflight(workout, trainer)
                start = datetime.now(timezone.utc)
                prefix = "demo" if args.demo else "ride"
                path = saved.gpx if saved else (args.output
                                                 or Path("exports") / f"{prefix}-{start:%Y%m%d-%H%M%S-%f}.gpx")
                if path.suffix == journal.SUFFIX:
                    raise ValueError(f"--output cannot end in {journal.SUFFIX}; "
                                     "that name is kept for the ride journal.")
                journal_path = saved.path if saved else path.with_suffix(journal.SUFFIX)
                if not saved:
                    stack.enter_context(journal.claim(journal_path))
                name = route.name + (f" / {workout.name}" if workout else "")
                origin = None
                with ExitStack() as files:
                    if saved:
                        ride = saved.ride()
                        ride.speed = 0
                        start, name = saved.start, saved.settings["name"]
                        log = files.enter_context(GpxLog(path, name, args.demo, start, replace=True))
                        journal.replay(saved, route, log)
                        recorder = files.enter_context(journal.JournalWriter(journal_path))
                        log.new_segment = True
                        last = start + timedelta(seconds=saved.samples[-1].wall + 1) if saved.samples else start
                        origin = max(datetime.now(timezone.utc), last)
                    else:
                        log = files.enter_context(GpxLog(path, name, args.demo, start))
                        settings = journal.settings_for(args, route.name, seed, workout, path, start)
                        recorder = files.enter_context(journal.JournalWriter(journal_path, settings))
                    action = "Resuming" if saved else "Recording"
                    print(f"{action} {clean(name)}  |  {'simulated sensors' if args.demo else 'live sensors'}  |  {path}",
                          flush=True)
                    if screen is None:
                        screen = files.enter_context(Terminal(enabled=not args.fast, ftp=args.ftp))
                    finished = await ride_loop(args, route, workout, trainer, log, ride, screen, recorder, origin)
                    if finished and log.count:
                        log.sync()
                if finished and log.count:
                    journal.sync_dir(path.parent)  # the GPX must be durable before its recovery copy goes
                    journal_path.unlink()
    finally:
        if log and log.count:
            print(f"Saved {log.path}  |  {clock(ride.elapsed)} active  |  "
                  f"{ride.distance/1000:.2f} km  |  {ride.gain:.0f} m climbed")
    return log.path if log and log.count else None


def finished(path):
    """A ride is finished once its GPX is final and its journal is gone; Save for later keeps the journal."""
    return bool(path) and not Path(path).with_suffix(journal.SUFFIX).exists()


def upload(path):
    """Send a finished ride to Strava. Returns False if it did not get there."""
    print("Uploading to Strava...", flush=True)
    try:
        print(f"On Strava: {strava.upload(path)}")
    except strava.StravaError as exc:
        print(f"Strava: {clean(exc)}" + (f" {exc.url}" if exc.url else
              f" The ride stays in {path}. Retry with: spinlock --strava-upload {path}"), file=sys.stderr)
        return bool(exc.url)
    return True


def main(argv=None):
    parser = options()
    argv = sys.argv[1:] if argv is None else argv
    args = parser.parse_args(argv)
    try:
        with config.only_instance():
            return _main(parser, argv, args)
    except (ValueError, RuntimeError, OSError, EOFError) as exc:
        print(f"Spinlock: {clean(exc)}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


def _main(parser, argv, args):
    if args.gui_stats and not args.gui:
        raise ValueError("--gui-stats requires --gui.")
    if args.strava_link:
        strava.link_terminal()
        return 0
    if args.strava_unlink:
        strava.disconnect()
        print(f"Strava disconnected. Your API app keys stay in {strava.path()}.")
        return 0
    if args.strava_upload:
        return 0 if upload(args.strava_upload) else 1
    if args.resume:
        clash = [f"--{name}" for name in RESTORED if getattr(args, name) != parser.get_default(name)]
        if clash:
            raise ValueError(f"--resume takes {', '.join(clash)} from the saved ride.")
        restore(args, resumable(args.resume))
    if args.gui and not args.scan:
        if args.fast:
            raise ValueError("Use --duration to time a GUI ride. --fast is for offline replay.")
        from .gui import launch
        return asyncio.run(launch(args))
    if not argv:
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            parser.print_help()
            return 0
        if not garage(args):
            return 0
    path = asyncio.run(run(args))
    if finished(path) and strava.wants_upload(args.demo):
        upload(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
