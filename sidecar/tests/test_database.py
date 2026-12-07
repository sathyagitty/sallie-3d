import json
import os
import stat

from sidecar import config, database


def test_session_file(tmp_path):
    token = config.write_session(tmp_path)
    p = tmp_path / "session.json"
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    data = json.loads(p.read_text())
    assert data == {"port": config.PORT, "token": token}
    assert config.write_session(tmp_path) != token


def test_wal_and_jobs(tmp_path):
    conn = database.connect(tmp_path)
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    jid = database.create_job(conn, "generate")
    assert database.get_job(conn, jid)["status"] == "queued"
    database.set_status(conn, jid, "failed", "boom")
    job = database.get_job(conn, jid)
    assert (job["status"], job["error"]) == ("failed", "boom")
    database.save_manifest(conn, jid, "mug", '{"a": 1}')
    assert database.get_manifest(conn, jid, "mug") == '{"a": 1}'
    assert database.get_manifest(conn, jid, "none") is None


def test_write_session_tightens_existing_file_perms(tmp_path):
    import os
    (tmp_path / "session.json").write_text("old")
    os.chmod(tmp_path / "session.json", 0o644)
    config.write_session(tmp_path)
    assert (tmp_path / "session.json").stat().st_mode & 0o777 == 0o600


def test_inputs_round_trip(tmp_path):
    conn = database.connect(tmp_path)
    jid = database.create_job(conn, "generate")
    assert database.get_inputs(conn, jid) is None
    database.save_inputs(conn, jid, ["/a.png", "/b.png"], "brief", {"azimuth_deg": 5})
    assert database.get_inputs(conn, jid) == {
        "images": ["/a.png", "/b.png"], "brief": "brief", "view": {"azimuth_deg": 5}}
    assert "created" in database.get_job(conn, jid)


def test_rounds_single_attempt(tmp_path):
    conn = database.connect(tmp_path)
    jid = database.create_job(conn, "generate")
    assert database.rounds(conn, jid) == []
    assert database.start_round(conn, jid, 1) is True
    assert database.start_round(conn, jid, 1) is False
    database.finish_round(conn, jid, 1, "done", 0.1)
    assert database.start_round(conn, jid, 2) is True
    assert database.rounds(conn, jid) == [1, 2]


def test_old_schema_upgrades(tmp_path):
    import sqlite3
    old = sqlite3.connect(tmp_path / "sallie.db")
    old.executescript(
        "CREATE TABLE jobs (id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL,"
        " created REAL NOT NULL, error TEXT);"
        "INSERT INTO jobs VALUES ('j','generate','done',1.0,NULL);")
    old.commit()
    old.close()
    conn = database.connect(tmp_path)
    assert database.get_job(conn, "j")["status"] == "done"
    assert database.start_round(conn, "j", 1) is True
