"""Slices a model with Bambu Studio on the Mac."""

import json
import subprocess
from enum import StrEnum
from pathlib import Path

from src.env import DATA_DIR

STUDIO = Path("/Applications/BambuStudio.app/Contents")
SYSTEM_PROFILES = STUDIO / "Resources/profiles/BBL"
USER_PROFILES = Path.home() / "Library/Application Support/BambuStudio/user"
BUILD = DATA_DIR / "sliced"
SLICE_TIMEOUT_SECONDS = 600
DEFAULT_NOZZLE = 0.4


class ProfileKind(StrEnum):
    MACHINE = "machine"
    PROCESS = "process"
    FILAMENT = "filament"


def default_profiles(nozzle: float) -> dict[ProfileKind, str]:
    suffix = "" if nozzle == DEFAULT_NOZZLE else f" {nozzle} nozzle"
    return {
        ProfileKind.MACHINE: f"Bambu Lab P2S {nozzle} nozzle",
        ProfileKind.PROCESS: f"{nozzle / 2:.2f}mm Standard @BBL P2S{suffix}",
    }


def index_profiles(kind: ProfileKind) -> dict[str, dict]:
    paths = [*SYSTEM_PROFILES.glob(f"{kind}/**/*.json"), *USER_PROFILES.glob(f"*/{kind}/**/*.json")]
    profiles = {}
    for path in paths:
        profile = json.loads(path.read_text())
        profiles[profile.get("name", path.stem)] = profile
    return profiles


def flatten(name: str, profiles: dict[str, dict]) -> dict:
    """The command-line slicer doesn't follow a profile's parents itself."""
    if name not in profiles:
        raise ValueError(f"unknown profile: {name}")
    own = profiles[name]
    merged = {}
    for parent in [own.get("inherits"), *own.get("include", [])]:
        if parent:
            merged.update(flatten(parent, profiles))
    merged.update(own)
    merged.pop("inherits", None)
    merged.pop("include", None)
    return merged


def filament_profile(filament_id: str, machine: str) -> str:
    """The profile for what the printer reports in a slot, on the fitted nozzle."""
    profiles = index_profiles(ProfileKind.FILAMENT)
    for name, profile in profiles.items():
        fits = machine in profile.get("compatible_printers", [])
        if fits and flatten(name, profiles).get("filament_id") == filament_id:
            return name
    raise ValueError(f"no filament profile for {filament_id or 'this spool'}; pass --filament")


def write_profile(kind: ProfileKind, name: str, overrides: dict) -> Path:
    path = BUILD / f"{kind}.json"
    profile = flatten(name, index_profiles(kind)) | {"type": kind, "name": name, "from": "system"} | overrides
    path.write_text(json.dumps(profile))
    return path


def slice_model(model: Path, profiles: dict[ProfileKind, str], bed: str) -> Path:
    BUILD.mkdir(parents=True, exist_ok=True)
    output = BUILD / f"{model.stem}.gcode.3mf"
    output.unlink(missing_ok=True)
    (BUILD / "result.json").unlink(missing_ok=True)
    machine = write_profile(ProfileKind.MACHINE, profiles[ProfileKind.MACHINE], {})
    process = write_profile(ProfileKind.PROCESS, profiles[ProfileKind.PROCESS], {"wall_generator": "arachne"})
    filament = write_profile(ProfileKind.FILAMENT, profiles[ProfileKind.FILAMENT], {})
    subprocess.run(
        [
            STUDIO / "MacOS/BambuStudio",
            "--load-settings", f"{machine};{process}",
            "--load-filaments", filament,
            "--curr-bed-type", bed,
            "--slice", "0",
            "--outputdir", BUILD,
            "--export-3mf", output.name,
            model.resolve(),
        ],
        check=True,
        timeout=SLICE_TIMEOUT_SECONDS,
    )  # fmt: skip
    return output
