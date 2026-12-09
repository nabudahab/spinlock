#!/usr/bin/env bash
# Test the current checkout and cross-compile its Pi renderer on a standard Colab CPU.
set -euo pipefail
cd "$(dirname "$0")/../.."
cli=${COLAB_CLI:-colab}
command -v "$cli" >/dev/null || { echo 'Set COLAB_CLI to the installed Google Colab CLI.' >&2; exit 1; }
tmp=$(mktemp -d)
session="spinlock-$(basename "$tmp" | tr . -)"
started=false
cleanup() {
    if "$started"; then "$cli" stop -s "$session"; fi
    rm -rf "$tmp"
}
trap cleanup EXIT
git ls-files -z --cached --others --exclude-standard -- pyproject.toml spinlock native/engine \
    native/Cargo.toml native/Cargo.lock native/python native/tools/parity.py tests |
    tar --null -T - -czf "$tmp/source.tar.gz"
"$cli" new -s "$session"
started=true
"$cli" upload -s "$session" "$tmp/source.tar.gz" /content/spinlock.tar.gz
cat > "$tmp/build.py" <<'PY'
import subprocess, sys
from pathlib import Path

src = Path("/content/spinlock")
src.mkdir(exist_ok=True)
subprocess.run(["tar", "xf", "/content/spinlock.tar.gz", "-C", src], check=True)
subprocess.run([sys.executable, "-m", "pip", "install", "-q", ".[gui]"], cwd=src, check=True)
def shell(command, cwd):
    result = subprocess.run(["bash", "-ec", command], cwd=cwd, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    print(result.stdout[-6000:])
    result.check_returncode()

shell("""
export PATH="$HOME/.cargo/bin:$PATH"
if ! command -v rustup >/dev/null; then
    curl --proto '=https' --tlsv1.2 -fsSL https://sh.rustup.rs | sh -s -- -y --profile minimal
fi
cargo build --locked --release --lib
cargo test --locked --release
""", src / "native")
shell("SDL_VIDEODRIVER=dummy python -m unittest discover -s tests", src)
shell("python native/tools/parity.py --courses kerber --every 1000 --sizes 120x30", src)
shell("""
export PATH="$HOME/.cargo/bin:$PATH"
apt-get -qq update
DEBIAN_FRONTEND=noninteractive apt-get -qq install -y gcc-aarch64-linux-gnu
rustup target add aarch64-unknown-linux-gnu
export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_LINKER=aarch64-linux-gnu-gcc
cargo build --locked --release --lib --target aarch64-unknown-linux-gnu
aarch64-linux-gnu-strip -o /content/libspinlock_engine.so \
    target/aarch64-unknown-linux-gnu/release/libspinlock_engine.so
""", src / "native")
PY
"$cli" exec -s "$session" --timeout 1200 -f "$tmp/build.py"
mkdir -p build/gui
"$cli" download -s "$session" /content/libspinlock_engine.so "$tmp/libspinlock_engine.so"
python3 - "$tmp/libspinlock_engine.so" <<'PYCODE'
from pathlib import Path
import sys

header = Path(sys.argv[1]).read_bytes()[:20]
if header[:6] != b"\x7fELF\x02\x01" or int.from_bytes(header[18:20], "little") != 183:
    raise SystemExit("Colab returned an unexpected library format (expected ARM64 ELF)")
PYCODE
nm -D --defined-only "$tmp/libspinlock_engine.so" | awk '$3 == "sl_render_world_layer" {found=1} END {exit !found}'
install -m 755 "$tmp/libspinlock_engine.so" build/gui/libspinlock_engine.so.tmp."$$"
mv build/gui/libspinlock_engine.so.tmp."$$" build/gui/libspinlock_engine.so
