import builtins
import math
import re
import sys
import time

import bmesh
import bpy
import mathutils
from mathutils import Vector

from . import sandbox

_FILENAME = "<sallie_part>"
_ALLOWED_IMPORTS = {"bpy": bpy, "bmesh": bmesh, "mathutils": mathutils, "math": math}


class BuildError(Exception):
    pass


class _Deadline(BaseException):
    """BaseException so generated `except Exception` cannot swallow it."""


def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    if level != 0 or name not in _ALLOWED_IMPORTS:
        raise ImportError(f"import of {name!r} is not allowed")
    return __import__(name, globals, locals, fromlist, level)


def _safe_builtins():
    names = set(sandbox.ALLOWED_BUILTINS) | sandbox.EXCEPT_NAMES
    safe = {n: getattr(builtins, n) for n in names if hasattr(builtins, n)}
    safe["__import__"] = _safe_import
    return safe


def _make_tracer(deadline, fired):
    def local(frame, event, arg):
        if time.monotonic() > deadline:
            fired.append(True)
            raise _Deadline()
        return local

    def tracer(frame, event, arg):
        if frame.f_code.co_filename != _FILENAME:
            return None
        return local(frame, event, arg)

    return tracer


def _cleanup(collection):
    for obj in list(collection.all_objects):
        data = obj.data
        bpy.data.objects.remove(obj)
        if isinstance(data, bpy.types.Mesh) and data.users == 0:
            bpy.data.meshes.remove(data)
    bpy.data.collections.remove(collection)


def build_part(manifest_part, asset_collection, anchors, timeout=10.0):
    part_id = manifest_part["part_id"]
    func_name = f"build_{part_id}"
    result = sandbox.validate(manifest_part["bpy_code"], func_name)
    if not result.ok:
        raise BuildError(f"part {part_id} rejected by sandbox: " + "; ".join(result.errors))
    try:
        code = compile(manifest_part["bpy_code"], _FILENAME, "exec")
    except SyntaxError as e:
        raise BuildError(f"part {part_id}: {e}") from e

    collection = bpy.data.collections.new(part_id)
    asset_collection.children.link(collection)
    namespace = {
        "bpy": bpy, "bmesh": bmesh, "mathutils": mathutils, "math": math,
        "__builtins__": _safe_builtins(),
    }
    prev_trace = sys.gettrace()
    try:
        exec(code, namespace)
        func = namespace[func_name]
        fired = []
        sys.settrace(_make_tracer(time.monotonic() + timeout, fired))
        try:
            if manifest_part.get("parent") is None:
                func(collection)
            else:
                func(collection, {k: Vector(v) for k, v in anchors.items()})
        finally:
            sys.settrace(prev_trace)
        if fired:  # deadline hit but the exception was swallowed by generated code
            raise _Deadline()
        bpy.context.view_layer.update()
        found = {}
        for name in manifest_part.get("anchor_points") or {}:
            pattern = re.compile(re.escape(name) + r"(\.\d+)?")
            for obj in collection.objects:
                if pattern.fullmatch(obj.name):
                    found[name] = obj.matrix_world.translation.copy()
                    break
        return found
    except _Deadline:
        _cleanup(collection)
        raise BuildError(f"part {part_id} exceeded {timeout}s deadline") from None
    except Exception as e:
        _cleanup(collection)
        raise BuildError(f"part {part_id} failed: {type(e).__name__}: {e}") from e
