import sqlite3
import time
import uuid
from pathlib import Path

from . import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    created REAL NOT NULL,
    error TEXT
);
CREATE TABLE IF NOT EXISTS manifests (
    job_id TEXT NOT NULL REFERENCES jobs(id),
    asset_id TEXT NOT NULL,
    json TEXT NOT NULL,
    PRIMARY KEY (job_id, asset_id)
);
"""


def connect(workspace=None):
    ws = Path(workspace) if workspace is not None else config.WORKSPACE
    ws.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(ws / "sallie.db")
    conn.row_factory = sqlite3.Row
    mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
    if mode.lower() != "wal":
        raise RuntimeError(f"SQLite WAL not enabled (got {mode})")
    conn.executescript(_SCHEMA)
    return conn


def create_job(conn, kind):
    job_id = uuid.uuid4().hex
    with conn:
        conn.execute(
            "INSERT INTO jobs (id, kind, status, created) VALUES (?, ?, 'queued', ?)",
            (job_id, kind, time.time()),
        )
    return job_id


def set_status(conn, job_id, status, error=None):
    with conn:
        conn.execute("UPDATE jobs SET status=?, error=? WHERE id=?", (status, error, job_id))


def get_job(conn, job_id):
    row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    return dict(row) if row else None


def save_manifest(conn, job_id, asset_id, json_text):
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO manifests (job_id, asset_id, json) VALUES (?, ?, ?)",
            (job_id, asset_id, json_text),
        )


def get_manifest(conn, job_id, asset_id):
    row = conn.execute(
        "SELECT json FROM manifests WHERE job_id=? AND asset_id=?", (job_id, asset_id)
    ).fetchone()
    return row["json"] if row else None
