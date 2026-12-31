"""Sliced jobs on the printer's USB drive, and starting one."""

import ftplib
import io
import ssl
from contextlib import contextmanager
from typing import NamedTuple

from src import env
from src.commands import print_message
from src.job import NotSliced
from src.job import SlicedJob
from src.job import read_job
from src.job import read_render

FTPS_PORT = 990
FTPS_TIMEOUT_SECONDS = 30
JOB_SUFFIX = ".gcode.3mf"


class ImplicitFtps(ftplib.FTP_TLS):
    """The printer expects TLS from the first byte and the same TLS session on the data channel."""

    _socket = None

    @property
    def sock(self):
        return self._socket

    @sock.setter
    def sock(self, value):
        if value is not None and not isinstance(value, ssl.SSLSocket):
            value = self.context.wrap_socket(value)
        self._socket = value

    def ntransfercmd(self, cmd, rest=None):
        connection, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        return self.context.wrap_socket(connection, session=self.sock.session), size


@contextmanager
def connection():
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    with ImplicitFtps(context=context, timeout=FTPS_TIMEOUT_SECONDS) as ftps:
        ftps.connect(env.PRINTER_HOST, FTPS_PORT)
        ftps.login("bblp", env.PRINTER_ACCESS_CODE)
        ftps.prot_p()
        yield ftps


def list_jobs() -> list[str]:
    with connection() as ftps:
        names = [path.rsplit("/", 1)[-1] for path in ftps.nlst("/")]
    return sorted(name for name in names if name.endswith(JOB_SUFFIX))


def download(name: str) -> bytes:
    content = io.BytesIO()
    with connection() as ftps:
        ftps.retrbinary(f"RETR /{name}", content.write)
    return content.getvalue()


class Preview(NamedTuple):
    render: bytes | None
    job: SlicedJob | None


_previews: dict[tuple[str, int], Preview] = {}


def preview(name: str) -> Preview:
    """Kept per name and size, since reading it means downloading the whole job."""
    with connection() as ftps:
        ftps.voidcmd("TYPE I")
        key = name, ftps.size(f"/{name}")
    if key not in _previews:
        content = download(name)
        try:
            job = read_job(content)
        except NotSliced:
            job = None
        _previews[key] = Preview(read_render(content), job)
    return _previews[key]


def upload(name: str, content: bytes) -> None:
    """Raises OSError unless the whole file arrived."""
    with connection() as ftps:
        ftps.storbinary(f"STOR {name}", io.BytesIO(content))
        ftps.voidcmd("TYPE I")
        stored = ftps.size(f"/{name}")
    if stored != len(content):
        raise OSError(f"upload is incomplete: {stored} of {len(content)} bytes")


def start_message(name: str, slot: int, job: SlicedJob) -> dict:
    return print_message(
        "project_file",
        param="Metadata/plate_1.gcode",
        url=f"ftp:///{name}",
        subtask_name=name.removesuffix(JOB_SUFFIX),
        bed_type=job.bed_type,
        use_ams=True,
        ams_mapping=job.ams_mapping(slot),
        bed_leveling=True,
        flow_cali=False,
        vibration_cali=False,
        layer_inspect=False,
        timelapse=False,
        project_id="0",
        profile_id="0",
        task_id="0",
        subtask_id="0",
    )
