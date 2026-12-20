# Spinlock native workspace

`native/` holds the entire pure-Rust Spinlock workspace (`native/Cargo.toml`):

- `engine/` (`spinlock-engine`): course and scenery loaders (embedding `data/*.csv.gz`, including
  `data/plans.csv.gz`), rolling-route generator, cycling physics (implicit backward-Euler
  integration), workout state machine, pixel-art 3D world and sprites, world labels, and terminal
  half-block/plain-ASCII renderer. It has no external dependencies.
- `app/` (`spinlock`): the standalone CLI, raw-mode terminal UI (`tui.rs`), 960×600 pixel-art GUI
  (`gui.rs`, using `winit`, `softbuffer`, and `ab_glyph`), FTMS/HR Bluetooth client (`bluetooth.rs`,
  using `btleplug`), config and single-instance lock (`config.rs`), `VirtualRide` GPX writer
  (`gpx.rs`), binary `.spin` ride journal (`journal.rs`), ZWO/FIT workout loaders (`workouts.rs`),
  and Strava OAuth/upload client (`strava.rs`).

```
native/
  Cargo.toml              workspace definition and size-optimized release profile
  engine/src/             spinlock-engine library (zero external dependencies)
  engine/src/bin/         spinlock-native CLI: frame / bench / demo
  engine/tests/           smoke and embedded ground-plan tests
  engine/examples/        worst.rs (slow-frame finder)
  app/src/                spinlock binary (CLI, TUI, GUI, BLE, GPX, journal, workouts, Strava)
  release/README.md       release notes bundled with GitHub release archives
```

## Build

Install Rust once, and on Ubuntu/Debian install the Bluetooth and TLS development libraries:

```sh
sudo apt install pkg-config libdbus-1-dev libssl-dev bluez
```

From the repository root:

```sh
cargo build --release --manifest-path native/Cargo.toml --bin spinlock
```

This produces `native/target/release/spinlock` (about 3.6 MB with LTO and stripping). Optional
features in `native/app/Cargo.toml`:

- `ble` (default): Bluetooth smart trainer and HR monitor support via `btleplug`.
- `gui` (default): 960×600 pixel-art window via `winit`, `softbuffer`, and `ab_glyph`.

Build without them using `--no-default-features` and re-enable only what you need (for example
`--no-default-features --features ble` for a headless terminal-only build).

## Run

```sh
./native/target/release/spinlock                                 # interactive start screen
./native/target/release/spinlock --gui --demo --route kerber     # pixel-art ride window
./native/target/release/spinlock --demo --route nicotine         # terminal 3D ride
```

`spinlock-native` renders individual frames, benchmarks frame times, or runs a minimal engine demo
without Bluetooth or recording:

```sh
cargo run --release --manifest-path native/Cargo.toml --bin spinlock-native -- frame nicotine 5200 120x30 --rgb
cargo run --release --manifest-path native/Cargo.toml --bin spinlock-native -- frame kerber 1200 100x30 --plain --workout
cargo run --release --manifest-path native/Cargo.toml --bin spinlock-native -- bench
cargo run --release --manifest-path native/Cargo.toml --bin spinlock-native -- demo urban-sprawl --workout
```

Set `SPINLOCK_DATA` to load course tables from an alternate directory instead of the embedded
`data/*.csv.gz` tables.

## Test

```sh
cargo test --manifest-path native/Cargo.toml
```

This runs unit and integration tests across `spinlock-engine` and `spinlock`, including course and
ground-plan loading, physics parity and steep-climb checks, workouts, journals, GPX output, Strava
uploads, and Bluetooth parsing.

## Release

`.github/workflows/release.yml` tests and builds pure-Rust `spinlock` binaries for `linux-x86_64`,
`linux-arm64`, `windows-x86_64`, `macos-arm64`, and `macos-x86_64`. Pushing a tag such as `v0.2.0`
publishes the five archives as a GitHub release using `native/release/README.md` as the notes.

## Engine arithmetic notes

`engine/` preserves CPython-compatible arithmetic (`pymath.rs`, `pyrandom.rs`) so deterministic
rolling routes, sprites, caches, and world frames stay reproducible:

- `round()` rounds ties to even.
- `//` and `%` floor for integers and floats alike.
- `max(a, b)` and `min(a, b)` keep the first argument on a tie.
- `sum()` of floats uses Neumaier compensation.
- `math.hypot` and `math.dist` match CPython's `vector_norm`.
- `random.Random(seed)` is MT19937 seeded through `init_by_array`.
- Slices, `center()`, and `rfind()` count Unicode code points.
