"""Rider settings in a small JSON file that the GUI settings screen edits.

The file lives in the platform's per-user config folder (see ``directory``). Command-line options
override it for one ride. Secrets such as Strava tokens are kept in their own file beside it.
"""
from dataclasses import asdict, dataclass
import json
import math
import os
from pathlib import Path
import sys

from .workouts import MAX_WATTS

FILE = "config.json"
FALLBACK_CDA = 0.32  # the drag area every ride used before CdA became a setting


def directory() -> Path:
    """Per-user config folder. ``SPINLOCK_CONFIG_DIR`` moves it (tests and portable installs)."""
    if override := os.environ.get("SPINLOCK_CONFIG_DIR"):
        return Path(override)
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "Spinlock"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Spinlock"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "spinlock"


def path() -> Path:
    return directory() / FILE


def _frontal_area(rider_kg):
    # Bassett et al. (1999): rider-and-bike frontal area from height and mass, at a 1.75 m height.
    return 0.0293 * 1.75**0.725 * rider_kg**0.425 + 0.0604


def estimate_cda(rider_kg: float) -> float:
    """A rough hoods-position CdA in m² that grows with rider mass (0.32 at 75 kg)."""
    return FALLBACK_CDA * _frontal_area(rider_kg) / _frontal_area(75)


@dataclass(frozen=True, slots=True)
class Settings:
    rider_kg: float = 75.0
    bike_kg: float = 8.0
    ftp: int | None = None  # watts; None asks before a live workout
    cda: float | None = None  # m²; None estimates it from rider_kg

    @property
    def mass(self) -> float:
        return self.rider_kg + self.bike_kg

    @property
    def drag_area(self) -> float:
        return self.cda if self.cda is not None else estimate_cda(self.rider_kg)


# name: (label, unit, lowest, highest, whole number, may be empty)
FIELDS = {
    "rider_kg": ("Rider weight", "kg", 25, 250, False, False),
    "bike_kg": ("Bike weight", "kg", 3, 40, False, False),
    "ftp": ("FTP", "W", 1, MAX_WATTS, True, True),
    "cda": ("CdA", "m²", 0.1, 1.0, False, True),
}


def check(name, value):
    """Validate one setting, accepting a number or text typed into the GUI."""
    label, unit, low, high, whole, optional = FIELDS[name]
    if value is None or (isinstance(value, str) and not value.strip()):
        if optional:
            return None
        raise ValueError(f"{label} needs a value.")
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a number.")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a number.") from None
    if not math.isfinite(number) or not low <= number <= high or (whole and number != int(number)):
        kind = "a whole number" if whole else "a number"
        raise ValueError(f"{label} must be {kind} from {low:g} to {high:g} {unit}.")
    return int(number) if whole else round(number, 3)


def _raw(file):
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read settings {file}: {exc}. Fix or delete the file.") from None
    if not isinstance(data, dict):
        raise ValueError(f"Settings {file} must hold a JSON object. Fix or delete the file.")
    return data


def load() -> Settings:
    """Read the settings file. Missing keys take their defaults and unknown keys are ignored."""
    file = path()
    data = _raw(file)
    values = {}
    for name in FIELDS:
        if name in data:
            try:
                values[name] = check(name, data[name])
            except ValueError as exc:
                raise ValueError(f"{exc} Fix it in {file}.") from None
    return Settings(**values)


def save(settings: Settings) -> Path:
    """Write *settings* atomically, keeping any keys this version does not know about.

    An unreadable file is replaced, so the GUI can always repair it.
    """
    file = path()
    try:
        data = _raw(file)
    except ValueError:
        data = {}
    data.update(asdict(settings))
    file.parent.mkdir(parents=True, exist_ok=True)
    temporary = file.with_name(file.name + ".tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, file)
    return file


def update(**changes) -> Settings:
    """Validate, apply and save some settings. Returns the new settings."""
    values = asdict(load())
    for name, value in changes.items():
        values[name] = check(name, value)
    settings = Settings(**values)
    save(settings)
    return settings


def apply(args, settings: Settings | None = None):
    """Fill the ride options the command line left unset from the settings file."""
    settings = settings or load()
    if getattr(args, "ftp", None) is None:
        args.ftp = settings.ftp
    if getattr(args, "mass", None) is None:
        args.mass = settings.mass
    if getattr(args, "cda", None) is None:
        args.cda = settings.drag_area
    return args

