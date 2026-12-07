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

from extension import builder, lighting, operators, part_manager, print_animator, web_export, web_state  # noqa: E402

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
print("ALL PASS")
