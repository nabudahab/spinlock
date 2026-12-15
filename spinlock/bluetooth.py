"""Bluetooth FTMS and Heart Rate Service transport; Bleak is optional.

Protocol: https://www.bluetooth.com/specifications/specs/fitness-machine-service-1-0-1/
Client API: https://bleak.readthedocs.io/en/latest/api/client.html
Scanner API: https://bleak.readthedocs.io/en/latest/api/scanner.html
"""

import asyncio
import math
import struct
import time
import warnings
from dataclasses import dataclass


def _uuid(number):
    return f"0000{number:04x}-0000-1000-8000-00805f9b34fb"


FTMS = _uuid(0x1826)         # Fitness Machine Service
HEART_RATE = _uuid(0x180D)   # Heart Rate Service
BIKE_DATA = _uuid(0x2AD2)    # Indoor Bike Data characteristic
FEATURE = _uuid(0x2ACC)      # Fitness Machine Feature bitmask
CONTROL = _uuid(0x2AD9)      # Fitness Machine Control Point (write/indicate)
STATUS = _uuid(0x2ADA)       # Fitness Machine Status notifications
POWER_RANGE = _uuid(0x2AD8)       # Supported Power Range (min, max, increment)
INCLINATION_RANGE = _uuid(0x2AD5)  # Supported Inclination Range (min, max, increment; 0.1%)
HR_DATA = _uuid(0x2A37)      # Heart Rate Measurement characteristic
IO_TIMEOUT = 8.0
SCAN_TIMEOUT = 5.0
STALE_AFTER = 5.0

# FTMS Control Point opcodes (Bluetooth SIG FTMS 1.0.1, Table 4.15)
_OP_REQUEST_CONTROL = b"\x00"
_OP_SET_POWER = 0x05
_OP_START_RESUME = b"\x07"
_OP_STOP = b"\x08\x01"
_OP_PAUSE = b"\x08\x02"
_OP_SET_SIMULATION = 0x11
_OP_RESPONSE = 0x80
_STATUS_CONTROL_LOST = 0xFF
# FTMS Indoor Bike Data optional fields: (flag_bit, byte_size, field_name_or_None).
_BIKE_FIELDS = (
    (1, 2, None), (2, 2, "cadence"), (3, 2, None),
    (4, 3, None), (5, 2, None), (6, 2, "power"), (7, 2, None),
    (8, 5, None), (9, 1, "hr"), (10, 1, None), (11, 2, None),
    (12, 2, None),
)
_FTMS_ERRORS = {
    2: "not supported",
    3: "invalid parameter",
    4: "operation failed",
    5: "control not permitted",
}


class TrainerError(RuntimeError):
    """Bluetooth transport or FTMS operation failed."""


@dataclass(frozen=True, slots=True)
class Device:
    name: str
    address: str
    roles: tuple[str, ...]


def _bleak():
    try:
        from bleak import BleakClient, BleakScanner
    except ImportError as exc:
        raise TrainerError("Bluetooth requires Bleak; run pip install .") from exc
    return BleakClient, BleakScanner


async def _discover():
    _, scanner = _bleak()
    try:
        found = await asyncio.wait_for(
            scanner.discover(timeout=SCAN_TIMEOUT, return_adv=True),
            timeout=SCAN_TIMEOUT + IO_TIMEOUT,
        )
    except Exception as exc:
        raise TrainerError(f"Bluetooth scan failed: {exc}") from exc
    devices = []
    for device, advert in found.values():
        services = {uuid.lower() for uuid in advert.service_uuids}
        roles = tuple(role for uuid, role in ((FTMS, "trainer"), (HEART_RATE, "heart-rate"))
                      if uuid in services)
        devices.append((Device(advert.local_name or device.name or device.address,
                               device.address, roles), device))
    return devices


async def scan_devices():
    """List advertisements, including unclassified devices selectable by name/address."""
    return sorted((info for info, _ in await _discover()),
                  key=lambda info: (not info.roles, info.name.casefold(), info.address))


def _select(devices, selector):
    matches = [(info, device) for info, device in devices
               if info.address.casefold() == selector.casefold()]
    if not matches:
        matches = [(info, device) for info, device in devices
                   if info.name.casefold() == selector.casefold()]
    if not matches:
        raise TrainerError(f"Bluetooth device {selector!r} not found; scan and check that it is awake.")
    if len(matches) > 1:
        raise TrainerError(f"Multiple devices named {selector!r}; select an address from the scan.")
    return matches[0][1]


def parse_bike_data(data):
    """Decode fields present in one Indoor Bike Data notification (including split records)."""
    if len(data) < 2:
        raise ValueError("Truncated indoor bike data")
    flags, = struct.unpack_from("<H", data)
    # Bit 0 == 0 means instantaneous speed (uint16) is present right after flags.
    offset = 2 if flags & 1 else 4
    result = {}
    for bit, size, name in _BIKE_FIELDS:
        if not flags & (1 << bit):
            continue
        if offset + size > len(data):
            raise ValueError("Truncated indoor bike data")
        if name:
            raw = int.from_bytes(data[offset:offset + size], "little", signed=name == "power")
            result[name] = raw / 2 if name == "cadence" else raw
        offset += size
    if offset > len(data):
        raise ValueError("Truncated indoor bike data")
    return result


def parse_heart_rate(data):
    if not data:
        raise ValueError("Empty heart rate measurement")
    size = 2 if data[0] & 1 else 1
    if len(data) < 1 + size:
        raise ValueError("Truncated heart rate measurement")
    if data[0] & 0x06 == 0x04:  # Contact supported, but not detected.
        return None
    return int.from_bytes(data[1:1 + size], "little")


class Trainer:
    """Async BLE context manager for an FTMS trainer and optional external HR strap."""
    __slots__ = (
        "selector", "hr_selector", "_client", "_hr_client", "_samples",
        "_pending", "_lock", "_owns_control", "_running", "_mode",
        "_power_range", "_grade_range", "can_simulate", "control_issue", "control_lost",
    )

    def __init__(self, trainer: str, heart_rate: str | None = None):
        self.selector = trainer
        self.hr_selector = heart_rate
        self._client = None
        self._hr_client = None
        self._samples = {}
        self._pending = None
        self._lock = asyncio.Lock()
        self._owns_control = False
        self._running = False
        self._mode = None
        self._power_range = None
        self._grade_range = None
        self.can_simulate = False
        self.control_issue = None
        self.control_lost = False

    @property
    def connected(self):
        return self._client is not None and self._client.is_connected

    @property
    def can_erg(self):
        return self._power_range is not None

    @property
    def heart_rate_connected(self):
        return self._hr_client is not None and self._hr_client.is_connected

    def telemetry(self):
        now = time.monotonic()

        def fresh(name):
            value, stamp = self._samples.get(name, (None, 0))
            return value if now - stamp <= STALE_AFTER else None

        power = fresh("power") if self.connected else None
        cadence = fresh("cadence") if self.connected else None
        hr = fresh("hr") if self.connected else None
        if self.hr_selector:
            hr = fresh("strap") if self.heart_rate_connected else None
        return power, cadence, hr

    def _bike_notification(self, _, data):
        try:
            values = parse_bike_data(data)
        except (ValueError, struct.error):
            return
        now = time.monotonic()
        self._samples.update((name, (value, now)) for name, value in values.items())

    def _store_hr(self, key, data):
        try:
            self._samples[key] = (parse_heart_rate(data), time.monotonic())
        except ValueError:
            pass

    def _hr_notification(self, _, data):
        self._store_hr("strap", data)

    def _heart_rate_from_trainer(self, _, data):
        self._store_hr("hr", data)

    def _reply(self, _, data):
        if len(data) >= 3 and data[0] == _OP_RESPONSE and self._pending is not None:
            opcode, future = self._pending
            if data[1] == opcode and not future.done():
                future.set_result(data[2])

    def _disconnected(self, _):
        if self._owns_control and self._mode:
            self.control_lost = True
        self._owns_control = False
        self._running = False
        if self._pending is not None:
            _, future = self._pending
            if not future.done():
                future.set_exception(TrainerError("Trainer disconnected during control operation."))

    def _status(self, _, data):
        if data and data[0] == _STATUS_CONTROL_LOST:
            self.control_lost = True
            self._owns_control = False
            self._running = False
            self.control_issue = "Trainer control permission lost."
            if self._pending is not None:
                _, future = self._pending
                if not future.done():
                    future.set_exception(TrainerError(self.control_issue))

    async def _io(self, awaitable, label):
        try:
            return await asyncio.wait_for(awaitable, IO_TIMEOUT)
        except Exception as exc:
            raise TrainerError(f"{label} failed: {exc or type(exc).__name__}") from exc

    async def __aenter__(self):
        client_type, _ = _bleak()
        devices = await _discover()
        device = _select(devices, self.selector)
        strap = _select(devices, self.hr_selector) if self.hr_selector else None
        try:
            self._client = client_type(device, disconnected_callback=self._disconnected)
            await self._io(self._client.connect(), "Trainer connection")
            if not self._client.services.get_characteristic(BIKE_DATA):
                raise TrainerError("Selected trainer does not expose FTMS Indoor Bike Data.")
            await self._io(self._client.start_notify(BIKE_DATA, self._bike_notification), "Indoor bike subscription")
            await self._setup_control()
            if strap is not None:
                self._hr_client = self._client if strap.address == device.address else client_type(strap)
                if self._hr_client is not self._client:
                    await self._io(self._hr_client.connect(), "Heart-rate connection")
                if not self._hr_client.services.get_characteristic(HR_DATA):
                    raise TrainerError("Selected device does not expose Heart Rate Measurement.")
                await self._io(self._hr_client.start_notify(HR_DATA, self._hr_notification), "Heart-rate subscription")
            elif self._client.services.get_characteristic(HR_DATA):
                self._hr_client = self._client
                await self._io(self._client.start_notify(HR_DATA, self._heart_rate_from_trainer),
                               "Integrated heart-rate subscription")
            return self
        except BaseException:
            await self._close()
            raise

    async def _setup_control(self):
        services = self._client.services
        if not services.get_characteristic(FEATURE) or not services.get_characteristic(CONTROL):
            self.control_issue = "FTMS control not available; telemetry only."
            return
        try:
            data = await self._io(self._client.read_gatt_char(FEATURE), "Read FTMS features")
            _, target = struct.unpack("<II", data)
            if target & (1 << 3):
                try:
                    data = await self._io(self._client.read_gatt_char(POWER_RANGE), "Read power range")
                    minimum, maximum, step = struct.unpack("<hhH", data)
                    if minimum > maximum or not step:
                        raise ValueError("Invalid power range")
                    self._power_range = minimum, maximum, step
                except (TrainerError, struct.error, ValueError) as exc:
                    self.control_issue = f"ERG unavailable: {exc}"
            self.can_simulate = bool(target & (1 << 13))
            if self.can_simulate and services.get_characteristic(INCLINATION_RANGE):
                try:
                    data = await self._io(self._client.read_gatt_char(INCLINATION_RANGE), "Read inclination range")
                    minimum, maximum, _ = struct.unpack("<hhH", data)
                    if minimum <= maximum:
                        self._grade_range = minimum / 1000, maximum / 1000
                except (TrainerError, struct.error):
                    pass  # optional; trainers without a readable range clamp internally
            if self.can_erg or self.can_simulate:
                await self._io(self._client.start_notify(CONTROL, self._reply), "Control point subscription")
                if services.get_characteristic(STATUS):
                    await self._io(self._client.start_notify(STATUS, self._status), "Fitness machine status subscription")
            elif not self.control_issue:
                self.control_issue = "Trainer advertises neither ERG nor simulation control."
        except (TrainerError, struct.error) as exc:
            self.control_issue = f"FTMS control unavailable: {exc}"
            self._power_range = None
            self._grade_range = None
            self.can_simulate = False

    async def _command(self, data):
        if not self.connected:
            raise TrainerError("Trainer disconnected.")
        opcode = data[0]
        async with self._lock:
            future = asyncio.get_running_loop().create_future()
            self._pending = opcode, future
            try:
                await self._io(self._client.write_gatt_char(CONTROL, data, response=True),
                               f"FTMS write 0x{opcode:02x}")
                result = await asyncio.wait_for(future, IO_TIMEOUT)
                if result != 1:
                    description = _FTMS_ERRORS.get(result, f"code {result}")
                    if result == 5:
                        if self._owns_control and self._mode:
                            self.control_lost = True
                        self._owns_control = False
                    raise TrainerError(f"FTMS operation 0x{opcode:02x}: {description}")
            except asyncio.TimeoutError as exc:
                raise TrainerError(f"FTMS operation 0x{opcode:02x}: no confirmation") from exc
            finally:
                self._pending = None
                if future.done() and not future.cancelled():
                    future.exception()
                else:
                    future.cancel()

    async def _set_target(self, data, mode):
        if self.control_lost:
            raise TrainerError("Trainer control permission lost.")
        if not self._owns_control:
            await self._command(_OP_REQUEST_CONTROL)
            if self.control_lost:
                raise TrainerError("Trainer control permission lost.")
            self._owns_control = True
        # Set target before starting, so a trainer cannot start at an old target.
        self._mode = mode
        await self._command(data)
        if not self._running:
            await self.resume()

    def supported_power(self, watts) -> int:
        """Return the nearest advertised power increment; reject out-of-range watts."""
        if not self.can_erg:
            raise TrainerError(self.control_issue or "Trainer does not support ERG.")
        minimum, maximum, step = self._power_range
        if not math.isfinite(watts) or not minimum <= watts <= maximum:
            raise TrainerError(f"Target power must be between {minimum} and {maximum} W.")
        index = min((maximum - minimum) // step, round((watts - minimum) / step))
        return minimum + step * index

    async def set_power(self, watts):
        target = self.supported_power(watts)
        if target != watts:
            minimum, _, step = self._power_range
            raise TrainerError(f"Target power must use {step} W increments from {minimum} W.")
        await self._set_target(struct.pack("<Bh", _OP_SET_POWER, target), "erg")

    async def set_grade(self, grade_fraction):
        if not self.can_simulate:
            raise TrainerError(self.control_issue or "Trainer does not support simulation control.")
        if not math.isfinite(grade_fraction) or not -3.2768 <= grade_fraction <= 3.2767:
            raise TrainerError("Grade outside FTMS representable range.")
        # FTMS grade unit is 0.01% (1e-4); crr=40 -> 0.0040, cw=51 -> 0.51 kg/m, wind=0.
        if self._grade_range is not None:
            low, high = self._grade_range
            grade_fraction = min(high, max(low, grade_fraction))
        grade = round(grade_fraction * 10_000)
        await self._set_target(struct.pack("<BhhBB", _OP_SET_SIMULATION, 0, grade, 40, 51), "sim")

    async def pause(self):
        if self._mode and not self.connected:
            raise TrainerError("Trainer disconnected.")
        if self._mode and not self._owns_control:
            raise TrainerError(self.control_issue or "Trainer control permission lost.")
        if self._owns_control and self._running:
            await self._command(_OP_PAUSE)
            self._running = False

    async def resume(self):
        if self._mode and not self.connected:
            raise TrainerError("Trainer disconnected.")
        if self._mode and not self._owns_control:
            raise TrainerError(self.control_issue or "Trainer control permission lost.")
        if self._mode and self._owns_control and not self._running:
            await self._command(_OP_START_RESUME)
            self._running = True

    def _neutral(self):
        if self._mode == "erg":
            minimum, maximum, step = self._power_range
            safe = minimum + min((maximum - minimum) // step,
                                 math.ceil(max(0, -minimum) / step)) * step
            return struct.pack("<Bh", _OP_SET_POWER, safe)
        if self._mode == "sim":
            return struct.pack("<BhhBB", _OP_SET_SIMULATION, 0, 0, 0, 0)
        return None

    async def _release_load(self):
        errors = []
        for command in (self._neutral(), _OP_STOP):
            if command is not None:
                try:
                    await self._command(command)
                except TrainerError as exc:
                    errors.append(str(exc))
        if errors:
            raise TrainerError("; ".join(errors))
        self._running = False
        self._mode = None

    async def free_ride(self):
        """Neutralize and stop active control, while keeping the telemetry connection."""
        if self._mode:
            if not self._owns_control:
                raise TrainerError(self.control_issue or "Trainer control permission lost.")
            await self._release_load()

    async def _close(self):
        errors = []
        if self.connected and self._owns_control:
            try:
                await self._release_load()
            except TrainerError as exc:
                errors.append(str(exc))
        for client in (self._hr_client, self._client):
            if client is not None and client.is_connected:
                try:
                    await self._io(client.disconnect(), "Bluetooth disconnect")
                except TrainerError as exc:
                    errors.append(str(exc))
        self._owns_control = self._running = False
        if errors:
            warnings.warn("Trainer shutdown could not be fully confirmed: " + "; ".join(errors),
                          RuntimeWarning)

    async def __aexit__(self, exc_type, exc, traceback):
        await self._close()
