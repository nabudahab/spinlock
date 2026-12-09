"""Build a one-file Spinlock executable for this computer, with the Rust engine inside.

    python native/release/build.py

Needs Rust (cargo) and, in the running Python, PyInstaller and Spinlock's dependencies:

    python -m pip install pyinstaller ".[gui]"

The result is ``build/release/spinlock-<version>-<os>-<arch>.zip`` on Windows (``spinlock.exe``)
and ``.tar.gz`` elsewhere (``spinlock``), each with the instructions in README.md. PyInstaller
does not cross-compile: build each platform on that platform, as .github/workflows/release.yml does.
"""
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
NATIVE = HERE.parent
ROOT = NATIVE.parent
OUT = ROOT / "build" / "release"
LIBRARY = {"win32": "spinlock_engine.dll", "darwin": "libspinlock_engine.dylib"}.get(sys.platform,
                                                                                    "libspinlock_engine.so")
# Bleak picks its Bluetooth backend at run time; make sure this platform's one is bundled.
BACKEND = {"win32": "bleak.backends.winrt", "darwin": "bleak.backends.corebluetooth"}.get(sys.platform,
                                                                                         "bleak.backends.bluezdbus")


def target():
    system = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")
    machine = platform.machine().lower()
    arch = {"amd64": "x86_64", "aarch64": "arm64"}.get(machine, machine)
    return f"{system}-{arch}"


def run(*command, **kwargs):
    print("+", " ".join(str(part) for part in command), flush=True)
    subprocess.run([str(part) for part in command], check=True, **kwargs)


def main():
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    env = dict(os.environ)
    if sys.platform == "darwin":
        env.setdefault("MACOSX_DEPLOYMENT_TARGET", "11.0")
    run("cargo", "build", "--release", "--lib", cwd=NATIVE, env=env)
    library = NATIVE / "target" / "release" / LIBRARY

    sep = os.pathsep
    work = OUT / "work"
    run(sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--console",
        "--name", "spinlock", "--distpath", work / "dist", "--workpath", work, "--specpath", work,
        "--paths", ROOT, "--paths", NATIVE / "python",
        "--add-data", f"{ROOT / 'spinlock' / 'data'}{sep}spinlock/data",
        "--add-binary", f"{library}{sep}spinlock_native",
        "--hidden-import", "spinlock.__main__", "--collect-submodules", BACKEND,
        HERE / "launcher.py")

    exe = work / "dist" / ("spinlock.exe" if sys.platform == "win32" else "spinlock")
    name = f"spinlock-{version}-{target()}"
    readme = HERE / "README.md"
    if sys.platform == "win32":
        archive = OUT / f"{name}.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as out:
            out.write(exe, f"{name}/spinlock.exe")
            out.write(readme, f"{name}/README.md")
    else:
        archive = OUT / f"{name}.tar.gz"
        with tarfile.open(archive, "w:gz") as out:
            for path, arcname, mode in ((exe, "spinlock", 0o755), (readme, "README.md", 0o644)):
                info = out.gettarinfo(path, f"{name}/{arcname}")
                info.mode, info.uid, info.gid, info.uname, info.gname = mode, 0, 0, "", ""
                with path.open("rb") as data:
                    out.addfile(info, data)
    shutil.copy2(exe, OUT / exe.name)  # unpacked copy for the smoke test
    print(f"built {archive}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
