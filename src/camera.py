"""The newest camera frame. ffmpeg runs only while someone is asking for frames."""

import logging
import subprocess
import tempfile
import threading
import time

from src import env

logger = logging.getLogger(__name__)

IDLE_SECONDS = 10
FIRST_FRAME_SECONDS = 8
FRAMES_PER_SECOND = 5
STALL_MICROSECONDS = 10_000_000
JPEG_START, JPEG_END = b"\xff\xd8", b"\xff\xd9"


def split_frames(buffer: bytes) -> tuple[list[bytes], bytes]:
    frames = []
    while (end := buffer.find(JPEG_END)) >= 0:
        frame, buffer = buffer[: end + 2], buffer[end + 2 :]
        if (start := frame.find(JPEG_START)) >= 0:
            frames.append(frame[start:])
    return frames, buffer


def ffmpeg_command() -> list[str]:
    source = f"rtsps://bblp:{env.PRINTER_ACCESS_CODE}@{env.PRINTER_HOST}:322/streaming/live/1"
    return [
        "ffmpeg",
        "-loglevel",
        "error",
        "-rtsp_transport",
        "tcp",
        "-timeout",
        str(STALL_MICROSECONDS),
        # The printer's own timestamps stall the fps filter before it emits a frame.
        "-use_wallclock_as_timestamps",
        "1",
        "-i",
        source,
        "-vf",
        f"fps={FRAMES_PER_SECOND},scale=960:-2",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-",
    ]


class Camera:
    def __init__(self):
        self.lock = threading.Lock()
        self.arrived = threading.Condition()
        self.latest: bytes | None = None
        self.wanted_at = 0.0
        self.running = False

    def frame(self) -> bytes | None:
        self.wanted_at = time.monotonic()
        with self.lock:
            if not self.running:
                self.running = True
                threading.Thread(target=self._stream, daemon=True).start()
        with self.arrived:
            self.arrived.wait_for(lambda: self.latest is not None or not self.running, FIRST_FRAME_SECONDS)
            return self.latest

    def _stream(self) -> None:
        with tempfile.TemporaryFile() as errors:
            self._read_frames(errors)

    def _read_frames(self, errors) -> None:
        process = None
        try:
            process = subprocess.Popen(ffmpeg_command(), stdout=subprocess.PIPE, stderr=errors)
            buffer = b""
            while time.monotonic() - self.wanted_at < IDLE_SECONDS:
                chunk = process.stdout.read1(65536)
                if not chunk:
                    process.wait()
                    errors.seek(0)
                    reason = errors.read().decode(errors="replace").replace(env.PRINTER_ACCESS_CODE, "***")
                    logger.warning("Camera stream ended: %s", reason.strip()[-500:])
                    break
                frames, buffer = split_frames(buffer + chunk)
                if frames:
                    with self.arrived:
                        self.latest = frames[-1]
                        self.arrived.notify_all()
        except OSError as error:
            logger.error("Cannot run ffmpeg: %s", error)
        finally:
            if process:
                process.kill()
                process.wait()
            with self.arrived:
                self.latest = None
                self.running = False
                self.arrived.notify_all()
