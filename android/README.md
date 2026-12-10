# Spinlock for Android

A plain Kotlin app with no AndroidX, Compose or other libraries. It's one `Activity` and a
`SurfaceView`. The Rust engine in `native/engine` draws the world and runs the ride physics. A small
JNI bridge in `rust/` exposes it to Kotlin. The course tables come straight from `spinlock/data`.

The app shows the desktop GUI's screens (`spinlock/gui.py`) on the same 960 x 600 pixel-art page,
scaled to fit the display:

- **Ride setup**: course preview with the rider, `<` `>` to change course, the course profile,
  sensors, the workout, Settings, Saved rides and Start ride.
- **Sensors**: scans for FTMS trainers and heart-rate straps, as the desktop GUI does. Pick Demo
  sensors or a trainer, then the trainer's own heart rate or a strap. Android asks for the Nearby
  devices permission first (Location on Android 11 and older).
- **Workouts**: Free ride, the built-in intervals, or a JOIN `.fit` or `.zwo` file picked from the
  phone's files. Imported files stay in the list. The loader follows `spinlock/workouts.py`.
- **Ride**: the landscape with the sprite rider, the header with lap, distance and course profile,
  the power, speed, cadence, heart rate, time, grade and climbing bar, the workout chip, and Pause,
  Finish, Save for later and a settings cog. With a trainer, workout steps set ERG power and free
  riding sends the road's grade, at most once a second except at step boundaries
  (`__main__.RideControl`). Pausing pauses the trainer. A lost connection or lost control stops the
  ride and keeps it for later. The Back button pauses, as Esc does on the desktop. Leaving the app
  pauses the ride.
- **Settings**: rider weight, bike weight, FTP and CdA in `config.json`, with the desktop app's
  keys, limits and CdA estimate. Values are typed on a pixel keypad. Weight and CdA apply to a ride
  in progress. A trainer workout without an FTP asks for one first.
- **Strava**: the desktop's setup with your own Strava API application. Type the Client ID, paste
  the Client Secret, then Connect: the phone's browser hands the approval back to Spinlock on
  `127.0.0.1`. Finished trainer rides upload, and Upload a finished ride sends one again. Demo
  rides never upload.
- **Saved rides**: resume, finish and export GPX, or remove a saved ride. A trainer ride reconnects
  the trainer and strap it was ridden with.

Rides record a `.spin` ride journal, byte-compatible with the desktop app's, so Save for later can
resume after the app closes or crashes. Finish writes the GPX in the desktop layout and removes the
journal. Both live in `Android/data/app.spinlock/files/exports/`. A journal copied to the desktop's
`exports/` resumes or exports there too.

Not tested on hardware yet: the Bluetooth code follows the desktop's FTMS logic and its protocol
parts have JVM tests, but it has not met a real trainer, strap or phone. If the app is closed
mid-ride without Save for later, Android may end the process before the trainer is told to stop.

```
android/
  app/src/main/kotlin/app/spinlock/   MainActivity, SpinlockView (render thread), App (screens), Page (drawing),
                                      Settings (config.json), Journal (.spin and GPX), Engine (JNI declarations),
                                      Ftms and Bluetooth (trainer and strap), Sensors (scan screens),
                                      Workouts (FIT and ZWO), Strava and StravaScreens
  app/src/test/                       JVM tests for Settings, Journal, FTMS parsing and workout files
  rust/                               the JNI bridge crate (its own workspace; only dependency: jni-sys)
  build-native.sh                     cross-compiles the bridge with the NDK; Gradle runs it before each build
  colab-build.sh                      builds the APK on a Colab CPU
```

## Build

The Android SDK has no ARM64 Linux build tools, so on the Pi, build on Colab:

```sh
COLAB_CLI=/path/to/colab android/colab-build.sh            # build/android/spinlock.apk
COLAB_CLI=/path/to/colab android/colab-build.sh "testReleaseUnitTest assembleRelease"
```

On an x86_64 or macOS machine with JDK 17, the Android SDK and NDK, and Rust with
`rustup target add aarch64-linux-android`:

```sh
cd android
./gradlew testReleaseUnitTest assembleRelease               # app/build/outputs/apk/release/
./gradlew installDebug -PspinlockAbis=arm64-v8a,x86_64     # also runs on the emulator
```

The release build is signed with the debug key so it can be sideloaded. Install it with
`adb install build/android/spinlock.apk`, or copy it to the phone and open it.
