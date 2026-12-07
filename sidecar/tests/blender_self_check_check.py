"""Headless check: blender --background --factory-startup --online-mode --python <this file>"""
import struct
import sys
import tempfile
import time
from pathlib import Path

import bpy

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from extension import builder, self_check  # noqa: E402

BODY = '''def build_body(collection, anchors=None):
    import bpy
    import bmesh
    mesh = bpy.data.meshes.new("body_mesh")
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=0.4)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new("body_obj", mesh)
    collection.objects.link(obj)
    a = bpy.data.objects.new("top_anchor", None)
    collection.objects.link(a)
    a.location = (0.0, 0.0, 0.2)
'''
HEAD = '''def build_head(collection, anchors):
    import bpy
    import bmesh
    from mathutils import Vector
    mesh = bpy.data.meshes.new("head_mesh")
    bm = bmesh.new()
    bmesh.ops.create_uvsphere(bm, u_segments=16, v_segments=8, radius=0.15)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new("head_obj", mesh)
    collection.objects.link(obj)
    obj.location = anchors["top_anchor"] + Vector((0.12, 0.0, 0.1))
'''


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print("ok:", msg)


def snapshot():
    s = bpy.context.scene
    r, v = s.render, s.view_settings
    return {
        "camera": s.camera, "world": s.world, "engine": r.engine,
        "res": (r.resolution_x, r.resolution_y, r.resolution_percentage),
        "filepath": r.filepath, "ext": r.use_file_extension,
        "fmt": (r.image_settings.file_format, r.image_settings.color_mode),
        "transparent": r.film_transparent, "view": (v.view_transform, v.look),
        "samples": s.eevee.taa_render_samples,
        "hide": {o.name: o.hide_render for o in s.objects},
        "counts": {k: len(getattr(bpy.data, k)) for k in ("objects", "cameras", "lights", "worlds", "meshes", "collections")},
    }


def png_size(path):
    data = Path(path).read_bytes()
    check(data[:8] == b"\x89PNG\r\n\x1a\n", f"{Path(path).name} is a PNG")
    return struct.unpack(">II", data[16:24])


def load_pixels(path):
    img = bpy.data.images.load(path)
    try:
        w, h = img.size
        px = list(img.pixels)
        return w, h, px
    finally:
        bpy.data.images.remove(img)


def pixel(w, h, px, x, y):
    i = (y * w + x) * 4
    return tuple(px[i:i + 3])


# Distractor object that must be hidden from the render, plus an unrelated pre-existing hidden flag.
bpy.ops.mesh.primitive_cube_add(size=5, location=(0, 0, 0))
distractor = bpy.context.active_object
distractor.name = "distractor"
distractor.hide_render = False

asset = bpy.data.collections.new("test_asset")
bpy.context.scene.collection.children.link(asset)
anchors = builder.build_part({"part_id": "body", "parent": None, "attach_to": [], "anchor_points": {"top_anchor": [0, 0, 0.2]}, "bpy_code": BODY}, asset, {})
builder.build_part({"part_id": "head", "parent": "body", "attach_to": ["top_anchor"], "anchor_points": {}, "bpy_code": HEAD}, asset, anchors)

out = Path(sys.argv[-1]) if len(sys.argv) > 1 and Path(sys.argv[-1]).is_dir() else Path(tempfile.mkdtemp())
before = snapshot()
aspect = 0.75
view0 = {"azimuth_deg": 0, "elevation_deg": 10, "projection": "perspective", "fov_deg": 35}
view90 = dict(view0, azimuth_deg=90)

t = time.monotonic()
p0 = self_check.render_asset(asset, view0, out / "a0.png", aspect, size=384)
t0 = time.monotonic() - t
t = time.monotonic()
p90 = self_check.render_asset(asset, view90, out / "a90.png", aspect, size=384)
t90 = time.monotonic() - t
print(f"render time: first {t0:.2f}s, second {t90:.2f}s (budget 2s)")
check(p0 == str(out / "a0.png") and Path(p0).is_file(), "az 0 render written")
check(png_size(p0) == (288, 384), f"size matches aspect 0.75: {png_size(p0)}")
w, h, px0 = load_pixels(p0)
_, _, px90 = load_pixels(p90)
check(px0 != px90, "az 0 and az 90 renders differ")
bg = pixel(w, h, px0, 2, 2)
check(pixel(w, h, px0, w // 2, h // 2) != bg, "centre pixel is not background")
check(distractor.hide_render is False, "distractor flag restored")
check(snapshot() == before, "settings and datablocks identical after render")

# ortho + landscape aspect
po = self_check.render_asset(asset, dict(view0, projection="orthographic"), out / "ortho.png", 1.5, size=256)
check(png_size(po) == (256, 171), f"landscape size: {png_size(po)}")
check(snapshot() == before, "snapshot identical after ortho render")

# injected failure
real = bpy.ops.render.render
class Boom:
    def __call__(self, *a, **k):
        raise RuntimeError("boom")
orig_ops_render = bpy.ops.render
try:
    import extension.self_check as sc
    sc.bpy = type("B", (), {"__getattr__": lambda s, n: getattr(bpy, n)})()
    sc.bpy.ops = type("O", (), {"render": type("R", (), {"render": staticmethod(Boom())})()})()
    try:
        self_check.render_asset(asset, view0, out / "fail.png", aspect)
        raise AssertionError("expected RenderError")
    except self_check.RenderError as e:
        print("ok: RenderError raised:", e)
finally:
    sc.bpy = bpy
check(snapshot() == before, "snapshot identical after injected failure")
print("ALL OK")
