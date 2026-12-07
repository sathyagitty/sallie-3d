"""Headless check: blender --background --factory-startup --online-mode --python <this file>
Spawns a real sidecar (sidecar/.venv python, tmp workspace, free port); never touches port 8765."""
import http.client
import json
import math
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import bpy
from mathutils import Quaternion, Vector

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import extension  # noqa: E402
from extension import builder, client, operators, part_manager, web_bridge  # noqa: E402

CODE = '''def build_{n}(collection, anchors=None):
    import bpy
    import bmesh
    mesh = bpy.data.meshes.new("{n}_mesh")
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=0.1)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new("{n}_obj", mesh)
    collection.objects.link(obj)
'''


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print("ok:", msg)


extension.register(); extension.unregister(); extension.register(); extension.unregister(); extension.register()
check(True, "register/unregister twice")

repo = Path(tempfile.mkdtemp())
operators._repo_path = lambda: str(repo)
wm = bpy.context.window_manager

# ---- quaternion conversion ----
def near(a, b):
    return all(abs(x - y) < 1e-6 for x, y in zip(a, b))

# three.js identity camera (at +Z_gltf, looking down -Z_gltf, up +Y) == Blender front view:
# camera at -Y looking +Y, up +Z. Expected R_b = C^T = [[1,0,0],[0,0,-1],[0,1,0]] (== Rx(+90 deg)).
q = web_bridge.gltf_quat_to_blender([0, 0, 0, 1])
m = q.to_matrix()
check(near(sum((list(r) for r in m), []), [1, 0, 0, 0, 0, -1, 0, 1, 0]), "identity three.js camera -> expected matrix")
check(near(q @ Vector((0, 0, -1)), (0, 1, 0)) and near(q @ Vector((0, 1, 0)), (0, 0, 1)), "looks +Y, up +Z")
check(near(q, web_bridge.DEFAULT_VIEW), "equals default front view")
# orbit 90 deg about gltf +Y: camera at +X_gltf (= +X Blender) looking toward origin (-X)
s = math.sqrt(0.5)
q = web_bridge.gltf_quat_to_blender([0, s, 0, s])
check(near(q @ Vector((0, 0, -1)), (-1, 0, 0)) and near(q @ Vector((0, 1, 0)), (0, 0, 1)), "orbit to +X looks -X")
# pitch camera 90 deg up around gltf +X (looks +Y_gltf = +Z blender)
q = web_bridge.gltf_quat_to_blender([s, 0, 0, s])
check(near(q @ Vector((0, 0, -1)), (0, 0, 1)), "looking up gltf Y -> Blender Z")
for bad in (None, [1, 2, 3], [0, 0, 0, 0], [0, 0, 0, float("nan")], ["a", 0, 0, 1], [True, 0, 0, 1]):
    try:
        web_bridge.gltf_quat_to_blender(bad)
        check(False, f"rejects {bad!r}")
    except ValueError:
        check(True, f"rejects {bad!r}")

# ---- dispatch against a built cube asset ----
asset = bpy.data.collections.new("cubes")
bpy.context.scene.collection.children.link(asset)
asset["asset_id"] = "cubes"
for n in ("base", "top"):
    p = {"part_id": n, "parent": None if n == "base" else "base", "attach_to": [], "bpy_code": CODE.format(n=n)}
    builder.build_part(p, asset, {})
    part_manager.tag_part(asset, asset.children[-1], p)

d = web_bridge.dispatch
check(d({"type": "nope", "id": 1}) == {"id": 1, "ok": False, "error": "Unknown command type"}, "unknown type")
check(d({"type": "set_prompt"}) is None and d("x") is None and d({"id": True, "type": "set_prompt"}) is None, "no id -> None")
r = d({"id": 2, "type": "set_prompt", "text": "a mug"})
check(r == {"id": 2, "ok": True, "error": None} and wm.sallie_prompt == "a mug", "set_prompt")
check(not d({"id": 3, "type": "set_prompt", "text": "x" * 2001})["ok"], "prompt too long")
check(not d({"id": 4, "type": "select_part", "asset": "cubes", "part_id": "nope"})["ok"], "bad part")
check(not d({"id": 5, "type": "select_part", "asset": "../x", "part_id": "top"})["ok"], "bad asset name")
r = d({"id": 6, "type": "select_part", "asset": "cubes", "part_id": "top"})
check(r["ok"] and bpy.context.view_layer.objects.active.name == "top_obj", "select_part sets active")
d({"id": 7, "type": "select_part", "asset": "cubes", "part_id": "base"})
check(bpy.context.view_layer.objects.active.name == "base_obj"
      and not bpy.data.objects["top_obj"].select_get(), "select_part switches selection")
check(not d({"id": 8, "type": "remove_image", "index": 0})["ok"], "remove missing image")
check(not d({"id": 9, "type": "remove_image", "index": 9})["ok"], "bad index")
check(not d({"id": 10, "type": "stage_image", "ref": "web_" + "0" * 32 + ".png"})["ok"], "missing upload")
check(not d({"id": 11, "type": "stage_image", "ref": "../../etc/passwd"})["ok"], "bad ref")
refs = repo / "workspace" / "refs"
refs.mkdir(parents=True)
img = bpy.data.images.new("t", 4, 4)
img.filepath_raw = str(refs / ("web_" + "a" * 32 + ".png"))
img.file_format = 'PNG'
img.save()
check(d({"id": 12, "type": "stage_image", "ref": "web_" + "a" * 32 + ".png"})["ok"] and len(operators.staged()) == 1, "stage_image")
check(not d({"id": 13, "type": "set_light_point", "index": 0, "u": 2, "v": 0.5})["ok"], "light point out of range")
check(not d({"id": 14, "type": "set_light_point", "index": 0, "u": True, "v": 0.5})["ok"], "light point bool")
check(d({"id": 15, "type": "set_light_point", "index": 0, "u": 0.25, "v": 0.75})["ok"] and wm.sallie_light_picked, "set_light_point")
check(not d({"id": 16, "type": "generate_lighting", "asset": "cubes", "view": [0, 0, 0, 0]})["ok"], "bad view quaternion")
check(not d({"id": 17, "type": "generate_lighting", "asset": "nope", "view": None})["ok"], "lighting bad asset")
cap = {}
real_start = client.start_job
def _live_timer():
    return 1000.0
bpy.app.timers.register(_live_timer, first_interval=1000.0)
class FakeJob:
    def cancel(self): pass
    tick = staticmethod(_live_timer)
def fake_start(repo_path, body, handler, **kw):
    cap["body"], cap["handler"] = json.loads(body), handler
    return FakeJob()
client.start_job = fake_start
check(d({"id": 18, "type": "generate_lighting", "asset": "cubes", "view": [0, 0, 0, 1]})["ok"]
      and cap["body"]["point"] == {"u": 0.25, "v": 0.75}, "generate_lighting starts job")
check(d({"id": 19, "type": "generate_lighting", "asset": "cubes", "view": None})["error"] == "A Sallie job is already running", "busy -> ok false")
operators._active["job"] = None
wm.sallie_prompt = "make it red"
check(d({"id": 20, "type": "swap_part", "asset": "cubes", "part_id": "base"})["ok"]
      and cap["body"]["part_id"] == "base" and cap["body"]["instruction"] == "make it red", "swap_part starts job")
operators._active["job"] = None
operators._hide_bed()  # the swap job's print bed would block GLB export
operators.clear_tray()
wm.sallie_prompt = ""
check(d({"id": 21, "type": "generate"})["error"] == "Add an image or type a prompt", "generate needs input")
client.start_job = real_start
bpy.app.timers.unregister(_live_timer)

# ---- Bridge against a real sidecar ----
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
ws = repo / "workspace"
LAUNCH = f"""
import sys
sys.path.insert(0, {str(ROOT)!r})
import uvicorn
from sidecar import config, main
token = config.write_session({str(ws)!r}, {port})
uvicorn.run(main.create_app(object(), token, workspace={str(ws)!r}, port={port}), host="127.0.0.1", port={port}, log_level="warning")
"""
proc = subprocess.Popen([str(ROOT / "sidecar/.venv/bin/python"), "-c", LAUNCH], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
try:
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    sport, token = client.load_session(repo)
    check(sport == port, "session written for tmp sidecar")

    def http_json(method, path, tok, body=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request(method, path, body=json.dumps(body) if body is not None else None,
                  headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
        resp = c.getresponse()
        data = resp.read()
        check(resp.status == 200, f"{method} {path} -> 200 (got {resp.status} {data[:100]!r})")
        return json.loads(data)

    code = http_json("POST", "/api/web/launch", token)["url"].split("#code=")[1]
    web_token = http_json("POST", "/api/web/login", "", {"code": code})["token"]

    events = []
    def read_sse():
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        c.request("GET", "/api/web/events", headers={"Authorization": f"Bearer {web_token}"})
        for ev in client.parse_sse(c.getresponse()):
            events.append(ev)
    threading.Thread(target=read_sse, daemon=True).start()

    wm.sallie_prompt = ""
    bridge = web_bridge._bridge
    check(web_bridge.start(repo) is None and web_bridge.is_running(), "bridge starts")
    check(web_bridge.start(repo) is None, "start is idempotent")
    cid = http_json("POST", "/api/web/commands", web_token, {"type": "set_prompt", "text": "hello"})["id"]
    http_json("POST", "/api/web/commands", web_token, {"type": "select_part", "asset": "cubes", "part_id": "nope"})
    deadline = time.time() + 15
    while time.time() < deadline:
        web_bridge._timer()  # what bpy.app.timers would call
        if (any(e == "result" and d_["id"] == cid for e, d_ in events)
                and any(e == "state" and d_["prompt"] == "hello" and d_["glb"]["version"] >= 1 for e, d_ in events)):
            break
        time.sleep(0.1)
    results = {d_["id"]: d_ for e, d_ in events if e == "result"}
    check(results[cid]["ok"] is True and wm.sallie_prompt == "hello", "command applied; result reached browser side")
    check(any(not r["ok"] for r in results.values()), "failed command result reached browser side")
    state = [d_ for e, d_ in events if e == "state"][-1]
    check(state["prompt"] == "hello" and state["glb"]["error"] is None and state["assets"][0]["asset"] == "cubes",
          "state sync reached browser side")
    check((ws / "web" / "scene.glb").is_file() and bridge.glb_version >= 1, "GLB exported, version bumped")
    check(bridge.connected and "connected" in web_bridge.status_text(), "connection state")
    web_bridge.launch()
    for _ in range(50):
        if not bridge.ui.empty():
            break
        time.sleep(0.1)
    kind, url = bridge.ui.get_nowait()
    check(kind == "open" and url.startswith(f"http://127.0.0.1:{port}/app/#code="), "launch URL obtained")

    web_bridge.stop()
    check(not web_bridge.is_running() and not any(t.is_alive() for t in bridge._threads), "stop() ends threads")
    web_bridge.stop()
    proc.kill(); proc.wait(5)  # open SSE stream blocks graceful shutdown
    # sidecar gone: a restarted bridge backs off without raising
    check(web_bridge.start(repo) is None, "restart ok")
    time.sleep(0.5)
    check(not bridge.connected, "connection failure -> not connected")
    web_bridge.stop()
finally:
    web_bridge.stop()
    if proc.poll() is None:
        proc.kill()

extension.unregister(); extension.register(); extension.unregister()
print("ALL PASS")
