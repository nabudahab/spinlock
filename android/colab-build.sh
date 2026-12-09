#!/usr/bin/env bash
# Build the Android APK on a standard Colab CPU (the Android SDK has no ARM64 Linux build tools).
# Writes build/android/spinlock.apk. Set COLAB_CLI if the Google Colab CLI is not on PATH.
# Usage: android/colab-build.sh [gradle task, default assembleRelease]
set -euo pipefail
cd "$(dirname "$0")/.."
task=${1:-assembleRelease}
cli=${COLAB_CLI:-colab}
command -v "$cli" >/dev/null || { echo 'Set COLAB_CLI to the installed Google Colab CLI.' >&2; exit 1; }
tmp=$(mktemp -d)
session="spinlock-android-$(basename "$tmp" | tr . -)"
started=false
cleanup() {
    if "$started"; then "$cli" stop -s "$session"; fi
    rm -rf "$tmp"
}
trap cleanup EXIT
git ls-files -z --cached --others --exclude-standard -- android native/engine spinlock/data |
    tar --null -T - -czf "$tmp/source.tar.gz"
"$cli" new -s "$session"
started=true
"$cli" upload -s "$session" "$tmp/source.tar.gz" /content/spinlock.tar.gz
cat > "$tmp/build.py" <<PY
import subprocess
from pathlib import Path

src = Path("/content/spinlock")
src.mkdir(exist_ok=True)
subprocess.run(["tar", "xf", "/content/spinlock.tar.gz", "-C", src], check=True)
result = subprocess.run(["bash", "-ec", r"""
export ANDROID_HOME=/content/android-sdk PATH="\$HOME/.cargo/bin:\$PATH"
export JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64
apt-get -qq update
DEBIAN_FRONTEND=noninteractive apt-get -qq install -y openjdk-17-jdk-headless >/dev/null
if [ ! -d \$ANDROID_HOME/cmdline-tools/latest ]; then
    curl -fsSL -o /tmp/tools.zip https://dl.google.com/android/repository/commandlinetools-linux-11076708_latest.zip
    mkdir -p \$ANDROID_HOME/cmdline-tools && unzip -q /tmp/tools.zip -d \$ANDROID_HOME/cmdline-tools
    mv \$ANDROID_HOME/cmdline-tools/cmdline-tools \$ANDROID_HOME/cmdline-tools/latest
fi
yes | \$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager --licenses >/dev/null
\$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager "platforms;android-35" "build-tools;34.0.0" "ndk;27.2.12479018" >/dev/null
export ANDROID_NDK_HOME=\$ANDROID_HOME/ndk/27.2.12479018
command -v rustup >/dev/null || curl --proto '=https' --tlsv1.2 -fsSL https://sh.rustup.rs | sh -s -- -y --profile minimal
rustup target add aarch64-linux-android
cd android && ./gradlew --no-daemon -q $task
ls -l app/build/outputs/apk/*/
cp app/build/outputs/apk/*/*.apk /content/spinlock.apk
"""], cwd=src, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
print(result.stdout[-8000:])
result.check_returncode()
PY
"$cli" exec -s "$session" --timeout 1800 -f "$tmp/build.py"
mkdir -p build/android
"$cli" download -s "$session" /content/spinlock.apk build/android/spinlock.apk
ls -l build/android/spinlock.apk
