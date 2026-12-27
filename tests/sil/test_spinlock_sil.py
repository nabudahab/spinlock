#!/usr/bin/env python3
"""Software-in-the-Loop (SIL) test suite for Spinlock against real nRF52840 BLE hardware."""

from __future__ import annotations

import fcntl
import os
import pty
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from emulator import BleEmulator, bluez_remove

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BIN = REPO_ROOT / "native" / "target" / "release" / "spinlock"
SPINLOCK_BIN = Path(os.environ.get("SPINLOCK_BIN", str(DEFAULT_BIN)))

GPX_NS = {
    "gpx": "http://www.topografix.com/GPX/1/1",
    "gpxtpx": "http://www.garmin.com/xmlschemas/TrackPointExtension/v1",
}


@dataclass
class RunResult:
    returncode: int
    stdout: str
    stderr: str
    elapsed: float


def make_env(config_dir: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env["SPINLOCK_CONFIG_DIR"] = str(config_dir)
    env["NO_COLOR"] = "1"
    if extra:
        env.update(extra)
    return env


class ManagedSpinlock:
    """Runs Spinlock with stdout/stderr redirected to files so pipe buffers can never deadlock."""

    def __init__(
        self,
        args: list[str],
        config_dir: Path,
        log_dir: Path,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self._stdout_path = log_dir / "stdout.log"
        self._stderr_path = log_dir / "stderr.log"
        self._out_f = open(self._stdout_path, "wb")
        self._err_f = open(self._stderr_path, "wb")
        self._t0 = time.monotonic()
        self.proc = subprocess.Popen(
            [str(SPINLOCK_BIN), *args],
            cwd=str(REPO_ROOT),
            env=make_env(config_dir, extra_env),
            stdin=subprocess.DEVNULL,
            stdout=self._out_f,
            stderr=self._err_f,
        )

    def wait(self, timeout: float = 35.0) -> RunResult:
        try:
            rc = self.proc.wait(timeout=timeout)
        finally:
            self._close_files()
        return RunResult(
            rc,
            self._stdout_path.read_text(encoding="utf-8", errors="replace"),
            self._stderr_path.read_text(encoding="utf-8", errors="replace"),
            time.monotonic() - self._t0,
        )

    def terminate_and_read(self) -> RunResult:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=5)
        self._close_files()
        return RunResult(
            self.proc.returncode if self.proc.returncode is not None else -9,
            self._stdout_path.read_text(encoding="utf-8", errors="replace"),
            self._stderr_path.read_text(encoding="utf-8", errors="replace"),
            time.monotonic() - self._t0,
        )

    def _close_files(self) -> None:
        for f in (self._out_f, self._err_f):
            try:
                if not f.closed:
                    f.close()
            except Exception:
                pass

    def __enter__(self) -> "ManagedSpinlock":
        return self

    def __exit__(self, *_: Any) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            try:
                self.proc.wait(timeout=5)
            except Exception:
                pass
        self._close_files()


def run_spinlock(
    args: list[str],
    config_dir: Path,
    log_dir: Path,
    timeout: float = 35.0,
    extra_env: dict[str, str] | None = None,
) -> RunResult:
    with ManagedSpinlock(args, config_dir, log_dir, extra_env) as proc:
        return proc.wait(timeout=timeout)


def parse_gpx(path: Path) -> dict[str, Any]:
    tree = ET.parse(path)
    root = tree.getroot()
    trk = root.find("gpx:trk", GPX_NS)
    assert trk is not None, f"Missing <trk> in {path}"
    name = trk.findtext("gpx:name", default="", namespaces=GPX_NS)
    trk_type = trk.findtext("gpx:type", default="", namespaces=GPX_NS)
    segs = trk.findall("gpx:trkseg", GPX_NS)
    points: list[dict[str, Any]] = []
    for seg_idx, seg in enumerate(segs):
        for pt in seg.findall("gpx:trkpt", GPX_NS):
            ext = pt.find("gpx:extensions", GPX_NS)
            power = None
            hr = None
            cad = None
            if ext is not None:
                p_txt = ext.findtext("gpx:power", namespaces=GPX_NS)
                if p_txt is not None:
                    power = int(p_txt)
                tpe = ext.find("gpxtpx:TrackPointExtension", GPX_NS)
                if tpe is not None:
                    h_txt = tpe.findtext("gpxtpx:hr", namespaces=GPX_NS)
                    c_txt = tpe.findtext("gpxtpx:cad", namespaces=GPX_NS)
                    if h_txt is not None:
                        hr = int(h_txt)
                    if c_txt is not None:
                        cad = int(c_txt)
            points.append(
                {
                    "seg": seg_idx,
                    "lat": float(pt.attrib["lat"]),
                    "lon": float(pt.attrib["lon"]),
                    "ele": float(pt.findtext("gpx:ele", default="0", namespaces=GPX_NS)),
                    "time": pt.findtext("gpx:time", default="", namespaces=GPX_NS),
                    "power": power,
                    "hr": hr,
                    "cad": cad,
                }
            )
    span_s = 0.0
    if len(points) >= 2 and points[0]["time"] and points[-1]["time"]:
        t0 = datetime.fromisoformat(points[0]["time"].replace("Z", "+00:00"))
        t1 = datetime.fromisoformat(points[-1]["time"].replace("Z", "+00:00"))
        span_s = (t1 - t0).total_seconds()
    return {
        "name": name,
        "type": trk_type,
        "segments": len(segs),
        "points": points,
        "span_s": span_s,
    }


def write_zwo(path: Path, name: str, steps_xml: str) -> Path:
    path.write_text(
        f"""<?xml version="1.0" encoding="UTF-8"?>
<workout_file>
  <name>{name}</name>
  <sportType>bike</sportType>
  <durationType>time</durationType>
  <workout>
{steps_xml}
  </workout>
</workout_file>
""",
        encoding="utf-8",
    )
    return path


def _fit_crc16(data: bytes) -> int:
    table = (
        0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
        0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400,
    )
    crc = 0
    for b in data:
        tmp = table[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ table[b & 0xF]
        tmp = table[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ table[(b >> 4) & 0xF]
    return crc


def write_fit_workout(path: Path, name: str, steps: list[tuple[str, int, int, int, int]]) -> Path:
    """Build a valid Garmin FIT cycling workout file.

    Each step is (label, duration_ms, target_type, custom_low, custom_high).
      target_type: 4=power (watts encoded as value+1000, or %FTP <=1000), 2=open, 1=hr (bpm+100)
    """
    body = bytearray()

    # Local 0: file_id (global 0): field 0 type(enum,1B)
    body += bytes([0x40, 0x00, 0x00]) + struct.pack("<HB", 0, 1) + bytes([0, 1, 0])
    body += bytes([0x00, 5])  # file_id.type = 5 (workout)

    # Local 1: workout (global 26): field 4 sport(enum,1B), field 6 num_valid_steps(u16,2B), field 8 wkt_name(str,16B)
    name_bytes = name.encode("ascii")[:15].ljust(16, b"\x00")
    body += bytes([0x41, 0x00, 0x00]) + struct.pack("<HB", 26, 3) + bytes([4, 1, 0, 6, 2, 0x84, 8, 16, 7])
    body += bytes([0x01, 2]) + struct.pack("<H", len(steps)) + name_bytes

    # Local 2: workout_step (global 27):
    #   254: message_index (u16,2B)
    #   0:   wkt_step_name (str,16B)
    #   1:   duration_type (enum,1B) -> 0=time
    #   2:   duration_value (u32,4B) -> ms
    #   3:   target_type (enum,1B)
    #   4:   target_value (u32,4B) -> 0 (custom range)
    #   5:   custom_target_value_low (u32,4B)
    #   6:   custom_target_value_high (u32,4B)
    body += (
        bytes([0x42, 0x00, 0x00])
        + struct.pack("<HB", 27, 8)
        + bytes([
            254, 2, 0x84,
            0, 16, 7,
            1, 1, 0,
            2, 4, 0x86,
            3, 1, 0,
            4, 4, 0x86,
            5, 4, 0x86,
            6, 4, 0x86,
        ])
    )
    for idx, (label, dur_ms, ttype, lo, hi) in enumerate(steps):
        lbl = label.encode("ascii")[:15].ljust(16, b"\x00")
        body += bytes([0x02]) + struct.pack("<H", idx) + lbl + bytes([0]) + struct.pack("<I", dur_ms) + bytes([ttype]) + struct.pack("<III", 0, lo, hi)

    header_12 = struct.pack("<BBHI4s", 14, 0x20, 2100, len(body), b".FIT")
    header = header_12 + struct.pack("<H", _fit_crc16(header_12))
    payload = header + bytes(body)
    path.write_bytes(payload + struct.pack("<H", _fit_crc16(payload)))
    return path


class SilContext:
    def __init__(self, emu: BleEmulator, tmp_root: Path) -> None:
        self.emu = emu
        self.tmp_root = tmp_root
        self._counter = 0

    def workdir(self, label: str) -> tuple[Path, Path, Path]:
        self._counter += 1
        d = self.tmp_root / f"{self._counter:02d}_{label}"
        cfg = d / "cfg"
        out = d / "out"
        logs = d / "logs"
        cfg.mkdir(parents=True, exist_ok=True)
        out.mkdir(parents=True, exist_ok=True)
        logs.mkdir(parents=True, exist_ok=True)
        return cfg, out, logs


# ============================================================================
# Category A: Discovery, Service Advertisement, Role Detection & Reconnect
# ============================================================================

def test_scan_full_trainer(ctx: SilContext) -> None:
    cfg, _, logs = ctx.workdir("scan_full")
    ctx.emu.switch_profile("full_trainer")
    res = run_spinlock(["--scan"], cfg, logs, timeout=20)
    assert res.returncode == 0, f"--scan failed: {res.stderr}"
    matching = [ln for ln in res.stdout.splitlines() if "SL-FullTrainer" in ln]
    assert matching, f"SL-FullTrainer not found in scan output:\n{res.stdout}"
    line = matching[0]
    assert "trainer" in line and "heart-rate" in line, f"Expected both trainer and heart-rate roles: {line}"
    assert ctx.emu.mac.lower() in line.lower(), f"Expected MAC {ctx.emu.mac} in {line}"


def test_scan_trainer_only_roles(ctx: SilContext) -> None:
    cfg, _, logs = ctx.workdir("scan_trainer_only")
    ctx.emu.switch_profile("erg_sim_no_hrs")
    res = run_spinlock(["--scan"], cfg, logs, timeout=20)
    assert res.returncode == 0, res.stderr
    matching = [ln for ln in res.stdout.splitlines() if "SL-TrainerOnly" in ln]
    assert matching, f"SL-TrainerOnly not found:\n{res.stdout}"
    assert "trainer" in matching[0] and "heart-rate" not in matching[0], matching[0]


def test_scan_and_reject_hrs_only(ctx: SilContext) -> None:
    cfg, out, logs = ctx.workdir("hrs_only")
    ctx.emu.switch_profile("hrs_only")
    scan = run_spinlock(["--scan"], cfg, logs, timeout=20)
    assert scan.returncode == 0, scan.stderr
    matching = [ln for ln in scan.stdout.splitlines() if "SL-HRStrap" in ln]
    assert matching, f"SL-HRStrap not found:\n{scan.stdout}"
    assert "heart-rate" in matching[0] and "trainer" not in matching[0], matching[0]

    res = run_spinlock(
        ["--trainer", "SL-HRStrap", "--duration", "2", "--output", str(out / "bad.gpx")],
        cfg,
        logs,
        timeout=25,
    )
    assert res.returncode != 0, "Connecting --trainer to HRS-only device must fail"
    assert "Indoor Bike Data" in res.stderr, f"Unexpected stderr: {res.stderr}"
    ctx.emu.assert_disconnected()


def test_scan_and_reject_cps_only_power_meter(ctx: SilContext) -> None:
    cfg, out, logs = ctx.workdir("cps_only")
    ctx.emu.switch_profile("cps_only")
    scan = run_spinlock(["--scan"], cfg, logs, timeout=20)
    assert scan.returncode == 0, scan.stderr
    matching = [ln for ln in scan.stdout.splitlines() if "SL-PowerMeter" in ln]
    assert matching, f"SL-PowerMeter not found:\n{scan.stdout}"

    res = run_spinlock(
        ["--trainer", "SL-PowerMeter", "--duration", "2", "--output", str(out / "cps.gpx")],
        cfg,
        logs,
        timeout=25,
    )
    assert res.returncode != 0, "CPS-only device without FTMS should exit non-zero cleanly"
    assert "Indoor Bike Data" in res.stderr, f"Unexpected stderr: {res.stderr}"
    ctx.emu.assert_disconnected()


def test_connect_by_mac_address(ctx: SilContext) -> None:
    cfg, out, logs = ctx.workdir("connect_mac")
    ctx.emu.switch_profile("full_trainer")
    ctx.emu.set("MODE", "manual")
    ctx.emu.set("POWER", 200)
    ctx.emu.set("CADENCE", 180)
    ctx.emu.set("HR", 140)
    gpx = out / "mac.gpx"
    res = run_spinlock(
        ["--trainer", ctx.emu.mac.lower(), "--duration", "3", "--output", str(gpx)],
        cfg,
        logs,
        timeout=30,
    )
    assert res.returncode == 0, f"Connect by MAC failed: {res.stderr}"
    parsed = parse_gpx(gpx)
    assert len(parsed["points"]) >= 3
    assert any(p["power"] == 200 for p in parsed["points"]), parsed["points"]


def test_rescan_and_reride_after_disconnect_no_reboot(ctx: SilContext) -> None:
    """Verify advertising flags & UUIDs stay intact after connect/disconnect without MCU reboot."""
    cfg, out, logs = ctx.workdir("rescan_noreboot")
    ctx.emu.switch_profile("full_trainer")
    ctx.emu.set("MODE", "manual")
    ctx.emu.set("POWER", 190)
    ctx.emu.set("CADENCE", 170)
    ctx.emu.set("HR", 136)

    # First ride (connects & disconnects cleanly)
    res1 = run_spinlock(
        ["--trainer", "SL-FullTrainer", "--duration", "3", "--output", str(out / "leg1.gpx")],
        cfg,
        logs,
        timeout=30,
    )
    assert res1.returncode == 0, res1.stderr
    ctx.emu.assert_disconnected()
    ctx.emu.ensure_idle_advertising()

    # Clear BlueZ cache and scan again WITHOUT rebooting Arduino — catches stale advertising pointers!
    bluez_remove(ctx.emu.mac)
    time.sleep(0.3)
    scan = run_spinlock(["--scan"], cfg, logs, timeout=20)
    assert scan.returncode == 0, scan.stderr
    matching = [ln for ln in scan.stdout.splitlines() if "SL-FullTrainer" in ln]
    assert matching, f"SL-FullTrainer vanished after disconnect:\n{scan.stdout}"
    assert "trainer" in matching[0] and "heart-rate" in matching[0], (
        f"Advertising service UUIDs corrupted after disconnect: {matching[0]}"
    )

    # Second ride without reboot
    ctx.emu.set("POWER", 225)
    gpx2 = out / "leg2.gpx"
    res2 = run_spinlock(
        ["--trainer", "SL-FullTrainer", "--duration", "3", "--output", str(gpx2)],
        cfg,
        logs,
        timeout=30,
    )
    assert res2.returncode == 0, res2.stderr
    assert any(p["power"] == 225 for p in parse_gpx(gpx2)["points"])
    ctx.emu.assert_disconnected()


# ============================================================================
# Category B: FTMS Indoor Bike Data (0x2AD2) Parsing & Telemetry Fidelity
# ============================================================================

def test_ibd_standard_telemetry_and_gpx_fidelity(ctx: SilContext) -> None:
    cfg, out, logs = ctx.workdir("ibd_fidelity")
    ctx.emu.switch_profile("full_trainer")
    ctx.emu.set("MODE", "manual")
    ctx.emu.set("POWER", 235)
    ctx.emu.set("CADENCE", 184)  # 92.0 rpm
    ctx.emu.set("HR", 151)
    cur = ctx.emu.cursor()

    gpx = out / "fidelity.gpx"
    res = run_spinlock(
        ["--trainer", "SL-FullTrainer", "--route", "kerber", "--duration", "5", "--output", str(gpx)],
        cfg,
        logs,
        timeout=35,
    )
    assert res.returncode == 0, f"Ride failed: {res.stderr}"
    assert gpx.exists(), "GPX file not created"

    evs = ctx.emu.events(after=cur)
    subs = {e["char"] for e in evs if e.get("event") == "subscribe" and e.get("enabled")}
    assert {"2ad2", "2ad9", "2ada", "2a37"}.issubset(subs), f"Missing subscriptions: {subs}"

    parsed = parse_gpx(gpx)
    assert parsed["type"] == "VirtualRide"
    assert parsed["name"].startswith("Virtual ride - Kerber Hill")
    assert len(parsed["points"]) >= 4
    tail = parsed["points"][-3:]
    assert all(p["power"] == 235 for p in tail), f"Power mismatch: {tail}"
    assert all(p["cad"] == 92 for p in tail), f"Cadence mismatch: {tail}"
    assert all(p["hr"] == 151 for p in tail), f"HR mismatch: {tail}"
    first, last = parsed["points"][0], parsed["points"][-1]
    assert (first["lat"], first["lon"]) != (last["lat"], last["lon"]), "Rider did not advance"
    ctx.emu.assert_disconnected()


def test_ibd_all_optional_fields_layout(ctx: SilContext) -> None:
    """Exercise every optional field offset in FTMS 0x2AD2 (speed, avg speed, uint24 dist, 5-byte energy, etc.)."""
    cfg, out, logs = ctx.workdir("ibd_layouts")
    ctx.emu.switch_profile("erg_sim_no_hrs")
    ctx.emu.set("MODE", "manual")
    ctx.emu.set("POWER", 268)
    ctx.emu.set("CADENCE", 175)  # 87.5 rpm -> rounds to 88
    ctx.emu.set("HR", 159)

    # Layout 1: bit0=0 (Speed) + AvgSpeed(1) + Cad(2) + Res(5) + Power(6) + AvgPower(7) + HR(9) = 0x02E6 (15 B)
    ctx.emu.set("BIKE_FLAGS", "02E6")
    gpx1 = out / "layout1.gpx"
    res1 = run_spinlock(["--trainer", "SL-TrainerOnly", "--duration", "4", "--output", str(gpx1)], cfg, logs, timeout=30)
    assert res1.returncode == 0, res1.stderr
    p1 = parse_gpx(gpx1)["points"][-2:]
    assert all(p["power"] == 268 and p["cad"] == 88 and p["hr"] == 159 for p in p1), f"Layout 0x02E6 failed: {p1}"

    # Layout 2: bit0=1 (MoreData) + Cad(2) + Dist(4, 3B) + Power(6) + Energy(8, 5B) + HR(9) + Elapsed(11, 2B) = 0x0B55 (17 B)
    ctx.emu.set("POWER", 312)
    ctx.emu.set("CADENCE", 190)  # 95.0 rpm
    ctx.emu.set("HR", 167)
    ctx.emu.set("BIKE_FLAGS", "0B55")
    gpx2 = out / "layout2.gpx"
    res2 = run_spinlock(["--trainer", "SL-TrainerOnly", "--duration", "4", "--output", str(gpx2)], cfg, logs, timeout=30)
    assert res2.returncode == 0, res2.stderr
    p2 = parse_gpx(gpx2)["points"][-2:]
    assert all(p["power"] == 312 and p["cad"] == 95 and p["hr"] == 167 for p in p2), f"Layout 0x0B55 failed: {p2}"

    # Layout 3: bit0=1 (MoreData) + Cad(2) + AvgCad(3) + Power(6) + HR(9) + MET(10) + Remaining(12) = 0x164D (12 B)
    ctx.emu.set("POWER", 284)
    ctx.emu.set("CADENCE", 178)  # 89.0 rpm
    ctx.emu.set("HR", 155)
    ctx.emu.set("BIKE_FLAGS", "164D")
    gpx3 = out / "layout3.gpx"
    res3 = run_spinlock(["--trainer", "SL-TrainerOnly", "--duration", "4", "--output", str(gpx3)], cfg, logs, timeout=30)
    assert res3.returncode == 0, res3.stderr
    p3 = parse_gpx(gpx3)["points"][-2:]
    assert all(p["power"] == 284 and p["cad"] == 89 and p["hr"] == 155 for p in p3), f"Layout 0x164D failed: {p3}"


def test_ibd_negative_power_clamping(ctx: SilContext) -> None:
    cfg, out, logs = ctx.workdir("neg_power")
    ctx.emu.switch_profile("erg_sim_no_hrs")
    ctx.emu.set("MODE", "manual")
    ctx.emu.set("POWER", -25)
    ctx.emu.set("CADENCE", 0)
    ctx.emu.set("HR", 110)
    gpx = out / "neg.gpx"
    res = run_spinlock(["--trainer", "SL-TrainerOnly", "--duration", "4", "--output", str(gpx)], cfg, logs, timeout=30)
    assert res.returncode == 0, res.stderr
    pts = parse_gpx(gpx)["points"]
    assert len(pts) >= 3
    assert any(p["power"] == 0 for p in pts), f"Expected clamped 0 W power point, got: {pts}"
    for pt in pts:
        if pt["power"] is not None:
            assert pt["power"] >= 0, f"GPX recorded negative power: {pt}"


def test_ibd_truncated_packet_resilience(ctx: SilContext) -> None:
    cfg, out, logs = ctx.workdir("trunc_bike")
    ctx.emu.switch_profile("erg_sim_no_hrs")
    ctx.emu.set("MODE", "manual")
    ctx.emu.set("POWER", 195)
    ctx.emu.set("CADENCE", 170)
    ctx.emu.set("HR", 138)
    cur = ctx.emu.cursor()

    gpx = out / "trunc.gpx"
    with ManagedSpinlock(
        ["--trainer", "SL-TrainerOnly", "--duration", "6", "--output", str(gpx)], cfg, logs
    ) as proc:
        ctx.emu.wait_event(lambda e: e.get("action") == "start" and e.get("result") == 1, timeout=20, after=cur)
        time.sleep(1.5)
        fcur = ctx.emu.cursor()
        ctx.emu.fault("TRUNCATED_BIKE")
        ctx.emu.wait_event(
            lambda e: e.get("event") == "tx_fault" and e.get("kind") == "truncated_bike",
            timeout=5,
            after=fcur,
        )
        # Change power AFTER the malformed packet to prove Spinlock keeps processing subsequent valid packets
        ctx.emu.set("POWER", 242)
        res = proc.wait(timeout=25)
    assert res.returncode == 0, f"Spinlock failed after truncated bike packet: {res.stderr}"
    pts = parse_gpx(gpx)["points"]
    assert any(p["power"] == 242 for p in pts), f"Did not recover new power 242 after truncated packet: {pts}"


def test_ibd_split_packet_more_data(ctx: SilContext) -> None:
    """FTMS split record: packet 1 (MoreData=1) has Cadence+Power, packet 2 (MoreData=0) has Speed+HR."""
    cfg, out, logs = ctx.workdir("ibd_split")
    ctx.emu.switch_profile("erg_sim_no_hrs")
    ctx.emu.set("MODE", "manual")
    ctx.emu.set("POWER", 255)
    ctx.emu.set("CADENCE", 182)  # 91.0 rpm
    ctx.emu.set("HR", 156)
    ctx.emu.set("SPLIT_IBD", 1)

    gpx = out / "split.gpx"
    res = run_spinlock(["--trainer", "SL-TrainerOnly", "--duration", "4", "--output", str(gpx)], cfg, logs, timeout=30)
    assert res.returncode == 0, res.stderr
    pts = parse_gpx(gpx)["points"][-2:]
    assert all(p["power"] == 255 and p["cad"] == 91 and p["hr"] == 156 for p in pts), (
        f"Split FTMS record failed to merge fields: {pts}"
    )


# ============================================================================
# Category C: Heart Rate Service (0x180D / 0x2A37) Variations
# ============================================================================

def test_hrs_16bit_ee_rr_format(ctx: SilContext) -> None:
    """Test 16-bit HR + contact detected + Energy Expended + RR-Interval flags (0x1F)."""
    cfg, out, logs = ctx.workdir("hrs_16bit")
    ctx.emu.switch_profile("full_trainer")
    ctx.emu.set("MODE", "manual")
    ctx.emu.set("POWER", 210)
    ctx.emu.set("CADENCE", 176)
    ctx.emu.set("HR", 262)  # > 255 proves 16-bit decoding!
    ctx.emu.set("BIKE_FLAGS", "0044")  # Speed + Cad + Power, NO HR in IBD
    ctx.emu.set("HR_FLAGS", "1F")      # 16-bit | Contact Detected | EE | RR

    gpx = out / "hr16.gpx"
    res = run_spinlock(["--trainer", "SL-FullTrainer", "--duration", "4", "--output", str(gpx)], cfg, logs, timeout=30)
    assert res.returncode == 0, res.stderr
    pts = parse_gpx(gpx)["points"][-2:]
    assert all(p["hr"] == 262 for p in pts), f"Expected 16-bit HR=262 from HRS 0x2A37, got: {pts}"


def test_hrs_sensor_contact_lost_expires(ctx: SilContext) -> None:
    """When HRS reports contact-not-detected (0x04), HR must expire after STALE_AFTER (5s)."""
    cfg, out, logs = ctx.workdir("hrs_contact_lost")
    ctx.emu.switch_profile("full_trainer")
    ctx.emu.set("MODE", "manual")
    ctx.emu.set("POWER", 180)
    ctx.emu.set("CADENCE", 160)
    ctx.emu.set("HR", 148)
    ctx.emu.set("BIKE_FLAGS", "0044")  # no HR in IBD
    ctx.emu.set("HR_FLAGS", "06")      # 8-bit, contact detected
    cur = ctx.emu.cursor()

    gpx = out / "contact.gpx"
    with ManagedSpinlock(
        ["--trainer", "SL-FullTrainer", "--duration", "10", "--output", str(gpx)], cfg, logs
    ) as proc:
        ctx.emu.wait_event(lambda e: e.get("action") == "start" and e.get("result") == 1, timeout=20, after=cur)
        time.sleep(2.0)
        ctx.emu.set("HR_FLAGS", "04")  # contact supported, NOT detected
        res = proc.wait(timeout=30)
    assert res.returncode == 0, res.stderr
    pts = parse_gpx(gpx)["points"]
    assert any(p["hr"] == 148 for p in pts[:4]), f"Initial HR missing: {pts[:5]}"
    assert pts[-1]["hr"] is None, f"HR should have expired after contact lost >5s: {pts[-3:]}"


def test_hrs_explicit_same_device_flag(ctx: SilContext) -> None:
    """Passing --trainer X --hr X when X exposes both FTMS and HRS must still record HR."""
    cfg, out, logs = ctx.workdir("hrs_same_dev")
    ctx.emu.switch_profile("full_trainer")
    ctx.emu.set("MODE", "manual")
    ctx.emu.set("POWER", 190)
    ctx.emu.set("CADENCE", 168)
    ctx.emu.set("HR", 154)
    ctx.emu.set("BIKE_FLAGS", "0044")  # no HR in IBD; must come from 0x2A37
    ctx.emu.set("HR_FLAGS", "06")

    gpx = out / "same_dev_hr.gpx"
    res = run_spinlock(
        ["--trainer", "SL-FullTrainer", "--hr", "SL-FullTrainer", "--duration", "4", "--output", str(gpx)],
        cfg,
        logs,
        timeout=30,
    )
    assert res.returncode == 0, res.stderr
    pts = parse_gpx(gpx)["points"][-2:]
    assert all(p["hr"] == 154 for p in pts), f"Same-device --hr failed to record HR: {pts}"


def test_hrs_ibd_only_no_hrs_service(ctx: SilContext) -> None:
    cfg, out, logs = ctx.workdir("ibd_hr_only")
    ctx.emu.switch_profile("erg_sim_no_hrs")
    ctx.emu.set("MODE", "manual")
    ctx.emu.set("POWER", 175)
    ctx.emu.set("CADENCE", 166)
    ctx.emu.set("HR", 137)
    ctx.emu.set("BIKE_FLAGS", "0244")

    gpx = out / "ibd_hr.gpx"
    res = run_spinlock(["--trainer", "SL-TrainerOnly", "--duration", "4", "--output", str(gpx)], cfg, logs, timeout=30)
    assert res.returncode == 0, res.stderr
    pts = parse_gpx(gpx)["points"][-2:]
    assert all(p["hr"] == 137 for p in pts), pts


def test_hrs_truncated_resilience_and_zero_hr(ctx: SilContext) -> None:
    """Verify truncated 0x2A37 notification is ignored, recovery works, and HR=0 is handled cleanly."""
    cfg, out, logs = ctx.workdir("hrs_trunc")
    ctx.emu.switch_profile("full_trainer")
    ctx.emu.set("MODE", "manual")
    ctx.emu.set("POWER", 180)
    ctx.emu.set("CADENCE", 164)
    ctx.emu.set("HR", 141)
    ctx.emu.set("BIKE_FLAGS", "0044")  # HR only via HRS 0x2A37
    ctx.emu.set("HR_FLAGS", "06")
    cur = ctx.emu.cursor()

    gpx = out / "hr_trunc.gpx"
    with ManagedSpinlock(
        ["--trainer", "SL-FullTrainer", "--duration", "7", "--output", str(gpx)], cfg, logs
    ) as proc:
        ctx.emu.wait_event(lambda e: e.get("action") == "start" and e.get("result") == 1, timeout=20, after=cur)
        time.sleep(1.5)
        fcur = ctx.emu.cursor()
        ctx.emu.fault("TRUNCATED_HR")
        ctx.emu.wait_event(
            lambda e: e.get("event") == "tx_fault" and e.get("kind") == "truncated_hr",
            timeout=5,
            after=fcur,
        )
        ctx.emu.set("HR", 163)
        time.sleep(2.0)
        ctx.emu.set("HR", 0)
        res = proc.wait(timeout=25)
    assert res.returncode == 0, res.stderr
    pts = parse_gpx(gpx)["points"]
    assert any(p["hr"] == 163 for p in pts), f"Did not recover HR=163 after truncated HR packet: {pts}"
    assert any(p["hr"] == 0 for p in pts[-2:]), f"Expected HR=0 handled cleanly at end: {pts[-3:]}"


# ============================================================================
# Category D: FTMS SLOPE / Simulation Mode & Inclination Range Clamping
# ============================================================================

def test_sim_grade_commands_and_clamping_both_bounds(ctx: SilContext) -> None:
    """Verify FTMS 0x11 command sequence and BOTH negative (-50) and positive (+100) grade clamping."""
    cfg, out, logs = ctx.workdir("sim_clamp")
    ctx.emu.switch_profile("strict_ranges")  # 0x2AD5 inclination range: -0.5%..+1.0% (-50..+100 in 0.01%)
    ctx.emu.set("MODE", "sim_track")
    ctx.emu.set("POWER", 220)

    # 1) Kerber starts at -1.23% -> MUST clamp to EXACTLY -50 (-0.50%)
    cur1 = ctx.emu.cursor()
    res1 = run_spinlock(
        ["--trainer", "SL-StrictRange", "--route", "kerber", "--duration", "3", "--output", str(out / "neg_clamp.gpx")],
        cfg,
        logs,
        timeout=30,
    )
    assert res1.returncode == 0, res1.stderr
    evs1 = ctx.emu.events(after=cur1)
    req_idx = next((i for i, e in enumerate(evs1) if e.get("action") == "request_control" and e.get("result") == 1), None)
    sim_evs1 = [(i, e) for i, e in enumerate(evs1) if e.get("event") == "ftms_sim" and e.get("result") == 1]
    start_idx = next((i for i, e in enumerate(evs1) if e.get("action") == "start" and e.get("result") == 1), None)
    stop_idx = next((i for i, e in enumerate(evs1) if e.get("action") == "stop" and e.get("result") == 1), None)

    assert req_idx is not None and sim_evs1 and start_idx is not None and stop_idx is not None, evs1
    assert req_idx < sim_evs1[0][0] < start_idx < stop_idx, "FTMS command order wrong"
    assert sim_evs1[0][1]["grade_001pct"] == -50, f"Expected exact negative clamp -50 on Kerber, got: {sim_evs1[0][1]}"
    for _, se in sim_evs1:
        assert se["wind"] == 0 and se["crr"] == 40 and se["cw"] == 51, se
        assert -50 <= se["grade_001pct"] <= 100, f"Grade exceeded 0x2AD5 bounds: {se}"

    # 2) Late for Class starts at +3.26% -> MUST clamp to EXACTLY +100 (+1.00%)
    ctx.emu.assert_disconnected()
    ctx.emu.ensure_idle_advertising()
    cur2 = ctx.emu.cursor()
    res2 = run_spinlock(
        ["--trainer", "SL-StrictRange", "--route", "late-for-class", "--duration", "3", "--output", str(out / "pos_clamp.gpx")],
        cfg,
        logs,
        timeout=30,
    )
    assert res2.returncode == 0, res2.stderr
    sim_evs2 = [e for e in ctx.emu.events(after=cur2) if e.get("event") == "ftms_sim" and e.get("result") == 1]
    assert sim_evs2, "Missing FTMS sim command on Late for Class"
    assert sim_evs2[0]["grade_001pct"] == 100, f"Expected exact positive clamp +100 on Late for Class, got: {sim_evs2[0]}"


def test_sim_without_optional_inclination_range(ctx: SilContext) -> None:
    cfg, out, logs = ctx.workdir("no_incl")
    ctx.emu.switch_profile("no_incl_range")
    ctx.emu.set("MODE", "sim_track")
    ctx.emu.set("POWER", 200)
    cur = ctx.emu.cursor()

    gpx = out / "no_incl.gpx"
    res = run_spinlock(
        ["--trainer", "SL-NoInclRng", "--route", "late-for-class", "--duration", "3", "--output", str(gpx)],
        cfg,
        logs,
        timeout=30,
    )
    assert res.returncode == 0, res.stderr
    sim_evs = [e for e in ctx.emu.events(after=cur) if e.get("event") == "ftms_sim" and e.get("result") == 1]
    assert sim_evs, "Expected FTMS 0x11 even when optional 0x2AD5 is absent"
    # Late for Class starts at +3.26% -> rounded to 0.1% in RideControl => exact +330 (+3.30%)
    assert sim_evs[0]["grade_001pct"] == 330, f"Expected exact unclamped uphill grade 330, got: {sim_evs[0]}"


def test_meters_only_trainer_free_ride_and_erg_reject(ctx: SilContext) -> None:
    """meters_only exposes Control Point 0x2AD9 with target features=0; Spinlock must send 0 commands."""
    cfg, out, logs = ctx.workdir("meters_only")
    ctx.emu.switch_profile("meters_only")
    ctx.emu.set("MODE", "manual")
    ctx.emu.set("POWER", 185)
    ctx.emu.set("CADENCE", 164)
    ctx.emu.set("HR", 133)
    cur = ctx.emu.cursor()

    gpx = out / "meters.gpx"
    res = run_spinlock(["--trainer", "SL-MetersOnly", "--duration", "4", "--output", str(gpx)], cfg, logs, timeout=30)
    assert res.returncode == 0, res.stderr
    pts = parse_gpx(gpx)["points"][-2:]
    assert all(p["power"] == 185 and p["cad"] == 82 and p["hr"] == 133 for p in pts), pts
    ctrl_evs = [e for e in ctx.emu.events(after=cur) if str(e.get("event", "")).startswith("ftms_")]
    assert not ctrl_evs, f"Meters-only trainer should receive zero FTMS control commands: {ctrl_evs}"

    res_erg = run_spinlock(
        ["--trainer", "SL-MetersOnly", "--workout", "intervals", "--ftp", "200", "--output", str(out / "bad_erg.gpx")],
        cfg,
        logs,
        timeout=25,
    )
    assert res_erg.returncode != 0
    assert "does not support ERG" in res_erg.stderr, res_erg.stderr


# ============================================================================
# Category E: FTMS ERG Mode, Workouts (ZWO & FIT), Ramps, FlatRoad & Snapping
# ============================================================================

def test_erg_zwo_multistep_ramp_and_flat_road(ctx: SilContext) -> None:
    cfg, out, logs = ctx.workdir("erg_zwo")
    ctx.emu.switch_profile("full_trainer")
    ctx.emu.set("MODE", "erg_track")
    ctx.emu.set("CADENCE", 180)
    cur = ctx.emu.cursor()

    zwo = write_zwo(
        out / "sil_workout.zwo",
        "SIL Multistep",
        """    <SteadyState Duration="4" Power="1.00"/>
    <Ramp Duration="4" PowerLow="0.80" PowerHigh="1.20"/>
    <FreeRide Duration="3" FlatRoad="1"/>
    <SteadyState Duration="3" Power="0.75"/>""",
    )
    gpx = out / "erg_zwo.gpx"
    res = run_spinlock(
        ["--trainer", "SL-FullTrainer", "--workout", str(zwo), "--ftp", "200", "--output", str(gpx)],
        cfg,
        logs,
        timeout=45,
    )
    assert res.returncode == 0, f"ERG ZWO ride failed: {res.stderr}"
    assert gpx.exists(), "GPX missing"
    assert not gpx.with_suffix(".spin").exists(), "Completed workout must remove .spin journal"

    evs = ctx.emu.events(after=cur)
    pwr_cmds = [e["watts"] for e in evs if e.get("event") == "ftms_power" and e.get("result") == 1]
    sim_cmds = [e for e in evs if e.get("event") == "ftms_sim" and e.get("result") == 1]
    stops = [e for e in evs if e.get("action") == "stop" and e.get("result") == 1]

    assert pwr_cmds and pwr_cmds[0] == 200, f"Expected first ERG step 200 W, got: {pwr_cmds}"
    assert any(155 <= w <= 185 for w in pwr_cmds), f"Missing ramp start (~160 W): {pwr_cmds}"
    assert any(w >= 215 for w in pwr_cmds), f"Missing ramp climb (>215 W): {pwr_cmds}"
    assert pwr_cmds[-1] == 150, f"Expected final ERG step 150 W, got: {pwr_cmds}"
    assert all(e["grade_001pct"] == 0 for e in sim_cmds) and sim_cmds, (
        f"Expected all FlatRoad=1 sim commands to have grade 0: {sim_cmds}"
    )
    assert stops, "Expected FTMS Stop at workout completion"


def test_erg_power_snapping_and_preflight_bounds(ctx: SilContext) -> None:
    cfg, out, logs = ctx.workdir("erg_snap")
    ctx.emu.switch_profile("strict_ranges")  # 50..350 W, strict 5 W increment enforced by emulator!
    ctx.emu.set("MODE", "erg_track")

    # 1) Snapping: 202 W -> 200 W, 203 W -> 205 W (emulator rejects non-multiples of 5 W with 0x03!)
    zwo_snap = write_zwo(
        out / "snap.zwo",
        "Snap Test",
        """    <SteadyState Duration="2" Power="1.01"/>
    <SteadyState Duration="2" Power="1.015"/>""",
    )
    cur = ctx.emu.cursor()
    res = run_spinlock(
        ["--trainer", "SL-StrictRange", "--workout", str(zwo_snap), "--ftp", "200", "--output", str(out / "snap.gpx")],
        cfg,
        logs,
        timeout=35,
    )
    assert res.returncode == 0, res.stderr
    pwr_cmds = [e["watts"] for e in ctx.emu.events(after=cur) if e.get("event") == "ftms_power" and e.get("result") == 1]
    assert pwr_cmds == [200, 205], f"Expected exact snapped power sequence [200, 205], got: {pwr_cmds}"

    # 2) Out-of-range HIGH (400 W > 350 W) rejected in preflight
    zwo_hi = write_zwo(out / "high.zwo", "Too High", '    <SteadyState Duration="3" Power="2.00"/>')
    res_hi = run_spinlock(
        ["--trainer", "SL-StrictRange", "--workout", str(zwo_hi), "--ftp", "200", "--output", str(out / "hi.gpx")],
        cfg,
        logs,
        timeout=25,
    )
    assert res_hi.returncode != 0
    assert "between 50 and 350" in res_hi.stderr, res_hi.stderr
    ctx.emu.assert_disconnected()

    # 3) Out-of-range LOW (30 W < 50 W) rejected in preflight
    zwo_lo = write_zwo(out / "low.zwo", "Too Low", '    <SteadyState Duration="3" Power="0.15"/>')
    res_lo = run_spinlock(
        ["--trainer", "SL-StrictRange", "--workout", str(zwo_lo), "--ftp", "200", "--output", str(out / "lo.gpx")],
        cfg,
        logs,
        timeout=25,
    )
    assert res_lo.returncode != 0
    assert "between 50 and 350" in res_lo.stderr, res_lo.stderr
    ctx.emu.assert_disconnected()


def test_erg_only_trainer_freeride_transition(ctx: SilContext) -> None:
    cfg, out, logs = ctx.workdir("erg_only_trans")
    ctx.emu.switch_profile("erg_only")
    ctx.emu.set("MODE", "erg_track")
    cur = ctx.emu.cursor()

    zwo = write_zwo(
        out / "erg_free_erg.zwo",
        "ERG Free ERG",
        """    <SteadyState Duration="3" Power="0.90"/>
    <FreeRide Duration="3" FlatRoad="0"/>
    <SteadyState Duration="3" Power="1.10"/>""",
    )
    res = run_spinlock(
        ["--trainer", "SL-ErgOnly", "--workout", str(zwo), "--ftp", "200", "--output", str(out / "ef.gpx")],
        cfg,
        logs,
        timeout=40,
    )
    assert res.returncode == 0, res.stderr
    evs = ctx.emu.events(after=cur)
    pwrs = [e["watts"] for e in evs if e.get("event") == "ftms_power" and e.get("result") == 1]
    stops = [e for e in evs if e.get("action") == "stop" and e.get("result") == 1]
    starts = [e for e in evs if e.get("action") == "start" and e.get("result") == 1]
    assert pwrs == [180, 220], f"Expected [180, 220], got: {pwrs}"
    assert len(stops) >= 2 and len(starts) >= 2, f"Expected >=2 starts & >=2 stops: starts={starts}, stops={stops}"


def test_sim_only_trainer_allows_slope_rejects_erg(ctx: SilContext) -> None:
    cfg, out, logs = ctx.workdir("sim_only")
    ctx.emu.switch_profile("sim_only")
    ctx.emu.set("MODE", "sim_track")
    ctx.emu.set("POWER", 200)
    cur = ctx.emu.cursor()

    res_free = run_spinlock(
        ["--trainer", "SL-SimOnly", "--duration", "3", "--output", str(out / "sim.gpx")],
        cfg,
        logs,
        timeout=30,
    )
    assert res_free.returncode == 0, res_free.stderr
    assert any(e.get("event") == "ftms_sim" and e.get("result") == 1 for e in ctx.emu.events(after=cur))
    ctx.emu.assert_disconnected()

    res_erg = run_spinlock(
        ["--trainer", "SL-SimOnly", "--workout", "intervals", "--ftp", "200", "--output", str(out / "erg.gpx")],
        cfg,
        logs,
        timeout=25,
    )
    assert res_erg.returncode != 0
    assert "does not support ERG" in res_erg.stderr, res_erg.stderr


def test_fit_workout_erg_and_hr_block(ctx: SilContext) -> None:
    """Test a genuine binary Garmin .fit workout (power range midpoint -> HR-guided slope -> %FTP power)."""
    cfg, out, logs = ctx.workdir("fit_workout")
    ctx.emu.switch_profile("full_trainer")
    ctx.emu.set("MODE", "erg_track")
    cur = ctx.emu.cursor()

    fit = write_fit_workout(
        out / "sil.fit",
        "SIL FIT",
        [
            # Step 0: Power 170..190 W (encoded +1000) -> midpoint 180 W, 3s
            ("Warmup", 3000, 4, 1170, 1190),
            # Step 1: HR guided 135..145 bpm (encoded +100) -> switches to SLOPE, 3s
            ("HR Block", 3000, 1, 235, 245),
            # Step 2: Power 110%..120% FTP (at FTP=200 => 220..240 W -> midpoint 230 W), 3s
            ("Work", 3000, 4, 110, 120),
        ],
    )
    gpx = out / "fit.gpx"
    res = run_spinlock(
        ["--trainer", "SL-FullTrainer", "--workout", str(fit), "--ftp", "200", "--output", str(gpx)],
        cfg,
        logs,
        timeout=40,
    )
    assert res.returncode == 0, f"FIT workout failed: {res.stderr}"
    evs = ctx.emu.events(after=cur)
    pwrs = [e["watts"] for e in evs if e.get("event") == "ftms_power" and e.get("result") == 1]
    sims = [e for e in evs if e.get("event") == "ftms_sim" and e.get("result") == 1]
    assert pwrs == [180, 230], f"Expected FIT ERG targets [180, 230], got: {pwrs}"
    assert sims, "Expected SLOPE simulation command during FIT HR-guided step"
    assert not gpx.with_suffix(".spin").exists(), "Completed FIT workout should remove .spin journal"


# ============================================================================
# Category F: Interactive Pause/Resume (PTY) & Live Journal Resume
# ============================================================================

def test_pty_pause_resume_and_finish(ctx: SilContext) -> None:
    cfg, out, _ = ctx.workdir("pty_pause")
    ctx.emu.switch_profile("full_trainer")
    ctx.emu.set("MODE", "erg_track")
    ctx.emu.set("CADENCE", 176)
    cur = ctx.emu.cursor()

    zwo = write_zwo(out / "pause.zwo", "Pause Test", '    <SteadyState Duration="5" Power="1.00"/>')
    gpx = out / "paused.gpx"
    master_fd, slave_fd = pty.openpty()
    output_chunks: list[bytes] = []

    def drain() -> None:
        while True:
            r, _, _ = select.select([master_fd], [], [], 0.2)
            if not r:
                if proc.poll() is not None:
                    break
                continue
            try:
                data = os.read(master_fd, 4096)
                if not data:
                    break
                output_chunks.append(data)
            except OSError:
                break

    proc = subprocess.Popen(
        [str(SPINLOCK_BIN), "--trainer", "SL-FullTrainer", "--workout", str(zwo), "--ftp", "200", "--output", str(gpx)],
        cwd=str(REPO_ROOT),
        env=make_env(cfg),
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        close_fds=True,
    )
    os.close(slave_fd)
    t = threading.Thread(target=drain, daemon=True)
    t.start()
    try:
        ctx.emu.wait_event(lambda e: e.get("action") == "start" and e.get("result") == 1, timeout=20, after=cur)
        time.sleep(2.2)
        pcur = ctx.emu.cursor()
        os.write(master_fd, b" ")  # Pause!
        ctx.emu.wait_event(lambda e: e.get("action") == "pause" and e.get("result") == 1, timeout=8, after=pcur)
        time.sleep(2.0)
        rcur = ctx.emu.cursor()
        os.write(master_fd, b" ")  # Resume!
        # Must re-send target power AND Start/Resume after unpausing!
        ctx.emu.wait_event(lambda e: e.get("event") == "ftms_power" and e.get("watts") == 200, timeout=8, after=rcur)
        ctx.emu.wait_event(lambda e: e.get("action") == "start" and e.get("result") == 1, timeout=8, after=rcur)
        # The final power target gives way to grade control until the rider chooses Finish.
        ctx.emu.wait_event(lambda e: e.get("event") == "ftms_sim" and e.get("result") == 1, timeout=8, after=rcur)
        time.sleep(1.2)
        assert proc.poll() is None, "The last interval ended the interactive ride"
        os.write(master_fd, b"f")
        proc.wait(timeout=15)
    finally:
        if proc.poll() is None:
            proc.kill()
        t.join(timeout=2)
        os.close(master_fd)

    out_text = b"".join(output_chunks).decode(errors="replace")
    assert proc.returncode == 0, f"PTY ride exited {proc.returncode}: {out_text[-500:]}"
    assert gpx.exists() and not gpx.with_suffix(".spin").exists(), "Finish should remove .spin journal"
    parsed = parse_gpx(gpx)
    assert parsed["segments"] >= 2, f"Expected >=2 GPX track segments after pause/resume: {parsed['segments']}"
    # Five seconds of intervals, a two-second pause and a final stretch of free riding.
    assert parsed["span_s"] >= 7.5, f"Expected the recording to continue past the workout, got {parsed['span_s']:.2f}s"
    seg0 = [p for p in parsed["points"] if p["seg"] == 0]
    seg1 = [p for p in parsed["points"] if p["seg"] == 1]
    assert seg0 and seg1, parsed["points"]
    t_pause_start = datetime.fromisoformat(seg0[-1]["time"].replace("Z", "+00:00"))
    t_pause_end = datetime.fromisoformat(seg1[0]["time"].replace("Z", "+00:00"))
    pause_gap = (t_pause_end - t_pause_start).total_seconds()
    assert pause_gap >= 1.5, f"Expected >=1.5s timestamp gap across pause (no points during pause), got {pause_gap:.2f}s"
    ctx.emu.assert_disconnected()


def test_save_and_resume_live_ride(ctx: SilContext) -> None:
    cfg, out, logs = ctx.workdir("live_resume")
    ctx.emu.switch_profile("full_trainer")
    ctx.emu.set("MODE", "manual")
    ctx.emu.set("POWER", 215)
    ctx.emu.set("CADENCE", 176)
    ctx.emu.set("HR", 144)

    gpx = out / "resumable.gpx"
    spin = gpx.with_suffix(".spin")

    res1 = run_spinlock(
        ["--trainer", "SL-FullTrainer", "--route", "kerber", "--duration", "4", "--output", str(gpx)],
        cfg,
        logs,
        timeout=30,
    )
    assert res1.returncode == 0, res1.stderr
    assert gpx.exists() and spin.exists(), "Partial --duration ride must keep .spin journal"
    p1 = parse_gpx(gpx)
    ctx.emu.assert_disconnected()

    ctx.emu.ensure_idle_advertising()
    ctx.emu.set("POWER", 245)
    res2 = run_spinlock(["--resume", str(spin), "--duration", "3"], cfg, logs, timeout=30)
    assert res2.returncode == 0, f"Resume failed: {res2.stderr}"
    p2 = parse_gpx(gpx)
    assert p2["segments"] >= 2, f"Resumed GPX should have a new segment: {p2['segments']}"
    assert len(p2["points"]) > len(p1["points"]), "Resumed GPX did not append new points"
    assert any(p["power"] == 245 for p in p2["points"]), "Leg 2 live power missing after resume"


# ============================================================================
# Category G: Fault Injection (Stale Data, Control Loss, Reject, Timeout, Disconnect)
# ============================================================================

def test_stale_telemetry_expiration(ctx: SilContext) -> None:
    """Silence BLE notifications for 7s (> 5s STALE_AFTER), then resume; verify GPX drops & recovers telemetry."""
    cfg, out, logs = ctx.workdir("stale_telemetry")
    ctx.emu.switch_profile("erg_sim_no_hrs")
    ctx.emu.set("MODE", "manual")
    ctx.emu.set("POWER", 210)
    ctx.emu.set("CADENCE", 176)
    ctx.emu.set("HR", 145)
    cur = ctx.emu.cursor()

    gpx = out / "stale.gpx"
    with ManagedSpinlock(
        ["--trainer", "SL-TrainerOnly", "--duration", "13", "--output", str(gpx)], cfg, logs
    ) as proc:
        ctx.emu.wait_event(lambda e: e.get("action") == "start" and e.get("result") == 1, timeout=20, after=cur)
        time.sleep(2.5)
        ctx.emu.fault("SILENCE", 7000)
        res = proc.wait(timeout=35)

    assert res.returncode == 0, res.stderr
    pts = parse_gpx(gpx)["points"]
    has_early = any(p["power"] == 210 for p in pts[:4])
    has_stale_gap = any(p["power"] is None and p["cad"] is None and p["hr"] is None for p in pts[5:-1])
    has_recovery = pts[-1]["power"] == 210
    assert has_early, f"Early power missing: {pts[:4]}"
    assert has_stale_gap, f"Telemetry never expired during 7s silence: {pts}"
    assert has_recovery, f"Telemetry did not recover after silence ended: {pts[-3:]}"


def test_control_permission_lost_stops_ride(ctx: SilContext) -> None:
    cfg, out, logs = ctx.workdir("control_lost")
    ctx.emu.switch_profile("full_trainer")
    ctx.emu.set("MODE", "erg_track")
    cur = ctx.emu.cursor()

    zwo = write_zwo(out / "cl.zwo", "Control Lost", '    <SteadyState Duration="30" Power="1.00"/>')
    gpx = out / "cl.gpx"
    with ManagedSpinlock(
        ["--trainer", "SL-FullTrainer", "--workout", str(zwo), "--ftp", "200", "--output", str(gpx)], cfg, logs
    ) as proc:
        ctx.emu.wait_event(lambda e: e.get("action") == "start" and e.get("result") == 1, timeout=20, after=cur)
        time.sleep(1.0)
        t_inj = time.monotonic()
        ctx.emu.fault("CONTROL_LOST")
        res = proc.wait(timeout=10)
        elapsed_after = time.monotonic() - t_inj

    assert res.returncode != 0, "Ride must stop with error on FTMS Control Permission Lost (0xFF)"
    assert elapsed_after < 5.0, f"Took too long to detect control lost: {elapsed_after:.1f}s"
    assert "control permission lost" in res.stderr.lower(), f"Expected control permission lost error: {res.stderr!r}"
    ctx.emu.assert_disconnected()


def test_ftms_command_rejected_by_trainer(ctx: SilContext) -> None:
    cfg, out, logs = ctx.workdir("reject_op")
    ctx.emu.switch_profile("full_trainer")
    ctx.emu.set("MODE", "erg_track")
    ctx.emu.fault("REJECT_OP", "05", "04")  # Reject Set Target Power (0x05) with Operation Failed (0x04)

    zwo = write_zwo(out / "rej.zwo", "Reject Test", '    <SteadyState Duration="10" Power="1.00"/>')
    res = run_spinlock(
        ["--trainer", "SL-FullTrainer", "--workout", str(zwo), "--ftp", "200", "--output", str(out / "rej.gpx")],
        cfg,
        logs,
        timeout=25,
    )
    assert res.returncode != 0, "Rejected FTMS command must fail"
    assert "operation failed" in res.stderr.lower(), res.stderr
    ctx.emu.assert_disconnected()


def test_ftms_ack_timeout(ctx: SilContext) -> None:
    cfg, out, logs = ctx.workdir("drop_ack")
    ctx.emu.switch_profile("full_trainer")
    ctx.emu.fault("DROP_ACK", "1")  # Drop indication for Request Control (0x00)

    zwo = write_zwo(out / "ack.zwo", "Ack Timeout", '    <SteadyState Duration="10" Power="1.00"/>')
    res = run_spinlock(
        ["--trainer", "SL-FullTrainer", "--workout", str(zwo), "--ftp", "200", "--output", str(out / "ack.gpx")],
        cfg,
        logs,
        timeout=30,
    )
    assert res.returncode != 0, "Missing FTMS Control Point indication must time out with error"
    assert "no confirmation" in res.stderr.lower(), res.stderr
    ctx.emu.assert_disconnected()


def test_unexpected_ble_disconnect_mid_ride(ctx: SilContext) -> None:
    """Use a steady ERG block (no grade writes!) so ONLY true BLE disconnect detection can stop the ride."""
    cfg, out, logs = ctx.workdir("ble_disconnect")
    ctx.emu.switch_profile("full_trainer")
    ctx.emu.set("MODE", "erg_track")
    cur = ctx.emu.cursor()

    zwo = write_zwo(out / "steady_disc.zwo", "Disconnect Test", '    <SteadyState Duration="25" Power="1.00"/>')
    gpx = out / "disc.gpx"
    with ManagedSpinlock(
        ["--trainer", "SL-FullTrainer", "--workout", str(zwo), "--ftp", "200", "--output", str(gpx)], cfg, logs
    ) as proc:
        ctx.emu.wait_event(lambda e: e.get("action") == "start" and e.get("result") == 1, timeout=20, after=cur)
        time.sleep(2.0)
        t_inj = time.monotonic()
        ctx.emu.fault("DISCONNECT")
        try:
            res = proc.wait(timeout=12)
        except subprocess.TimeoutExpired:
            res = proc.terminate_and_read()
            raise AssertionError(
                "Spinlock hung after unexpected BLE disconnect during steady ERG! "
                f"stderr={res.stderr!r}"
            )
        elapsed_after = time.monotonic() - t_inj

    assert res.returncode != 0, f"Ride must fail on unexpected BLE disconnect! stderr={res.stderr!r}"
    assert elapsed_after < 3.5, f"Disconnect detection too slow: {elapsed_after:.1f}s"
    assert "disconnected" in res.stderr.lower() and "control" not in res.stderr.lower(), (
        f"Expected specific disconnect error (not control-lost): {res.stderr!r}"
    )


def test_mid_ride_start_rejection(ctx: SilContext) -> None:
    """Reject Start/Resume (0x07) with Control Not Permitted (0x05) after RequestControl & SetPower succeed."""
    cfg, out, logs = ctx.workdir("reject_start")
    ctx.emu.switch_profile("full_trainer")
    ctx.emu.fault("REJECT_OP", "07", "05")

    zwo = write_zwo(out / "rej_start.zwo", "Reject Start", '    <SteadyState Duration="10" Power="1.00"/>')
    res = run_spinlock(
        ["--trainer", "SL-FullTrainer", "--workout", str(zwo), "--ftp", "200", "--output", str(out / "rs.gpx")],
        cfg,
        logs,
        timeout=25,
    )
    assert res.returncode != 0, "Rejected Start/Resume must fail"
    assert "control not permitted" in res.stderr.lower(), res.stderr
    ctx.emu.assert_disconnected()


def test_mid_ride_freeride_stop_and_second_step_rejection(ctx: SilContext) -> None:
    """Verify mid-ride FTMS errors on ERG->FreeRide OP_STOP and on a second ERG step propagate cleanly."""
    # 1) Reject OP_STOP (0x08) when transitioning ERG -> FreeRide on erg_only trainer (M2 check!)
    cfg1, out1, logs1 = ctx.workdir("rej_freeride_stop")
    ctx.emu.switch_profile("erg_only")
    ctx.emu.set("MODE", "erg_track")
    cur1 = ctx.emu.cursor()

    zwo1 = write_zwo(
        out1 / "ef_rej.zwo",
        "FreeRide Stop Rej",
        """    <SteadyState Duration="3" Power="0.90"/>
    <FreeRide Duration="4" FlatRoad="0"/>""",
    )
    with ManagedSpinlock(
        ["--trainer", "SL-ErgOnly", "--workout", str(zwo1), "--ftp", "200", "--output", str(out1 / "ef.gpx")],
        cfg1,
        logs1,
    ) as proc:
        ctx.emu.wait_event(lambda e: e.get("action") == "start" and e.get("result") == 1, timeout=20, after=cur1)
        ctx.emu.fault("REJECT_OP", "08", "04")  # Reject OP_STOP when entering FreeRide!
        res1 = proc.wait(timeout=25)
    assert res1.returncode != 0, f"Rejected FreeRide OP_STOP must fail the ride! stderr={res1.stderr!r}"
    assert "operation failed" in res1.stderr.lower(), res1.stderr
    ctx.emu.assert_disconnected()

    # 2) Reject OP_SET_POWER (0x05) on Step 2 (mid-ride ERG transition!)
    cfg2, out2, logs2 = ctx.workdir("rej_step2_erg")
    ctx.emu.switch_profile("full_trainer")
    ctx.emu.set("MODE", "erg_track")
    cur2 = ctx.emu.cursor()

    zwo2 = write_zwo(
        out2 / "step2_rej.zwo",
        "Step 2 Rej",
        """    <SteadyState Duration="3" Power="0.90"/>
    <SteadyState Duration="5" Power="1.15"/>""",
    )
    with ManagedSpinlock(
        ["--trainer", "SL-FullTrainer", "--workout", str(zwo2), "--ftp", "200", "--output", str(out2 / "s2.gpx")],
        cfg2,
        logs2,
    ) as proc:
        ctx.emu.wait_event(lambda e: e.get("action") == "start" and e.get("result") == 1, timeout=20, after=cur2)
        ctx.emu.fault("REJECT_OP", "05", "04")  # Reject Step 2 Set Target Power!
        res2 = proc.wait(timeout=25)
    assert res2.returncode != 0, f"Rejected Step 2 ERG target must fail the ride! stderr={res2.stderr!r}"
    assert "operation failed" in res2.stderr.lower(), res2.stderr
    ctx.emu.assert_disconnected()


def test_sigint_stops_and_disconnects_trainer(ctx: SilContext) -> None:
    """Verify signal handling at prompts, mid-ride SIGINT/SIGTERM (terminal & GUI), and SIGHUP terminal close."""
    # 1) Prompt interruptibility: SIGINT and SIGTERM at the interactive Start menu must quit immediately!
    for sig_name, sig_num in [("SIGINT", signal.SIGINT), ("SIGTERM", signal.SIGTERM)]:
        cfg, _, _ = ctx.workdir(f"prompt_{sig_name.lower()}")
        m_fd, s_fd = pty.openpty()
        proc = subprocess.Popen(
            [str(SPINLOCK_BIN), "--terminal"],
            cwd=str(REPO_ROOT),
            env=make_env(cfg),
            stdin=s_fd,
            stdout=s_fd,
            stderr=s_fd,
            close_fds=True,
        )
        os.close(s_fd)
        try:
            time.sleep(0.5)
            proc.send_signal(sig_num)
            rc = proc.wait(timeout=3)
            assert rc != 0, f"Prompt should terminate on {sig_name}, got rc={rc}"
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=3)
            os.close(m_fd)

    # 2) Mid-ride SIGINT (terminal & headless GUI) and SIGTERM (terminal) must send FTMS Stop and disconnect cleanly
    for label, sig_num, extra_args, extra_env in [
        ("sigint_terminal", signal.SIGINT, [], None),
        ("sigterm_terminal", signal.SIGTERM, [], None),
        ("sigint_gui", signal.SIGINT, ["--gui"], {"SDL_VIDEODRIVER": "dummy"}),
    ]:
        cfg, out, logs = ctx.workdir(label)
        ctx.emu.switch_profile("full_trainer")
        ctx.emu.set("MODE", "erg_track")
        cur = ctx.emu.cursor()

        zwo = write_zwo(out / "sig.zwo", "Signal Test", '    <SteadyState Duration="30" Power="1.00"/>')
        gpx = out / "sig.gpx"
        with ManagedSpinlock(
            [*extra_args, "--trainer", "SL-FullTrainer", "--workout", str(zwo), "--ftp", "200", "--output", str(gpx)],
            cfg,
            logs,
            extra_env=extra_env,
        ) as proc:
            ctx.emu.wait_event(lambda e: e.get("action") == "start" and e.get("result") == 1, timeout=20, after=cur)
            time.sleep(1.2)
            scur = ctx.emu.cursor()
            proc.proc.send_signal(sig_num)
            res = proc.wait(timeout=10)

        assert res.returncode == 0, f"{label} exited {res.returncode}: {res.stderr}"
        evs = ctx.emu.events(after=scur)
        assert any(e.get("action") == "stop" and e.get("result") == 1 for e in evs), (
            f"{label} did not send FTMS Stop before exiting: {evs}"
        )
        ctx.emu.assert_disconnected()
        assert gpx.exists() and gpx.with_suffix(".spin").exists(), (
            f"{label} should save GPX and preserve .spin journal for resume"
        )

    # 3) Closing the pseudo-terminal mid-ride (real SIGHUP + dead stdout EIO!) must still Stop & disconnect trainer
    cfg, out, _ = ctx.workdir("sighup_pty_close")
    ctx.emu.switch_profile("full_trainer")
    ctx.emu.set("MODE", "erg_track")
    cur = ctx.emu.cursor()
    zwo = write_zwo(out / "hup.zwo", "SIGHUP Test", '    <SteadyState Duration="30" Power="1.00"/>')
    gpx = out / "hup.gpx"
    m_fd, s_fd = pty.openpty()
    stop_drain = threading.Event()

    def drain_pty() -> None:
        while not stop_drain.is_set():
            r, _, _ = select.select([m_fd], [], [], 0.1)
            if not r:
                continue
            try:
                if not os.read(m_fd, 4096):
                    break
            except OSError:
                break

    def attach_ctty() -> None:
        os.setsid()
        fcntl.ioctl(s_fd, termios.TIOCSCTTY, 0)

    proc = subprocess.Popen(
        [str(SPINLOCK_BIN), "--trainer", "SL-FullTrainer", "--workout", str(zwo), "--ftp", "200", "--output", str(gpx)],
        cwd=str(REPO_ROOT),
        env=make_env(cfg),
        stdin=s_fd,
        stdout=s_fd,
        stderr=s_fd,
        preexec_fn=attach_ctty,
        close_fds=True,
    )
    os.close(s_fd)
    t = threading.Thread(target=drain_pty, daemon=True)
    t.start()
    try:
        ctx.emu.wait_event(lambda e: e.get("action") == "start" and e.get("result") == 1, timeout=20, after=cur)
        time.sleep(1.2)
        scur = ctx.emu.cursor()
        stop_drain.set()
        t.join(timeout=1.0)
        os.close(m_fd)  # Kernel delivers SIGHUP to session leader and makes stdout/stderr EIO!
        m_fd = -1
        rc = proc.wait(timeout=10)
    finally:
        stop_drain.set()
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)
        if m_fd >= 0:
            os.close(m_fd)

    assert rc == 0, f"Closed-PTY SIGHUP exited with rc={rc} (aborted instead of clean exit!)"
    evs = ctx.emu.events(after=scur)
    assert any(e.get("action") == "stop" and e.get("result") == 1 for e in evs), (
        f"Closed-PTY SIGHUP did not send FTMS Stop: {evs}"
    )
    ctx.emu.assert_disconnected()
    assert gpx.exists() and gpx.with_suffix(".spin").exists()


# ============================================================================
# Category H: GUI Mode (--gui headless) Over Real BLE
# ============================================================================

def test_gui_headless_live_erg_and_control_lost(ctx: SilContext) -> None:
    cfg, out, logs = ctx.workdir("gui_ble")
    ctx.emu.switch_profile("full_trainer")
    ctx.emu.set("MODE", "erg_track")
    ctx.emu.set("CADENCE", 180)
    cur = ctx.emu.cursor()

    # 1) Normal 4s ERG workout completion in --gui (headless dummy)
    zwo = write_zwo(out / "gui_erg.zwo", "GUI ERG", '    <SteadyState Duration="4" Power="1.05"/>')
    gpx = out / "gui_erg.gpx"
    res = run_spinlock(
        ["--gui", "--trainer", "SL-FullTrainer", "--workout", str(zwo), "--ftp", "200", "--output", str(gpx)],
        cfg,
        logs,
        timeout=35,
        extra_env={"SDL_VIDEODRIVER": "dummy"},
    )
    assert res.returncode == 0, f"GUI ERG failed: {res.stderr}"
    evs = ctx.emu.events(after=cur)
    pwrs = [e["watts"] for e in evs if e.get("event") == "ftms_power" and e.get("result") == 1]
    stops = [e for e in evs if e.get("action") == "stop" and e.get("result") == 1]
    assert 210 in pwrs, f"GUI ERG did not send 210 W target: {pwrs}"
    assert stops, "GUI ERG did not send FTMS Stop at workout completion"
    assert not gpx.with_suffix(".spin").exists(), "Completed GUI workout must remove .spin journal"
    parsed = parse_gpx(gpx)
    assert parsed["span_s"] >= 3.5, f"GUI workout cut short (span={parsed['span_s']:.2f}s instead of ~4s)"

    # 2) Control loss during --gui ride MUST stop the ride with error!
    ctx.emu.assert_disconnected()
    ctx.emu.ensure_idle_advertising()
    cur2 = ctx.emu.cursor()
    zwo2 = write_zwo(out / "gui_cl.zwo", "GUI CL", '    <SteadyState Duration="25" Power="1.00"/>')
    gpx2 = out / "gui_cl.gpx"
    with ManagedSpinlock(
        [
            "--gui",
            "--trainer",
            "SL-FullTrainer",
            "--workout",
            str(zwo2),
            "--ftp",
            "200",
            "--duration",
            "25",
            "--output",
            str(gpx2),
        ],
        cfg,
        logs,
        extra_env={"SDL_VIDEODRIVER": "dummy"},
    ) as proc:
        ctx.emu.wait_event(lambda e: e.get("action") == "start" and e.get("result") == 1, timeout=20, after=cur2)
        time.sleep(1.0)
        ctx.emu.fault("CONTROL_LOST")
        try:
            res2 = proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            res2 = proc.terminate_and_read()
            raise AssertionError("GUI mode did NOT stop on FTMS Control Permission Lost (0xFF)!")

    assert res2.returncode != 0, f"GUI mode exited 0 despite Control Permission Lost! stderr={res2.stderr!r}"
    assert "control permission lost" in res2.stderr.lower(), f"Expected control permission lost in GUI stderr: {res2.stderr!r}"
    ctx.emu.assert_disconnected()


ALL_TESTS: list[tuple[str, Callable[[SilContext], None]]] = [
    ("A1_scan_full_trainer", test_scan_full_trainer),
    ("A2_scan_trainer_only_roles", test_scan_trainer_only_roles),
    ("A3_scan_and_reject_hrs_only", test_scan_and_reject_hrs_only),
    ("A4_scan_and_reject_cps_only", test_scan_and_reject_cps_only_power_meter),
    ("A5_connect_by_mac_address", test_connect_by_mac_address),
    ("A6_rescan_after_disconnect_no_reboot", test_rescan_and_reride_after_disconnect_no_reboot),
    ("B1_ibd_standard_telemetry_gpx", test_ibd_standard_telemetry_and_gpx_fidelity),
    ("B2_ibd_all_optional_fields", test_ibd_all_optional_fields_layout),
    ("B3_ibd_negative_power_clamp", test_ibd_negative_power_clamping),
    ("B4_ibd_truncated_resilience", test_ibd_truncated_packet_resilience),
    ("B5_ibd_split_packet_more_data", test_ibd_split_packet_more_data),
    ("C1_hrs_16bit_ee_rr", test_hrs_16bit_ee_rr_format),
    ("C2_hrs_contact_lost_expires", test_hrs_sensor_contact_lost_expires),
    ("C3_hrs_explicit_same_device", test_hrs_explicit_same_device_flag),
    ("C4_hrs_ibd_only_no_hrs_svc", test_hrs_ibd_only_no_hrs_service),
    ("C5_hrs_truncated_resilience", test_hrs_truncated_resilience_and_zero_hr),
    ("D1_sim_grade_and_clamping_both", test_sim_grade_commands_and_clamping_both_bounds),
    ("D2_sim_no_inclination_range", test_sim_without_optional_inclination_range),
    ("D3_meters_only_free_and_erg", test_meters_only_trainer_free_ride_and_erg_reject),
    ("E1_erg_zwo_ramp_and_flatroad", test_erg_zwo_multistep_ramp_and_flat_road),
    ("E2_erg_snapping_and_preflight", test_erg_power_snapping_and_preflight_bounds),
    ("E3_erg_only_freeride_trans", test_erg_only_trainer_freeride_transition),
    ("E4_sim_only_slope_vs_erg", test_sim_only_trainer_allows_slope_rejects_erg),
    ("E5_fit_workout_erg_and_hr", test_fit_workout_erg_and_hr_block),
    ("F1_pty_pause_resume_finish", test_pty_pause_resume_and_finish),
    ("F2_save_and_resume_live_ride", test_save_and_resume_live_ride),
    ("G1_stale_telemetry_expiration", test_stale_telemetry_expiration),
    ("G2_control_permission_lost", test_control_permission_lost_stops_ride),
    ("G3_ftms_command_rejected", test_ftms_command_rejected_by_trainer),
    ("G4_ftms_ack_timeout", test_ftms_ack_timeout),
    ("G5_unexpected_ble_disconnect", test_unexpected_ble_disconnect_mid_ride),
    ("G6_mid_ride_start_rejection", test_mid_ride_start_rejection),
    ("G7_mid_ride_stop_and_step2_rej", test_mid_ride_freeride_stop_and_second_step_rejection),
    ("G8_sigint_stops_and_disconnects", test_sigint_stops_and_disconnects_trainer),
    ("H1_gui_headless_erg_and_cl", test_gui_headless_live_erg_and_control_lost),
]


def check_binary_freshness() -> None:
    bin_mtime = SPINLOCK_BIN.stat().st_mtime
    newer = []
    build_inputs = [
        REPO_ROOT / "native" / "Cargo.toml",
        REPO_ROOT / "native" / "Cargo.lock",
        REPO_ROOT / "native" / "app" / "Cargo.toml",
        REPO_ROOT / "native" / "engine" / "Cargo.toml",
        *(REPO_ROOT / "data").glob("*.csv.gz"),
    ]
    for p in build_inputs:
        if p.exists() and p.stat().st_mtime > bin_mtime:
            newer.append(p.relative_to(REPO_ROOT))
    for src_dir in (REPO_ROOT / "native" / "app" / "src", REPO_ROOT / "native" / "engine" / "src"):
        for p in src_dir.rglob("*.rs"):
            if p.stat().st_mtime > bin_mtime:
                newer.append(p.relative_to(REPO_ROOT))
    if newer:
        print(
            f"ERROR: {SPINLOCK_BIN} is older than {len(newer)} build input(s), e.g. {newer[0]}! Rebuild first.",
            file=sys.stderr,
        )
        sys.exit(2)


def main() -> int:
    if not SPINLOCK_BIN.exists():
        print(f"Spinlock binary not found at {SPINLOCK_BIN}. Build it first.", file=sys.stderr)
        return 2
    check_binary_freshness()

    filters = sys.argv[1:]
    selected = [
        (name, fn)
        for name, fn in ALL_TESTS
        if not filters or any(f.lower() in name.lower() for f in filters)
    ]
    if not selected:
        print(f"No tests matched filters: {filters}", file=sys.stderr)
        return 2

    tmp_root = Path(tempfile.mkdtemp(prefix="spinlock-sil-"))
    emu = BleEmulator()
    passed = 0
    failed: list[tuple[str, str]] = []

    try:
        info = emu.open()
        print(
            f"Connected to emulator: profile={info['profile']} name={info['name']} "
            f"mac={info['mac']} services={info['services']}"
        )
        print(f"Testing binary: {SPINLOCK_BIN}")
        print(f"Running {len(selected)} SIL scenarios...\n")

        ctx = SilContext(emu, tmp_root)
        for name, fn in selected:
            t0 = time.monotonic()
            print(f"[RUN ] {name} ... ", end="", flush=True)
            try:
                fn(ctx)
                emu.assert_disconnected()
                dt = time.monotonic() - t0
                print(f"PASS ({dt:.1f}s)")
                passed += 1
            except Exception as exc:
                dt = time.monotonic() - t0
                print(f"FAIL ({dt:.1f}s): {exc}")
                failed.append((name, str(exc)))
                # Thorough recovery so a failed test never cascades into the next one
                try:
                    bluez_remove(emu.mac)
                    emu.reset_state()
                    emu.ensure_idle_advertising()
                except Exception:
                    pass
    finally:
        mac = emu.mac
        emu.close()
        bluez_remove(mac)
        shutil.rmtree(tmp_root, ignore_errors=True)

    print(f"\n=== SIL SUMMARY: {passed}/{len(selected)} passed, {len(failed)} failed ===")
    for name, err in failed:
        print(f"  FAIL {name}: {err}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
