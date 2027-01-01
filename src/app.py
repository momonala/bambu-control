"""HTTP API for the Hub app. Every request needs the Hub token, on the LAN too."""

import ftplib
import hmac
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Annotated

from flask import Flask
from flask import Response
from flask import jsonify
from flask import request
from pydantic import BaseModel
from pydantic import Field
from pydantic import TypeAdapter
from pydantic import ValidationError

from src import env
from src import files
from src.camera import Camera
from src.checks import blockers
from src.checks import check
from src.commands import Command
from src.config import FLASK_PORT
from src.error_codes import ErrorCodes
from src.history import History
from src.job import NotSliced
from src.job import read_job
from src.link import PrinterLink
from src.push import Apple
from src.push import TokenKind
from src.push import Tokens
from src.status import READY
from src.watcher import Watcher

logger = logging.getLogger(__name__)

KEEPALIVE_SECONDS = 20
SAMPLE_WINDOW_SECONDS = 30 * 60
JOB_ANSWER_SECONDS = 30
COMMAND = TypeAdapter(Command)


class TokenUpload(BaseModel):
    kind: TokenKind = TokenKind.DEVICE
    token: str


JobName = Annotated[str, Field(pattern=r"^[^/\\\r\n]+\.gcode\.3mf$")]
JOB_NAME = TypeAdapter(JobName)


class Reprint(BaseModel):
    name: JobName
    slot: Annotated[int, Field(ge=1, le=4)]


def refuse(message: str, status: int):
    return jsonify(error=message), status


def create_app(
    link: PrinterLink, history: History, codes: ErrorCodes, tokens: Tokens, camera: Camera
) -> Flask:
    app = Flask(__name__)

    @app.before_request
    def require_token():
        expected = f"Bearer {env.HUB_TOKEN}"
        given = request.headers.get("Authorization", "")
        if not env.HUB_TOKEN or not hmac.compare_digest(given.encode(), expected.encode()):
            return refuse("Not authorised", 401)

    @app.errorhandler(ValidationError)
    def invalid(error):
        return refuse("Invalid request", 400)

    @app.errorhandler(OSError)
    @app.errorhandler(ftplib.Error)
    def unreachable(error):
        logger.error("Printer file access failed: %s", error)
        return refuse("Cannot reach the printer's files", 502)

    @app.get("/api/status")
    def status():
        return Response(link.status.model_dump_json(), mimetype="application/json")

    @app.get("/api/events")
    def events():
        def stream():
            version = -1
            while True:
                seen, current = link.wait_for_change(version, KEEPALIVE_SECONDS)
                yield f"data: {current.model_dump_json()}\n\n" if seen != version else ": keepalive\n\n"
                version = seen

        return Response(stream(), mimetype="text/event-stream", headers={"X-Accel-Buffering": "no"})

    @app.get("/api/diagnostics")
    def diagnostics():
        errors = [entry | {"text": codes.describe(entry["code"])} for entry in history.errors()]
        active = [{"code": code, "text": codes.describe(code)} for code in link.status.error_codes]
        modules = [
            {
                "name": module.get("product_name") or module.get("name", ""),
                "version": module.get("sw_ver", ""),
            }
            for module in link.modules
        ]
        return jsonify(
            active=active,
            errors=errors,
            jobs=history.jobs(),
            samples=history.samples(SAMPLE_WINDOW_SECONDS),
            modules=modules,
        )

    @app.post("/api/command")
    def command():
        wanted = COMMAND.validate_python(request.get_json(silent=True))
        if not wanted.allowed(link.status.state):
            return refuse(f"Not possible while {link.status.state}", 409)
        if not link.send(wanted.message()):
            return refuse("Printer is offline", 503)
        return jsonify(ok=True)

    @app.get("/api/files")
    def job_files():
        return jsonify(files=files.list_jobs())

    @app.get("/api/files/<name>/render")
    def job_render(name: str):
        picture = files.preview(JOB_NAME.validate_python(name)).render
        if picture is None:
            return refuse("No render", 404)
        return Response(picture, mimetype="image/png")

    @app.get("/api/files/<name>/estimate")
    def job_estimate(name: str):
        job = files.preview(JOB_NAME.validate_python(name)).job
        if job is None:
            return refuse("Not a sliced job", 404)
        return jsonify(minutes=job.minutes, grams=sum(filament.grams for filament in job.filaments))

    @app.post("/api/print")
    def reprint():
        wanted = Reprint.model_validate(request.get_json(silent=True))
        if link.status.state not in READY:
            return refuse(f"Not possible while {link.status.state}", 409)
        try:
            job = read_job(files.download(wanted.name))
        except NotSliced:
            return refuse("Not a sliced job", 400)
        if blocked := blockers(check(job, link.status, wanted.slot)):
            return refuse(blocked[0], 409)
        if not link.start_job(files.start_message(wanted.name, wanted.slot, job)):
            return refuse("Printer is offline", 503)
        if not link.wait_for_job_start(JOB_ANSWER_SECONDS):
            return refuse("Printer did not answer", 504)
        if link.rejection:
            return refuse(f"Printer refused the job: {link.rejection}", 409)
        return jsonify(ok=True)

    @app.post("/api/push-token")
    def push_token():
        upload = TokenUpload.model_validate(request.get_json(silent=True))
        try:
            tokens.save(upload.kind, upload.token)
        except ValueError as error:
            return refuse(str(error), 400)
        return jsonify(ok=True)

    @app.get("/api/camera")
    def camera_frame():
        frame = camera.frame()
        if frame is None:
            return refuse("No camera", 503)
        return Response(frame, mimetype="image/jpeg", headers={"Cache-Control": "no-store"})

    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s:%(levelname)s: %(message)s")
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    # httpx logs full URLs at INFO, and Apple's contain the phone's push token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    history = History(env.DATA_DIR / "bambu-control.db")
    codes = ErrorCodes()
    tokens = Tokens(env.DATA_DIR / "push_tokens.json")
    watcher = Watcher(
        history,
        Apple(tokens),
        codes,
        ThreadPoolExecutor(max_workers=1),
        env.DATA_DIR / "last_status.json",
    )
    link = PrinterLink(watcher)
    link.start()
    create_app(link, history, codes, tokens, Camera()).run(host="0.0.0.0", port=FLASK_PORT, threaded=True)
