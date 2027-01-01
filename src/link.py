"""One long-lived connection to the printer, holding its latest status."""

import json
import logging
import ssl
import threading
from collections.abc import Callable

import paho.mqtt.client as mqtt

from src import env
from src.status import ACTIVE
from src.status import Status
from src.status import merge
from src.status import summarise

logger = logging.getLogger(__name__)

MQTT_PORT = 8883
MQTT_USER = "bblp"
SILENCE_SECONDS = 90


class PrinterLink:
    def __init__(self, on_change: Callable[[Status, Status], None]):
        self.on_change = on_change
        self.report: dict = {}
        self.status = Status()
        self.version = 0
        self.modules: list[dict] = []
        self.rejection = ""
        self.job_answered = False
        self.changed = threading.Condition()
        self.silence: threading.Timer | None = None
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self.client.username_pw_set(MQTT_USER, env.PRINTER_ACCESS_CODE)
        self.client.tls_set(cert_reqs=ssl.CERT_NONE)
        self.client.tls_insecure_set(True)
        # A report that can't be parsed must not end paho's network thread.
        self.client.suppress_exceptions = True
        self.client.enable_logger(logger)
        self.client.on_connect = self._connected
        self.client.on_disconnect = self._disconnected
        self.client.on_message = self._received

    def start(self) -> None:
        self.client.connect_async(env.PRINTER_HOST, MQTT_PORT)
        self.client.loop_start()

    def send(self, message: dict) -> bool:
        info = self.client.publish(f"device/{env.PRINTER_SERIAL}/request", json.dumps(message))
        return info.rc == mqtt.MQTT_ERR_SUCCESS

    def start_job(self, message: dict) -> bool:
        with self.changed:
            self.job_answered, self.rejection = False, ""
        return self.send(message)

    def wait_for_job_start(self, timeout: float) -> bool:
        """False if the printer neither answers the job nor gets busy."""
        with self.changed:
            return self.changed.wait_for(lambda: self.job_answered or self.status.state in ACTIVE, timeout)

    def wait_for_change(self, seen_version: int, timeout: float) -> tuple[int, Status]:
        with self.changed:
            self.changed.wait_for(lambda: self.version != seen_version, timeout)
            return self.version, self.status

    def _connected(self, client, userdata, flags, reason, properties) -> None:
        if reason.is_failure:
            logger.error("Printer refused the connection: %s", reason)
            return
        client.subscribe(f"device/{env.PRINTER_SERIAL}/report")
        self._request_all()
        self.send({"info": {"sequence_id": "0", "command": "get_version"}})

    def _request_all(self) -> None:
        self.send({"pushing": {"sequence_id": "0", "command": "pushall"}})

    def _disconnected(self, client, userdata, flags, reason, properties) -> None:
        logger.warning("Lost the printer: %s", reason)
        self._go_offline()

    def _received(self, client, userdata, message) -> None:
        payload = json.loads(message.payload)
        if "module" in payload.get("info", {}):
            self.modules = payload["info"]["module"]
        update = payload.get("print")
        if update and update.get("command") == "project_file" and "result" in update:
            self._answer_job(update)
        if not update or update.get("command") != "push_status":
            return
        self.report = merge(self.report, update)
        if "gcode_state" in self.report:
            self._publish(summarise(self.report))
            self._watch_silence()

    def _answer_job(self, answer: dict) -> None:
        with self.changed:
            if answer["result"].lower() == "fail":
                self.rejection = answer.get("reason") or "no reason given"
            self.job_answered = True
            self.changed.notify_all()

    def _watch_silence(self) -> None:
        if self.silence:
            self.silence.cancel()
        self.silence = threading.Timer(SILENCE_SECONDS, self._silent)
        self.silence.daemon = True
        self.silence.start()

    def _silent(self) -> None:
        """Partial reports can't rebuild a cleared one, so ask for everything until it answers."""
        self._go_offline()
        self._request_all()
        self._watch_silence()

    def _go_offline(self) -> None:
        self.report = {}
        self._publish(Status())

    def _publish(self, status: Status) -> None:
        with self.changed:
            previous, self.status = self.status, status
            if previous == status:
                return
            self.version += 1
            self.changed.notify_all()
        try:
            self.on_change(previous, status)
        except Exception:
            logger.exception("Failed to react to a status change")
