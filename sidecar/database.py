import json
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
CREATE TABLE IF NOT EXISTS job_inputs (
    job_id TEXT PRIMARY KEY REFERENCES jobs(id),
    images_json TEXT NOT NULL,
    brief TEXT,
    view_json TEXT
);
CREATE TABLE IF NOT EXISTS refine_rounds (
    job_id TEXT NOT NULL REFERENCES jobs(id),
    round INTEGER NOT NULL,
    status TEXT NOT NULL,
    cost REAL,
    created REAL NOT NULL,
    PRIMARY KEY (job_id, round)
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


def save_inputs(conn, job_id, image_paths, brief, view):
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO job_inputs (job_id, images_json, brief, view_json)"
            " VALUES (?, ?, ?, ?)",
            (
                job_id,
                json.dumps([str(p) for p in image_paths]),
                brief,
                json.dumps(view) if view is not None else None,
            ),
        )


def get_inputs(conn, job_id):
    row = conn.execute("SELECT * FROM job_inputs WHERE job_id=?", (job_id,)).fetchone()
    if not row:
        return None
    return {
        "images": json.loads(row["images_json"]),
        "brief": row["brief"],
        "view": json.loads(row["view_json"]) if row["view_json"] is not None else None,
    }


def start_round(conn, job_id, round_no):
    with conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO refine_rounds (job_id, round, status, created)"
            " VALUES (?, ?, 'running', ?)",
            (job_id, round_no, time.time()),
        )
    return cur.rowcount == 1


def finish_round(conn, job_id, round_no, status, cost):
    with conn:
        conn.execute(
            "UPDATE refine_rounds SET status=?, cost=? WHERE job_id=? AND round=?",
            (status, cost, job_id, round_no),
        )


def rounds(conn, job_id):
    rows = conn.execute(
        "SELECT round FROM refine_rounds WHERE job_id=? ORDER BY round", (job_id,)
    ).fetchall()
    return [r["round"] for r in rows]
