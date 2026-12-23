# Spinlock BLE Hardware-in-the-Loop (HIL/SIL) Test Suite

Tests the native Rust `spinlock` binary over real Bluetooth Low Energy (BlueZ + `btleplug`) against an Arduino Nano 33 BLE (nRF52840) emulating standard Bluetooth SIG GATT profiles:

- **FTMS (`0x1826`)**: Indoor Bike Data (`0x2AD2`), Feature (`0x2ACC`), Control Point (`0x2AD9`), Status (`0x2ADA`), Supported Power Range (`0x2AD8`), Supported Inclination Range (`0x2AD5`), Supported Resistance Level Range (`0x2AD6`), plus FTMS Service Data in advertising (`0x16`).
- **HRS (`0x180D`)**: Heart Rate Measurement (`0x2A37`, 8-bit/16-bit, sensor contact flags, energy expended, RR intervals), Body Sensor Location (`0x2A38`), Heart Rate Control Point (`0x2A39`).
- **CPS (`0x1818`)**: Cycling Power Measurement (`0x2A63`, power, pedal balance, crank revolution timestamps), Cycling Power Feature (`0x2A65`), Sensor Location (`0x2A5D`).

## Prerequisites

- Linux with BlueZ (`bluetoothctl`) running and an Arduino Nano 33 BLE attached over USB
- Rust toolchain (`cargo`), PlatformIO (`pio`), and Python 3 with `pyserial` (`pip install pyserial`)

## Build and Run

1. Build `spinlock`:
   ```bash
   cargo build --release --manifest-path native/Cargo.toml --bin spinlock
   ```
2. Flash the Arduino Nano 33 BLE emulator:
   ```bash
   cd tests/sil/firmware && pio run -t upload
   ```
3. Run the 35-scenario test suite (requires BlueZ running and the Nano 33 BLE attached over USB):
   ```bash
   python3 -u tests/sil/test_spinlock_sil.py
   ```
   Pass substring filters (e.g. `python3 -u tests/sil/test_spinlock_sil.py G8 H1`) to run a subset.

## Known Untested Surfaces

- **Separate heart-rate strap (`--trainer A --hr B`)**: requires a second BLE peripheral; only same-device `--trainer A --hr A` and trainer-embedded HRS/IBD HR are exercised on a single Nano 33 BLE.
- **Windowed GUI event loop (`winit` + `softbuffer`)**: `SDL_VIDEODRIVER=dummy` exercises `run_headless_gui`, not the live X11/Wayland window: the setup screens, connecting from them (`Ui::wait`) and the ride loop (`run_gui_ride`).
- **Adapter power loss / `bluetoothd` restart**: the 3-error poll watchdog in `bluetooth.rs` is not triggered by unplugging the laptop's Bluetooth radio in automated tests.
- **CPS telemetry parsing**: Spinlock requires FTMS (`0x1826`) and does not subscribe to CPS (`0x2A63`), so the emulator's CPS notification path is verified only for clean discovery and rejection.
- **Other platforms and real trainers**: this suite runs on Linux/BlueZ against the nRF52840 emulator (not macOS CoreBluetooth, Windows WinRT, or physical smart trainers) and does not run in CI.
