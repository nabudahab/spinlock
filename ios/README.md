# Spinlock for iPhone and iPad

A Swift port of the Android app (`android/`) on the same Rust engine: ride setup, rides with demo
sensors or a Bluetooth FTMS trainer and heart-rate strap, FIT/ZWO workouts, settings, saved rides
and Strava upload. `PORTING.md` maps each Swift file to its Kotlin original.

## Building

There is no Mac in the loop: GitHub Actions (`.github/workflows/ios.yml`, macOS runner) builds the
Rust engine (`ios/rust`) for the device and the simulator, writes `Spinlock.xcodeproj` from
`project.yml` with XcodeGen, runs the unit tests and the screen tour in the simulator, and checks
that the device build compiles. The run's `ios-build` artifact holds the screen captures and the
simulator app.

On a Mac: `cargo build --release --target aarch64-apple-ios-sim` in `ios/rust`, `xcodegen` in `ios/`,
then open `Spinlock.xcodeproj`.

## Getting it on a phone

- **TestFlight** (real iPhone, Bluetooth works). Needs the Apple Developer Program. Create an App
  Store Connect API key (Users and Access > Integrations, role App Manager), create the app in App
  Store Connect with bundle ID `app.spinlock.ride` (or change `SPINLOCK_BUNDLE_ID` in `project.yml`),
  then add repository secrets `ASC_KEY_ID`, `ASC_ISSUER_ID`, `ASC_KEY_P8` (the .p8 file's text) and
  `APPLE_TEAM_ID`. Each push to `ios` then signs in the cloud and uploads a build to TestFlight.
- **Appetize.io** (simulator in a web browser, no Bluetooth). Add secret `APPETIZE_API_TOKEN`; each
  run uploads the simulator app and prints its link in the run summary. Set the repository variable
  `APPETIZE_APP` to that app's public key to keep updating the same link.

## Differences from Android

- Bluetooth devices are identified by iOS's per-phone identifier, not a MAC address.
- Strava sign-in uses the system sign-in sheet with redirect `spinlock://localhost/strava`; the
  Strava app's Authorization Callback Domain stays `localhost`.
- Finished rides' GPX files are in the Files app under On My iPhone > Spinlock > exports.
