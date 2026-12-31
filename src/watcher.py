"""Turns status changes into history rows, notifications and Live Activity updates."""

import time
from collections.abc import Callable
from concurrent.futures import Executor
from pathlib import Path

from src.error_codes import ErrorCodes
from src.history import History
from src.push import Apple
from src.status import ACTIVE
from src.status import READY
from src.status import State
from src.status import Status

PROGRESS_PUSH_SECONDS = 60


def activity_state(status: Status, problem: str) -> dict:
    """Keys must match `BambuControlActivity.ContentState` in Hub."""
    spool = next((spool for spool in status.spools if spool.slot == status.active_slot), None)
    return {
        "job": status.job,
        "state": status.state,
        "percent": status.percent,
        "layer": status.layer,
        "totalLayers": status.total_layers,
        "endsAt": int(time.time()) + status.minutes_left * 60,
        "nozzle": round(status.nozzle),
        "bed": round(status.bed),
        "color": spool.color if spool else "",
        "problem": problem,
    }


class Watcher:
    def __init__(
        self, history: History, apple: Apple, codes: ErrorCodes, background: Executor, last_seen: Path
    ):
        self.history = history
        self.apple = apple
        self.codes = codes
        self.background = background
        self.last_progress_push = 0.0
        self.last_seen = last_seen
        self.last_online = Status.model_validate_json(last_seen.read_text()) if last_seen.exists() else None

    def __call__(self, previous: Status, status: Status) -> None:
        if status.state == State.OFFLINE:
            return
        if previous.state == State.OFFLINE and self.last_online:
            previous = self.last_online
        self._remember(status)
        self.history.sample(
            status.nozzle, status.nozzle_target, status.bed, status.bed_target, status.chamber
        )
        new_codes = [code for code in status.error_codes if code not in previous.error_codes]
        for code in new_codes:
            self.history.error(code, status.job)
        problem = self._problem(new_codes or status.error_codes)
        if status.state in ACTIVE:
            self.history.job_started(status.job)
        elif status.state in READY:
            self.history.job_ended(status.state)
        if status.state == State.CANCELLED and previous.state == State.FAILED:
            self.history.job_cancelled(status.job)
        # Nothing to compare with on the very first run.
        if previous.state == State.OFFLINE:
            return
        self._notify(previous, status, new_codes, problem)
        self._activity(previous, status, problem)

    def _remember(self, status: Status) -> None:
        """Written only when something worth announcing changes, to spare the SD card."""
        seen = self.last_online
        self.last_online = status
        if seen is None or (seen.state, seen.error_codes) != (status.state, status.error_codes):
            self.last_seen.parent.mkdir(exist_ok=True)
            partial = self.last_seen.with_suffix(".tmp")
            partial.write_text(status.model_dump_json())
            partial.replace(self.last_seen)

    def _problem(self, codes: list[str]) -> str:
        if not codes:
            return ""
        code = codes[0]
        return f"{self.codes.describe(code) or 'Printer error'} ({code})"

    def _notify(self, previous: Status, status: Status, new_codes: list[str], problem: str) -> None:
        became = status.state if status.state != previous.state else None
        if became == State.FINISHED:
            self._push(self.apple.alert, "Print finished", status.job)
        elif became == State.FAILED:
            self._push(self.apple.alert, "Print failed", problem or status.job)
        elif became == State.PAUSED:
            self._push(self.apple.alert, "Print paused", problem or status.job)
        elif new_codes:
            self._push(self.apple.alert, "Printer error", problem)

    def _activity(self, previous: Status, status: Status, problem: str) -> None:
        state = activity_state(status, problem)
        if status.state in ACTIVE and previous.state not in ACTIVE:
            self.last_progress_push = time.monotonic()
            self._push(self.apple.start_activity, state, "Printing")
        elif status.state not in ACTIVE and previous.state in ACTIVE:
            self._push(self.apple.end_activity, state)
        elif status.state in ACTIVE:
            urgent = status.state != previous.state or status.error_codes != previous.error_codes
            if urgent or time.monotonic() - self.last_progress_push >= PROGRESS_PUSH_SECONDS:
                self.last_progress_push = time.monotonic()
                self._push(self.apple.update_activity, state, urgent=urgent)

    def _push(self, send: Callable, *args, **kwargs) -> None:
        """Pushes must not hold up the thread that reads the printer."""
        self.background.submit(send, *args, **kwargs)
