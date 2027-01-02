import io
import json
import zipfile
from concurrent.futures import Executor
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

from src import camera
from src import env
from src import files
from src import push
from src.app import create_app
from src.history import History
from src.job import read_job
from src.job import read_render
from src.link import PrinterLink
from src.push import Tokens
from src.status import Spool
from src.status import State
from src.status import Status
from src.status import error_codes
from src.status import merge
from src.status import summarise
from src.watcher import Watcher
from tests.test_checks import sliced

AUTH = {"Authorization": "Bearer secret"}


class FakeLink:
    def __init__(self, status: Status):
        self.status = status
        self.sent: list[dict] = []
        self.modules: list[dict] = []
        self.rejection = ""
        self.answers = True

    def send(self, message: dict) -> bool:
        self.sent.append(message)
        return True

    start_job = send

    def wait_for_job_start(self, timeout: float) -> bool:
        return self.answers


class Immediately(Executor):
    def submit(self, fn, /, *args, **kwargs):
        fn(*args, **kwargs)


class FakeApple:
    def __init__(self):
        self.calls: list[tuple] = []

    def alert(self, title, body):
        self.calls.append(("alert", title, body))

    def start_activity(self, state, title):
        self.calls.append(("start", state["job"]))

    def update_activity(self, state, *, urgent):
        self.calls.append(("update", state["percent"], urgent))

    def end_activity(self, state):
        self.calls.append(("end", state["state"]))


class FakeCodes:
    def describe(self, code):
        return "Nozzle mismatch"


def client(monkeypatch, tmp_path, state: State):
    monkeypatch.setattr(env, "HUB_TOKEN", "secret")
    link = FakeLink(Status(state=state))
    app = create_app(link, History(tmp_path / "db"), FakeCodes(), Tokens(tmp_path / "tokens"), camera=None)
    return app.test_client(), link


def test_changed_fields_merge_into_the_full_report():
    full = {
        "gcode_state": "RUNNING",
        "layer_num": 1,
        "mc_percent": 10,
        "ams": {"tray_now": "1", "version": 1},
    }
    merged = merge(full, {"mc_percent": 11, "ams": {"version": 2}})
    status = summarise(merged)
    assert (status.state, status.percent, status.active_slot) == (State.PRINTING, 11, 2)


@pytest.mark.parametrize(("layer", "state"), [(0, State.PREPARING), (1, State.PRINTING)])
def test_a_running_job_is_preparing_until_its_first_layer(layer: int, state: State):
    report = {"gcode_state": "RUNNING", "layer_num": layer, "total_layer_num": 12, "mc_percent": 6}
    assert summarise(report).state == state


def test_error_codes_are_written_as_bambu_writes_them():
    report = {"print_error": 83918908, "hms": [{"attr": 0x05000200, "code": 0x00030012}]}
    assert error_codes(report) == ["0500-803C", "0500-0200-0003-0012"]


def test_requests_without_the_token_are_refused(monkeypatch, tmp_path):
    web, link = client(monkeypatch, tmp_path, State.PRINTING)
    assert web.post("/api/command", json={"kind": "stop"}).status_code == 401
    assert link.sent == []


@pytest.mark.parametrize(
    "command",
    [
        {"kind": "home"},
        {"kind": "move", "axis": "Z", "millimetres": 10},
        {"kind": "go_to", "x": "low", "y": "high"},
        {"kind": "nozzle_temperature", "celsius": 0},
    ],
)
def test_a_running_print_cannot_be_disturbed(monkeypatch, tmp_path, command):
    web, link = client(monkeypatch, tmp_path, State.PRINTING)
    assert web.post("/api/command", json=command, headers=AUTH).status_code == 409
    assert link.sent == []


@pytest.mark.parametrize(
    "command",
    [{"kind": "gcode", "line": "M112"}, {"kind": "nozzle_temperature", "celsius": 400}],
)
def test_anything_outside_the_fixed_list_is_refused(monkeypatch, tmp_path, command):
    web, link = client(monkeypatch, tmp_path, State.IDLE)
    assert web.post("/api/command", json=command, headers=AUTH).status_code == 400
    assert link.sent == []


def test_stop_reaches_the_printer(monkeypatch, tmp_path):
    web, link = client(monkeypatch, tmp_path, State.PAUSED)
    assert web.post("/api/command", json={"kind": "stop"}, headers=AUTH).status_code == 200
    assert link.sent[0]["print"]["command"] == "stop"


def test_a_print_is_followed_from_start_to_a_paused_error_to_the_end(tmp_path):
    apple = FakeApple()
    history = History(tmp_path / "db")
    watch = Watcher(history, apple, FakeCodes(), Immediately(), tmp_path / "seen.json")
    idle = Status(state=State.IDLE)
    printing = Status(state=State.PRINTING, job="shim")
    paused = printing.model_copy(update={"state": State.PAUSED, "error_codes": ["0500-803C"]})

    watch(idle, printing)
    watch(printing, paused)
    watch(paused, printing.model_copy(update={"state": State.FINISHED}))

    assert apple.calls == [
        ("start", "shim"),
        ("alert", "Print paused", "Nozzle mismatch (0500-803C)"),
        ("update", 0, True),
        ("alert", "Print finished", "shim"),
        ("end", "finished"),
    ]
    assert [(job["name"], job["result"]) for job in history.jobs()] == [("shim", "finished")]


def test_reconnecting_does_not_announce_old_news(tmp_path):
    apple = FakeApple()
    seen = tmp_path / "seen.json"
    Watcher(History(tmp_path / "db"), apple, FakeCodes(), Immediately(), seen)(
        Status(), Status(state=State.FINISHED, job="shim")
    )
    assert apple.calls == []


def test_only_hex_push_tokens_are_stored(tmp_path):
    tokens = Tokens(tmp_path / "tokens.json")
    with pytest.raises(ValueError):
        tokens.save("device", "../../x")
    tokens.save("device", "ab12")
    assert json.loads((tmp_path / "tokens.json").read_text()) == {"device": "ab12"}


def test_alerts_let_hub_show_the_apps_logo(tmp_path, monkeypatch):
    monkeypatch.setattr(push, "_provider_token", lambda issued_at: "token")
    sent = []

    def accept(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200)

    tokens = Tokens(tmp_path / "tokens.json")
    tokens.save("device", "ab12")
    push.Apple(tokens, httpx.MockTransport(accept)).alert("Print finished", "shim")

    assert [(payload["app"], payload["aps"]["mutable-content"]) for payload in sent] == [("bambu-control", 1)]


@pytest.mark.parametrize("restarted", [False, True])
def test_a_print_that_ends_while_the_printer_is_away_is_still_announced(tmp_path, restarted):
    apple = FakeApple()
    history = History(tmp_path / "db")
    seen = tmp_path / "seen.json"
    watch = Watcher(history, apple, FakeCodes(), Immediately(), seen)
    watch(Status(state=State.IDLE), Status(state=State.PRINTING, job="shim"))
    if restarted:
        watch = Watcher(history, apple, FakeCodes(), Immediately(), seen)

    watch(Status(), Status(state=State.FINISHED, job="shim"))

    assert apple.calls[1:] == [("alert", "Print finished", "shim"), ("end", "finished")]


def test_an_alert_names_the_new_error_not_the_old_one(tmp_path):
    apple = FakeApple()
    watch = Watcher(History(tmp_path / "db"), apple, FakeCodes(), Immediately(), tmp_path / "s")
    old = Status(state=State.IDLE, error_codes=["0300-0001"])
    both = Status(state=State.IDLE, error_codes=["0300-0001", "0500-803C"])

    watch(old, both)

    assert apple.calls == [("alert", "Printer error", "Nozzle mismatch (0500-803C)")]


def test_an_unknown_printer_state_unlocks_nothing():
    assert summarise({"gcode_state": "INIT"}).state == State.OFFLINE


def test_empty_trays_are_left_out_and_clear_filament_has_no_colour():
    trays = [{"id": "0"}, {"id": "1", "tray_type": "PETG", "tray_color": "00000000"}]

    spools = summarise({"gcode_state": "IDLE", "ams": {"ams": [{"tray": trays}]}}).spools

    assert [(spool.slot, spool.color) for spool in spools] == [(2, "")]


def test_a_silent_printer_is_asked_for_a_full_report(monkeypatch):
    link = PrinterLink(lambda previous, status: None)
    sent = []
    monkeypatch.setattr(link, "send", sent.append)
    monkeypatch.setattr(link, "_watch_silence", lambda: None)

    link._silent()

    assert sent[0]["pushing"]["command"] == "pushall"


@pytest.mark.parametrize(("material", "code", "started"), [("PLA", 200, 1), ("PETG", 409, 0)])
def test_reprinting_from_the_app_is_checked_too(monkeypatch, tmp_path, material, code, started):
    web, link = client(monkeypatch, tmp_path, State.IDLE)
    spool = Spool(slot=2, material="PLA", product="", color="", remaining=None)
    link.status = Status(state=State.IDLE, usb_drive=True, nozzle_diameter=0.8, spools=[spool])
    monkeypatch.setattr(files, "download", lambda name: sliced(material=material))

    response = web.post("/api/print", json={"name": "shim.gcode.3mf", "slot": 2}, headers=AUTH)

    assert (response.status_code, len(link.sent)) == (code, started)


@pytest.mark.parametrize(
    ("rejection", "answers", "code", "error"),
    [
        ("bad file", True, 409, "Printer refused the job: bad file"),
        ("", False, 504, "Printer did not answer"),
    ],
)
def test_a_reprint_the_printer_does_not_take_is_an_error(
    monkeypatch, tmp_path, rejection, answers, code, error
):
    web, link = client(monkeypatch, tmp_path, State.IDLE)
    spool = Spool(slot=2, material="PLA", product="", color="", remaining=None)
    link.status = Status(state=State.IDLE, usb_drive=True, nozzle_diameter=0.8, spools=[spool])
    link.rejection, link.answers = rejection, answers
    monkeypatch.setattr(files, "download", lambda name: sliced())

    response = web.post("/api/print", json={"name": "shim.gcode.3mf", "slot": 2}, headers=AUTH)

    assert (response.status_code, response.json["error"]) == (code, error)


@pytest.mark.parametrize(("result", "rejection"), [("FAIL", "bad file"), ("success", "")])
def test_the_printers_answer_to_a_job_ends_the_wait(monkeypatch, result, rejection):
    link = PrinterLink(lambda previous, status: None)
    monkeypatch.setattr(link, "send", lambda message: True)
    answer = {"print": {"command": "project_file", "result": result, "reason": "bad file"}}
    link.start_job({})
    assert not link.wait_for_job_start(0)

    link._received(None, None, SimpleNamespace(payload=json.dumps(answer)))

    assert (link.wait_for_job_start(0), link.rejection) == (True, rejection)


@pytest.mark.parametrize(
    ("report", "celsius"),
    [({"device": {"ctc": {"info": {"temp": (45 << 16) | 31}}}}, 31), ({"chamber_temper": 29}, 29), ({}, 0)],
)
def test_the_chamber_temperature_is_read_from_either_place(report, celsius):
    assert summarise({"gcode_state": "IDLE"} | report).chamber == celsius


@pytest.mark.parametrize(
    ("report", "state"),
    [
        ({"fail_reason": "50348044", "print_error": 0}, State.CANCELLED),
        ({"print_error": 50348044}, State.CANCELLED),
        ({"fail_reason": "0"}, State.FAILED),
    ],
)
def test_a_cancelled_print_is_not_a_failure(report, state):
    status = summarise({"gcode_state": "FAILED"} | report)

    assert (status.state, status.error_codes) == (state, [])


def test_a_cancel_reason_that_arrives_late_corrects_the_job(tmp_path):
    apple = FakeApple()
    history = History(tmp_path / "db")
    watch = Watcher(history, apple, FakeCodes(), Immediately(), tmp_path / "seen.json")
    printing = Status(state=State.PRINTING, job="shim")
    failed = Status(state=State.FAILED, job="shim")
    watch(Status(state=State.IDLE), printing)
    watch(printing, failed)

    watch(failed, failed.model_copy(update={"state": State.CANCELLED}))

    assert [job["result"] for job in history.jobs()] == ["cancelled"]


def test_a_render_is_neutral_shading_cut_to_the_model():
    picture = Image.new("RGBA", (8, 8))
    picture.paste((0, 100, 40, 255), (2, 2, 6, 4))
    picture.paste((0, 200, 80, 255), (2, 4, 6, 6))
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as archive:
        png = io.BytesIO()
        picture.save(png, "PNG")
        archive.writestr("Metadata/plate_1.png", png.getvalue())

    render = Image.open(io.BytesIO(read_render(content.getvalue())))

    assert (render.size, render.getpixel((0, 0)), render.getpixel((0, 3))) == ((4, 4), (127, 255), (255, 255))


def test_a_job_reports_its_print_time_and_filament_weight(monkeypatch, tmp_path):
    job = read_job(sliced())
    monkeypatch.setattr(files, "preview", lambda name: files.Preview(None, job))
    web, _ = client(monkeypatch, tmp_path, State.IDLE)

    answer = web.get("/api/files/shim.gcode.3mf/estimate", headers=AUTH)

    assert answer.json == {"minutes": job.minutes, "grams": sum(used.grams for used in job.filaments)}


def test_a_failed_camera_logs_ffmpegs_reason_without_the_access_code(monkeypatch, caplog):
    monkeypatch.setattr(env, "PRINTER_ACCESS_CODE", "s3cret")
    failing = ["sh", "-c", "echo 'cannot open bblp:s3cret@printer' >&2; exit 1"]
    monkeypatch.setattr(camera, "ffmpeg_command", lambda: failing)

    assert camera.Camera().frame() is None

    assert "cannot open bblp:***@printer" in caplog.text
    assert "s3cret" not in caplog.text
