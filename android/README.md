# Spinlock for Android

A plain Kotlin app with no AndroidX, Compose or other libraries. It's one `Activity` and a
`SurfaceView`. The Rust engine in `native/engine` does the drawing and the ride physics. A small JNI
bridge in `rust/` exposes it to Kotlin. The course tables come straight from `spinlock/data`.

For now the app is a demo ride on Kerber Hill with simulated sensors. Tap to pause or resume.

```
android/
  app/src/main/kotlin/app/spinlock/   MainActivity, RideView (render loop), Engine (JNI declarations)
  rust/                               the JNI bridge crate (its own workspace; only dependency: jni-sys)
  build-native.sh                     cross-compiles the bridge with the NDK; Gradle runs it before each build
  colab-build.sh                      builds the APK on a Colab CPU
```

## Build

The Android SDK has no ARM64 Linux build tools, so on the Pi, build on Colab:

```sh
COLAB_CLI=/path/to/colab android/colab-build.sh            # build/android/spinlock.apk
```

On an x86_64 or macOS machine with JDK 17, the Android SDK and NDK, and Rust with
`rustup target add aarch64-linux-android`:

```sh
cd android
./gradlew assembleRelease                                   # app/build/outputs/apk/release/
./gradlew installDebug -PspinlockAbis=arm64-v8a,x86_64     # also runs on the emulator
```

The release build is signed with the debug key so it can be sideloaded. Install it with
`adb install build/android/spinlock.apk`, or copy it to the phone and open it.
