# <img src="assets/icon.png" width="64" height="64" alt="" /> Spinlock

*a busy-waiting implementation for human beings*

Ride six Indiana courses or a seeded random circuit as a standalone native Rust binary (`spinlock`), with your choice of a **pixel-art graphical window** or a **2×-resolution true-color terminal view** (`▀`). Forked from [kalishert25/simple-power](https://github.com/kalishert25/simple-power). Indiana courses follow local fields, woods, towns, river crossings, and the Purdue campus ground plan in pixel art, complete with virtual pacers, lap banners and workout interval arches. The GUI fills its window with the pixel world and keeps live power, heart rate and cadence on a thin elevation line along the bottom edge; the terminal view adds glassmorphic HUD cards, an ERG compliance gauge, a sub-pixel route minimap, and 8×-resolution gradient elevation and interval charts.

![Kerber Hill climb in the terminal](docs/ride.png)

## Screenshots

![Kerber Hill in the graphical cycling display](docs/gui.png)

| Memorial Mall (Late for Class) | Downtown Attica (Nicotine) |
| :---: | :---: |
| ![Memorial Mall on Late for Class](docs/memorial-mall.png) | ![Downtown Attica on Nicotine](docs/attica.png) |

| Wind turbines (Excommunicated) | Bean Blossom climb (Sugar Crash) |
| :---: | :---: |
| ![Benton and White County wind farms on Excommunicated](docs/windmills.png) | ![Steep climb on Bean Blossom Road on Sugar Crash](docs/bean-blossom.png) |

![Wooded road on Sugar Crash](docs/sugar-crash-woods.png)

## Pixel-art GUI

Run `spinlock` to open the native graphical window (`winit` + `softbuffer`) on the course menu, which shows a picture from every course. Pick one with the mouse or the arrow keys and **Enter**. On the setup screen that follows, select **Connect sensors** to pair a trainer and heart-rate strap, and choose a free ride, pick intervals or select **New workout** to make your own. Once a trainer is connected, its live power, cadence and heart rate appear there and **Start ride** begins. The sensors stay connected from ride to ride, with the resistance off in between, and Spinlock [remembers them](#pair-a-trainer). **Demo ride** needs no trainer, and **Resume** carries on the latest saved ride. After each ride the window returns to the setup, and **All courses** or **Esc** goes back to the menu. The mouse, or **Tab** and **Enter**, operate every button. `spinlock --gui --route nicotine` skips the menu.

With `--gui` and one of `--demo`, `--trainer` or `--resume`, the window opens straight into the ride:

    spinlock --gui --demo --route late-for-class
    spinlock --gui --demo --route kerber --workout intervals --ftp 230 --gui-stats
    spinlock --gui --trainer "Trainer name" --hr "Strap name" --workout intervals --ftp 230

The world fills the whole window, at any size and shape. On an open stretch you can see up to 720 m along the road. Tall landmarks appear farther away. On a 1920×1200 display the landscape uses 960×600 pixels. The rider and controls use a separate 240×150 grid so they stay easy to see. Menus and setup screens use at least 320×200 pixels. The type is the public-domain X11 "fixed" font. The GUI targets 60 FPS during a ride. Course previews use the same detailed scenery. The camera trails the rider along the course, so in a bend the rider leans and moves to the inside together with the road; on roads the rider keeps to the right-hand lane, and on ground-plan stretches such as the Purdue campus to the mapped path.

Crossing the line starts the next lap without a prompt. Time, distance, climbing and workout progress carry on, and the whole ride stays in one recording.

The lap runs along the bottom edge as a thin elevation line with a dot at your position. Power, heart rate and cadence follow the dot and keep clear of the rider as far as the page allows, with ride time, distance and the grade under you on the other side; the grade turns orange from 4%. During a workout the top edge fills as the block runs, with its time left and target watts at the tip; the time grows for the last ten seconds and the next block is named for the last fifteen. Move the mouse to see the lap number, course name, speed, climbing and the **Pause**, **Finish** and **Save** buttons. They hide again after three seconds and stay while paused. The screen stays awake for the whole ride, in the terminal view too.

Keyboard controls in the GUI: **Space**, **P** or **Esc** pauses or resumes, **F** finishes and exports the GPX, **Q** saves for later, and **F11** toggles fullscreen. `--gui-stats` prints frame rate every five seconds. For an offscreen smoke test, set `SDL_VIDEODRIVER=dummy` and supply `--demo --duration 1`.

Rider settings live in a [settings file](#settings), and Strava linking runs from the terminal.

## Download a release

Prebuilt single-file binaries are published on [GitHub Releases](https://github.com/nabudahab/spinlock/releases)—no Python or Rust installation required:

| Computer | Download |
| --- | --- |
| Windows 10 or 11 | `spinlock-windows-x86_64.zip` |
| macOS (Apple silicon, M1+) | `spinlock-macos-arm64.tar.gz` |
| macOS (Intel) | `spinlock-macos-x86_64.tar.gz` |
| Linux PC | `spinlock-linux-x86_64.tar.gz` |
| Raspberry Pi / 64-bit ARM Linux | `spinlock-linux-arm64.tar.gz` |

Unpack the archive and run `spinlock` (`spinlock.exe` on Windows). On macOS, clear the quarantine flag with `xattr -d com.apple.quarantine spinlock` if needed and grant Bluetooth permission to your terminal. See [native/release/README.md](native/release/README.md) for platform notes.

## Build and start

Spinlock is a single standalone Rust executable with all course tables (`data/*.csv.gz`, including `data/plans.csv.gz`) embedded inside—no Python or separate runtime is needed to run it. Prebuilt release binaries are published for Linux (`x86_64`, `arm64`), macOS (`arm64`, `x86_64`), and Windows (`x86_64`).

To build from source, install Rust and, on Ubuntu/Debian, the Bluetooth and TLS development libraries:

    sudo apt install pkg-config libdbus-1-dev libssl-dev bluez
    cargo build --release --manifest-path native/Cargo.toml --bin spinlock

The compiled binary is `native/target/release/spinlock` (about 4.5 MB with LTO and stripping). Run it directly:

    ./native/target/release/spinlock
    ./native/target/release/spinlock --demo --route kerber --workout intervals

You can also disable optional features when building (`--no-default-features` with `--features ble` or `--features gui` in `native/app/Cargo.toml`).

On a computer with a screen, `spinlock` opens the [graphical window](#pixel-art-gui). `spinlock --terminal` opens the terminal start screen instead, as does plain `spinlock` where there is no screen, such as over SSH. The terminal start screen lets you choose a trainer, demo, or resume a saved ride, then pick a course and a workout. In a ride, **Space** or **P** pauses or resumes, **Q** saves for later, and **F** finishes and exports the ride. The view adapts to terminal size. An 80-column, 24-row terminal shows the 3D road, profile and interval chart, and a larger window adds virtual pacer tags and, from 96 columns, the sub-pixel route minimap. Colour terminals use 24-bit half-block pixel graphics when `COLORTERM=truecolor` or `24bit` is set (and 256-colour shading otherwise); set `NO_COLOR=1` for plain-ASCII monochrome. Redirecting standard output keeps ride summaries and skips the animated display. The ride keys still work when standard input is a terminal.

Bluetooth uses `btleplug` with the operating system's native backend (BlueZ on Linux, CoreBluetooth on macOS, WinRT on Windows). On macOS, grant Bluetooth permission to your terminal. Tanner Kalisher's original Odin/Raylib Windows build lives upstream at [kalishert25/simple-power](https://github.com/kalishert25/simple-power).

### Settings

Rider weight, bike weight, FTP, CdA and the trainer and strap last connected in the window are stored in `config.json` in your user config folder: `~/.config/spinlock/` on Linux, `~/Library/Application Support/Spinlock/` on macOS and `%APPDATA%\Spinlock\` on Windows. `SPINLOCK_CONFIG_DIR` moves the folder. The file is plain JSON and safe to edit by hand.

Rider plus bike weight is the mass in the speed model. CdA (drag area) is estimated from rider weight unless you set your own: a hoods-position 0.32 m² at 75 kg, scaled with frontal area from Bassett et al. (1999) at an average height. `--ftp`, `--mass` and `--cda` override the settings for one ride.

## Connect and ride

Spinlock connects directly to Bluetooth Low Energy (BLE) smart trainers that expose the Fitness Machine Service (FTMS), over the Generic Attribute Profile (GATT), using `btleplug`. FTMS specifies which GATT characteristics carry trainer telemetry and control; the standard Heart Rate Service supplies heart-rate measurements. No ANT+ dongle or intermediary training app is required.

Only one Spinlock runs at a time for each user, in the GUI or the terminal. A second one stops with "Spinlock is already running", so two windows never fight over a trainer, a ride or the settings. The lock is `spinlock.lock` in the config folder; the operating system releases it when Spinlock exits or crashes.

### Pair a trainer

1. Wake the trainer by pedaling and put on your heart-rate strap if you have one. Turn on Bluetooth (and make sure BlueZ is running on Ubuntu).
2. Close other apps that may already control the trainer.
3. Launch `spinlock`, pick a course and select **Connect sensors**. The list updates as devices wake up. Select your trainer, then your heart-rate strap or **from the trainer**, and select **Connect**. **All devices** also lists named devices that don't announce themselves as a trainer or strap.
4. Choose a workout, then select **Start ride**.

The window remembers the trainer and strap you connect. From then on it looks for them by itself when it opens, and again if one of them drops its connection between rides: just wake the trainer and put on the strap. The setup screen shows each one as "looking", "found" or "not found" while the search goes on, and connects once both are there. To ride without the strap or with other sensors, select **Connect sensors** and choose again. Closing the window disconnects them.

In the terminal menu (`spinlock --terminal`), choose **Pair a Bluetooth trainer** and type the numbers beside your trainer and strap when asked.

If the trainer drops its connection during a ride, the ride stops and stays saved. Wake the trainer and select **Resume** to reconnect and carry on.

You can also scan and connect directly from the command line:

    spinlock --scan
    spinlock --trainer "Trainer name" --hr "Strap name" --route kerber
    spinlock --trainer "Trainer name" --route random --seed 425 --mass 83
    spinlock --trainer "Trainer name" --workout intervals --ftp 230

Use the exact advertised name or the address shown by the scan. Rider and bike weight come from [Settings](#settings); `--mass` overrides their combined total in kilograms for one ride. Every start of Spinlock draws a fresh random-route seed. The route title includes the seed for riding it again.

The app reads FTMS Indoor Bike Data for power and cadence and records heart rate from the trainer or a separate Bluetooth Heart Rate Service monitor. Virtual speed is computed from measured power, grade, mass, drag and rolling resistance using implicit backward-Euler integration (route grade updated in steps of at most 0.25 s, physics integrated in sub-steps of at most 0.1 s, with real-time `dt` capped at 1.0 s), so positive power continues advancing uphill even on steep climbs such as Bean Blossom. Old sensor readings expire after five seconds and appear as dashes.

On a free ride, an FTMS trainer with simulation support changes resistance with the grade, clamped to the trainer's optional Supported Inclination Range (`0x2AD5`) when advertised. A telemetry-only trainer can ride the virtual course and displays **METERS ONLY**. ERG intervals require FTMS target-power support. The app checks all targets against the trainer's power range before the workout, uses its advertised watt increments, waits for command acknowledgements and stops the session on control loss. The watt target takes priority over grade during a power block, while terrain continues to affect virtual speed and climbing.

## Courses

Choose a course in the menu or pass its key to `--route`. Distances and climbing are per lap, measured from the bundled track.

| Course | Key | Distance | Climbing | On the ride |
| --- | --- | ---: | ---: | --- |
| Late for Class | `late-for-class` | 5.92 km | 46 m | State Street and Chauncey Hill, the Purdue campus (Memorial, Centennial, Purdue & Stadium Malls, Bell Tower, Engineering Fountain, Gateway to the Future), Northwestern Avenue, two Wabash crossings and downtown Lafayette with its courthouse, the whole lap from a real ground plan |
| Kerber Hill | `kerber` | 6.52 km | 69 m | Wooded Division Road climb, crest turn and open farm roads |
| Sugar Crash | `sugar-crash` | 22.63 km | 282 m | Wooded ridges near Hindustan, Anderson Road valley and steep Bean Blossom climb |
| Nicotine | `nicotine` | 58.00 km | 386 m | Attica loop from Division Road and South 700 West, including detailed Downtown Attica storefronts |
| Advanced | `advanced` | 67.68 km | 321 m | Farm roads between Advance, Jamestown and Ladoga |
| Excommunicated | `excommunicated` | 168.00 km | 703 m | West Lafayette and the Benton and White County wind farms |

    spinlock --demo --route nicotine

For a random countryside circuit, choose **Random route** (`random`). On its setup screen, select **Seed** or just type a number to ride a certain route, or **New route** for another random one; on the command line, use `--seed`. It is no real place, so its map position circles 0°N 0°E, in the open sea.

Scenery includes a deeper forest backdrop behind foreground trees (`WOODS_BACKSET = 14 m`), trees whose leaves and trunks move smoothly across pixel boundaries, 24-column historic storefronts with gap clipping and end walls in Downtown Attica, and the OpenStreetMap/NAIP-derived ground plan of the whole Late for Class lap (`data/plans.csv.gz`). [Terrain data](docs/terrain.md) · [Roadside scenery and its sources](docs/scenery.md)

## Workouts

Choose how to ride from the setup screen.

- **Free ride:** choose a course and ride without a prescribed workout.
- **Built-in intervals:** select **Workout** in the ride setup, enter `i` in the terminal menu or pass `--workout intervals`.
- **Custom workouts:** select **New workout** or import a cycling workout as a `.fit` or `.zwo` file.

### Create a workout

1. Pick a course, select **New workout** and type a name.
2. Set the first step’s duration in **Seconds** and its target as a percentage of your functional threshold power (**FTP**). Choose **Free** to ride that step without a power target.
3. Use **+ Step** to insert a step after the selected one. Click a bar in the timeline or use the left and right arrows to select a step. Click a number or move to it with **Tab**, then type to replace it.
4. Select **Save & select**, check your FTP in setup and start the ride. **Cancel** or **Esc** discards the draft.

Spinlock stores each workout as a `.zwo` file in `workouts/` inside your [config folder](#settings). Select **Workout** in setup to cycle through saved workouts on any course. Changing FTP adjusts the targets when you start the workout again.

### Import a workout from JOIN

1. Choose your planned cycling workout in JOIN and export it as a **FIT workout file**. See [JOIN's file export instructions](https://help.join.cc/hc/en-150/articles/24484847420177-Exporting-to-non-listed-Devices-Apps).
2. Run `spinlock --gui --workout ~/Downloads/workout.fit` to open the window with the file as its workout. In the terminal menu, enter the full path to the file at the workout prompt.
3. Set the same functional threshold power (FTP) in watts that you use in JOIN, so percentage-based power targets match your training plan. Then connect your trainer and optional heart-rate strap.

No JOIN account connection or cloud sync is required: Spinlock reads the downloaded file locally. You can also import a ZWO workout created in another workout editor, or skip the menu with the following commands:

    spinlock --trainer "Trainer name" --hr "Strap name" --workout ~/Downloads/workout.fit --ftp 230
    spinlock --demo --workout ~/Downloads/workout.zwo --ftp 230

Time-based FIT workouts support repeated blocks, open riding, power targets in watts or percent FTP and guided heart-rate targets. For a power range the ERG target is its midpoint. An HR block shows its prescribed bpm range, percent of maximum HR or zone while you pace yourself. ZWO supports warmups, ramps, cooldowns, steady efforts, repeated intervals and free riding. A free block marked FlatRoad uses zero trainer grade. Unsupported steps such as distance- or lap-button-ended intervals produce an error before riding.

The built-in **intervals** workout is 30 minutes, including a five-minute warmup, four three-minute work/two-minute recovery pairs and a five-minute cooldown. After the last block, the window and interactive terminal switch to free riding. Resistance follows the grade where supported. Press **F** to finish or **Q** to save for later. Offline replays and headless workouts stop at the last block. Use `--demo --fast --workout FILE --ftp WATTS` to replay an import without waiting in real time.

## Ride files

The recorder saves timestamped GPX files in `exports/` with `<type>VirtualRide</type>`, virtual coordinates and elevation, sensor power, cadence and heart rate. A pause creates a separate track segment. Missing measurements are omitted. Use `--output path/to/new.gpx` to pick a destination. An existing file is protected from overwrite.

### Resume a stopped ride

Beside each GPX file the recorder keeps a ride journal with the same name and a `.spin` suffix. It is a compact binary log, far smaller than the GPX, holding the course and seed, the workout steps in watts, FTP, mass, sensors and one 24-byte record per second with monotonic high-water marks. It is written as you ride and synced to disk every 30 records, so a crash, a closed window or a power cut loses at most the last few samples.

To carry on where a ride stopped, run `spinlock --resume` for the latest journal in `exports/`, or `spinlock --resume exports/ride-….spin` for an older one. The window's course menu and setup offer **Resume** and the terminal start screen **[3] Resume** for the latest one. Add `--gui` to `--resume` to resume in the window. The ride restarts from a standstill with its elapsed time, distance, climb and workout position intact. The GPX is rebuilt from the journal and continues in a new track segment, the same as after a pause. The journal supplies the course, workout, FTP, mass, CdA and demo mode. `--trainer` and `--hr` each replace their saved sensor on a live ride, and `--duration` counts the additional active seconds. Finishing a ride removes the `.spin` file after the GPX is saved. If you save for later after the last workout step, you resume in free ride. An interrupted ride, a ride saved for later, or one stopped early by `--duration` keeps its journal. `--resume` without a file skips a ride that another window is riding. A ride started too long ago can no longer continue, and `spinlock --resume FILE.spin` finishes and exports its GPX. Recovery checks that the GPX and journal share a folder and filename stem. For a nonempty GPX it also checks the Spinlock header and start time. If the header is damaged or the times differ, move the GPX aside and resume the journal to rebuild the track. An invalid saved workout stops recovery so a trainer ride cannot silently switch to free ride.

Simulator recordings have a **Demo** title and simulated sensor readings. They are never sent to Strava.

## Strava

Spinlock can upload each finished trainer ride to your Strava account. It has no shared Strava app, so you link it through your own Strava API application, which takes a minute to create:

1. Sign in at [strava.com/settings/api](https://www.strava.com/settings/api) and create an application. Strava requires a subscription to create one. Any name works; pick a category such as Training and enter `http://localhost` as the website.
2. Set **Authorization Callback Domain** to `localhost`.
3. Run `spinlock --strava-link` in a terminal, paste the **Client ID** and **Client Secret** from that page, then sign in to Strava in the browser and choose **Authorize**. Leave the box for uploading activities ticked; Spinlock needs it.

Spinlock catches Strava's answer on a one-off `localhost` address. If no browser opens on this computer, such as on a headless Pi over SSH, open the shown address on any other device and approve there. Its last page will not load, which is expected: copy that page's address, which contains `code=`, and paste it into Spinlock.

Once linked, each finished trainer ride uploads automatically by default. Spinlock requests a **Virtual Ride** on upload and confirms the sport type and trainer flag on the new activity. If the upload succeeds but this update fails, open the reported activity on Strava and check its sport type. The GPX stays on disk.

Retry a failed upload with `spinlock --strava-upload exports/ride-….gpx`. The file must have Spinlock’s live trainer title and no companion `.spin` journal. Finish a saved ride before uploading it. Duplicate uploads return a link to the existing activity when Strava supplies its ID. Run `spinlock --strava-unlink` to delete local tokens and request [revocation](https://developers.strava.com/docs/authentication/#deauthorization). Spinlock keeps the app keys for reconnecting. If Strava cannot confirm revocation, check [My Apps](https://www.strava.com/settings/apps).

The keys and tokens are kept in `strava.json` beside `config.json`, as plain text readable only by your user account (mode 0600 on Linux and macOS). They are not encrypted: the key to decrypt them would have to be stored on the same disk, so encryption would only hide them. This is the same approach as the GitHub and AWS command-line tools. Anyone who can read your files can use the tokens to upload to your Strava account until you disconnect, or until you revoke Spinlock under [strava.com/settings/apps](https://www.strava.com/settings/apps). [Strava's upload format](https://developers.strava.com/docs/uploads/) · [Strava's virtual trainer guidance](https://support.strava.com/en-us/articles/15401857-virtual-trainer-activities-on-strava)

## CLI options

Without options, `spinlock` opens the window on the course menu, or the terminal start screen where there is no screen. Run `spinlock --help` to see the same list from the binary.

| Option | Purpose |
| --- | --- |
| `--demo` | Ride with simulated trainer and heart-rate data |
| `--trainer NAME_OR_ADDRESS` | Connect to an FTMS smart trainer by name or address |
| `--scan` | List nearby Bluetooth devices and exit |
| `--gui` | Open the pixel-art graphical window, on the course menu or straight into a ride with `--demo`, `--trainer` or `--resume` |
| `--terminal` | Open the terminal start screen |
| `--gui-stats` | Print GUI frame rate every five seconds (requires `--gui`) |
| `--hr NAME_OR_ADDRESS` | Pair a separate Bluetooth heart-rate monitor |
| `--route COURSE` | Course key (`kerber` default, or `late-for-class`, `sugar-crash`, `nicotine`, `advanced`, `excommunicated`, `random`) |
| `--seed INT` | Ride a certain `random` route again |
| `--workout INTERVALS_OR_FILE` | Built-in `intervals`, a JOIN `.fit` file, or a `.zwo` file |
| `--ftp WATTS` | Functional threshold power in watts |
| `--mass KG` | Override combined rider-plus-bike mass in kg |
| `--cda M2` | Override aerodynamic drag area in m² |
| `--output PATH` | Write GPX to a new path (default: timestamped file in `exports/`) |
| `--duration SECONDS` | Finish after this many active seconds |
| `--fast` | Replay a finite `--demo` ride without waiting in real time |
| `--resume [RIDE.spin]` | Resume a stopped or crashed ride (default: latest in `exports/`) |
| `--strava-link` | Link your own Strava API app and exit |
| `--strava-unlink` | Disconnect Strava (keeping app keys) and exit |
| `--strava-upload RIDE.gpx` | Upload a saved trainer ride GPX to Strava and exit |
| `--engine-version` | Print version and exit |
| `-h`, `--help` | Show help and exit |

## Verify locally

    cargo test --manifest-path native/Cargo.toml
    cargo run --release --manifest-path native/Cargo.toml --bin spinlock -- --demo --route random --seed 425 --duration 120 --fast
    ./native/target/release/spinlock --engine-version

Unit and integration tests cover the pure-Rust engine, embedded Purdue campus ground plan, physics verification, workouts, journal, GPX, Strava uploads and Bluetooth parsing.
