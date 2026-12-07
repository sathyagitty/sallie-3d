import re
from pathlib import Path

from sidecar import main
from sidecar.brief import parse_brief
from sidecar.critique import parse_patch
from sidecar.manifest import parse_manifest

PROMPTS = Path(main.PROMPT_PATH).parent


def _fences(path, lang):
    return [b for l, b in re.findall(r"```(\w*)\n(.*?)```", Path(path).read_text(), re.S) if l == lang]


def test_describe_example_parses():
    blocks = _fences(PROMPTS / "describe.md", "json")
    assert len(blocks) == 1
    assert parse_brief(blocks[0]).parts[0].parent is None


def test_critique_example_parses():
    blocks = _fences(PROMPTS / "critique.md", "json")
    assert len(blocks) == 1
    current = [{"part_id": "handle", "parent": "body", "attach_to": ["handle_top"], "anchor_names": [],
                "bpy_code": "def build_handle(collection, anchors):\n    pass"}]
    assert parse_patch(blocks[0], current).parts[0].part_id == "handle"
    assert parse_patch('{"match": true, "issues": [], "parts": []}', current).match is True


def test_full_asset_example_and_sections():
    text = main.PROMPT_PATH.read_text()
    assert text.index("# Build brief") < text.index("# Function contract") < text.index("# Complete example")
    assert "2 to 24 parts" in text and "2 to 8" not in text
    assert len(parse_manifest(_fences(main.PROMPT_PATH, "json")[0]).parts) >= 2


def test_swap_prompt_slice_intact():
    prompt = main.load_swap_prompt()
    assert "{{RULES}}" not in prompt and "# Sandbox rules" in prompt and "# Build brief" not in prompt


def test_critique_rules_splice():
    full = main.PROMPT_PATH.read_text()
    rules = full[full.index("# Function contract"):full.index("# Complete example")].strip()
    text = (PROMPTS / "critique.md").read_text()
    assert text.count("{{RULES}}") == 1
    assert rules in text.replace("{{RULES}}", rules)
