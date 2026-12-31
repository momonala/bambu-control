import os
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
load_dotenv(PROJECT_ROOT / ".env")

PRINTER_HOST = os.environ.get("PRINTER_HOST", "")
PRINTER_SERIAL = os.environ.get("PRINTER_SERIAL", "")
PRINTER_ACCESS_CODE = os.environ.get("PRINTER_ACCESS_CODE", "")
HUB_TOKEN = os.environ.get("HUB_TOKEN", "")
APNS_KEY = os.environ.get("APNS_KEY", "")
APNS_KEY_ID = os.environ.get("APNS_KEY_ID", "")
APNS_TEAM_ID = os.environ.get("APNS_TEAM_ID", "")


def use_keychain() -> None:
    """On the Mac, fill in whatever the printer connection lacks from the Keychain."""
    if sys.platform != "darwin":
        return
    for name, item in [("HOST", "host"), ("SERIAL", "serial"), ("ACCESS_CODE", "access-code")]:
        if not globals()[f"PRINTER_{name}"]:
            command = ["security", "find-generic-password", "-s", f"bambu-p2s-{item}", "-w"]
            found = subprocess.run(command, check=True, capture_output=True, text=True)
            globals()[f"PRINTER_{name}"] = found.stdout.strip()
