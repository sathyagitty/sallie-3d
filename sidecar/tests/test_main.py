import base64
import json

import pytest
from fastapi.testclient import TestClient

from sidecar import main
from sidecar.providers.base import ProviderError

PNG = main.PNG_MAGIC + b"\x00" * 16
B64 = base64.b64encode(PNG).decode()
AUTH = {"Authorization": "Bearer tok"}
HOSTS = {"testserver"}


def manifest(code="def build_body():\n    import bpy\n    bpy.ops.mesh.primitive_cylinder_add()\n"):
    return {"asset_id": "mug", "parts": [{
        "part_id": "body", "parent": None, "anchor_points": {}, "attach_to": [],
        "material": "ceramic", "bpy_code": code}]}


class Fake:
    def __init__(self, result=None, exc=None):
        self.result, self.exc = result, exc

    async def generate(self, image_paths, instruction, system_prompt, brief=None):
        if self.exc:
            raise self.exc
        return self.result, 0.01


CHILD_CODE = "def build_handle(collection, anchors):\n    import bpy\n    top = anchors[\"a\"]\n"
ROOT_CODE = "def build_handle(collection):\n    import bpy\n"


def new_part(code=CHILD_CODE, part_id="handle"):
    return {"part_id": part_id, "parent": "body", "anchor_points": {}, "attach_to": ["a"],
            "material": "ceramic", "bpy_code": code}


def swap_body(**over):
    body = {"part_id": "handle", "bpy_code": CHILD_CODE, "attach_to": {"a": [0, 0, 0]},
            "bbox": {"min": [0, 0, 0], "max": [1, 1, 1]}, "instruction": "thicker"}
    body.update(over)
    return body


class FakeSwap:
    def __init__(self, part):
        self.part, self.args = part, None

    async def swap_part(self, *args):
        self.args = args
        return self.part, 0.02


def client(tmp_path, provider, **kw):
    return TestClient(main.create_app(provider, "tok", workspace=tmp_path, allowed_hosts=HOSTS, **kw))


def events(resp):
    out = []
    for block in resp.text.strip().split("\n\n"):
        name, data = block.split("\n")
        out.append((name[len("event: "):], json.loads(data[len("data: "):])))
    return out


def test_auth_required(tmp_path):
    c = client(tmp_path, Fake(manifest()))
    assert c.get("/api/health").status_code == 401
    assert c.get("/api/health", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.post("/api/generate", json={"images": [B64]}).status_code == 401
    assert c.get("/api/health", headers=AUTH).status_code == 200


def test_happy_path(tmp_path):
    c = client(tmp_path, Fake(manifest()))
    r = c.post("/api/generate", json={"images": [B64], "describe": False}, headers=AUTH)
    ev = events(r)
    assert [e[0] for e in ev] == ["status", "manifest"]
    assert ev[0][1]["state"] == "thinking"
    assert ev[1][1]["manifest"]["asset_id"] == "mug"
    assert len(list((tmp_path / "screenshots").glob("*.png"))) == 1


def test_sandbox_rejection(tmp_path):
    c = client(tmp_path, Fake(manifest("def f():\n    import os\n")))
    ev = events(c.post("/api/generate", json={"images": [B64], "describe": False}, headers=AUTH))
    assert [e[0] for e in ev] == ["status", "error"]


def test_provider_error(tmp_path):
    c = client(tmp_path, Fake(exc=ProviderError("boom")))
    ev = events(c.post("/api/generate", json={"images": [B64], "describe": False}, headers=AUTH))
    assert ev[-1] == ("error", {"job_id": ev[0][1]["job_id"], "message": "boom"})


def test_bad_png(tmp_path):
    c = client(tmp_path, Fake(manifest()))
    assert c.post("/api/generate", json={"images": [base64.b64encode(b"nope").decode()]}, headers=AUTH).status_code == 400


def test_rate_limit(tmp_path):
    c = client(tmp_path, Fake(manifest()), rate_limit=2)
    for _ in range(2):
        assert c.post("/api/generate", json={"images": [B64], "describe": False}, headers=AUTH).status_code == 200
    assert c.post("/api/generate", json={"images": [B64], "describe": False}, headers=AUTH).status_code == 429


class Slow:
    """Blocks on the first call (until cancelled), answers instantly afterwards."""
    calls = 0

    async def generate(self, image_paths, instruction, system_prompt, brief=None):
        import asyncio
        self.calls += 1
        if self.calls == 1:
            await asyncio.sleep(30)
        return manifest(), None


def test_disconnect_clears_busy(tmp_path):
    import asyncio
    from sidecar import database
    app = main.create_app(Slow(), "tok", workspace=tmp_path, allowed_hosts=HOSTS)

    async def run():
        sent = [{"type": "http.request", "body": json.dumps({"images": [B64], "describe": False}).encode(), "more_body": False}]

        async def receive():
            if sent:
                return sent.pop()
            await asyncio.sleep(0.2)  # let the stream start, then drop the client
            return {"type": "http.disconnect"}

        async def send(message):
            pass

        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
                 "path": "/api/generate", "raw_path": b"/api/generate", "query_string": b"", "scheme": "http",
                 "root_path": "", "server": ("127.0.0.1", 8765), "client": ("127.0.0.1", 1),
                 "headers": [(b"host", b"testserver"), (b"authorization", b"Bearer tok"), (b"content-type", b"application/json")]}
        await asyncio.wait_for(app(scope, receive, send), 5)

    asyncio.run(run())
    r = TestClient(app).post("/api/generate", json={"images": [B64], "describe": False}, headers=AUTH)
    assert r.status_code == 200
    conn = database.connect(tmp_path)
    assert sorted(r[0] for r in conn.execute("SELECT status FROM jobs")) == ["cancelled", "done"]
    conn.close()


def test_file_failure_does_not_stick_busy(tmp_path, monkeypatch):
    from pathlib import Path
    c = client(tmp_path, Fake(manifest()))
    real = Path.write_bytes

    def boom(self, data):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_bytes", boom)
    with pytest.raises(OSError):
        c.post("/api/generate", json={"images": [B64], "describe": False}, headers=AUTH)
    monkeypatch.setattr(Path, "write_bytes", real)
    assert c.post("/api/generate", json={"images": [B64], "describe": False}, headers=AUTH).status_code == 200


def test_content_length_rejected_before_body(tmp_path):
    import asyncio
    app = main.create_app(Fake(manifest()), "tok", workspace=tmp_path, allowed_hosts=HOSTS)
    sent = []

    async def receive():
        raise AssertionError("body must not be read")

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
             "path": "/api/generate", "raw_path": b"/api/generate", "query_string": b"", "scheme": "http",
             "root_path": "", "server": ("127.0.0.1", 8765), "client": ("127.0.0.1", 1),
             "headers": [(b"host", b"testserver"), (b"authorization", b"Bearer tok"),
                         (b"content-length", str(main.MAX_GENERATE_BODY_BYTES + 1).encode())]}
    asyncio.run(app(scope, receive, send))
    assert sent[0]["status"] == 413


def post_swap(c, body):
    return c.post("/api/swap-part", json=body, headers=AUTH)


def test_swap_happy_path(tmp_path):
    fake = FakeSwap(new_part())
    c = client(tmp_path, fake)
    ev = events(post_swap(c, swap_body(images=[B64])))
    assert [e[0] for e in ev] == ["status", "part"]
    assert ev[0][1]["state"] == "thinking"
    assert ev[1][1]["part"]["part_id"] == "handle" and ev[1][1]["cost_usd"] == 0.02
    assert fake.args[5] == [PNG] and fake.args[4] == "thicker"
    assert "Sandbox rules" in fake.args[6]
    assert post_swap(c, swap_body(images=[], instruction=None)).status_code == 422
    assert c.post("/api/swap-part", json=swap_body()).status_code == 401


def test_swap_instruction_only_and_image_only(tmp_path):
    fake = FakeSwap(new_part())
    c = client(tmp_path, fake)
    assert [e[0] for e in events(post_swap(c, swap_body()))] == ["status", "part"]
    assert fake.args[5] == []
    r = post_swap(c, swap_body(instruction=None, images=[B64]))
    assert [e[0] for e in events(r)] == ["status", "part"]


def test_swap_renamed_function_rejected(tmp_path):
    code = CHILD_CODE.replace("build_handle", "build_grip")
    ev = events(post_swap(client(tmp_path, FakeSwap(new_part(code))), swap_body()))
    assert [e[0] for e in ev] == ["status", "error"]


def test_swap_changed_arity_rejected(tmp_path):
    ev = events(post_swap(client(tmp_path, FakeSwap(new_part(ROOT_CODE))), swap_body()))
    assert [e[0] for e in ev] == ["status", "error"]
    assert "parameters" in ev[1][1]["message"]


def test_swap_changed_part_id_rejected(tmp_path):
    ev = events(post_swap(client(tmp_path, FakeSwap(new_part(part_id="other"))), swap_body()))
    assert ev[-1][0] == "error"


def test_swap_missing_image_and_text_422(tmp_path):
    c = client(tmp_path, FakeSwap(new_part()))
    assert post_swap(c, swap_body(instruction="  ")).status_code == 422
    assert post_swap(c, {"part_id": "handle"}).status_code == 422


def test_swap_bad_image(tmp_path):
    c = client(tmp_path, FakeSwap(new_part()))
    assert post_swap(c, swap_body(images=[base64.b64encode(b"nope").decode()])).status_code == 400
    assert post_swap(c, swap_body(images=["!!!"])).status_code == 422


def test_swap_oversized_413(tmp_path):
    c = client(tmp_path, FakeSwap(new_part()))
    big = base64.b64encode(main.PNG_MAGIC + b"\x00" * main.MAX_IMAGE_BYTES).decode()
    assert post_swap(c, swap_body(images=[big])).status_code == 413
    huge = c.post("/api/swap-part", content=b"x" * (main.MAX_SWAP_BODY_BYTES + 1), headers=AUTH)
    assert huge.status_code == 413


def test_swap_content_length_rejected_before_body(tmp_path):
    import asyncio
    app = main.create_app(FakeSwap(new_part()), "tok", workspace=tmp_path, allowed_hosts=HOSTS)
    sent = []

    async def receive():
        raise AssertionError("body must not be read")

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
             "path": "/api/swap-part", "raw_path": b"/api/swap-part", "query_string": b"", "scheme": "http",
             "root_path": "", "server": ("127.0.0.1", 8765), "client": ("127.0.0.1", 1),
             "headers": [(b"host", b"testserver"), (b"authorization", b"Bearer tok"),
                         (b"content-length", str(main.MAX_SWAP_BODY_BYTES + 1).encode())]}
    asyncio.run(app(scope, receive, send))
    assert sent[0]["status"] == 413


def test_swap_busy_shares_rate_limit(tmp_path):
    c = client(tmp_path, FakeSwap(new_part()), rate_limit=1)
    assert post_swap(c, swap_body()).status_code == 200
    assert post_swap(c, swap_body()).status_code == 429


def test_generate_image_count_and_validation(tmp_path):
    c = client(tmp_path, Fake(manifest()))

    def post(images):
        return c.post("/api/generate", json={"images": images, "describe": False}, headers=AUTH)

    assert post([]).status_code == 422
    assert post([B64] * 5).status_code == 422
    assert post(["!!!"]).status_code == 422
    big = base64.b64encode(main.PNG_MAGIC + b"\x00" * main.MAX_IMAGE_BYTES).decode()
    assert post([big]).status_code == 413
    assert c.post("/api/generate", json={"nope": 1}, headers=AUTH).status_code == 422
    assert c.post("/api/generate", content=PNG, headers=AUTH).status_code == 422


def test_generate_four_images_saved_and_passed(tmp_path):
    class Rec(Fake):
        async def generate(self, image_paths, instruction, system_prompt, brief=None):
            self.paths = image_paths
            return self.result, 0.01

    rec = Rec(manifest())
    c = client(tmp_path, rec)
    r = c.post("/api/generate", json={"images": [B64] * 4, "describe": False}, headers=AUTH)
    assert [e[0] for e in events(r)] == ["status", "manifest"]
    assert len(rec.paths) == 4
    assert len(list((tmp_path / "screenshots").glob("*.png"))) == 4


def test_swap_too_many_images_422(tmp_path):
    c = client(tmp_path, FakeSwap(new_part()))
    assert post_swap(c, swap_body(images=[B64] * 5)).status_code == 422
    assert post_swap(c, swap_body(images=[B64] * 4)).status_code == 200


def test_generate_text_only_passes_instruction(tmp_path):
    class Rec(Fake):
        async def generate(self, image_paths, instruction, system_prompt, brief=None):
            self.seen = (image_paths, instruction, system_prompt)
            return self.result, 0.01

    rec = Rec(manifest())
    c = client(tmp_path, rec)
    r = c.post("/api/generate", json={"instruction": "  a red mug  "}, headers=AUTH)
    assert [e[0] for e in events(r)] == ["status", "manifest"]
    assert rec.seen[0] == [] and rec.seen[1] == "a red mug"
    assert "a red mug" not in rec.seen[2]


def test_generate_images_plus_instruction(tmp_path):
    class Rec(Fake):
        async def generate(self, image_paths, instruction, system_prompt, brief=None):
            self.seen = (image_paths, instruction)
            return self.result, 0.01

    rec = Rec(manifest())
    c = client(tmp_path, rec)
    r = c.post("/api/generate", json={"images": [B64], "instruction": "taller", "describe": False}, headers=AUTH)
    assert [e[0] for e in events(r)] == ["status", "manifest"]
    assert len(rec.seen[0]) == 1 and rec.seen[1] == "taller"


def test_generate_neither_422(tmp_path):
    c = client(tmp_path, Fake(manifest()))
    assert c.post("/api/generate", json={}, headers=AUTH).status_code == 422
    assert c.post("/api/generate", json={"images": [], "instruction": "   "}, headers=AUTH).status_code == 422


def test_instruction_too_long_422(tmp_path):
    c = client(tmp_path, Fake(manifest()))
    long = "x" * (main.MAX_INSTRUCTION_CHARS + 1)
    assert c.post("/api/generate", json={"instruction": long}, headers=AUTH).status_code == 422
    assert post_swap(c, swap_body(instruction=long)).status_code == 422
