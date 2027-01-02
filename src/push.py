"""Notifications and Live Activity pushes to Hub through Apple's push service (APNs)."""

import json
import logging
import re
import time
from enum import StrEnum
from functools import lru_cache
from pathlib import Path

import httpx
import jwt

from src import env

logger = logging.getLogger(__name__)

# Development-signed builds get sandbox tokens; a TestFlight build needs api.push.apple.com.
APNS_HOST = "https://api.sandbox.push.apple.com"
HUB_BUNDLE_ID = "org.mnalavadi.Hub"
APP_ID = "bambu-control"
ACTIVITY_TYPE = "BambuControlActivity"
EXPIRY_SECONDS = 10 * 60
END_EXPIRY_SECONDS = 12 * 60 * 60
PROVIDER_TOKEN_SECONDS = 30 * 60


class TokenKind(StrEnum):
    DEVICE = "device"
    ACTIVITY_START = "activity_start"
    ACTIVITY = "activity"


class Tokens:
    """The phone's push tokens: device, Live Activity start, and the running activity's own."""

    def __init__(self, path: Path):
        self.path = path

    def get(self, kind: TokenKind) -> str | None:
        return self._all().get(kind)

    def save(self, kind: TokenKind, token: str) -> None:
        """Raises ValueError if `token`, which becomes part of a URL, isn't hex."""
        if not re.fullmatch(r"[0-9a-fA-F]+", token):
            raise ValueError("token must be a hex string")
        self._write(self._all() | {kind: token})

    def forget(self, kind: TokenKind) -> None:
        self._write({key: value for key, value in self._all().items() if key != kind})

    def _all(self) -> dict[str, str]:
        return json.loads(self.path.read_text()) if self.path.exists() else {}

    def _write(self, tokens: dict[str, str]) -> None:
        self.path.parent.mkdir(exist_ok=True)
        self.path.write_text(json.dumps(tokens))


class Apple:
    def __init__(self, tokens: Tokens, transport: httpx.BaseTransport | None = None):
        self.tokens = tokens
        self.transport = transport

    def alert(self, title: str, body: str) -> None:
        aps = {
            "alert": {"title": title, "body": body},
            "sound": "default",
            "interruption-level": "time-sensitive",
            "mutable-content": 1,
        }
        self._post(TokenKind.DEVICE, "alert", HUB_BUNDLE_ID, {"aps": aps, "app": APP_ID}, urgent=True)

    def start_activity(self, state: dict, title: str) -> None:
        aps = {
            "timestamp": int(time.time()),
            "event": "start",
            "content-state": state,
            "attributes-type": ACTIVITY_TYPE,
            "attributes": {},
            "alert": {"title": title, "body": state["job"]},
        }
        self.tokens.forget(TokenKind.ACTIVITY)
        self._activity(TokenKind.ACTIVITY_START, aps, urgent=True)

    def update_activity(self, state: dict, *, urgent: bool) -> None:
        aps = {"timestamp": int(time.time()), "event": "update", "content-state": state}
        self._activity(TokenKind.ACTIVITY, aps, urgent=urgent)

    def end_activity(self, state: dict) -> None:
        now = int(time.time())
        aps = {
            "timestamp": now,
            "event": "end",
            "content-state": state,
            "dismissal-date": now + EXPIRY_SECONDS,
        }
        self._activity(TokenKind.ACTIVITY, aps, urgent=True, expiry=END_EXPIRY_SECONDS)

    def _activity(self, kind: TokenKind, aps: dict, *, urgent: bool, expiry: int = EXPIRY_SECONDS) -> None:
        topic = f"{HUB_BUNDLE_ID}.push-type.liveactivity"
        self._post(kind, "liveactivity", topic, {"aps": aps}, urgent=urgent, expiry=expiry)

    def _post(
        self,
        kind: TokenKind,
        push_type: str,
        topic: str,
        payload: dict,
        *,
        urgent: bool,
        expiry: int = EXPIRY_SECONDS,
    ) -> None:
        """Failures are only logged."""
        token = self.tokens.get(kind)
        if not token:
            return
        now = int(time.time())
        try:
            headers = {
                "apns-push-type": push_type,
                "apns-topic": topic,
                "apns-priority": "10" if urgent else "5",
                "apns-expiration": str(now + expiry),
                "authorization": f"bearer {_provider_token(now - now % PROVIDER_TOKEN_SECONDS)}",
            }
            with httpx.Client(http2=True, timeout=10, transport=self.transport) as client:
                response = client.post(f"{APNS_HOST}/3/device/{token}", json=payload, headers=headers)
        except (ValueError, httpx.HTTPError, jwt.PyJWTError) as error:
            logger.error("Failed to push: %s", error)
            return
        if response.status_code != 200:
            logger.error("APNs refused a %s push: %s %s", push_type, response.status_code, response.text)


@lru_cache(1)
def _provider_token(issued_at: int) -> str:
    return jwt.encode(
        {"iss": env.APNS_TEAM_ID, "iat": issued_at},
        env.APNS_KEY,
        algorithm="ES256",
        headers={"kid": env.APNS_KEY_ID},
    )
