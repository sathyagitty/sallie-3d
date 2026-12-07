"""Blender-side client for the Sallie sidecar. Stdlib only, no asyncio.

Pure-Python part (no bpy): load_session, parse_sse, Job.
Blender part (bpy imported lazily): start_job, which drains a Job's queue on the main thread.
"""
import http.client
import json
import queue
import socket
import threading
from pathlib import Path

TERMINAL = ("manifest", "part", "lighting", "error")
READ_TIMEOUT = 360  # seconds without any bytes from the sidecar


def load_session(repo_path):
    """Return (port, token) from <repo>/workspace/session.json. Raises OSError/ValueError/KeyError."""
    data = json.loads((Path(repo_path) / "workspace" / "session.json").read_text())
    return int(data["port"]), str(data["token"])


def parse_sse(lines):
    """Yield (event, data) from an iterable of bytes/str lines; data is JSON-decoded."""
    event, data = None, []
    for raw in lines:
        line = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        line = line.rstrip("\r\n")
        if line == "":
            if event is not None and data:
                yield event, json.loads("\n".join(data))
            event, data = None, []
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip(" "))


class Job:
    """POSTs a body to path on a daemon thread; (event, data) tuples land in self.events."""

    def __init__(self, port, token, body, path="/api/generate", *, content_type, terminal=TERMINAL):
        self.port, self.token, self.body = port, token, body
        self.path, self.content_type = path, content_type
        self.terminal = tuple(terminal)  # events after which the stream is finished
        self.events = queue.Queue()
        self.cancelled = threading.Event()
        self._conn = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def cancel(self):
        self.cancelled.set()
        conn = self._conn
        if conn is not None and conn.sock is not None:
            try:
                conn.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            conn.close()

    def _run(self):
        try:
            if self.cancelled.is_set():
                return
            self._conn = conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=READ_TIMEOUT)
            if self.cancelled.is_set():
                return
            conn.request("POST", self.path, body=self.body, headers={
                "Content-Type": self.content_type,
                "Authorization": f"Bearer {self.token}",
                "Accept": "text/event-stream"})
            resp = conn.getresponse()
            if self.cancelled.is_set():
                return
            if resp.status != 200:
                detail = resp.read(2000).decode("utf-8", "replace")
                self.events.put(("error", {"message": f"sidecar returned HTTP {resp.status}: {detail}"}))
                return
            for event, data in parse_sse(resp):
                self.events.put((event, data))
                if event in self.terminal:
                    return
            self.events.put(("error", {"message": "sidecar closed the stream without a result"}))
        except Exception as e:
            if not self.cancelled.is_set():
                self.events.put(("error", {"message": f"cannot reach sidecar: {e}"}))
        finally:
            if self._conn is not None:
                self._conn.close()


def start_job(repo_path, body, handler, interval=0.1, path="/api/generate", *, content_type, terminal=TERMINAL):
    """Blender only. Start a Job and drain it on the main thread via bpy.app.timers.

    Pass path="/api/swap-part", content_type="application/json" with a JSON body to swap a part.
    handler(event, data) is called for status/manifest/part/error. The timer stops after a terminal event
    or after job.cancel(). Session problems are reported as handler("error", ...) on the next tick.
    terminal: events that end the job (default TERMINAL; describe adds "brief", refine adds "patch").
    Returns the Job (call .cancel() to abort).
    """
    import bpy

    try:
        port, token = load_session(repo_path)
    except (OSError, ValueError, KeyError) as e:
        job = Job(0, "", b"", content_type="application/json")
        job.events.put(("error", {"message": f"cannot read workspace/session.json (is the sidecar running?): {e}"}))
    else:
        job = Job(port, token, body, path, content_type=content_type, terminal=terminal).start()

    def tick():
        if job.cancelled.is_set():
            return None
        while True:
            try:
                event, data = job.events.get_nowait()
            except queue.Empty:
                return interval
            try:
                handler(event, data)
            except Exception as e:
                try:
                    handler("error", {"message": f"bad event {event!r}: {type(e).__name__}: {e}"})
                except Exception:
                    pass
                return None
            if event in job.terminal or job.cancelled.is_set():
                return None

    job.tick = tick  # lets callers check bpy.app.timers.is_registered(job.tick)
    bpy.app.timers.register(tick, first_interval=interval)
    return job
