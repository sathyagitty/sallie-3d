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
