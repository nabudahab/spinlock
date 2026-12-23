"""Host-side serial controller and BlueZ helper for the nRF52840 BLE GATT emulator."""

from __future__ import annotations

import glob
import json
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

import serial


ARDUINO_USB_VID = "2341"


def find_arduino_port() -> str:
    """Locate the Arduino Nano 33 BLE USB CDC serial port (matching USB VID 2341)."""
    by_id = sorted(glob.glob("/dev/serial/by-id/*Arduino*Nano*33*BLE*"))
    if by_id:
        return by_id[0]
    for tty in sorted(glob.glob("/dev/ttyACM*")):
        name = Path(tty).name
        vid_path = Path(f"/sys/class/tty/{name}/device/../idVendor")
        try:
            if vid_path.read_text(encoding="ascii").strip().lower() == ARDUINO_USB_VID:
                return tty
        except OSError:
            continue
    raise RuntimeError("Arduino Nano 33 BLE serial port (VID 2341) not found")


def bluez_remove(mac: str) -> None:
    """Evict a cached BLE peripheral from BlueZ so GATT service discovery starts fresh."""
    if not mac:
        return
    mac_up = mac.strip().upper()
    try:
        subprocess.run(
            ["bluetoothctl", "remove", mac_up],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    except Exception:
        pass


class BleEmulator:
    """Controls the Arduino Nano 33 BLE emulator over USB serial JSON-lines.

    Uses a single lock-and-condition event log with monotonic sequence numbers so
    waiters can anchor to a cursor taken before sending a command and never match
    stale events or lose history during mid-ride SET/FAULT calls.
    """

    def __init__(self, port: str | None = None, baud: int = 115200) -> None:
        self._explicit_port = port
        self.baud = baud
        self._ser: serial.Serial | None = None
        self._reader_thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._cond = threading.Condition()
        self._events: list[dict[str, Any]] = []
        self._next_seq: int = 1
        self._reader_error: Exception | None = None
        self.mac: str = ""
        self.profile: str = ""
        self.name: str = ""
        self.services: list[str] = []

    def open(self, timeout: float = 10.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        last_err: Exception | None = None
        while time.monotonic() < deadline:
            try:
                port = self._explicit_port or find_arduino_port()
                self._ser = serial.Serial(port, self.baud, timeout=0.1)
                break
            except Exception as exc:
                last_err = exc
                time.sleep(0.15)
        if self._ser is None:
            raise RuntimeError(f"Could not open Arduino serial port: {last_err}")

        with self._cond:
            self._reader_error = None
        self._stop.clear()
        self._reader_thread = threading.Thread(target=self._read_loop, daemon=True)
        self._reader_thread.start()

        time.sleep(0.25)
        info = self.ping(timeout=5.0)
        self._update_identity(info)
        return info

    def close(self) -> None:
        self._stop.set()
        if self._reader_thread is not None:
            self._reader_thread.join(timeout=1.5)
            self._reader_thread = None
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:
                pass
            self._ser = None

    def _update_identity(self, msg: dict[str, Any]) -> None:
        if "mac" in msg:
            self.mac = str(msg["mac"]).upper()
        if "profile" in msg:
            self.profile = str(msg["profile"])
        if "name" in msg:
            self.name = str(msg["name"])
        if "services" in msg:
            self.services = list(msg["services"])

    def _read_loop(self) -> None:
        buf = b""
        while not self._stop.is_set():
            ser = self._ser
            if ser is None:
                break
            try:
                chunk = ser.read(256)
            except Exception as exc:
                if not self._stop.is_set():
                    with self._cond:
                        self._reader_error = exc
                        self._cond.notify_all()
                break
            if not chunk:
                continue
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                text = line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    parsed = json.loads(text)
                    if isinstance(parsed, dict):
                        ev = parsed
                    else:
                        ev = {"event": "raw", "value": parsed}
                except json.JSONDecodeError:
                    ev = {"event": "raw", "text": text}
                with self._cond:
                    ev["_seq"] = self._next_seq
                    ev["_ts"] = time.monotonic()
                    self._next_seq += 1
                    self._events.append(ev)
                    self._cond.notify_all()

    def send_cmd(self, cmd: str) -> None:
        if self._ser is None:
            raise RuntimeError("Emulator serial port is not open")
        self._ser.write((cmd.strip() + "\n").encode("ascii"))
        self._ser.flush()

    def cursor(self) -> int:
        """Return the sequence number of the latest observed event (0 if none)."""
        with self._cond:
            return self._next_seq - 1

    def clear_events(self) -> None:
        with self._cond:
            self._events.clear()

    def events(self, after: int = 0) -> list[dict[str, Any]]:
        with self._cond:
            return [ev for ev in self._events if ev["_seq"] > after]

    def wait_event(
        self,
        predicate: Callable[[dict[str, Any]], bool],
        timeout: float = 10.0,
        after: int = 0,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        scan_from = 0
        with self._cond:
            while True:
                if self._reader_error is not None:
                    raise RuntimeError(f"Emulator serial reader failed: {self._reader_error}") from self._reader_error
                while scan_from < len(self._events):
                    ev = self._events[scan_from]
                    scan_from += 1
                    if ev["_seq"] > after and predicate(ev):
                        return ev
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    recent = self._events[-12:]
                    raise TimeoutError(
                        f"Timed out after {timeout:.1f}s waiting for emulator event (after={after}). "
                        f"Recent events: {recent}"
                    )
                self._cond.wait(timeout=min(remaining, 0.2))

    def ping(self, timeout: float = 5.0) -> dict[str, Any]:
        cur = self.cursor()
        self.send_cmd("PING")
        ev = self.wait_event(lambda e: e.get("event") == "pong", timeout=timeout, after=cur)
        self._update_identity(ev)
        return ev

    def info(self, timeout: float = 5.0) -> dict[str, Any]:
        cur = self.cursor()
        self.send_cmd("INFO")
        ev = self.wait_event(lambda e: e.get("event") == "info", timeout=timeout, after=cur)
        self._update_identity(ev)
        return ev

    def set(self, key: str, value: Any, timeout: float = 3.0) -> None:
        cur = self.cursor()
        self.send_cmd(f"SET {key} {value}")
        ev = self.wait_event(
            lambda e: (e.get("event") == "ok" and e.get("set") == key) or e.get("event") == "error",
            timeout=timeout,
            after=cur,
        )
        if ev.get("event") == "error":
            raise RuntimeError(f"Emulator SET {key} {value} error: {ev.get('msg')}")

    def fault(self, *args: Any, timeout: float = 3.0) -> None:
        cmd = "FAULT " + " ".join(str(a) for a in args)
        kind = str(args[0]).lower()
        cur = self.cursor()
        self.send_cmd(cmd)
        ev = self.wait_event(
            lambda e: (e.get("event") == "fault_applied" and e.get("kind") == kind) or e.get("event") == "error",
            timeout=timeout,
            after=cur,
        )
        if ev.get("event") == "error":
            raise RuntimeError(f"Emulator {cmd} error: {ev.get('msg')}")

    def reset_state(self, timeout: float = 5.0) -> dict[str, Any]:
        """Restore all runtime settings/counters/faults to active profile defaults."""
        cur = self.cursor()
        self.send_cmd("RESET_STATE")
        ev = self.wait_event(lambda e: e.get("event") == "state_reset", timeout=timeout, after=cur)
        self._update_identity(ev)
        return ev

    def assert_disconnected(self, timeout: float = 4.0) -> None:
        """Verify Spinlock cleanly disconnected without any forced BlueZ removal."""
        deadline = time.monotonic() + timeout
        last_info: dict[str, Any] = {}
        while time.monotonic() < deadline:
            last_info = self.ping(timeout=3.0)
            if not last_info.get("connected"):
                return
            time.sleep(0.2)
        raise AssertionError(f"Emulator remained connected after Spinlock exited (leaked BLE link!): {last_info}")

    def ensure_idle_advertising(self, timeout: float = 6.0) -> dict[str, Any]:
        """Ensure the emulator is disconnected and advertising before the next test."""
        deadline = time.monotonic() + timeout
        last_info: dict[str, Any] = {}
        while time.monotonic() < deadline:
            last_info = self.ping(timeout=3.0)
            if not last_info.get("connected") and last_info.get("advertising"):
                return last_info
            if last_info.get("connected"):
                bluez_remove(self.mac)
                try:
                    self.fault("DISCONNECT")
                except Exception:
                    pass
            else:
                self.send_cmd("ADV on")
            time.sleep(0.3)
        raise RuntimeError(f"Emulator did not return to idle+advertising state: {last_info}")

    def switch_profile(self, profile: str, force_reboot: bool = False) -> dict[str, Any]:
        """Switch GATT profile cleanly via NVIC_SystemReset, reset runtime state, and clear BlueZ cache."""
        if not force_reboot and self.profile == profile:
            self.ensure_idle_advertising()
            bluez_remove(self.mac)
            info = self.reset_state()
            time.sleep(0.25)
            self.clear_events()
            return info

        old_mac = self.mac
        cur = self.cursor()
        self.send_cmd(f"PROFILE {profile}")
        try:
            self.wait_event(lambda e: e.get("event") == "rebooting", timeout=2.0, after=cur)
        except (TimeoutError, RuntimeError):
            pass
        self.close()

        time.sleep(1.2)
        info = self.open(timeout=12.0)
        if info.get("profile") != profile:
            raise RuntimeError(f"Expected profile '{profile}' after reboot, got '{info.get('profile')}'")

        bluez_remove(old_mac or self.mac)
        if self.mac and self.mac != old_mac:
            bluez_remove(self.mac)
        info = self.ensure_idle_advertising()
        time.sleep(0.3)
        self.clear_events()
        return info
