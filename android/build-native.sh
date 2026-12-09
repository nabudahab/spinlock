#!/bin/sh
# Cross-compile the Rust bridge for Android and copy it to <out>/<abi>/libspinlock_android.so.
# Usage: build-native.sh <out> [abi...]   (default abi: arm64-v8a; x86_64 runs on the emulator)
# The NDK comes from ANDROID_NDK_HOME, ANDROID_NDK_LATEST_HOME or the newest $ANDROID_HOME/ndk/*.
set -eu
out=$1; shift
[ $# -gt 0 ] || set -- arm64-v8a
api=26  # keep in step with minSdk in app/build.gradle.kts

ndk=${ANDROID_NDK_HOME:-${ANDROID_NDK_LATEST_HOME:-}}
if [ -z "$ndk" ]; then
    sdk=${ANDROID_HOME:-${ANDROID_SDK_ROOT:-}}
    [ -n "$sdk" ] && ndk=$(ls -d "$sdk"/ndk/* 2>/dev/null | sort -V | tail -1)
fi
[ -n "$ndk" ] && [ -d "$ndk" ] || { echo "build-native.sh: no Android NDK found; set ANDROID_NDK_HOME" >&2; exit 1; }
bin=$(ls -d "$ndk"/toolchains/llvm/prebuilt/*/bin | head -1)

cd "$(dirname "$0")/rust"
for abi in "$@"; do
    case $abi in
        arm64-v8a) target=aarch64-linux-android ;;
        x86_64) target=x86_64-linux-android ;;
        *) echo "build-native.sh: unsupported ABI $abi" >&2; exit 1 ;;
    esac
    env_target=$(echo "$target" | tr a-z- A-Z_)
    export "CARGO_TARGET_${env_target}_LINKER=$bin/$target$api-clang"
    export "CC_$(echo "$target" | tr - _)=$bin/$target$api-clang"
    export "AR_$(echo "$target" | tr - _)=$bin/llvm-ar"
    cargo build --release --locked --target "$target"
    mkdir -p "$out/$abi"
    cp "target/$target/release/libspinlock_android.so" "$out/$abi/"
done
