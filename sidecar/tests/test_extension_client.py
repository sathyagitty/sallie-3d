import base64
import importlib.util
import json
from pathlib import Path
import socket
import threading
import time

import pytest
import uvicorn

from sidecar import config, main
from sidecar.providers.base import ProviderError
from sidecar.tests.test_main import PNG, Fake, manifest

TOKEN = "tok"
BODY = json.dumps({"images": [base64.b64encode(PNG).decode()]}).encode()

# extension/__init__.py imports bpy, so load client.py directly by path.
_spec = importlib.util.spec_from_file_location(
    "sallie_client", Path(__file__).resolve().parents[2] / "extension" / "client.py")
client = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(client)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(tmp_path):
    servers = []

    def start(provider):
        port = free_port()
        app = main.create_app(provider, TOKEN, workspace=tmp_path, allowed_hosts={f"127.0.0.1:{port}"})
        srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
        t = threading.Thread(target=srv.run, daemon=True)
        t.start()
        while not srv.started:
            time.sleep(0.01)
        servers.append((srv, t))
        return port

    yield start
    for srv, t in servers:
        srv.should_exit = True
        t.join(5)


def collect(job, timeout=10):
    out, end = [], time.time() + timeout
    while time.time() < end:
        try:
            ev = job.events.get(timeout=0.1)
        except Exception:
            continue
        out.append(ev)
        if ev[0] in client.TERMINAL:
            return out
    pytest.fail(f"timed out, got {out}")


def test_status_then_manifest(server):
    port = server(Fake(result=manifest()))
    out = collect(client.Job(port, TOKEN, BODY, content_type="application/json").start())
    assert [e for e, _ in out] == ["status", "manifest"]
    assert out[1][1]["manifest"]["asset_id"] == "mug"


def test_error_event(server):
    port = server(Fake(exc=ProviderError("boom")))
    out = collect(client.Job(port, TOKEN, BODY, content_type="application/json").start())
    assert out[-1] == ("error", {"job_id": out[-1][1]["job_id"], "message": "boom"})


def test_wrong_token_surfaces_error(server):
    port = server(Fake(result=manifest()))
    out = collect(client.Job(port, "bad", BODY, content_type="application/json").start())
    assert out[0][0] == "error" and "401" in out[0][1]["message"]


def test_unreachable_surfaces_error():
    out = collect(client.Job(free_port(), TOKEN, BODY, content_type="application/json").start())
    assert out[0][0] == "error"


def test_cancel_stops_thread(server):
    class Slow:
        async def generate(self, image_path, instruction, system_prompt):
            import asyncio
            await asyncio.sleep(30)

    port = server(Slow())
    job = client.Job(port, TOKEN, BODY, content_type="application/json").start()
    assert collect_first(job) == "status"
    job.cancel()
    job.thread.join(3)
    assert not job.thread.is_alive()
    assert job.events.empty()


def collect_first(job):
    return job.events.get(timeout=10)[0]


def test_load_session(tmp_path):
    config.write_session(tmp_path / "workspace", port=1234)
    port, token = client.load_session(tmp_path)
    assert port == 1234 and token


def test_parse_sse():
    lines = [b"event: a\n", b'data: {"x": 1}\n', b"\n", b"event: b\n", b"data: [2]\n", b"\n"]
    assert list(client.parse_sse(lines)) == [("a", {"x": 1}), ("b", [2])]
