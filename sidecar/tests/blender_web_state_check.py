"""Headless check: blender --background --factory-startup --online-mode --python <this file>
Run from anywhere; repo root is derived from this file."""
import json
import struct
import sys
import tempfile
from pathlib import Path

import bpy

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from extension import builder, client, lighting, operators, part_manager, print_animator, web_bridge, web_export, web_state  # noqa: E402

CODE = '''def build_{n}(collection, anchors=None):
    import bpy
    import bmesh
    from mathutils import Vector
    mesh = bpy.data.meshes.new("{n}_mesh")
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=0.1)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new("{n}_obj", mesh)
    collection.objects.link(obj)
    a = bpy.data.objects.new("{n}_anchor", None)
    collection.objects.link(a)
    a.location = Vector((0.0, 0.0, 0.05))
'''


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print("ok:", msg)


operators.register()
asset = bpy.data.collections.new("cubes")
bpy.context.scene.collection.children.link(asset)
asset["asset_id"] = "cubes"
parts = [
    {"part_id": "base", "parent": None, "attach_to": [], "anchor_points": {"base_anchor": [0.0, 0.0, 0.05]}, "bpy_code": CODE.format(n="base")},
    {"part_id": "top", "parent": "base", "anchor_points": {}, "attach_to": ["base_anchor"], "bpy_code": CODE.format(n="top")},
]
anchors = {}
for p in parts:
    anchors[p["part_id"]] = builder.build_part(p, asset, {} if p["parent"] is None else {"base_anchor": anchors["base"]["base_anchor"]})
    part_manager.tag_part(asset, asset.children[-1], p)

# a lighting rig with an AREA light
rig = bpy.data.collections.new("cubes_lighting")
bpy.context.scene.collection.children.link(rig)
ld = bpy.data.lights.new("Fill", "AREA")
ld.energy, ld.size = 123.0, 0.7
lo = bpy.data.objects.new("Fill", ld)
rig.objects.link(lo)
lo.location = (1.0, 2.0, 3.0)
bpy.context.view_layer.update()
lighting._set_world({"color": [0.2, 0.3, 0.4], "strength": 0.5})

bpy.context.view_layer.objects.active = asset.children[0].all_objects[0]
st = web_state.build_state(3, None)
json.loads(json.dumps(st))
check(st["glb"] == {"version": 3, "error": None}, "glb field")
check([p["part_id"] for p in st["assets"][0]["parts"]] == ["base", "top"], "both parts listed")
check(st["assets"][0]["parts"][1]["parent"] == "base", "parent link")
check("base_obj" in st["assets"][0]["parts"][0]["objects"], "object names")
check(st["selection"] == {"asset": "cubes", "part_id": "base"}, "selection")
fill = next(l for l in st["lights"] if l["name"] == "Fill")  # all visible lights are listed (factory scene has one too)
check(fill["type"] == "AREA" and fill["size"] > 0.69 and fill["position"] == [1.0, 3.0, -2.0]
      and fill["collection"] == "cubes_lighting", "area light data in glTF coords")
check(st["world"]["strength"] == 0.5, "world")
check(st["tray"] == [] and st["light_point"] is None and st["busy"] is False, "tray/busy defaults")

print_animator._beds.append({})
check(not web_export.is_quiet_for_export(), "not quiet while bed active")
print_animator._beds.clear()
check(web_export.is_quiet_for_export(), "quiet when idle")

with tempfile.TemporaryDirectory() as d:
    dest = Path(d) / "scene.glb"
    ok, err, secs = web_export.export_glb(dest)
    check(ok and err is None and secs > 0, f"export ok ({secs:.3f}s)")
    check(not (Path(d) / "scene.tmp.glb").exists(), "tmp removed")
    raw = dest.read_bytes()
    check(raw[:4] == b"glTF", "glb magic")
    n = struct.unpack("<I", raw[12:16])[0]
    gj = json.loads(raw[20:20 + n])
    names = {x["name"] for x in gj["nodes"]}
    want = {o for a in st["assets"] for p in a["parts"] for o in p["objects"]}
    check(want <= names, "node names include all part objects")
    ok, err, _ = web_export.export_glb(Path(d) / "bad.gltf")
    check(not ok and err, "rejects non-.glb dest")

# Debouncer
t = [0.0]
db = web_export.Debouncer(clock=lambda: t[0])
check(not db.due(10, 0.5), "clean is not due")
db.mark_dirty()
check(not db.due(0.4, 0.5) and db.due(0.5, 0.5), "due after delay")
t[0] = 0.4
db.mark_dirty()
check(not db.due(0.8, 0.5) and db.due(0.9, 0.5), "mark_dirty resets quiet window")
db.clear()
check(not db.due(99, 0.5), "clear")
# brief / self-check / cancel: state and dispatch (client.start_job faked, no sidecar)
wm = bpy.context.window_manager
check(st["brief"] == "" and st["self_check"] is True and st["check"] is None, "brief/self_check/check defaults")
d = web_bridge.dispatch
check(d({"id": 1, "type": "set_brief", "text": "Subject: mug"})["ok"], "set_brief ok")
check(operators.get_brief() == "Subject: mug" and web_state.build_state(0)["brief"] == "Subject: mug", "brief in state")
operators.set_brief("with view", {"azimuth_deg": 30})
d({"id": 2, "type": "set_brief", "text": "edited"})
check(json.loads(bpy.data.texts[operators.BRIEF_TEXT]["view"]) == {"azimuth_deg": 30}, "set_brief keeps view")
check(not d({"id": 3, "type": "set_brief", "text": "x" * 8001})["ok"] and not d({"id": 4, "type": "set_brief", "text": 5})["ok"], "set_brief rejects bad text")
d({"id": 5, "type": "set_brief", "text": "  "})
check(operators.get_brief() == "" and operators.BRIEF_TEXT not in bpy.data.texts, "empty text clears brief")
check(d({"id": 6, "type": "set_self_check", "on": False})["ok"] and web_state.build_state(0)["self_check"] is False, "set_self_check")
check(not d({"id": 7, "type": "set_self_check", "on": 1})["ok"], "set_self_check rejects non-bool")
check(d({"id": 8, "type": "cancel"})["error"] == "Nothing to cancel", "cancel when idle")
cap = {}
real_start = client.start_job
def _live():
    return 1000.0
bpy.app.timers.register(_live, first_interval=1000.0)
class FakeJob:
    def cancel(self): cap["cancelled"] = True
    tick = staticmethod(_live)
def fake_start(repo_path, body, handler, **kw):
    cap["body"], cap["path"] = json.loads(body), kw.get("path")
    return FakeJob()
client.start_job = fake_start
try:
    check(d({"id": 9, "type": "describe"})["error"] == "Stage a reference image first", "describe needs an image")
    operators._tray.append({"path": str(ROOT / "assets" / "mug_reference.png"), "name": "x"})
    operators._staged_b64 = lambda: ["QQ=="]
    r = d({"id": 10, "type": "describe"})
    check(r["ok"] and cap["path"] == "/api/describe" and cap["body"]["images"] == ["QQ=="], "describe starts job")
    check(web_state.build_state(0)["busy"] is True, "busy while describing")
    check(d({"id": 11, "type": "cancel"})["ok"] and cap.get("cancelled") and operators._active["job"] is None, "cancel drops job")
    operators._check.update(active=True, round=1)
    stt = web_state.build_state(0)
    check(stt["check"] == {"round": 1, "max": 2} and stt["busy"] is True, "check state")
    check(d({"id": 12, "type": "cancel"})["ok"] and web_state.build_state(0)["check"] is None, "cancel ends check")
finally:
    client.start_job = real_start
    bpy.app.timers.unregister(_live)
    operators._tray.clear()
print("ALL PASS")
