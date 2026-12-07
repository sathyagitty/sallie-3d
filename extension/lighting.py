"""Lighting rig builder: clamp model spec, click -> key direction, build lights.

Nothing from the model is executed; the spec is plain data clamped here.
"""
import math

import bpy
from mathutils import Vector

WORLD_NAME = "Sallie_World"

# Effective (applied) limits, tighter than clamp_spec, so the key light decides the look.
# Calibrated in Cycles: an AREA light of P watts at distance d gives ~0.3*P/d^2 W/m2 on a
# surface facing it, so P = KEY_IRRADIANCE/0.3 * d^2 and a 0.4 m and a 2 m asset expose alike.
KEY_IRRADIANCE = 3.0
MAX_KEY_INTENSITY = 2.0
MAX_FILL_RATIO = 0.3
MAX_RIM_RATIO = 1.0
MAX_WORLD_STRENGTH = 0.2
FILL_DISTANCE_SCALE = 1.4


class LightingError(Exception):
    pass


def _num(value, lo, hi, what):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LightingError("%s must be a number" % what)
    value = float(value)
    if math.isnan(value):
        raise LightingError("%s must not be NaN" % what)
    return max(lo, min(hi, value))


def _color(value, what):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise LightingError("%s must be [r,g,b]" % what)
    return [_num(c, 0.0, 1.0, what) for c in value]


def _section(spec, name):
    sec = spec.get(name)
    if sec is None:
        return {}
    if not isinstance(sec, dict):
        raise LightingError("%s must be an object" % name)
    return sec


def clamp_spec(spec):
    """Return a fully-populated, range-clamped copy of a lighting spec."""
    if not isinstance(spec, dict):
        raise LightingError("lighting spec must be an object")
    key = _section(spec, "key")
    fill = _section(spec, "fill")
    world = _section(spec, "world")
    ktype = key.get("type", "AREA")
    if ktype not in ("AREA", "SUN"):
        raise LightingError("key.type must be AREA or SUN")
    rim = spec.get("rim")
    if rim is not None and not isinstance(rim, dict):
        raise LightingError("rim must be an object or null")
    notes = spec.get("notes") or ""
    if not isinstance(notes, str):
        raise LightingError("notes must be a string")
    return {
        "key": {
            "type": ktype,
            "color": _color(key.get("color", [1, 1, 1]), "key.color"),
            "intensity": _num(key.get("intensity", 1.0), 0.1, 5.0, "key.intensity"),
            "softness": _num(key.get("softness", 0.5), 0.0, 1.0, "key.softness"),
        },
        "fill": {
            "color": _color(fill.get("color", [1, 1, 1]), "fill.color"),
            "ratio": _num(fill.get("ratio", 0.3), 0.0, 1.0, "fill.ratio"),
        },
        "rim": None if rim is None else {
            "color": _color(rim.get("color", [1, 1, 1]), "rim.color"),
            "ratio": _num(rim.get("ratio", 0.5), 0.0, 2.0, "rim.ratio"),
        },
        "world": {
            "color": _color(world.get("color", [0.05, 0.05, 0.05]), "world.color"),
            "strength": _num(world.get("strength", 1.0), 0.0, 2.0, "world.strength"),
        },
        "notes": notes[:200],
    }


def _basis(view_rot):
    return (view_rot @ Vector((1, 0, 0)),
            view_rot @ Vector((0, 1, 0)),
            view_rot @ Vector((0, 0, 1)))


def key_direction(u, v, view_rot):
    """Unit vector from asset center toward the key light."""
    right, up, toward = _basis(view_rot)
    d = 2.0 * (u - 0.5) * right + 2.0 * (v - 0.5) * up + 0.6 * toward
    return d.normalized()


def _world_bbox(asset_coll):
    pts = []
    for obj in asset_coll.all_objects:
        if obj.type == "EMPTY":
            pts.append(obj.matrix_world.translation.copy())
        else:
            pts.extend(obj.matrix_world @ Vector(c) for c in obj.bound_box)
    if not pts:
        raise LightingError("asset collection has no objects")
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    return (lo + hi) / 2.0, max((hi - lo).length, 0.1)


def remove_rig(name):
    old = bpy.data.collections.get(name)
    if old is None:
        return
    for obj in list(old.all_objects):
        data = obj.data
        bpy.data.objects.remove(obj)
        if data is not None and data.users == 0:
            bpy.data.lights.remove(data)
    bpy.data.collections.remove(old)


def _add_light(coll, name, ltype, color, energy, pos, target):
    light = bpy.data.lights.new(name, ltype)
    light.color = color
    light.energy = energy
    obj = bpy.data.objects.new(name, light)
    coll.objects.link(obj)
    obj.location = pos
    obj.rotation_euler = (target - pos).to_track_quat("-Z", "Y").to_euler()
    return light


def _set_world(world_spec):
    world = bpy.data.worlds.get(WORLD_NAME) or bpy.data.worlds.new(WORLD_NAME)
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg is None:
        bg = world.node_tree.nodes.new("ShaderNodeBackground")
    bg.inputs["Color"].default_value = (*world_spec["color"], 1.0)
    bg.inputs["Strength"].default_value = world_spec["strength"]
    bpy.context.scene.world = world


def apply_lighting(asset_coll, spec, u, v, view_rot):
    """Replace '<asset>_lighting' with a key/fill/(rim) rig; return the collection."""
    spec = clamp_spec(spec)
    u = _num(u, 0.0, 1.0, "u")
    v = _num(v, 0.0, 1.0, "v")
    bpy.context.view_layer.update()
    center, diag = _world_bbox(asset_coll)
    right, up, toward = _basis(view_rot)
    dist = 2.5 * diag
    kd = key_direction(u, v, view_rot)

    name = asset_coll.name + "_lighting"
    remove_rig(name)
    coll = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(coll)

    key, fill, rim = spec["key"], spec["fill"], spec["rim"]
    intensity = min(key["intensity"], MAX_KEY_INTENSITY)
    watts = intensity * KEY_IRRADIANCE / 0.3  # W per m^2 of distance^2
    size = (0.1 + (1.0 - 0.1) * key["softness"]) * diag

    klight = _add_light(coll, "Key", key["type"], key["color"],
                        intensity * KEY_IRRADIANCE if key["type"] == "SUN" else watts * dist * dist,
                        center + kd * dist, center)
    if key["type"] == "SUN":
        klight.angle = math.radians(0.5 + (30.0 - 0.5) * key["softness"])
    else:
        klight.size = size

    # Fill: opposite side horizontally, lower than the key, farther away and wider.
    kr = kd.dot(right)
    ku = kd.dot(up)
    fr = -kr if abs(kr) > 0.35 else -math.copysign(0.35, kr if kr else 1.0)
    fd = (fr * right + (0.3 * ku if ku > 0 else ku) * up + kd.dot(toward) * toward).normalized()
    fdist = dist * FILL_DISTANCE_SCALE
    flight = _add_light(coll, "Fill", "AREA", fill["color"],
                        watts * min(fill["ratio"], MAX_FILL_RATIO) * fdist * fdist,
                        center + fd * fdist, center)
    flight.size = size * 2.0

    if rim is not None:
        rd = (-0.8 * toward + 0.6 * up).normalized()
        rlight = _add_light(coll, "Rim", "AREA", rim["color"],
                            watts * min(rim["ratio"], MAX_RIM_RATIO) * dist * dist,
                            center + rd * dist, center)
        rlight.size = size

    world = dict(spec["world"], strength=min(spec["world"]["strength"], MAX_WORLD_STRENGTH))
    _set_world(world)
    return coll
