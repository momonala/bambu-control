"""Whether a sliced job can safely start on the printer as it is now."""

from enum import StrEnum

from pydantic import BaseModel

from src.job import SlicedJob
from src.status import READY
from src.status import Status

PRINTER_MODEL = "Bambu Lab P2S"
FITTED_PLATE = "textured_plate"


class Level(StrEnum):
    BLOCK = "block"
    WARN = "warn"


class Problem(BaseModel):
    level: Level
    message: str


def check(job: SlicedJob, status: Status, slot: int) -> list[Problem]:
    blocks: list[str] = []
    warnings: list[str] = list(job.warnings)

    if status.state not in READY:
        blocks.append(f"Printer is {status.state}")
    if not status.usb_drive:
        blocks.append("No USB drive in the printer")
    if job.printer_model != PRINTER_MODEL:
        blocks.append(f"Sliced for {job.printer_model}, not {PRINTER_MODEL}")
    if job.nozzle_diameter != status.nozzle_diameter:
        blocks.append(f"Sliced for {job.nozzle_diameter} mm, printer has {status.nozzle_diameter} mm")
    if job.plates != [1]:
        blocks.append(f"Has plates {job.plates}; only a single plate can be printed")
    if len(job.filaments) != 1:
        blocks.append(f"Uses {len(job.filaments)} filaments; only one can be printed")
    if not job.intact:
        blocks.append("G-code does not match its checksum")
    if job.outside_plate:
        blocks.append("Model reaches outside the plate")

    spool = next((spool for spool in status.spools if spool.slot == slot), None)
    if spool is None or not spool.material:
        blocks.append(f"Slot {slot} has no known filament")
    elif len(job.filaments) == 1:
        filament = job.filaments[0]
        if spool.material != filament.material:
            blocks.append(f"Sliced for {filament.material}, slot {slot} holds {spool.material}")
        if spool.remaining is not None and spool.weight * spool.remaining / 100 < filament.grams:
            warnings.append(f"Needs {filament.grams:.0f} g, slot {slot} has about {spool.remaining}% left")
        if (
            spool.temperatures
            and not spool.temperatures[0] <= job.nozzle_temperature <= spool.temperatures[1]
        ):
            low, high = spool.temperatures
            warnings.append(f"Nozzle at {job.nozzle_temperature} C, this spool wants {low} to {high} C")

    if job.bed_type != FITTED_PLATE:
        warnings.append(f"Sliced for {job.bed_type}, the usual plate is {FITTED_PLATE}")
    if status.error_codes:
        warnings.append(f"Printer is reporting {', '.join(status.error_codes)}")

    return [Problem(level=Level.BLOCK, message=text) for text in blocks] + [
        Problem(level=Level.WARN, message=text) for text in warnings
    ]


def blockers(problems: list[Problem]) -> list[str]:
    return [problem.message for problem in problems if problem.level == Level.BLOCK]
