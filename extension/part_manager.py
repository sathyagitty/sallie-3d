"""Part metadata stored on collections, plus selection lookup for part swapping."""
import json
import re

import bpy


class PartError(Exception):
    pass


def tag_part(asset, part_collection, manifest_part, job_id=""):
    asset_id = asset.get("asset_id", asset.name)
    asset["asset_id"] = asset_id
    part_collection["asset_id"] = asset_id
    part_collection["part_id"] = manifest_part["part_id"]
    part_collection["parent"] = manifest_part.get("parent") or ""
    part_collection["attach_to"] = json.dumps(list(manifest_part.get("attach_to") or []))
    part_collection["bpy_code"] = manifest_part["bpy_code"]
    part_collection["job_id"] = job_id or ""


def _is_part(coll):
    return "part_id" in coll and "asset_id" in coll


def _parent_collection(coll):
    for c in bpy.data.collections:
        if coll.name in c.children:
            return c
    return None


def part_for_object(obj):
    """The Sallie part collection containing obj (directly or via a nested collection), else None."""
    try:
        colls = list(obj.users_collection)
    except ReferenceError:
        return None
    for coll in colls:
        while coll is not None:
            if _is_part(coll):
                return coll
            coll = _parent_collection(coll)
    return None


def _find_part(asset_id, part_id):
    for c in bpy.data.collections:
        if _is_part(c) and c["asset_id"] == asset_id and c["part_id"] == part_id:
            return c
    return None


def anchor_world(part_coll, name):
    pattern = re.compile(re.escape(name) + r"(\.\d+)?")
    for obj in part_coll.all_objects:
        if obj.type == "EMPTY" and pattern.fullmatch(obj.name):
            return list(obj.matrix_world.translation)
    return None


def descendants(asset, part_id):
    """Part collections below part_id in the asset, level by level (parents before children)."""
    parts = [c for c in asset.children if _is_part(c)]
    out, level = [], [part_id]
    while level:
        nxt = [c for c in parts if c.get("parent") in level]
        out.extend(nxt)
        level = [c["part_id"] for c in nxt]
    return out


def part_context(part_coll):
    """Dict for /api/swap-part: part_id, bpy_code, attach_to (world coords), bbox (world space)."""
    try:
        if not _is_part(part_coll):
            raise PartError("not a Sallie part collection")
        part_id = part_coll["part_id"]
        parent_id = part_coll.get("parent", "")
        names = json.loads(part_coll.get("attach_to", "[]"))
        attach_to = {}
        if parent_id:
            parent = _find_part(part_coll["asset_id"], parent_id)
            if parent is None:
                raise PartError(f"parent part '{parent_id}' no longer exists")
            for name in names:
                pos = anchor_world(parent, name)
                if pos is None:
                    raise PartError(f"parent part '{parent_id}' has no anchor empty '{name}'")
                attach_to[name] = pos
        meshes = [o for o in part_coll.all_objects if o.type == "MESH"]
        if not meshes:
            raise PartError(f"part '{part_id}' has no mesh objects")
        bpy.context.view_layer.update()
        # use source vertices: bound_box can reflect the print-reveal modifier's clipped result
        corners = [o.matrix_world @ v.co for o in meshes for v in o.data.vertices]
        bbox = {
            "min": [min(v[i] for v in corners) for i in range(3)],
            "max": [max(v[i] for v in corners) for i in range(3)],
        }
        return {"part_id": part_id, "bpy_code": part_coll["bpy_code"], "attach_to": attach_to, "bbox": bbox}
    except ReferenceError:
        raise PartError("part collection or its objects were deleted") from None
