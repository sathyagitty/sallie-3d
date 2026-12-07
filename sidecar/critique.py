"""Critique patch schema: validate Claude's proposed part rewrites against the current asset."""
import json

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from sidecar.manifest import ManifestError, Part, func_arity, parse_part

MAX_PATCH_PARTS = 12
MAX_ISSUES = 10


class PatchError(ValueError):
    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


class Patch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    match: bool
    issues: list[str] = Field(default=[], max_length=MAX_ISSUES)
    parts: list[Part] = Field(default=[], max_length=MAX_PATCH_PARTS)


def parse_patch(obj, current_parts):
    """Validate a patch (dict or JSON string) against current_parts
    [{part_id, parent, attach_to, anchor_names, bpy_code}]."""
    try:
        data = json.loads(obj) if isinstance(obj, str) else obj
        patch = Patch.model_validate(data)
    except (json.JSONDecodeError, ValidationError) as e:
        raise PatchError([f"invalid patch: {e}"])

    errors = []
    if any(len(i) > 200 for i in patch.issues):
        errors.append("issues must be at most 200 characters each")
    if patch.match and patch.parts:
        errors.append("match=true requires parts to be empty")
    current = {p["part_id"]: p for p in current_parts}
    seen = set()
    for part in patch.parts:
        pid = part.part_id
        if pid in seen:
            errors.append(f"duplicate part_id: {pid}")
            continue
        seen.add(pid)
        cur = current.get(pid)
        if cur is None:
            errors.append(f"unknown part_id: {pid}")
            continue
        if part.parent != cur["parent"]:
            errors.append(f"{pid}: parent must stay {cur['parent']!r}")
        if part.attach_to != list(cur["attach_to"]):
            errors.append(f"{pid}: attach_to must stay {list(cur['attach_to'])!r}")
        if set(part.anchor_points) != set(cur["anchor_names"]):
            errors.append(f"{pid}: anchor_points keys must stay {sorted(cur['anchor_names'])!r}")
        arity = func_arity(cur["bpy_code"], f"build_{pid}")
        if arity is None:
            arity = 1 if cur["parent"] is None else 2
        try:
            parse_part(part.model_dump_json(), pid, set(cur["attach_to"]), arity)
        except ManifestError as e:
            errors.extend(f"{pid}: {m}" for m in e.errors)
    if errors:
        raise PatchError(errors)
    return patch
