import asyncio
import base64
import json
import os
import stat

import pytest

from sidecar.providers.base import ProviderError
from sidecar.providers.claude_provider import ClaudeCliProvider, extract_json

GOOD = {"asset_id": "mug", "parts": [{
    "part_id": "body", "parent": None, "anchor_points": {}, "attach_to": [],
    "material": "ceramic",
    "bpy_code": "def build_body():\n    import bpy\n    bpy.ops.mesh.primitive_cylinder_add()\n",
}]}

SCRIPT = """#!{py}
import json, os, sys, time
mode = os.environ["FAKE_MODE"]
open(os.environ["FAKE_ARGV"], "w").write(json.dumps(sys.argv[1:]))
raw = sys.stdin.read()
lines = raw.splitlines()
assert len(lines) == 1, "stdin must be one line"
msg = json.loads(lines[0])
content = msg["message"]["content"]
assert content[-1]["type"] == "text"
assert all(b["source"]["type"] == "base64" for b in content if b["type"] == "image")
open(os.environ["FAKE_STDIN"], "w").write(lines[0])
if mode == "exit":
    sys.stderr.write("boom"); sys.exit(3)
if mode == "sleep":
    time.sleep(30)
text = {{"good": "```json\\n" + os.environ["FAKE_JSON"] + "\\n```", "bad": "not json at all"}}[mode]
print(json.dumps({{"type": "system", "subtype": "init"}}))
print(json.dumps({{"type": "result", "is_error": False, "result": text, "total_cost_usd": 0.0123}}))
"""


@pytest.fixture
def fake(tmp_path, monkeypatch):
    import sys
    exe = tmp_path / "claude"
    exe.write_text(SCRIPT.format(py=sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    img = tmp_path / "a.png"
    img.write_bytes(b"\x89PNG fake")
    argv_file = tmp_path / "argv.json"
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("FAKE_ARGV", str(argv_file))
    monkeypatch.setenv("FAKE_JSON", json.dumps(GOOD))
    monkeypatch.setenv("FAKE_STDIN", str(tmp_path / "stdin.json"))
    return img, argv_file


def run(provider, img, instruction=None):
    return asyncio.run(provider.generate([str(i) for i in (img if isinstance(img, list) else [img])], instruction, "SYS"))


def test_success(fake, monkeypatch):
    img, argv_file = fake
    monkeypatch.setenv("FAKE_MODE", "good")
    manifest, cost = run(ClaudeCliProvider(binary="claude", model="haiku"), img)
    assert manifest["asset_id"] == "mug"
    assert cost == 0.0123
    argv = json.loads(argv_file.read_text())
    assert all(isinstance(a, str) for a in argv)
    assert "--dangerously-skip-permissions" not in argv
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--model") + 1] == "haiku"
    assert argv[argv.index("--system-prompt") + 1] == "SYS"


def test_model_omitted_when_empty(fake, monkeypatch):
    img, argv_file = fake
    monkeypatch.setenv("FAKE_MODE", "good")
    run(ClaudeCliProvider(binary="claude", model=""), img)
    assert "--model" not in json.loads(argv_file.read_text())


def test_nonzero_exit(fake, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "exit")
    with pytest.raises(ProviderError, match="code 3.*boom"):
        run(ClaudeCliProvider(binary="claude"), fake[0])


def test_invalid_json(fake, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "bad")
    with pytest.raises(ProviderError, match="invalid manifest"):
        run(ClaudeCliProvider(binary="claude"), fake[0])


def test_timeout(fake, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "sleep")
    with pytest.raises(ProviderError, match="timed out"):
        run(ClaudeCliProvider(binary="claude", timeout=0.5), fake[0])


def test_missing_binary(fake):
    with pytest.raises(ProviderError, match="cannot start"):
        run(ClaudeCliProvider(binary="no-such-claude-bin"), fake[0])


def test_extract_json_fence():
    assert extract_json('hi ```json\n{"a": 1}\n``` bye') == '{"a": 1}'


def _prompt_fences():
    import re
    from pathlib import Path
    text = (Path(__file__).resolve().parents[1] / "prompts" / "full_asset.md").read_text()
    return re.findall(r"```(\w*)\n(.*?)```", text, re.S)


def test_prompt_examples_pass_sandbox():
    from sidecar.manifest import parse_manifest
    from sidecar.sandbox import validate
    fences = _prompt_fences()
    manifests = [body for lang, body in fences if lang == "json"]
    assert len(manifests) == 1
    manifest = parse_manifest(manifests[0])
    assert [p.part_id for p in manifest.parts] == ["body", "handle"]
    for lang, body in fences:
        if lang == "python":
            assert validate(body, body.split("def ", 1)[1].split("(", 1)[0]).ok


CHILD_CODE = "def build_handle(collection, anchors):\n    import bpy\n    top = anchors[\"a\"]\n"
CHILD = {"part_id": "handle", "parent": "body", "anchor_points": {}, "attach_to": ["a"],
         "material": "ceramic", "bpy_code": CHILD_CODE}


def swap(provider, image=None, instruction="thicker", code=CHILD_CODE):
    return asyncio.run(provider.swap_part(
        "handle", code, {"a": [0, 0, 0]}, {"min": [0, 0, 0], "max": [1, 1, 1]}, instruction, image or [], "SYS"))


def test_swap_part_success_with_and_without_image(fake, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_MODE", "good")
    monkeypatch.setenv("FAKE_JSON", json.dumps(CHILD))
    part, cost = swap(ClaudeCliProvider(binary="claude"), image=[b"\x89PNG", b"\x89PNG2"])
    assert part["part_id"] == "handle" and cost == 0.0123
    content = json.loads((tmp_path / "stdin.json").read_text())["message"]["content"]
    assert [b["type"] for b in content] == ["image", "image", "text"]
    assert "thicker" in content[-1]["text"]
    argv = json.loads(fake[1].read_text())
    assert argv[argv.index("--tools") + 1] == ""
    swap(ClaudeCliProvider(binary="claude"))
    content = json.loads((tmp_path / "stdin.json").read_text())["message"]["content"]
    assert [b["type"] for b in content] == ["text"]


@pytest.mark.parametrize("bad", [
    {**CHILD, "part_id": "other"},
    {**CHILD, "bpy_code": CHILD_CODE.replace("def build_handle", "def build_grip")},
    {**CHILD, "bpy_code": "def build_handle(collection):\n    import bpy\n"},
    {**CHILD, "attach_to": ["zzz"]},
    {**CHILD, "parent": None},
])
def test_swap_part_rejects_bad_part(fake, monkeypatch, bad):
    monkeypatch.setenv("FAKE_MODE", "good")
    monkeypatch.setenv("FAKE_JSON", json.dumps(bad))
    with pytest.raises(ProviderError, match="invalid part"):
        swap(ClaudeCliProvider(binary="claude"))


def test_swap_prompt_examples_pass_sandbox():
    from sidecar import main
    from sidecar.manifest import func_arity, parse_part
    from sidecar.sandbox import validate
    prompt = main.load_swap_prompt()
    assert "{{RULES}}" not in prompt and "# Sandbox rules" in prompt
    import re
    fences = re.findall(r"```(\w*)\n(.*?)```", main.SWAP_PROMPT_PATH.read_text(), re.S)
    parts = [body for lang, body in fences if lang == "json"]
    assert len(parts) == 1
    part = parse_part(parts[0], "handle", {"handle_top", "handle_bottom"}, 2)
    assert func_arity(part.bpy_code, "build_handle") == 2
    for lang, body in fences:
        if lang == "python":
            assert validate(body, body.split("def ", 1)[1].split("(", 1)[0]).ok


def test_generate_sends_one_block_per_image(fake, monkeypatch, tmp_path):
    img, _ = fake
    img2 = tmp_path / "b.png"
    img2.write_bytes(b"\x89PNG other")
    monkeypatch.setenv("FAKE_MODE", "good")
    run(ClaudeCliProvider(binary="claude"), [img, img2])
    content = json.loads((tmp_path / "stdin.json").read_text())["message"]["content"]
    assert [b["type"] for b in content] == ["image", "image", "text"]


def test_generate_instruction_block(fake, monkeypatch, tmp_path):
    img, _ = fake
    monkeypatch.setenv("FAKE_MODE", "good")
    run(ClaudeCliProvider(binary="claude"), img, "make it blue")
    msg = json.loads((tmp_path / "stdin.json").read_text())["message"]["content"]
    assert [b["type"] for b in msg] == ["image", "text"]
    assert msg[1]["text"].endswith("User instructions: make it blue")
    run(ClaudeCliProvider(binary="claude"), img)
    msg = json.loads((tmp_path / "stdin.json").read_text())["message"]["content"]
    assert "User instructions" not in msg[-1]["text"]


def test_generate_text_only_has_no_image_block(fake, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_MODE", "good")
    run(ClaudeCliProvider(binary="claude"), [], "a chair")
    msg = json.loads((tmp_path / "stdin.json").read_text())["message"]["content"]
    assert [b["type"] for b in msg] == ["text"]


BRIEF = {"subject": "mug", "view": {"azimuth_deg": 0, "elevation_deg": 10, "projection": "perspective", "fov_deg": 35},
         "height_m": 0.1, "width_frac": 1.0, "depth_frac": 0.8,
         "parts": [{"name": "body", "parent": None, "shape": "cylinder", "size": [0.8, 0.8, 1.0],
                    "center": [0, 0, 0.5], "pose": "", "color": "#FFFFFF", "finish": "glossy"}],
         "notes": []}


def _content(tmp_path):
    return json.loads((tmp_path / "stdin.json").read_text())["message"]["content"]


def test_describe_sends_images_and_parses_brief(fake, monkeypatch, tmp_path):
    img, _ = fake
    img2 = tmp_path / "b.png"
    img2.write_bytes(b"\x89PNG other")
    monkeypatch.setenv("FAKE_MODE", "good")
    monkeypatch.setenv("FAKE_JSON", json.dumps(BRIEF))
    brief, cost = asyncio.run(ClaudeCliProvider(binary="claude").describe(
        [str(img), str(img2)], "make it tall", "SYS"))
    assert brief["subject"] == "mug" and cost == 0.0123
    content = _content(tmp_path)
    assert [b["type"] for b in content] == ["image", "image", "text"]
    assert content[-1]["text"].endswith("User instructions: make it tall")
    argv = json.loads(fake[1].read_text())
    assert argv[argv.index("--tools") + 1] == "" and "--no-session-persistence" in argv


def test_describe_rejects_invalid_brief(fake, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "good")
    monkeypatch.setenv("FAKE_JSON", json.dumps({**BRIEF, "height_m": 999}))
    with pytest.raises(ProviderError, match="invalid brief"):
        asyncio.run(ClaudeCliProvider(binary="claude").describe([str(fake[0])], None, "SYS"))


def test_generate_with_brief_puts_it_in_last_text_block(fake, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_MODE", "good")
    asyncio.run(ClaudeCliProvider(binary="claude").generate([str(fake[0])], "blue", "SYS", brief="Subject: mug"))
    content = _content(tmp_path)
    assert [b["type"] for b in content] == ["image", "text"]
    text = content[-1]["text"]
    assert text.index("User instructions: blue") < text.index("Build brief (") 
    assert text.endswith("Subject: mug")


CRIT_ROOT = "def build_body(collection):\n    import bpy\n"
CRIT_PARTS = [{"part_id": "body", "parent": None, "attach_to": [], "anchor_names": [], "bpy_code": CRIT_ROOT}]


def critique(provider, ref, round_no=1):
    return asyncio.run(provider.critique([str(ref)], b"\x89PNGrender", "Subject: mug", CRIT_PARTS, round_no, "SYS"))


def test_critique_orders_refs_then_render(fake, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_MODE", "good")
    monkeypatch.setenv("FAKE_JSON", json.dumps({"match": True, "issues": []}))
    patch, cost = critique(ClaudeCliProvider(binary="claude"), fake[0], 2)
    assert patch["match"] is True and patch["parts"] == [] and cost == 0.0123
    content = _content(tmp_path)
    assert [b["type"] for b in content] == ["image", "text", "image", "text"]
    assert "Subject: mug" in content[1]["text"]
    assert content[2]["source"]["data"] == base64.b64encode(b"\x89PNGrender").decode()
    assert "round 2 of 2" in content[3]["text"] and '"part_id":"body"' in content[3]["text"]


def test_critique_rejects_invalid_patch(fake, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "good")
    monkeypatch.setenv("FAKE_JSON", json.dumps({"match": False, "issues": ["x"], "parts": [
        {"part_id": "ghost", "parent": None, "anchor_points": {}, "attach_to": [],
         "material": "m", "bpy_code": CRIT_ROOT}]}))
    with pytest.raises(ProviderError, match="invalid patch"):
        critique(ClaudeCliProvider(binary="claude"), fake[0])


def test_base_defaults_raise():
    from sidecar.providers.base import BaseProvider

    class P(BaseProvider):
        async def generate(self, *a, **k): pass
        async def swap_part(self, *a): pass

    with pytest.raises(ProviderError):
        asyncio.run(P().describe([], None, "S"))
    with pytest.raises(ProviderError):
        asyncio.run(P().critique([], b"", "", [], 1, "S"))
