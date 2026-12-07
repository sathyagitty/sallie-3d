"""Render a generated asset from the reference image's view for the self-check loop."""
import math
from pathlib import Path

import bpy
from mathutils import Vector

ENGINE = "BLENDER_EEVEE"  # the only engine identifier in Blender 5.3
SAMPLES = 16
MARGIN = 0.95  # asset fills at most 95% of the frame


class RenderError(Exception):
    pass


def _bbox_corners(asset_coll):
    pts = []
    depsgraph = bpy.context.evaluated_depsgraph_get()  # modifier/GN output counts, not just the base mesh
    for obj in asset_coll.all_objects:
        if obj.type in {"EMPTY", "LIGHT", "CAMERA"} or obj.hide_render:
            continue
        ev = obj.evaluated_get(depsgraph)
        pts.extend(ev.matrix_world @ Vector(c) for c in ev.bound_box)
    if not pts:
        raise RenderError("asset has no renderable geometry")
    return pts


def _frame(pts, view, aspect):
    """Return (location, rotation quaternion, camera settings dict) fitting pts."""
    az = math.radians(view["azimuth_deg"])
    el = math.radians(view["elevation_deg"])
    # az 0 = camera at -Y looking +Y, +az orbits toward +X, +el looks down.
    direction = Vector((math.sin(az) * math.cos(el), -math.cos(az) * math.cos(el), math.sin(el)))
    rot = (-direction).to_track_quat("-Z", "Y")
    right, up = rot @ Vector((1, 0, 0)), rot @ Vector((0, 1, 0))
    center = sum(pts, Vector()) / len(pts)
    rel = [p - center for p in pts]
    xs = [abs(v.dot(right)) for v in rel]
    ys = [abs(v.dot(up)) for v in rel]
    ds = [v.dot(direction) for v in rel]  # toward the camera
    radius = max(v.length for v in rel)
    if view["projection"] == "orthographic":
        scale = max(2 * max(ys), 2 * max(xs) / aspect) / MARGIN
        return center + direction * (radius * 3 + 1), rot, {"type": "ORTHO", "ortho_scale": scale}
    fov = math.radians(view["fov_deg"])
    tan_v = math.tan(fov / 2) * MARGIN  # sensor_fit VERTICAL: fov is the vertical angle
    tan_h = tan_v * aspect
    dist = max(max(x / tan_h + d, y / tan_v + d) for x, y, d in zip(xs, ys, ds))
    dist = max(dist, radius * 0.1 + 0.01)
    return center + direction * dist, rot, {"type": "PERSP", "angle_y": fov, "radius": radius}


def render_asset(asset_coll, view, out_path, aspect, size=384):
    """Render asset_coll from view to out_path (PNG) and return out_path; raises RenderError."""
    try:
        return _render(asset_coll, view, str(out_path), float(aspect), int(size))
    except RenderError:
        raise
    except Exception as e:
        raise RenderError(f"render failed: {type(e).__name__}: {e}") from e


def _render(asset_coll, view, out_path, aspect, size):
    if not out_path.lower().endswith(".png"):
        raise RenderError("out_path must end with .png")
    if aspect <= 0:
        raise RenderError("aspect must be positive")
    scene = bpy.context.scene
    render, vs, image = scene.render, scene.view_settings, scene.render.image_settings
    saved = {
        "camera": scene.camera, "world": scene.world, "engine": render.engine,
        "res": (render.resolution_x, render.resolution_y, render.resolution_percentage),
        "filepath": render.filepath, "ext": render.use_file_extension,
        "fmt": (image.file_format, image.color_mode),
        "transparent": render.film_transparent, "view": (vs.view_transform, vs.look),
        "samples": scene.eevee.taa_render_samples,
        "hidden": {o: o.hide_render for o in scene.objects},
    }
    created_objs, created_data = [], []
    try:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        pts = _bbox_corners(asset_coll)
        loc, rot, cam_cfg = _frame(pts, view, aspect)
        asset_objs = set(asset_coll.all_objects)
        has_light = any(o.type == "LIGHT" and not o.hide_render for o in scene.objects)

        cam = bpy.data.cameras.new("sallie_check_cam")
        created_data.append(cam)
        cam.sensor_fit = "VERTICAL"
        cam.clip_start = 0.001
        cam.clip_end = 1000.0
        cam.type = cam_cfg["type"]
        if cam.type == "ORTHO":
            cam.ortho_scale = cam_cfg["ortho_scale"]
        else:
            cam.angle_y = cam_cfg["angle_y"]
            cam.clip_start = max(0.001, cam_cfg["radius"] * 0.01)
        cam_obj = bpy.data.objects.new("sallie_check_cam", cam)
        created_objs.append(cam_obj)
        scene.collection.objects.link(cam_obj)
        cam_obj.location = loc
        cam_obj.rotation_mode = "QUATERNION"
        cam_obj.rotation_quaternion = rot

        if not has_light:
            sun = bpy.data.lights.new("sallie_check_sun", "SUN")
            created_data.append(sun)
            sun.energy = 3.0
            sun_obj = bpy.data.objects.new("sallie_check_sun", sun)
            created_objs.append(sun_obj)
            scene.collection.objects.link(sun_obj)
            toward = (rot @ Vector((0, 0, 1))) + 0.5 * (rot @ Vector((-1, 0, 0))) + 0.7 * (rot @ Vector((0, 1, 0)))
            sun_obj.rotation_mode = "QUATERNION"
            sun_obj.rotation_quaternion = (-toward).to_track_quat("-Z", "Y")
        if scene.world is None:
            world = bpy.data.worlds.new("sallie_check_world")
            created_data.append(world)
            world.use_nodes = False
            world.color = (0.35, 0.35, 0.35)
            scene.world = world

        for o in scene.objects:
            if o not in asset_objs and o.type != "LIGHT":
                o.hide_render = True
        scene.camera = cam_obj
        render.engine = ENGINE
        scene.eevee.taa_render_samples = SAMPLES
        render.resolution_x = max(1, round(size if aspect >= 1 else size * aspect))
        render.resolution_y = max(1, round(size / aspect if aspect >= 1 else size))
        render.resolution_percentage = 100
        render.film_transparent = False
        image.file_format, image.color_mode = "PNG", "RGB"
        vs.view_transform = "Standard"
        vs.look = "None"
        render.use_file_extension = False
        render.filepath = out_path
        bpy.ops.render.render(write_still=True)
        if not Path(out_path).is_file():
            raise RenderError("render produced no file")
        return out_path
    finally:
        for obj in created_objs:
            bpy.data.objects.remove(obj)
        for data in created_data:
            if isinstance(data, bpy.types.Camera):
                bpy.data.cameras.remove(data)
            elif isinstance(data, bpy.types.Light):
                bpy.data.lights.remove(data)
            else:
                bpy.data.worlds.remove(data)
        scene.camera, scene.world, render.engine = saved["camera"], saved["world"], saved["engine"]
        render.resolution_x, render.resolution_y, render.resolution_percentage = saved["res"]
        render.filepath, render.use_file_extension = saved["filepath"], saved["ext"]
        image.file_format, image.color_mode = saved["fmt"]
        render.film_transparent = saved["transparent"]
        vs.view_transform, vs.look = saved["view"]
        scene.eevee.taa_render_samples = saved["samples"]
        for o, hidden in saved["hidden"].items():
            o.hide_render = hidden
