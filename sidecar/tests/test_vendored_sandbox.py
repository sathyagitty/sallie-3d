from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_extension_sandbox_is_identical_copy():
    assert (ROOT / "extension/sandbox.py").read_bytes() == (ROOT / "sidecar/sandbox.py").read_bytes()
