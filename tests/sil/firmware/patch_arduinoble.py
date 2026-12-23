"""Pre-build patch for ArduinoBLE 2.1.1 bugs affecting FTMS Control Point and disconnects.

1. BLELocalCharacteristic::writeValue(BLEDevice, ...) calls writeValue(value, length),
   which sends an unsolicited ATT Indication/Notification echoing the central's write back
   before the application's BLEWritten handler can emit the FTMS 0x80 response.
2. HCIClass::handleEventPkt(EVT_DISCONN_COMPLETE) never resets _pendingPkt, which can
   eventually stall sendAclPkt() across repeated disconnects.
"""

from pathlib import Path

Import("env")  # type: ignore[name-defined]


def patch_file(path: Path, old: str, new: str, marker: str) -> None:
    if not path.exists():
        print(f"[patch_arduinoble] ERROR: expected file not found: {path}")
        env.Exit(1)
    text = path.read_text(encoding="utf-8")
    if marker in text:
        return
    if old not in text:
        print(f"[patch_arduinoble] ERROR: expected snippet not found in {path}")
        env.Exit(1)
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    print(f"[patch_arduinoble] Patched {path.name}")


libdeps = Path(env.subst("$PROJECT_LIBDEPS_DIR")) / env.subst("$PIOENV") / "ArduinoBLE" / "src"

patch_file(
    libdeps / "local" / "BLELocalCharacteristic.cpp",
    """void BLELocalCharacteristic::writeValue(BLEDevice device, const uint8_t value[], int length)
{
  _written = true;

  writeValue(value, length);

  if (_eventHandlers[BLEWritten]) {
    _eventHandlers[BLEWritten](device, BLECharacteristic(this));
  }
}""",
    """void BLELocalCharacteristic::writeValue(BLEDevice device, const uint8_t value[], int length)
{
  /* spinlock-sil: store remote write without echoing an ATT indication/notification */
  _written = true;

  _valueLength = min(length, _valueSize);
  memcpy(_value, value, _valueLength);
  if (_fixedLength) {
    _valueLength = _valueSize;
  }

  if (_eventHandlers[BLEWritten]) {
    _eventHandlers[BLEWritten](device, BLECharacteristic(this));
  }
}""",
    "spinlock-sil: store remote write",
)

patch_file(
    libdeps / "utility" / "HCI.cpp",
    """    ATT.removeConnection(disconnComplete->handle, disconnComplete->reason);
    L2CAPSignaling.removeConnection(disconnComplete->handle, disconnComplete->reason);""",
    """    /* spinlock-sil: clear pending ACL packet count on disconnect */
    _pendingPkt = 0;
    ATT.removeConnection(disconnComplete->handle, disconnComplete->reason);
    L2CAPSignaling.removeConnection(disconnComplete->handle, disconnComplete->reason);""",
    "spinlock-sil: clear pending ACL packet count",
)
