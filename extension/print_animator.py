"""3D-print reveal: a Geometry Nodes Z-slice over a collection plus a glowing ring."""
import math

import bmesh
import bpy
from mathutils import Vector

_GROUP = "Sallie_Print_Reveal"
_state = {}
_timers = {}  # "reveal" -> timer fn
_beds = []  # live bed handles


def _build_group():
    ng = bpy.data.node_groups.new(_GROUP, "GeometryNodeTree")
    it = ng.interface
    it.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    it.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    axis = it.new_socket("Axis", in_out='INPUT', socket_type='NodeSocketVector')
    cut = it.new_socket("Cut", in_out='INPUT', socket_type='NodeSocketFloat')
    n = ng.nodes
    gin, gout = n.new("NodeGroupInput"), n.new("NodeGroupOutput")
    pos = n.new("GeometryNodeInputPosition")
    dot = n.new("ShaderNodeVectorMath")
    dot.operation = 'DOT_PRODUCT'
    cmp = n.new("FunctionNodeCompare")
    cmp.data_type = 'FLOAT'
    cmp.operation = 'GREATER_THAN'
    dele = n.new("GeometryNodeDeleteGeometry")
    dele.domain = 'POINT'
    lk = ng.links.new
    lk(pos.outputs["Position"], dot.inputs[0])
    lk(gin.outputs[axis.identifier], dot.inputs[1])
    lk(dot.outputs["Value"], cmp.inputs[0])
    lk(gin.outputs[cut.identifier], cmp.inputs[1])
    lk(cmp.outputs["Result"], dele.inputs["Selection"])
    lk(gin.outputs[0], dele.inputs["Geometry"])
    lk(dele.outputs["Geometry"], gout.inputs[0])
    return ng, axis.identifier, cut.identifier


def _make_ring(radius, scene_coll):
    mat = bpy.data.materials.new("Sallie_Print_Ring")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    em = nt.nodes.new("ShaderNodeEmission")
    em.inputs["Color"].default_value = (0.1, 0.8, 1.0, 1.0)
    em.inputs["Strength"].default_value = 8.0
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    nt.links.new(em.outputs["Emission"], out.inputs["Surface"])
    mesh = bpy.data.meshes.new("Sallie_Print_Ring")
    bm = bmesh.new()
    # open conical band (no caps): a thin, nearly flat annulus
    bmesh.ops.create_cone(bm, cap_ends=False, segments=64, radius1=radius,
                          radius2=radius * 0.97, depth=max(radius * 0.01, 1e-4))
    bm.to_mesh(mesh)
    bm.free()
    mesh.materials.append(mat)
    ring = bpy.data.objects.new("Sallie_Print_Ring", mesh)
    scene_coll.objects.link(ring)
    return ring


def _mesh_objects(collections):
    """Mesh objects of one collection or an iterable of collections (deduplicated)."""
    if isinstance(collections, bpy.types.Collection):
        collections = [collections]
    return list(dict.fromkeys(o for c in collections for o in c.all_objects if o.type == 'MESH'))


def _safe_remove(collection, idb):
    """Remove a datablock; ignore it if the user already deleted it."""
    try:
        collection.remove(idb)
    except ReferenceError:
        pass


def _remove_object(obj, datablocks):
    """Remove obj, then its mesh/material datablocks (all tolerate prior deletion)."""
    if obj is not None:
        _safe_remove(bpy.data.objects, obj)
    for idb in datablocks:
        try:
            coll = bpy.data.meshes if isinstance(idb, bpy.types.Mesh) else bpy.data.materials
        except ReferenceError:
            continue
        _safe_remove(coll, idb)


def _ring_datablocks(ring):
    return [ring.data, *ring.data.materials]


def is_active():
    """True while a print reveal or a print bed exists (scene is mid-animation)."""
    return bool(_state) or bool(_beds)


def _stop_timer(fn):
    if fn is not None and bpy.app.timers.is_registered(fn):
        bpy.app.timers.unregister(fn)


def begin(collection):
    """Add the shared GN group as a modifier on every mesh and create the ring."""
    if _state:
        finish()
    _stop_timer(_timers.pop("reveal", None))
    objs = _mesh_objects(collection)
    if not objs:
        return False
    pts = [o.matrix_world @ Vector(c) for o in objs for c in o.bound_box]
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    ng, axis_id, cut_id = _build_group()
    _state.update(ng=ng, axis_id=axis_id, cut_id=cut_id, mods=[], ring=None, parts=[],
                  zmin=lo.z, zmax=hi.z)
    try:
        for o in objs:
            m = o.modifiers.new("Sallie_Print_Reveal", "NODES")
            _state["mods"].append((o, m))
            m.node_group = ng
        radius = max(hi.x - lo.x, hi.y - lo.y) * 0.5 * 1.15
        ring = _make_ring(radius, bpy.context.scene.collection)
        _state["ring"] = ring
        _state["parts"] = _ring_datablocks(ring)
        ring.location = ((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, lo.z)
        bpy.context.view_layer.update()
        step(0.0)
    except Exception:
        finish()
        return False
    return True


def step(progress):
    """Pure progress (0..1) -> set each modifier's local cut and the ring Z."""
    progress = min(max(progress, 0.0), 1.0)
    z = _state["zmin"] + progress * (_state["zmax"] - _state["zmin"])
    for o, m in _state["mods"]:
        # modifier inputs only become {"value": ...} groups after the first evaluation
        # (begin() forces one); the public inputs[...] setter is ignored by evaluation.
        # world z = row . (x, y, z, 1) = a.x + b.y + c.z + d; delete where world z > cut
        row = o.matrix_world.row[2]
        sockets = m.properties.bl_system_properties_get()["inputs"]
        sockets[_state["axis_id"]]["value"] = [row[0], row[1], row[2]]
        sockets[_state["cut_id"]]["value"] = z - row[3]
        o.update_tag()
    _state["ring"].location.z = z
    bpy.context.view_layer.update()


def finish():
    """Remove modifiers, ring, material, mesh and node group; always clears state."""
    _stop_timer(_timers.pop("reveal", None))
    if not _state:
        return
    try:
        for o, m in _state["mods"]:
            try:
                o.modifiers.remove(m)
            except ReferenceError:
                pass
        _remove_object(_state["ring"], _state["parts"])
        _safe_remove(bpy.data.node_groups, _state["ng"])
    finally:
        _state.clear()


def start_reveal(collection, duration=3.0, on_done=None):
    """Animate the reveal with a timer (never blocks the UI).

    on_done() runs after the animation completes naturally (or at once if there is nothing to
    reveal); never when finish()/shutdown() cuts it short.
    """
    if not begin(collection):
        if on_done is not None:
            on_done()
        return False
    clock = {"t": 0.0}
    interval = 1 / 30

    def on_timer():
        if not _state:
            return None
        clock["t"] += interval
        p = clock["t"] / max(duration, 1e-3)
        try:
            step(min(p, 1.0))
        except ReferenceError:
            p = 1.0
        if p >= 1.0:
            _timers.pop("reveal", None)
            finish()
            if on_done is not None:
                on_done()
            return None
        return interval

    _timers["reveal"] = on_timer
    bpy.app.timers.register(on_timer, first_interval=interval)
    return True


_BED_SIZE = (0.4, 0.4, 0.4)
_BED_PERIOD = 2.0


def tick(handle, t):
    """Pure: place the bed ring on a cosine sweep between the box floor and ceiling at time t."""
    phase = 0.5 - 0.5 * math.cos(2 * math.pi * t / _BED_PERIOD)
    handle["ring"].location.z = handle["zmin"] + phase * (handle["zmax"] - handle["zmin"])


def show_print_bed(location):
    """Create a wireframe box with a ring pulsing along Z (timer-driven). Returns a handle."""
    loc = Vector(location)
    sx, sy, sz = _BED_SIZE
    scene_coll = bpy.context.scene.collection
    mesh = bpy.data.meshes.new("Sallie_Print_Bed")
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    bm.to_mesh(mesh)
    bm.free()
    box = bpy.data.objects.new("Sallie_Print_Bed", mesh)
    box.display_type = 'WIRE'
    box.scale = _BED_SIZE
    box.location = loc
    scene_coll.objects.link(box)
    ring = _make_ring(max(sx, sy) * 0.5, scene_coll)
    handle = {"box": box, "ring": ring, "zmin": loc.z - sz / 2, "zmax": loc.z + sz / 2,
              "timer": None, "parts": [(box, [mesh]), (ring, _ring_datablocks(ring))]}
    ring.location = (loc.x, loc.y, handle["zmin"])
    clock = {"t": 0.0}
    interval = 1 / 30

    def _run():
        if handle.get("timer") is None:
            return None
        clock["t"] += interval
        try:
            tick(handle, clock["t"])
        except ReferenceError:
            hide_print_bed(handle)
            return None
        return interval

    handle["timer"] = _run
    _beds.append(handle)
    bpy.app.timers.register(_run, first_interval=interval)
    return handle


def hide_print_bed(handle):
    """Stop the timer and remove the bed's objects, meshes and material. Safe to call twice."""
    timer = handle.get("timer")
    if timer is None:
        return
    handle["timer"] = None
    if handle in _beds:
        _beds.remove(handle)
    _stop_timer(timer)
    for obj, datablocks in handle.pop("parts"):
        _remove_object(obj, datablocks)
    handle.pop("ring", None)
    handle.pop("box", None)


def shutdown():
    """Stop every timer and clean up (called from addon unregister). Idempotent."""
    for handle in list(_beds):
        hide_print_bed(handle)
    finish()
