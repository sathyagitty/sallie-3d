import asyncio
import json
import os
import stat
import sys

import pytest

from sidecar.providers.base import BaseProvider, ProviderError
from sidecar.providers.claude_provider import ClaudeCliProvider
from sidecar.tests.test_main import AUTH, B64, client, events
from sidecar import main

SPEC = {"key": {"type": "AREA", "color": [1, 0.9, 0.8], "intensity": 1.0, "softness": 0.5},
        "fill": {"color": [0.5, 0.6, 0.8], "ratio": 0.3}, "world": {"color": [0.2, 0.2, 0.2], "strength": 0.5}}


class FakeLight:
    def __init__(self, result=None, exc=None):
        self.result, self.exc, self.args = result, exc, None

    async def lighting(self, *args):
        self.args = args
        if self.exc:
            raise self.exc
        return self.result, 0.03


def body(**over):
    b = {"image": B64, "point": {"u": 0.25, "v": 0.75}}
    b.update(over)
    return b


def post(c, b, headers=AUTH):
    return c.post("/api/lighting", json=b, headers=headers)


def test_auth_required(tmp_path):
    c = client(tmp_path, FakeLight(SPEC))
    assert post(c, body(), headers={}).status_code == 401


@pytest.mark.parametrize("b", [
    {"point": {"u": 0.5, "v": 0.5}},
    body(point={"u": 1.5, "v": 0.5}),
    body(point={"u": 0.5, "v": -0.1}),
    body(instruction="x" * (main.MAX_INSTRUCTION_CHARS + 1)),
])
def test_422(tmp_path, b):
    assert post(client(tmp_path, FakeLight(SPEC)), b).status_code == 422


def test_non_png_400(tmp_path):
    import base64
    c = client(tmp_path, FakeLight(SPEC))
    assert post(c, body(image=base64.b64encode(b"nope").decode())).status_code == 400


def test_busy_429(tmp_path):
    c = client(tmp_path, FakeLight(SPEC), rate_limit=1)
    assert post(c, body()).status_code == 200
    assert post(c, body()).status_code == 429


def test_happy_path(tmp_path):
    p = FakeLight(SPEC)
    ev = events(post(client(tmp_path, p), body(instruction=" warm ")))
    assert [e[0] for e in ev] == ["status", "lighting"]
    assert ev[0][1]["state"] == "thinking"
    assert ev[1][1]["cost_usd"] == 0.03
    assert ev[1][1]["lighting"]["key"]["type"] == "AREA" and ev[1][1]["lighting"]["rim"] is None
    assert p.args[0] == B64 and p.args[1] == {"u": 0.25, "v": 0.75} and p.args[2] == "warm"
    assert "lighting" in p.args[3].lower()


def test_invalid_spec_error_event(tmp_path):
    ev = events(post(client(tmp_path, FakeLight({**SPEC, "extra": 1})), body()))
    assert ev[-1][0] == "error"


def test_provider_error_event(tmp_path):
    ev = events(post(client(tmp_path, FakeLight(exc=ProviderError("boom"))), body()))
    assert ev[-1][0] == "error" and ev[-1][1]["message"] == "boom"


def test_base_provider_default_raises():
    class P(BaseProvider):
        async def generate(self, *a): pass
        async def swap_part(self, *a): pass
    with pytest.raises(ProviderError, match="lighting not supported"):
        asyncio.run(P().lighting(B64, {"u": 0, "v": 0}, None, "SYS"))


SCRIPT = """#!{py}
import json, os, sys
msg = json.loads(sys.stdin.read())
open(os.environ["FAKE_STDIN"], "w").write(json.dumps(msg))
print(json.dumps({{"type": "result", "is_error": False, "result": "```json\\n" + os.environ["FAKE_JSON"] + "\\n```", "total_cost_usd": 0.5}}))
"""


def test_provider_lighting_blocks(tmp_path, monkeypatch):
    exe = tmp_path / "claude"
    exe.write_text(SCRIPT.format(py=sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("FAKE_STDIN", str(tmp_path / "stdin.json"))
    monkeypatch.setenv("FAKE_JSON", json.dumps(SPEC))
    spec, cost = asyncio.run(ClaudeCliProvider(binary="claude").lighting(B64, {"u": 0.25, "v": 0.75}, "moody", "SYS"))
    assert spec == SPEC and cost == 0.5
    content = json.loads((tmp_path / "stdin.json").read_text())["message"]["content"]
    assert [b["type"] for b in content] == ["image", "text"]
    assert content[0]["source"]["data"] == B64
    assert "u=0.25" in content[1]["text"] and "v=0.75" in content[1]["text"] and "moody" in content[1]["text"]
