"""Asset Manifest models and cross-checks for AI-generated parts."""
import ast
import json
from typing import Optional

from pydantic import BaseModel, ValidationError

from sidecar.sandbox import validate


class ManifestError(ValueError):
    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


class Part(BaseModel):
    part_id: str
    parent: Optional[str] = None
    # Names the body code creates as empties; coords are optional hints only.
    anchor_points: dict[str, Optional[list[float]]] = {}
    attach_to: list[str] = []
    material: str
    bpy_code: str


class AssetManifest(BaseModel):
    asset_id: str
    parts: list[Part]


def parse_manifest(text):
    """Parse manifest JSON and run all cross-checks; raise ManifestError on any failure."""
    try:
        manifest = AssetManifest.model_validate(json.loads(text))
    except (json.JSONDecodeError, ValidationError) as e:
        raise ManifestError([f"invalid manifest: {e}"])

    errors = []
    by_id = {}
    for part in manifest.parts:
        if part.part_id in by_id:
            errors.append(f"duplicate part_id: {part.part_id}")
        by_id[part.part_id] = part

    for part in manifest.parts:
        pid = part.part_id
        if part.parent is not None:
            parent = by_id.get(part.parent)
            if parent is None:
                errors.append(f"{pid}: parent '{part.parent}' does not exist")
            else:
                for name in part.attach_to:
                    if name not in parent.anchor_points:
                        errors.append(f"{pid}: attach_to '{name}' not in anchor_points of '{part.parent}'")
        elif part.attach_to:
            errors.append(f"{pid}: attach_to requires a parent")
        result = validate(part.bpy_code, f"build_{pid}")
        errors.extend(f"{pid}: {e}" for e in result.errors)

    for part in manifest.parts:
        seen = {part.part_id}
        cur = by_id.get(part.parent)
        while cur is not None:
            if cur.part_id in seen:
                errors.append(f"{part.part_id}: parent cycle")
                break
            seen.add(cur.part_id)
            cur = by_id.get(cur.parent)

    if errors:
        raise ManifestError(errors)
    return manifest


def func_arity(code, name):
    """Positional parameter count of top-level def `name`, or None if absent/unparseable."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return None
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return len(node.args.posonlyargs) + len(node.args.args)
    return None


def parse_part(text, part_id, attach_names, arity):
    """Parse ONE replacement part JSON; it must keep part_id, build_<part_id> arity and fit attach_names."""
    try:
        part = Part.model_validate(json.loads(text))
    except (json.JSONDecodeError, ValidationError) as e:
        raise ManifestError([f"invalid part: {e}"])
    errors = []
    if part.part_id != part_id:
        errors.append(f"part_id must stay '{part_id}', got '{part.part_id}'")
    got = func_arity(part.bpy_code, f"build_{part_id}")
    if got is not None and got != arity:
        errors.append(f"build_{part_id} must take {arity} parameters, got {got}")
    if arity == 1 and (part.parent is not None or part.attach_to):
        errors.append("root part must have parent null and empty attach_to")
    if arity != 1 and part.parent is None:
        errors.append("child part must keep a parent")
    for name in part.attach_to:
        if name not in attach_names:
            errors.append(f"attach_to '{name}' is not one of the given anchors")
    errors.extend(validate(part.bpy_code, f"build_{part_id}").errors)
    if errors:
        raise ManifestError(errors)
    return part
