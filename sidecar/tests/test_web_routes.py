import hashlib
import base64
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from sidecar import main
from sidecar.tests.test_main import AUTH, Fake

PNG = main.PNG_MAGIC + b"\x00" * 16
HOST = "testserver"
ORIGIN = {"Origin": "http://testserver"}


@pytest.fixture
def c(tmp_path):
    app = main.create_app(Fake(None), "tok", workspace=tmp_path, allowed_hosts={HOST})
    with TestClient(app) as client:
        client.ws = tmp_path
        yield client


def login(c):
    code = c.post("/api/web/launch", headers=AUTH).json()["url"].split("#code=")[1]
    r = c.post("/api/web/login", json={"code": code})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_default_allowed_hosts_and_bad_host(tmp_path):
    app = main.create_app(Fake(None), "tok", workspace=tmp_path)
    with TestClient(app, base_url="http://127.0.0.1:8765") as ok:
        assert ok.get("/api/health", headers=AUTH).status_code == 200
    with TestClient(app, base_url="http://localhost:8765") as ok:
        assert ok.get("/api/health", headers=AUTH).status_code == 200
    for base in ("http://evil.example:8765", "http://127.0.0.1:9999", "http://testserver"):
        with TestClient(app, base_url=base) as bad:
            assert bad.get("/api/health", headers=AUTH).status_code == 421
            assert bad.get("/app/").status_code == 421


def test_launch_requires_blender_token(c):
    assert c.post("/api/web/launch").status_code == 401
    r = c.post("/api/web/launch", headers=AUTH)
    assert r.json()["url"].startswith("http://127.0.0.1:8765/app/#code=")


def test_login_single_use_and_bad_code(c):
    code = c.post("/api/web/launch", headers=AUTH).json()["url"].split("#code=")[1]
    assert c.post("/api/web/login", json={"code": code}).status_code == 200
    assert c.post("/api/web/login", json={"code": code}).status_code == 401
    assert c.post("/api/web/login", json={"code": "nope"}).status_code == 401
    assert c.post("/api/web/login", json={}).status_code == 422


def test_login_rejects_bad_origin(c):
    code = c.post("/api/web/launch", headers=AUTH).json()["url"].split("#code=")[1]
    assert c.post("/api/web/login", json={"code": code}, headers={"Origin": "http://evil.example"}).status_code == 403


def test_token_scope_separation(c):
    web = login(c)
    for method, path in [("get", "/api/health"), ("post", "/api/generate"), ("post", "/api/swap-part"),
                         ("post", "/api/lighting"), ("get", "/api/web/blender/commands"),
                         ("post", "/api/web/blender/sync"), ("post", "/api/web/launch")]:
        assert getattr(c, method)(path, headers=web).status_code == 401, path
    for method, path in [("post", "/api/web/commands"), ("post", "/api/web/refs"), ("get", "/api/web/scene.glb"),
                         ("get", "/api/web/refs/web_x.png"), ("get", "/api/web/events")]:
        assert getattr(c, method)(path, headers=AUTH).status_code == 401, path
        assert getattr(c, method)(path).status_code == 401, path


def test_bad_origin_forbidden_on_browser_routes(c):
    web = login(c)
    evil = {**web, "Origin": "http://evil.example"}
    assert c.post("/api/web/commands", json={"type": "generate"}, headers=evil).status_code == 403
    assert c.get("/api/web/scene.glb", headers=evil).status_code == 403
    assert c.post("/api/web/commands", json={"type": "generate"}, headers={**web, **ORIGIN}).status_code == 200


def test_commands_validation_and_queue(c):
    web = login(c)
    assert c.post("/api/web/commands", json={"type": "generate"}, headers=web).json() == {"id": 1}
    assert c.post("/api/web/commands", json={"type": "bogus"}, headers=web).status_code == 422
    assert c.post("/api/web/commands", json={"type": "remove_image", "index": "1"}, headers=web).status_code == 422
    assert c.post("/api/web/commands", content=b"{nope", headers=web).status_code == 422
    assert c.post("/api/web/commands", content=b"[]", headers=web).status_code == 422
    big = {"type": "set_prompt", "text": "x" * 70000}
    assert c.post("/api/web/commands", json=big, headers=web).status_code == 413
    for _ in range(63):
        assert c.post("/api/web/commands", json={"type": "clear_images"}, headers=web).status_code == 200
    assert c.post("/api/web/commands", json={"type": "clear_images"}, headers=web).status_code == 429


def test_long_poll_returns_enqueued_command(c):
    web = login(c)
    c.post("/api/web/commands", json={"type": "set_prompt", "text": "hi"}, headers=web)
    r = c.get("/api/web/blender/commands?wait=1", headers=AUTH)
    assert r.json() == {"commands": [{"id": 1, "type": "set_prompt", "text": "hi"}]}
    assert c.app.state.bridge.connected
    assert c.get("/api/web/blender/commands?wait=0", headers=AUTH).json() == {"commands": []}
    assert c.get("/api/web/blender/commands?wait=11", headers=AUTH).status_code == 422


def test_sync_validation(c):
    assert c.post("/api/web/blender/sync", json={"results": [{"id": "x", "ok": True}]}, headers=AUTH).status_code == 422
    assert c.post("/api/web/blender/sync", json={"bogus": 1}, headers=AUTH).status_code == 422
    assert c.post("/api/web/blender/sync", content=b"x" * (main.MAX_SYNC_BYTES + 1), headers=AUTH).status_code == 413
    assert c.post("/api/web/blender/sync", json={"results": [], "state": {"status": "ok"}}, headers=AUTH).status_code == 200
    assert c.app.state.bridge.state["status"] == "ok"


def test_refs_upload_and_fetch(c):
    web = login(c)
    r = c.post("/api/web/refs", content=PNG, headers=web)
    assert r.status_code == 200
    name = r.json()["ref"]
    import re
    assert re.fullmatch(r"web_[0-9a-f]{32}\.png", name)
    assert (c.ws / "refs" / name).read_bytes() == PNG
    got = c.get(f"/api/web/refs/{name}", headers=web)
    assert got.status_code == 200 and got.content == PNG
    assert c.post("/api/web/refs", content=b"GIF89a", headers=web).status_code == 400
    assert c.post("/api/web/refs", content=PNG + b"\0" * main.MAX_IMAGE_BYTES, headers=web).status_code == 413


def test_refs_traversal_rejected(c):
    web = login(c)
    (c.ws / "secret.png").write_bytes(PNG)
    (c.ws / "refs").mkdir(exist_ok=True)
    for name in ("..%2fsecret.png", "%2e%2e%2fsecret.png", "..%5csecret.png", "%2fetc%2fpasswd", "..", "a.txt",
                 "missing.png", "x" * 90 + ".png"):
        assert c.get(f"/api/web/refs/{name}", headers=web).status_code == 404, name
    assert c.get("/api/web/refs/../secret.png", headers=web).status_code == 404


def test_scene_glb(c):
    web = login(c)
    assert c.get("/api/web/scene.glb", headers=web).status_code == 404
    (c.ws / "web").mkdir()
    (c.ws / "web" / "scene.glb").write_bytes(b"glTF")
    r = c.get("/api/web/scene.glb", headers=web)
    assert r.content == b"glTF" and r.headers["cache-control"] == "no-store"


def test_static_app_headers(c):
    r = c.get("/app/")
    assert r.status_code == 200
    csp = r.headers["content-security-policy"]
    inner = main.IMPORTMAP.search(r.text).group(1)
    digest = base64.b64encode(hashlib.sha256(inner.encode()).digest()).decode()
    assert f"'sha256-{digest}'" in csp
    assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "base-uri 'none'" in csp
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert c.get("/app/index.html").status_code == 200
    assert c.get("/app/nope.js").status_code == 404
    assert c.get("/app/..%2fmain.py").status_code == 404
    assert "access-control-allow-origin" not in c.get("/app/", headers=ORIGIN).headers


def test_no_cors_preflight(c):
    r = c.options("/api/web/commands", headers={"Origin": "http://evil.example",
                                                "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in r.headers


# --- SSE over a real server (infinite streams hang TestClient) ---
@pytest.fixture
def live(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    app = main.create_app(Fake(None), "tok", workspace=tmp_path, port=port)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    while not srv.started:
        time.sleep(0.01)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    t.join(5)


def read_event(lines):
    event = None
    for line in lines:
        if line.startswith("event: "):
            event = line[7:]
        elif line.startswith("data: ") and event != "bridge":
            return event, line[6:]
    raise AssertionError("stream ended")


def test_sse_delivers_latest_state_then_result(live):
    import json
    code = httpx.post(f"{live}/api/web/launch", headers=AUTH).json()["url"].split("#code=")[1]
    web = {"Authorization": "Bearer " + httpx.post(f"{live}/api/web/login", json={"code": code}).json()["token"]}
    httpx.post(f"{live}/api/web/blender/sync", json={"state": {"status": "one"}}, headers=AUTH)
    httpx.post(f"{live}/api/web/blender/sync", json={"state": {"status": "two"}}, headers=AUTH)
    with httpx.stream("GET", f"{live}/api/web/events", headers=web, timeout=10) as r:
        assert r.status_code == 200
        lines = r.iter_lines()
        ev, data = read_event(lines)
        assert ev == "state" and json.loads(data)["status"] == "two"
        httpx.post(f"{live}/api/web/blender/sync", json={"results": [{"id": 5, "ok": True}]}, headers=AUTH)
        ev, data = read_event(lines)
        assert ev == "result" and json.loads(data) == {"id": 5, "ok": True, "error": None}


def test_sse_requires_web_token(live):
    assert httpx.get(f"{live}/api/web/events", headers=AUTH).status_code == 401
