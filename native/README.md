# Spinlock native engine

A Rust port of Spinlock's frame renderer: the half-block 3D world, riders and arches, the glass HUD,
the elevation and interval charts, the plain-ASCII and compact layouts, the course and scenery
loaders and the rolling-route generator. The Python files in `spinlock/` are the reference, and the
engine reproduces them pixel for pixel and byte for byte. `tools/parity.py` checks this.

It has no dependencies and builds a library with a C ABI, so the Python app can draw its frames
with the engine through `ctypes`. The library includes a small CLI. Bluetooth, the garage screen,
workout import and GPX recording stay in Python.

`native/` lives in the Spinlock repository and uses the checkout around it: the course tables in
`spinlock/data/` and the Python in `spinlock/`. It reads the same files the app reads, the gzip
tables (`*.csv.gz`) first and plain `*.csv` if those are missing. Two variables point it elsewhere:
`SPINLOCK_DATA` gives the CLI and `cargo test` another data folder, and `SPINLOCK_CHECKOUT` gives
`tools/parity.py` and `tools/bench.py` another Python checkout.

```
native/
  engine/src/        the crate: pymath (CPython arithmetic), pyrandom (MT19937), gzip (inflate),
                     color, pixels, terrain, scenery, view, sprites, world, screen, workout, ride, ffi
  engine/src/bin/    spinlock-native: frame / bench / demo
  engine/tests/      smoke tests (every course at odd sizes and in every colour mode)
  python/spinlock_native/   ctypes loader with a drop-in render(); install() patches spinlock.screen
  tools/parity.py    Python vs Rust: painters, trees, colours, rolling routes, worlds, whole screens
  tools/bench.py     Python vs Rust frame times over the same frames
  release/           one-file executables for friends: build.py, launcher.py, README.md
  engine/examples/worst.rs  finds unusually slow frames (cache rebuilds) in bench order
```

## Build

Install Rust once (on the Pi, minimal profile, in your home directory):

```sh
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal
```

Then, from `native/`:

```sh
CARGO_BUILD_JOBS=2 cargo build --release     # a few minutes on a Raspberry Pi 4
```

This produces `target/release/libspinlock_engine.so` (`.dylib` on macOS, `spinlock_engine.dll` on
Windows) and `target/release/spinlock-native`.

## Run

Ride the Python app with frames drawn by the engine, from the repository root:

```sh
PYTHONPATH=.:native/python python -m spinlock_native --demo --route nicotine
```

`spinlock_native` takes the same options as `python -m spinlock`. To use the engine from code:

```python
import spinlock_native
spinlock_native.install()        # spinlock.screen.render, and so Terminal.draw, now use the engine
```

`spinlock_native.render()` has the same signature as `spinlock.screen.render` and returns the same
text. If a frame needs something the engine does not take, it falls back to the Python renderer.
The two cases are scenery for a course that is not in `terrain.COURSES`, and an ERG target that is
not a whole number of watts. Set `SPINLOCK_ENGINE` to load the library from another path.

The CLI reads the course data from the checkout (or from `$SPINLOCK_DATA`):

```sh
target/release/spinlock-native frame nicotine 5200 120x30 --rgb     # one frame to stdout
target/release/spinlock-native frame kerber 1200 100x30 --plain --workout
target/release/spinlock-native bench                                # every 400 m, 3 sizes
target/release/spinlock-native demo urban-sprawl --workout          # simulated ride; q quits
```

## Test

```sh
cargo test --release                                     # unit and smoke tests (from native/)
python native/tools/parity.py                            # the full comparison (about 3 minutes)
python native/tools/parity.py --courses kerber --every 1000 --sizes 120x30   # a quick one
python native/tools/bench.py                             # Python vs Rust frame times
```

`parity.py` first compares the pieces one at a time. It draws every painter in `sprites.PAINTERS`
40 times with random scales, seeds, sizes and colours. It draws 300 trees and checks every colour
word the scenery uses, then compares 40 seeds of the rolling route. After that it renders a frame
every 400 m of every course at 120×30, 80×16 and 180×45, both as the world's pixel buffer and as
the whole screen in plain, 256-colour and truecolor text. The ride state varies from frame to frame:
speed, missing sensors, pauses, a workout with its laser arch, lap arches and descent streaks. The
tool exits 1 on any difference. `--dump DIR` saves mismatching frames from both sides.

Run the tool again whenever `sprites.py`, `world.py` or `screen.py` change. If a check reports a
painter missing from the engine, port that painter to `engine/src/sprites.rs`.

## Release

`release/build.py` makes a one-file executable for the computer it runs on: the Python app, the
course data and the engine library in a single program that needs neither Python nor Rust.
`release/launcher.py` is its entry point; it uses the engine, or the Python renderer if the library
won't load. `spinlock --engine-version` tells which.

```sh
python -m pip install pyinstaller ".[gui]"        # from the repository root
python native/release/build.py             # -> build/release/spinlock-<version>-<os>-<arch>.tar.gz/.zip
```

PyInstaller does not cross-compile, so `.github/workflows/release.yml` builds on GitHub's Windows,
macOS (Apple silicon and Intel) and Linux (x86_64 and arm64) machines and smoke-tests each build.
Pushing a tag such as `v0.1.0` publishes the five archives as a GitHub release, with
`release/README.md` (which is also inside every archive) as the notes.

## How it stays identical

The port follows CPython's arithmetic wherever it differs from Rust's:

- `round()` rounds ties to even.
- `//` and `%` floor, for integers and floats alike (CPython's `float_rem`).
- `max(a, b)` and `min(a, b)` keep the first argument on a tie.
- `sum()` of floats is Neumaier-compensated, as in Python 3.12 and later.
- `math.hypot` and `math.dist` use CPython's `vector_norm`.
- `random.Random(seed)` is MT19937 seeded through `init_by_array`.
- Slices, `center()` and `rfind()` count code points.

Expressions keep Python's operand order, and Rust does not fuse or reorder floating-point
operations, so every intermediate value rounds the same way. The caches in `sprites.py` and
`world.py` (columns, tree stamps, tints, forests) are deterministic and the engine keeps its own.
