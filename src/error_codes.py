"""Bambu's public error descriptions, downloaded once and kept in data/."""

import json
import logging
import time

import httpx

from src.env import DATA_DIR

logger = logging.getLogger(__name__)

SOURCE = "https://e.bambulab.com/query.php?lang=en"
CACHE = DATA_DIR / "error_codes.json"
RETRY_SECONDS = 60 * 60


class ErrorCodes:
    def __init__(self):
        self.texts: dict[str, str] | None = None
        self.retry_at = 0.0

    def describe(self, code: str) -> str:
        if self.texts is None and time.monotonic() >= self.retry_at:
            self.texts = self._load()
            self.retry_at = time.monotonic() + RETRY_SECONDS
        return (self.texts or {}).get(code.replace("-", ""), "")

    def _load(self) -> dict[str, str] | None:
        try:
            if not CACHE.exists():
                response = httpx.get(SOURCE, timeout=20)
                response.raise_for_status()
                response.json()["data"]
                DATA_DIR.mkdir(exist_ok=True)
                CACHE.write_text(response.text)
            data = json.loads(CACHE.read_text())["data"]
        except (httpx.HTTPError, OSError, ValueError, KeyError) as error:
            logger.warning("No error descriptions: %s", error)
            return None
        return {
            item["ecode"].upper(): item["intro"]
            for kind in ("device_hms", "device_error")
            for item in data.get(kind, {}).get("en", [])
            if item.get("intro")
        }
