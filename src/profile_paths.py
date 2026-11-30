"""Locations of the workbench's base profile and its writable overrides."""
import os
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_BASE = "user_profile.yaml"
_LOCAL = "user_profile.local.yaml"
_DEFAULTS = "user_profile.defaults.yaml"


def profile_paths(base_path: Path | None = None, *, first_save: bool = False) -> tuple[Path, Path]:
    """Explicit project roots are self-contained. Only a real save may initialize a profile."""
    if base_path is not None:
        config = Path(base_path) / "config"
        return config / _BASE, config / _LOCAL

    defaults = _ROOT / "config" / _DEFAULTS
    override = os.environ.get("ARKSCOPE_PROFILE_DIR")
    if override is not None:
        external = Path(override)
        if not external.is_absolute():
            raise ValueError("ARKSCOPE_PROFILE_DIR must be an absolute directory")
    else:
        external = Path.home() / ".config/arkscope/profiles/default"
    active, overlay = external / _BASE, external / _LOCAL
    if external.exists():
        if not active.is_file():
            raise FileNotFoundError(f"profile_base_missing: restore {active} before using the profile")
        return active, overlay

    if not first_save:
        return defaults, overlay
    # Copy only the reviewed defaults, never a legacy or operator-supplied base.
    neutral = defaults.read_bytes()
    try:
        external.mkdir(mode=0o700, parents=True)
    except FileExistsError:
        if not active.is_file():
            raise FileNotFoundError(f"profile_base_missing: restore {active} before using the profile")
    else:
        with os.fdopen(os.open(active, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as target:
            target.write(neutral)
    return active, overlay
