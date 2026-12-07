"""Scene snapshot for the web app (state schema in .orchestra/handoffs/plan-webapp.md).

build_state() returns plain JSON-serializable data (no bpy objects). Light vectors are in
glTF Y-up coordinates (Blender (x, y, z) -> (x, z, -y)) because the viewer rebuilds AREA
lights itself (the GLB is exported without lights, so every visible light comes from state).
"""
import os

import bpy
from mathutils import Vector

from . import lighting, operators, part_manager


def _gltf_vec(v):
    return [float(v.x), float(v.z), float(-v.y)]


def _tray():
    return [{"index": i, "file": os.path.basename(e["path"])} for i, e in enumerate(operators._tray)]


def _light_point(wm):
    if not getattr(wm, "sallie_light_picked", False):
        return None
    for i, e in enumerate(operators._tray):
        if e["path"] == wm.sallie_light_image:
            return {"index": i, "u": float(wm.sallie_light_u), "v": float(wm.sallie_light_v)}
    return None


def _assets():
    out = []
    for asset in bpy.data.collections:
        if "asset_id" not in asset or "part_id" in asset:
            continue
        parts = []
        for c in asset.children:
            if "part_id" in c and "asset_id" in c:
                parts.append({
                    "part_id": c["part_id"],
                    "parent": c.get("parent") or None,
                    "objects": [o.name for o in c.all_objects],
                    "material": None,
                })
        out.append({"asset": asset.name, "parts": parts})
    return out


def _light_entry(obj, coll_name):
    data = obj.data
    entry = {
        "name": obj.name,
        "collection": coll_name,
        "type": data.type,
        "color": [float(c) for c in data.color],
        "energy": float(data.energy),
        "position": _gltf_vec(obj.matrix_world.translation),
        # direction the light points (Blender local -Z)
        "direction": _gltf_vec((obj.matrix_world.to_quaternion() @ Vector((0.0, 0.0, -1.0)))),
    }
    if data.type == "AREA":
        entry["shape"] = data.shape
        entry["size"] = float(data.size)
        entry["size_y"] = float(data.size_y)
    elif data.type == "SUN":
        entry["angle"] = float(data.angle)
    else:
        entry["radius"] = float(data.shadow_soft_size)
        if data.type == "SPOT":
            entry["spot_size"] = float(data.spot_size)
            entry["spot_blend"] = float(data.spot_blend)
    return entry


def _lights():
    # All visible lights: the GLB is exported without lights (web_export), the viewer builds them.
    return [_light_entry(o, o.users_collection[0].name if o.users_collection else "")
            for o in bpy.context.scene.objects if o.type == "LIGHT" and o.visible_get()]


def _world():
    world = bpy.data.worlds.get(lighting.WORLD_NAME)
    if world is None or world.node_tree is None:
        return None
    bg = world.node_tree.nodes.get("Background")
    if bg is None:
        return None
    return {"color": [float(c) for c in bg.inputs["Color"].default_value[:3]],
            "strength": float(bg.inputs["Strength"].default_value)}


def _selection():
    obj = bpy.context.view_layer.objects.active
    if obj is None:
        return None
    part = part_manager.part_for_object(obj)
    if part is None:
        return None
    return {"asset": part["asset_id"], "part_id": part["part_id"]}


def _check():
    if not operators._check["active"]:
        return None
    return {"round": int(operators._check.get("round", 0)), "max": operators.MAX_CHECK_ROUNDS}


def build_state(glb_version, glb_error=None):
    """Snapshot of the Sallie scene; the sidecar adds the top-level "version"."""
    wm = bpy.context.window_manager
    return {
        "status": wm.sallie_status,
        "busy": operators.is_working(),
        "brief": operators.get_brief(),
        "self_check": bool(wm.sallie_self_check),
        "check": _check(),
        "tray": _tray(),
        "prompt": wm.sallie_prompt,
        "light_point": _light_point(wm),
        "assets": _assets(),
        "lights": _lights(),
        "world": _world(),
        "selection": _selection(),
        "glb": {"version": int(glb_version), "error": glb_error},
    }
