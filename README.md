# <img src="assets/icon.png" width="64" height="64" alt="" /> Spinlock

*a busy-waiting implementation for human beings*

Ride six Indiana courses or a seeded rolling circuit from a behind-the-rider 3D terminal world rendered with 2×-resolution true-color half-blocks (`▀`). Forked from [kalishert25/simple-power](https://github.com/kalishert25/simple-power). Indiana courses follow local fields, woods, towns and river crossings in pixel art. Virtual pacers, lap banners and workout interval arches share the road. Glassmorphic Zwift-style HUD cards show chunky half-block power numerals, an ERG target compliance gauge, heart rate, cadence, speed, grade and a 2×2 sub-pixel route minimap. Below, 8×-vertical-resolution gradient elevation and power-zone interval charts track your ride.

![Kerber Hill climb in the terminal](docs/ride.png)

## Pixel-art GUI on Raspberry Pi

From a graphical session in this checkout, open the ride setup with:

    .venv/bin/python -m spinlock --gui

![Kerber Hill in the graphical cycling display](docs/gui.png)

Use the arrows to preview a course. Select **Sensors** to scan for a trainer or leave it on demo. Choose a workout and select **Start ride**. Select a separate heart-rate strap after the trainer if desired. The mouse and Tab/Enter operate the controls. F11 toggles fullscreen. During a ride, Space pauses or resumes, and S or the cog button pauses and opens **Settings**. **Save for later** (Q) keeps the ride resumable. **Finish** (F) finalizes the GPX and clears its ride cache. To go straight into a ride or supply a heart-rate strap, FTP or workout file, use the usual ride options:

    .venv/bin/python -m spinlock --gui --demo --route urban-sprawl --gui-stats
    .venv/bin/python -m spinlock --gui --trainer "Trainer name" --hr "Strap name" --workout intervals --ftp 230

The native renderer targets 30 FPS with a 320 × 168 road scene and nearest-neighbor scaling. The GUI also has a lower-resolution Python renderer. Add `--gui-stats` to print presented FPS, process CPU, total Pi CPU, resident memory and available system memory every five seconds. For an offscreen measurement, set `SDL_VIDEODRIVER=dummy` and supply `--demo --duration 30`.

On a fresh 64-bit Raspberry Pi OS checkout, install the runtime wheels and build the native renderer on a standard Google Colab CPU:

    python3 -m venv .venv
    .venv/bin/pip install --only-binary=:all: pygame-ce 'bleak>=3,<4' 'garmin-fit-sdk>=21.200.0,<22'
    native/tools/colab-pi.sh

The script uses an authenticated Google Colab CLI (`colab` on PATH, or set `COLAB_CLI` to its executable). It sends the working source and tests to a dedicated standard-CPU session, runs the test suites, cross-compiles the ARM64 library, downloads it to `build/gui/` and stops the session. Account compute-unit rates and quotas apply. An installed Python package can use that library by setting `SPINLOCK_ENGINE` to its absolute path.

### Settings

Select **Settings** on the setup screen, or the cog during a ride, to set your rider weight, bike weight, FTP and CdA. Changes are saved at once to `config.json` in your user config folder: `~/.config/spinlock/` on Linux, `~/Library/Application Support/Spinlock/` on macOS and `%APPDATA%\Spinlock\` on Windows. The settings screen shows the exact path. `SPINLOCK_CONFIG_DIR` moves the folder. The file is plain JSON and safe to edit by hand.

Rider plus bike weight is the mass in the speed model. CdA (drag area) is estimated from rider weight unless you enter your own: a hoods-position 0.32 m² at 75 kg, scaled with frontal area from Bassett et al. (1999) at an average height. Clear the CdA field to return to the estimate. The FTP you enter before a trainer workout is remembered. Weight and CdA changes made during a ride apply immediately. Workout targets keep the FTP the ride started with, though power-zone colours follow the new value. `--ftp`, `--mass` and `--cda` override the settings for one ride.

## Start on Ubuntu

From this checkout, you can try the simulator immediately with Python 3.10 or newer.

    python3 -m spinlock --demo --route kerber --workout intervals

For a Bluetooth trainer, install the app in a virtual environment. Ubuntu's system packages are available with the first command if needed.

    sudo apt install python3-venv bluez
    python3 -m venv .venv
    .venv/bin/python -m pip install -e .
    .venv/bin/spinlock

The start screen lets you choose a trainer or demo, a course, and a workout. In a ride, **Space** or **P** pauses or resumes, **Q** saves for later and **F** finishes and exports the ride. The view adapts to terminal size. An 80-column, 24-row terminal shows the 3D road, profile and interval chart, and a larger window adds virtual pacer tags and, from 96 columns, the sub-pixel route minimap. Colour terminals use 24-bit half-block pixel graphics when `COLORTERM=truecolor` is set (and 256-colour shading otherwise); set `NO_COLOR=1` for pure plain-ASCII monochrome.

The Python edition uses Bleak's native Bluetooth backend on each OS (BlueZ on Linux, CoreBluetooth on macOS, WinRT on Windows). On macOS use the same virtual-environment commands after the Ubuntu package step and grant Bluetooth permission to your terminal. On Windows use Windows Terminal, run `py -m venv .venv`, then `.venv\Scripts\python -m pip install -e .` and `.venv\Scripts\spinlock`. Ubuntu is the tested platform; Tanner Kalisher's original Odin/Raylib Windows build lives upstream at [kalishert25/simple-power](https://github.com/kalishert25/simple-power).

## Connect and ride

Spinlock connects directly to Bluetooth Low Energy (BLE) smart trainers that expose the Fitness Machine Service (FTMS), over the Generic Attribute Profile (GATT), using the operating system's Bluetooth backend via Bleak. FTMS specifies which GATT characteristics carry trainer telemetry and control; the standard Heart Rate Service supplies heart-rate measurements. No ANT+ dongle or intermediary training app is required.

Only one Spinlock runs at a time for each user, in the GUI or the terminal. A second one stops with "Spinlock is already running", so two windows never fight over a trainer, a ride or the settings. The lock is `spinlock.lock` in the config folder; the operating system releases it when Spinlock exits or crashes.

### Pair a trainer

1. Wake the trainer by pedaling and put on your heart-rate strap if you have one. Turn on Bluetooth (and make sure BlueZ is running on Ubuntu).
2. Close other apps that may already control the trainer.
3. Launch `spinlock` and choose **Pair a Bluetooth trainer**, then select a course and workout.
4. Enter the number beside your trainer at the `Trainer number >` prompt, then enter the number beside your HR monitor at `HR strap number [Enter for trainer HR] >`. Press Enter to use the trainer's heart-rate data instead, if available.

After activating the virtual environment with `source .venv/bin/activate`, you can also scan and connect directly from the command line.

    spinlock --scan
    spinlock --trainer "Trainer name" --hr "Strap name" --route kerber
    spinlock --trainer "Trainer name" --route rolling --seed 425 --mass 83
    spinlock --trainer "Trainer name" --workout intervals --ftp 230

Use the exact advertised name or the address shown by the scan. Rider and bike weight come from [Settings](#settings); `--mass` overrides their combined total in kilograms for one ride. Every new rolling ride draws a fresh seed. The route title includes the seed for riding it again.

The app reads FTMS Indoor Bike Data for power and cadence and records heart rate from the trainer or a separate Bluetooth Heart Rate Service monitor. Virtual speed is computed from measured power, grade, mass, drag and rolling resistance. Old sensor readings expire after five seconds and appear as dashes.

On a free ride, an FTMS trainer with simulation support changes resistance with the grade. A telemetry-only trainer can ride the virtual course and displays **METERS ONLY**. ERG intervals require FTMS target-power support. The app checks all targets against the trainer's power range before the workout, uses its advertised watt increments, waits for command acknowledgements and stops the session on control loss. The watt target takes priority over grade during a power block, while terrain continues to affect virtual speed and climbing.

## Courses

Choose a course in the start screen or pass its key to `--route`. Distances and climbing are per lap, measured from the bundled track.

| Course | Key | Distance | Climbing | On the ride |
| --- | --- | ---: | ---: | --- |
| Urban Sprawl | `urban-sprawl` | 5.92 km | 46 m | Purdue Bell Tower, two Wabash crossings and the downtown courthouse |
| Kerber Hill | `kerber` | 6.52 km | 69 m | Wooded Division Road climb, crest turn and open farm roads |
| Sugar Crash | `sugar-crash` | 22.63 km | 282 m | Wooded ridges near Hindustan and the Anderson Road valley |
| Nicotine | `nicotine` | 58.00 km | 386 m | Attica loop from Division Road and South 700 West |
| Advanced | `advanced` | 67.68 km | 321 m | Farm roads between Advance, Jamestown and Ladoga |
| Excommunicated | `excommunicated` | 168.00 km | 703 m | West Lafayette and the Benton and White County wind farms |

    python3 -m spinlock --demo --route nicotine

For a generated countryside circuit, choose `rolling` and optionally supply a seed. Every course supports continuous laps. [Terrain data](docs/terrain.md) · [Roadside scenery and its sources](docs/scenery.md)

## Workouts

Spinlock offers three ways to ride:

- **Free ride:** choose a course and ride without a prescribed workout.
- **Built-in intervals:** select `i` in the start screen or pass `--workout intervals`.
- **Custom structured workouts:** import a cycling workout as a `.fit` or `.zwo` file. Create or schedule the workout in an external training app; Spinlock does not currently include a workout editor.

### Import a workout from JOIN

1. Choose your planned cycling workout in JOIN and export it as a **FIT workout file**. See [JOIN's file export instructions](https://help.join.cc/hc/en-150/articles/24484847420177-Exporting-to-non-listed-Devices-Apps).
2. Launch Spinlock, choose the Bluetooth trainer mode and a course, then enter the full path to the downloaded file at the workout prompt.
3. Enter the same functional threshold power (FTP) in watts that you use in JOIN, so percentage-based power targets match your training plan. Select your trainer and optional heart-rate strap when the scan results appear.

No JOIN account connection or cloud sync is required: Spinlock reads the downloaded file locally. You can also import a ZWO workout created in another workout editor, or skip the menu with the following commands:

    spinlock --trainer "Trainer name" --hr "Strap name" --workout ~/Downloads/workout.fit --ftp 230
    spinlock --demo --workout ~/Downloads/workout.zwo --ftp 230

Time-based FIT workouts support repeated blocks, open riding, power targets in watts or percent FTP and guided heart-rate targets. For a power range the ERG target is its midpoint. An HR block shows its prescribed bpm range, percent of maximum HR or zone while you pace yourself. ZWO supports warmups, ramps, cooldowns, steady efforts, repeated intervals and free riding. A free block marked FlatRoad uses zero trainer grade. Unsupported steps such as distance- or lap-button-ended intervals produce an error before riding.

The built-in **intervals** workout is 30 minutes, including a five-minute warmup, four three-minute work/two-minute recovery pairs and a five-minute cooldown. A power workout ends automatically at the last block. Use `--demo --fast --workout FILE --ftp WATTS` to replay an import without waiting in real time.

## Ride files

The recorder saves timestamped GPX files in `exports/` with the virtual coordinates and elevation, sensor power, cadence and heart rate. A pause creates a separate track segment. Missing measurements are omitted. Use `--output path/to/new.gpx` to pick a destination. An existing file is protected from overwrite.

### Resume a stopped ride

Beside each GPX file the recorder keeps a ride journal with the same name and a `.spin` suffix. It is a compact binary log, far smaller than the GPX, holding the course and seed, the workout steps in watts, FTP, mass, sensors and one 24-byte record per second. It is written as you ride and synced to disk every 30 seconds, so a crash, a closed window or a power cut loses at most the last few samples.

To carry on where a ride stopped, run `spinlock --resume` for the latest journal in `exports/`, or `spinlock --resume exports/ride-….spin` for an older one. The terminal garage offers **[3] Resume**. In the GUI, open **Saved rides** to browse the journals in `exports/`, newest first. Select a ride to resume it, finish it and export its GPX, or remove its cached journal. Removing a journal asks for confirmation and keeps any existing GPX. Add `--gui` to resume in the window. The ride restarts from a standstill with its elapsed time, distance, climb and workout position intact. The GPX is rebuilt from the journal and continues in a new track segment, the same as after a pause. The journal supplies the course, workout, FTP, mass, CdA and demo mode, including changes made in Settings during the ride. `--trainer` and `--hr` each replace their saved sensor on a live ride, and `--duration` counts the additional active seconds. Finishing a ride or reaching the end of its workout removes the `.spin` file after the GPX is saved. Looking up saved rides also finalizes completed workouts left by older versions. An interrupted ride, a ride saved for later, or one stopped early by `--duration` keeps its journal. `--resume` without a file skips a ride that another window is riding. A ride started more than about six weeks ago can no longer continue: **Saved rides** finishes and exports it, and `spinlock --resume FILE.spin` exports one kept outside `exports/`. Keep the journal and GPX together under the same filename stem. Recovery refuses to overwrite a GPX belonging to another ride.

Simulator recordings have a **Demo** title and simulated sensor readings. They are never sent to Strava.

## Strava

Spinlock can upload each finished trainer ride to your Strava account. It has no shared Strava app, so you link it through your own Strava API application, which takes a minute to create:

1. Sign in at [strava.com/settings/api](https://www.strava.com/settings/api) and create an application. Strava requires a subscription to create one. Any name works; pick a category such as Training and enter `http://localhost` as the website.
2. Set **Authorization Callback Domain** to `localhost`.
3. In Spinlock, open **Settings › Strava** (or run `spinlock --strava-link` in a terminal), select **Enter keys** and paste the **Client ID** and **Client Secret** from that page.
4. Select **Connect**, sign in to Strava in the browser and choose **Authorize**. Leave the box for uploading activities ticked; Spinlock needs it.

Spinlock catches Strava's answer on a one-off `localhost` address. If no browser opens on this computer, such as on a headless Pi over SSH, open the shown address on any other device and approve there. Its last page will not load, which is expected: copy that page's address, which contains `code=`, and paste it into Spinlock.

Once linked, each trainer ride uploads when you select **Finish** (a ride saved for later uploads once it is finished), as a Virtual Ride marked as a trainer activity, and the GUI shows a link to the activity. Finishing a ride from **Saved rides** uploads it too. Turn **Auto-upload** off on the Strava screen to keep rides local. The GPX always stays in `exports/`. Retry a failed upload with `spinlock --strava-upload exports/ride-….gpx`. Only finished trainer rides with a Spinlock trainer title and no companion `.spin` journal can be uploaded. A duplicate is reported as an existing activity. **Disconnect** (or `spinlock --strava-unlink`) deletes local tokens and requests revocation from Strava. If you disconnect offline, check [My Apps](https://www.strava.com/settings/apps). **Remove keys** also deletes the saved app keys.

The keys and tokens are kept in `strava.json` beside `config.json`, as plain text readable only by your user account (mode 0600 on Linux and macOS). They are not encrypted: the key to decrypt them would have to be stored on the same disk, so encryption would only hide them. This is the same approach as the GitHub and AWS command-line tools. Anyone who can read your files can use the tokens to upload to your Strava account until you disconnect, or until you revoke Spinlock under [strava.com/settings/apps](https://www.strava.com/settings/apps). [Strava's upload format](https://developers.strava.com/docs/uploads/) · [Strava's virtual trainer guidance](https://support.strava.com/en-us/articles/15401857-virtual-trainer-activities-on-strava)

## Verify locally

    .venv/bin/python -m unittest discover -s tests -v
    .venv/bin/spinlock --demo --route rolling --seed 425 --duration 120 --fast

Protocol tests use a mock FTMS trainer and HR strap. FIT tests decode binary workout files encoded with Garmin's SDK.
