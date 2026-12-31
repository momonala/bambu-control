import pytest
import typer

from src.cli import watch_start
from src.status import State
from src.status import Status


class Reports:
    rejection = ""

    def __init__(self, *statuses: Status):
        self.statuses = list(statuses)

    def wait_for_change(self, seen_version: int, timeout: float):
        return seen_version + 1, self.statuses.pop(0)


def test_success_means_the_first_layer_of_this_job_is_printing():
    link = Reports(
        Status(state=State.FINISHED, job="shim", layer=25),
        Status(state=State.PREPARING, job="shim"),
        Status(state=State.PRINTING, job="shim", layer=0),
        Status(state=State.PRINTING, job="shim", layer=1),
    )
    watch_start(link, "shim")
    assert link.statuses == []


def test_a_pause_before_the_first_layer_is_a_failure():
    link = Reports(
        Status(state=State.PREPARING, job="shim"),
        Status(state=State.PAUSED, job="shim", error_codes=["0500-803C"]),
    )
    with pytest.raises(typer.Exit):
        watch_start(link, "shim")
