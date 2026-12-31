"""Command line for slicing, checking and starting prints from a computer on the printer's network."""

import ftplib
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Annotated

import typer

from src import env
from src import files
from src import slicer
from src import walls
from src.checks import Level
from src.checks import Problem
from src.checks import blockers
from src.checks import check
from src.job import NotSliced
from src.job import SlicedJob
from src.job import read_job
from src.link import PrinterLink
from src.status import State
from src.status import Status

CONNECT_SECONDS = 15
ACCEPT_SECONDS = 90
FIRST_LAYER_SECONDS = 15 * 60
BED = "Textured PEI Plate"

app = typer.Typer(no_args_is_help=True, add_completion=False)

Slot = Annotated[int, typer.Option(min=1, max=4, help="AMS slot")]
ExistingFile = Annotated[Path, typer.Argument(exists=True, dir_okay=False)]


def fail(message: str) -> typer.Exit:
    typer.secho(message, fg=typer.colors.RED, err=True)
    return typer.Exit(1)


def connect() -> tuple[PrinterLink, Status]:
    env.use_keychain()
    link = PrinterLink(lambda previous, status: None)
    link.start()
    version, status = link.wait_for_change(0, CONNECT_SECONDS)
    if status.state == State.OFFLINE:
        raise fail("No answer from the printer")
    return link, status


def load(path: Path) -> tuple[bytes, SlicedJob]:
    content = path.read_bytes()
    try:
        return content, read_job(content)
    except NotSliced as error:
        raise fail(f"{path.name}: {error}") from error


def wall_warnings(content: bytes, job: SlicedJob) -> list[Problem]:
    try:
        region = walls.thin_region(walls.load_mesh(content), job.nozzle_diameter, job.nozzle_diameter / 2)
    except (ValueError, KeyError, IndexError) as error:
        return [Problem(level=Level.WARN, message=f"Could not check wall thickness: {error}")]
    if region is None:
        return []
    message = (
        f"Walls thinner than {job.nozzle_diameter} mm from {region.lowest:.1f} to {region.highest:.1f} mm up"
    )
    return [Problem(level=Level.WARN, message=message)]


def report(path: Path, content: bytes, job: SlicedJob, status: Status, slot: int) -> list[str]:
    """Prints every finding and returns the ones that stop the print."""
    problems = check(job, status, slot) + wall_warnings(content, job)
    grams = sum(filament.grams for filament in job.filaments)
    material = ", ".join(filament.material for filament in job.filaments)
    typer.echo(
        f"{path.name}: {material}, {job.nozzle_diameter} mm, {job.minutes} min, {grams:.1f} g, {job.bed_type}"
    )
    for problem in problems:
        colour = typer.colors.RED if problem.level == Level.BLOCK else typer.colors.YELLOW
        typer.secho(f"{problem.level.upper():5} {problem.message}", fg=colour)
    if not problems:
        typer.secho("OK", fg=typer.colors.GREEN)
    return blockers(problems)


def watch_start(link: PrinterLink, name: str) -> None:
    """Returns once the first layer is printing, so an early pause is not reported as success."""
    began = time.monotonic()
    version, preparing, shown = 0, False, None
    while True:
        version, status = link.wait_for_change(version, 5)
        waited = time.monotonic() - began
        if link.rejection:
            raise fail(f"Printer refused the job: {link.rejection}")
        if status.state == State.PREPARING:
            preparing = True
        if preparing and status.state in {State.PAUSED, State.FAILED}:
            raise fail(f"Print {status.state}: {', '.join(status.error_codes) or 'no error code'}")
        if preparing and status.state == State.PRINTING and status.job == name and status.layer >= 1:
            typer.secho("Printing the first layer", fg=typer.colors.GREEN)
            return
        if status.state != shown and preparing:
            typer.echo(status.state)
            shown = status.state
        if not preparing and waited > ACCEPT_SECONDS:
            raise fail("Printer did not start the job")
        if waited > FIRST_LAYER_SECONDS:
            raise fail("No first layer after 15 minutes; check the printer")


@app.command()
def status() -> None:
    """Show the printer's state and what is loaded."""
    _, current = connect()
    typer.echo(current.model_dump_json(indent=2))


@app.command("slice")
def slice_command(
    model: ExistingFile,
    slot: Slot,
    filament: str | None = typer.Option(
        None, help="Filament profile; default is the one for the spool in the slot"
    ),
    process: str | None = typer.Option(None, help="Process profile; default is Standard for the nozzle"),
    bed: str = BED,
) -> None:
    """Slice for the fitted nozzle and the slot's material, then check the result."""
    _, current = connect()
    spool = next((spool for spool in current.spools if spool.slot == slot), None)
    if spool is None or not spool.material:
        raise fail(f"Slot {slot} has no known filament")
    profiles = slicer.default_profiles(current.nozzle_diameter)
    profiles[slicer.ProfileKind.PROCESS] = process or profiles[slicer.ProfileKind.PROCESS]
    try:
        profiles[slicer.ProfileKind.FILAMENT] = filament or slicer.filament_profile(
            spool.profile_id, profiles[slicer.ProfileKind.MACHINE]
        )
        output = slicer.slice_model(model, profiles, bed)
    except (ValueError, subprocess.SubprocessError) as error:
        result = slicer.BUILD / "result.json"
        detail = json.loads(result.read_text()).get("error_string", "") if result.exists() else ""
        raise fail(f"Slicing failed: {detail or error}") from error
    content, job = load(output)
    report(output, content, job, current, slot)
    typer.echo(output)


@app.command("check")
def check_command(sliced: ExistingFile, slot: Slot) -> None:
    """Check a sliced job against the printer without sending it."""
    content, job = load(sliced)
    _, current = connect()
    if report(sliced, content, job, current, slot):
        raise typer.Exit(1)


@app.command("print")
def print_command(
    sliced: ExistingFile,
    slot: Slot,
    yes: bool = typer.Option(False, "--yes", help="Skip the question; the plate must be clear"),
) -> None:
    """Check, upload and start a sliced job, then wait for its first layer."""
    if not sliced.name.endswith(files.JOB_SUFFIX):
        raise fail(f"A sliced job is named *{files.JOB_SUFFIX}")
    content, job = load(sliced)
    link, current = connect()
    if report(sliced, content, job, current, slot):
        raise fail("Not started")
    if not yes and not (
        sys.stdin.isatty() and typer.confirm(f"Plate clear and {job.bed_type} fitted. Start?")
    ):
        raise fail("Not started")
    try:
        files.upload(sliced.name, content)
    except ftplib.all_errors as error:
        raise fail(f"Upload failed: {error}") from error
    # The printer may have been taken into use during the upload.
    _, current = link.wait_for_change(0, 1)
    if blocked := blockers(check(job, current, slot)):
        raise fail(f"Not started: {blocked[0]}")
    if not link.send(files.start_message(sliced.name, slot, job)):
        raise fail("Lost the printer before starting")
    watch_start(link, sliced.name.removesuffix(files.JOB_SUFFIX))


def main() -> None:
    app()
