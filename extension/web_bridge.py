"""Bridge between the Sallie sidecar web app and Blender. Stdlib only, no asyncio.

Two daemon threads (long-poll commands in, POST sync out) feed queues; a bpy.app.timers tick on the
main thread applies commands through the operators API, pushes state and exports the GLB.
Threads never touch bpy.
"""
import http.client
import json
import math
import queue
import re
import socket
import threading
import time
import webbrowser
from pathlib import Path

import bpy
from bpy.app.handlers import persistent
from mathutils import Matrix, Quaternion

from . import client, operators, web_export, web_state

TICK_S = 0.1
STATE_QUIET_S = 0.2
GLB_QUIET_S = 0.5
BACKOFF_S = 2.0
POLL_WAIT_S = 10
NAME_RE = re.compile(r"^[A-Za-z0-9_.\- ]{1,64}$")
REF_RE = re.compile(r"^web_[0-9a-f]{32}\.png$")

# Maps Blender (x, y, z) -> glTF (x, z, -y). Camera-local axes are identical in both worlds
# (looks down -Z, up +Y), so a camera rotation converts as R_blender = C^T @ R_gltf.
C = Matrix(((1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, -1.0, 0.0)))
DEFAULT_VIEW = Quaternion((1.0, 0.0, 0.0), math.pi / 2)  # Blender front view (camera at -Y looking +Y)


def gltf_quat_to_blender(xyzw):
    """three.js camera quaternion [x, y, z, w] (glTF Y-up) -> mathutils Quaternion in Blender Z-up."""
    if (not isinstance(xyzw, (list, tuple)) or len(xyzw) != 4
            or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in xyzw)):
        raise ValueError("view must be four finite numbers [x, y, z, w]")
    x, y, z, w = (float(v) for v in xyzw)
    if math.sqrt(x * x + y * y + z * z + w * w) < 1e-6:
        raise ValueError("view quaternion has zero length")
    q = Quaternion((w, x, y, z))
    q.normalize()
    return (C.transposed() @ q.to_matrix()).to_quaternion()


# ---- command handlers: each takes the command dict and returns an error string or None ----

def _check_name(value, what):
    if not isinstance(value, str) or not NAME_RE.match(value):
        raise ValueError(f"bad {what}")
    return value


def _check_index(value):
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 3:
        raise ValueError("bad index")
    return value


def _unit(value, what):
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0.0 <= value <= 1.0:
        raise ValueError(f"bad {what}")
    return float(value)


def _asset(name):
    coll = bpy.data.collections.get(_check_name(name, "asset"))
    if coll is None or "asset_id" not in coll or "part_id" in coll:
        raise ValueError(f"No such asset: {name}")
    return coll


def _part(cmd):
    asset = _asset(cmd.get("asset"))
    part_id = _check_name(cmd.get("part_id"), "part_id")
    for c in asset.children:
        if "part_id" in c and c["part_id"] == part_id:
            return c
    raise ValueError(f"No such part: {part_id}")


def _stage_image(cmd):
    ref = cmd.get("ref")
    if not isinstance(ref, str) or not REF_RE.match(ref):
        raise ValueError("bad ref")
    path = Path(operators._repo_path()) / "workspace" / "refs" / ref
    if not path.is_file():
        raise ValueError("No such uploaded image")
    error = operators.stage_file(path)
    if error is None:
        path.unlink(missing_ok=True)  # Blender keeps its own copy (uuid.png)
    return error


def _remove_image(cmd):
    index = _check_index(cmd.get("index"))
    if index >= len(operators.staged()):
        raise ValueError("No such staged image")
    error = operators.remove_staged(index)
    if error:
        raise ValueError(error)


def _clear_images(cmd):
    operators.clear_tray()


def _set_prompt(cmd):
    text = cmd.get("text")
    if not isinstance(text, str) or len(text) > 2000:
        raise ValueError("bad text")
    bpy.context.window_manager.sallie_prompt = text


def _generate(cmd):
    wm = bpy.context.window_manager
    if not operators.staged() and not wm.sallie_prompt.strip():
        return "Add an image or type a prompt"
    return operators.start_generate(tuple(bpy.context.scene.cursor.location), use_clipboard=False)


def _describe(cmd):
    return operators.start_describe()


def _set_brief(cmd):
    text = cmd.get("text")
    if not isinstance(text, str) or len(text) > operators.MAX_BRIEF_CHARS:
        raise ValueError("bad text")
    if text.strip():
        block = bpy.data.texts.get(operators.BRIEF_TEXT)
        raw = block.get("view") if block is not None else None  # keep the analysed view (JSON string)
        try:
            view = json.loads(raw) if raw else None
        except ValueError:
            view = None
        operators.set_brief(text, view)
    else:
        operators.clear_brief()


def _set_self_check(cmd):
    on = cmd.get("on")
    if not isinstance(on, bool):
        raise ValueError("bad on")
    bpy.context.window_manager.sallie_self_check = on


def _cancel(cmd):
    if not operators.is_working():
        return "Nothing to cancel"
    operators.cancel_job()


def _select_part(cmd):
    coll = _part(cmd)
    objs = [o for o in coll.all_objects if o.name in bpy.context.view_layer.objects]
    if not objs:
        raise ValueError("Part has no selectable objects")
    for o in bpy.context.view_layer.objects:
        o.select_set(False)
    for o in objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = next((o for o in objs if o.type == 'MESH'), objs[0])


def _swap_part(cmd):
    return operators.start_swap(_part(cmd))


def _set_light_point(cmd):
    return operators.set_light_point(_check_index(cmd.get("index")), _unit(cmd.get("u"), "u"), _unit(cmd.get("v"), "v"))


def _generate_lighting(cmd):
    asset = _asset(cmd.get("asset"))
    view = cmd.get("view")
    if view is not None:
        rot = gltf_quat_to_blender(view)
    elif bpy.context.scene.camera is not None:
        rot = bpy.context.scene.camera.matrix_world.to_quaternion()
    else:
        rot = DEFAULT_VIEW.copy()
    return operators.start_lighting(asset, rot)


DISPATCH = {
    "stage_image": _stage_image, "remove_image": _remove_image, "clear_images": _clear_images,
    "set_prompt": _set_prompt, "generate": _generate, "select_part": _select_part,
    "swap_part": _swap_part, "set_light_point": _set_light_point, "generate_lighting": _generate_lighting,
    "describe": _describe, "set_brief": _set_brief, "set_self_check": _set_self_check, "cancel": _cancel,
}


# Undo: scene edits happen when async jobs finish (operators._handle*, timer-driven, same as the
# Blender buttons), not in dispatch. An undo_push there could snapshot a mid-reveal scene and
# cannot be verified headless, so web-applied changes bypass undo like the button path (documented).
def dispatch(cmd):
    """Apply one command dict on the main thread. Returns {"id", "ok", "error"}, or None without a usable id."""
    cid = cmd.get("id") if isinstance(cmd, dict) else None
    if not isinstance(cid, int) or isinstance(cid, bool):
        return None
    handler = DISPATCH.get(cmd.get("type"))
    if handler is None:
        return {"id": cid, "ok": False, "error": "Unknown command type"}
    try:
        error = handler(cmd)
    except Exception as e:
        error = str(e) if isinstance(e, ValueError) else f"{type(e).__name__}: {e}"
    return {"id": cid, "ok": error is None, "error": error}


# ---- bridge ----

class Bridge:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self.inbound = queue.Queue()   # command dicts from the poller
        self.outbound = queue.Queue()  # {"results": [...], "state": dict|None} for the pusher
        self.ui = queue.Queue()        # ("open", url) | ("error", msg) from the launch thread
        self.stop_event = threading.Event()
        self.running = False
        self.connected = False
        self.port = 0
        self.token = ""
        self.repo = ""
        self.glb_version = 0
        self.glb_error = None
        self.state_debounce = web_export.Debouncer(clock)
        self.glb_debounce = web_export.Debouncer(clock)
        self._signature = None
        self._conns = {}
        self._threads = []

    # lifecycle
    def start(self, repo_path):
        """Start both threads. Returns an error string or None."""
        if self.running:
            return None
        try:
            self.port, self.token = client.load_session(repo_path)
        except (OSError, ValueError, KeyError) as e:
            return f"cannot read workspace/session.json (is the sidecar running?): {e}"
        self.repo = str(repo_path)
        self.stop_event = stop = threading.Event()  # fresh per start so a straggler thread stays stopped
        self.running = True
        for q in (self.inbound, self.outbound):  # drop leftovers from a previous run
            while not q.empty():
                try:
                    q.get_nowait()
                except queue.Empty:
                    break
        self.mark_dirty()
        self._threads = [threading.Thread(target=self._poll_loop, args=(stop,), daemon=True),
                         threading.Thread(target=self._push_loop, args=(stop,), daemon=True)]
        for t in self._threads:
            t.start()
        return None

    def stop(self):
        self.running = False
        self.connected = False
        self.stop_event.set()
        for conn in list(self._conns.values()):
            if conn.sock is not None:
                try:
                    conn.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            conn.close()
        for t in self._threads:
            t.join(timeout=1.0)
        self._threads = []

    def mark_dirty(self):
        self.state_debounce.mark_dirty()
        self.glb_debounce.mark_dirty()

    # threads
    def _request(self, name, method, path, body=None, timeout=15):
        conn = self._conns[name] = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            headers = {"Authorization": f"Bearer {self.token}"}
            if body is not None:
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read(4_000_000)
            if resp.status != 200:
                raise OSError(f"sidecar returned HTTP {resp.status}")
            return json.loads(data)
        finally:
            conn.close()

    def _poll_loop(self, stop):
        while not stop.is_set():
            try:
                data = self._request("poll", "GET", f"/api/web/blender/commands?wait={POLL_WAIT_S}")
                self.connected = True
                if stop.is_set():
                    break
                for cmd in data.get("commands", []):
                    self.inbound.put(cmd)
            except Exception:
                self.connected = False
                stop.wait(BACKOFF_S)

    def _push_loop(self, stop):
        pending = None
        while not stop.is_set():
            try:
                item = self.outbound.get(timeout=0.25)
            except queue.Empty:
                item = None
            if item is not None:
                pending = _merge(pending, item)
                while True:  # coalesce whatever else is queued
                    try:
                        pending = _merge(pending, self.outbound.get_nowait())
                    except queue.Empty:
                        break
            if pending is None:
                continue
            try:
                self._request("push", "POST", "/api/web/blender/sync", json.dumps(pending).encode())
                pending = None
            except Exception:
                stop.wait(BACKOFF_S)

    def launch(self):
        """POST /api/web/launch on a daemon thread; the tick opens the returned URL."""
        def run():
            try:
                url = self._request("launch", "POST", "/api/web/launch", b"{}")["url"]
                if not url.startswith(f"http://127.0.0.1:{self.port}/app/"):
                    raise ValueError("unexpected launch URL")
                self.ui.put(("open", url))
            except Exception as e:
                self.ui.put(("error", f"Open Web App failed: {e}"))
        threading.Thread(target=run, daemon=True).start()

    # main thread
    def _current_signature(self):
        wm = bpy.context.window_manager
        active = bpy.context.view_layer.objects.active
        return (wm.sallie_status, operators.is_working(), wm.sallie_prompt,
                operators.get_brief(), wm.sallie_self_check, operators._check.get("round") if operators._check["active"] else None,
                tuple(e["path"] for e in operators.staged()), wm.sallie_light_picked,
                wm.sallie_light_u, wm.sallie_light_v, active.name if active else None)

    def tick(self):
        """Drain commands/UI events, then push results, debounced state and GLB. Main thread only."""
        results = []
        while True:
            try:
                cmd = self.inbound.get_nowait()
            except queue.Empty:
                break
            res = dispatch(cmd)
            if res is not None:
                results.append(res)
            self.state_debounce.mark_dirty()
        while True:
            try:
                kind, value = self.ui.get_nowait()
            except queue.Empty:
                break
            if kind == "open":
                webbrowser.open(value)
            else:
                operators._set_status(value)
        sig = self._current_signature()
        if sig != self._signature:
            self._signature = sig
            self.state_debounce.mark_dirty()
        now = self._clock()
        if (self.glb_debounce.due(now, GLB_QUIET_S) and web_export.is_quiet_for_export()
                and bpy.context.mode == 'OBJECT'):
            ok, error, _ = web_export.export_glb(Path(self.repo) / "workspace" / "web" / "scene.glb")
            self.glb_error = error
            if ok:
                self.glb_version += 1
            self.glb_debounce.clear()
            self.state_debounce.mark_dirty()
            now = self._clock()
        state = None
        if self.state_debounce.due(now, STATE_QUIET_S):
            state = web_state.build_state(self.glb_version, self.glb_error)
            self.state_debounce.clear()
        if results or state is not None:
            self.outbound.put({"results": results, "state": state})


def _merge(a, b):
    if a is None:
        return b
    return {"results": a["results"] + b["results"], "state": b["state"] if b["state"] is not None else a["state"]}


# ---- module-level singleton, timer and handler ----

_bridge = Bridge()


def is_running():
    return _bridge.running


def status_text():
    if not _bridge.running:
        return "Web app: disconnected"
    return "Web app: connected" if _bridge.connected else "Web app: connecting..."


@persistent
def _on_depsgraph(*_):
    if _bridge.running and not web_export.is_exporting():
        _bridge.mark_dirty()


def _timer():
    if not _bridge.running:
        return None
    try:
        _bridge.tick()
    except Exception as e:
        print(f"[Sallie] web bridge tick failed: {type(e).__name__}: {e}")
    return TICK_S


def start(repo_path):
    """Start the bridge, the depsgraph handler and the tick timer. Returns an error string or None."""
    error = _bridge.start(repo_path)
    if error:
        return error
    if _on_depsgraph not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph)
    if not bpy.app.timers.is_registered(_timer):
        bpy.app.timers.register(_timer, first_interval=TICK_S)
    return None


def stop():
    _bridge.stop()
    if _on_depsgraph in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_on_depsgraph)
    if bpy.app.timers.is_registered(_timer):
        bpy.app.timers.unregister(_timer)


def launch():
    _bridge.launch()


@persistent
def _on_load_pre(*_):
    stop()
    _bridge.glb_version = 0
    _bridge.glb_error = None
    _bridge._signature = None


def register():
    bpy.app.handlers.load_pre.append(_on_load_pre)


def unregister():
    if _on_load_pre in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(_on_load_pre)
    stop()
