import json
import os
import secrets
from pathlib import Path

HOST = "127.0.0.1"
PORT = 8765
WORKSPACE = Path(__file__).resolve().parent.parent / "workspace"
CLAUDE_BIN = os.environ.get("SALLIE_CLAUDE_BIN", "claude")
CLAUDE_MODEL = os.environ.get("SALLIE_CLAUDE_MODEL", "")


def write_session(workspace=None, port=PORT):
    """Create a fresh per-launch token and write workspace/session.json (0600). Returns token."""
    ws = Path(workspace) if workspace is not None else WORKSPACE
    ws.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    path = ws / "session.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"port": port, "token": token}, f)
    return token
