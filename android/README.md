# Spinlock for Android

A plain Kotlin app with no AndroidX, Compose or other libraries. It's one `Activity` and a
`SurfaceView`. The Rust engine in `native/engine` draws the world and runs the ride physics. A small
JNI bridge in `rust/` exposes it to Kotlin. The course tables come straight from `spinlock/data`.

The app shows the desktop GUI's screens (`spinlock/gui.py`) on the same 960 x 600 pixel-art page,
scaled to fit the display:

- **Ride setup**: course preview with the rider, `<` `>` to change course, the course profile,
  Free ride or the built-in intervals, Settings, Saved rides and Start ride.
- **Ride**: the landscape with the sprite rider, the header with lap, distance and course profile,
  the power, speed, cadence, heart rate, time, grade and climbing bar, the workout chip, and Pause,
  Finish, Save for later and a settings cog. The Back button pauses, as Esc does on the desktop.
  Leaving the app pauses the ride.
- **Settings**: rider weight, bike weight, FTP and CdA in `config.json`, with the desktop app's
  keys, limits and CdA estimate. Values are typed on a pixel keypad. Weight and CdA apply to a ride
  in progress.
- **Saved rides**: resume, finish and export GPX, or remove a saved ride.

Rides record a `.spin` ride journal, byte-compatible with the desktop app's, so Save for later can
resume after the app closes or crashes. Finish writes the GPX in the desktop layout and removes the
journal. Both live in `Android/data/app.spinlock/files/exports/`. A journal copied to the desktop's
`exports/` resumes or exports there too.

Not in the Android app yet:

- **Bluetooth sensors.** Rides use simulated sensors only. Pairing an FTMS trainer and heart-rate
  strap is desktop-only.
- **Strava upload.** All Android rides use simulated sensors, and Spinlock never uploads demo rides
  to Strava, on the desktop either. This arrives with Bluetooth sensors.
- **FIT and ZWO workouts.** Only Free ride and the built-in intervals.

```
android/
  app/src/main/kotlin/app/spinlock/   MainActivity, SpinlockView (render thread), App (screens), Page (drawing),
                                      Settings (config.json), Journal (.spin and GPX), Engine (JNI declarations)
  app/src/test/                       JVM tests for Settings and Journal, against a journal written by Python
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
