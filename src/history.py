"""Past jobs, errors and temperatures, in sqlite."""

import sqlite3
import time
from contextlib import closing
from pathlib import Path

SAMPLE_SECONDS = 15
KEEP_SAMPLES_SECONDS = 24 * 60 * 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, started INTEGER NOT NULL, ended INTEGER, result TEXT
);
CREATE TABLE IF NOT EXISTS errors (id INTEGER PRIMARY KEY, code TEXT NOT NULL, at INTEGER NOT NULL, job TEXT);
CREATE TABLE IF NOT EXISTS samples (
    at INTEGER PRIMARY KEY, nozzle REAL, nozzle_target REAL, bed REAL, bed_target REAL, chamber REAL
);
"""


class History:
    def __init__(self, path: Path):
        self.path = path
        self.last_sample = 0
        path.parent.mkdir(exist_ok=True)
        with closing(self._connect()) as database, database:
            database.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        database = sqlite3.connect(self.path)
        database.row_factory = sqlite3.Row
        return database

    def _write(self, sql: str, *values) -> None:
        with closing(self._connect()) as database, database:
            database.execute(sql, values)

    def _read(self, sql: str, *values) -> list[dict]:
        with closing(self._connect()) as database:
            return [dict(row) for row in database.execute(sql, values)]

    def job_started(self, name: str) -> None:
        if not self._read("SELECT id FROM jobs WHERE ended IS NULL AND name = ?", name):
            self._write("INSERT INTO jobs (name, started) VALUES (?, ?)", name, int(time.time()))

    def job_ended(self, result: str) -> None:
        self._write("UPDATE jobs SET ended = ?, result = ? WHERE ended IS NULL", int(time.time()), result)

    def job_cancelled(self, name: str) -> None:
        """The reason can arrive after the job has already ended as failed."""
        self._write(
            "UPDATE jobs SET result = 'cancelled' WHERE result = 'failed'"
            " AND id = (SELECT MAX(id) FROM jobs WHERE name = ?)",
            name,
        )

    def error(self, code: str, job: str) -> None:
        self._write("INSERT INTO errors (code, at, job) VALUES (?, ?, ?)", code, int(time.time()), job)

    def sample(
        self, nozzle: float, nozzle_target: float, bed: float, bed_target: float, chamber: float
    ) -> None:
        now = int(time.time())
        if now - self.last_sample < SAMPLE_SECONDS:
            return
        self.last_sample = now
        self._write(
            "INSERT OR REPLACE INTO samples VALUES (?, ?, ?, ?, ?, ?)",
            now,
            nozzle,
            nozzle_target,
            bed,
            bed_target,
            chamber,
        )
        self._write("DELETE FROM samples WHERE at < ?", now - KEEP_SAMPLES_SECONDS)

    def jobs(self) -> list[dict]:
        return self._read("SELECT name, started, ended, result FROM jobs ORDER BY started DESC LIMIT 50")

    def errors(self) -> list[dict]:
        return self._read("SELECT code, at, job FROM errors ORDER BY at DESC, id DESC LIMIT 50")

    def samples(self, seconds: int) -> list[dict]:
        return self._read("SELECT * FROM samples WHERE at >= ? ORDER BY at", int(time.time()) - seconds)
