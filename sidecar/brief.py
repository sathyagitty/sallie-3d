"""Analysis brief schema: parse Claude's JSON, render it as the text the user sees and edits."""
import json
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

MAX_BRIEF_CHARS = 8000
_NAME = r"^[a-z][a-z0-9_]{0,39}$"
_COLOR = r"^#[0-9A-Fa-f]{6}$"


class BriefError(ValueError):
    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class View(_Strict):
    azimuth_deg: float = Field(ge=-180, le=180)
    elevation_deg: float = Field(ge=-89, le=89)
    projection: Literal["perspective", "orthographic"]
    fov_deg: float = Field(ge=10, le=90)


class BriefPart(_Strict):
    name: str = Field(pattern=_NAME)
    parent: Optional[str] = None
    shape: str = Field(max_length=160)
    size: list[float] = Field(min_length=3, max_length=3)
    center: list[float] = Field(min_length=3, max_length=3)
    pose: str = Field(max_length=160)
    color: str = Field(pattern=_COLOR)
    finish: str = Field(max_length=60)

    @field_validator("size")
    @classmethod
    def _size(cls, v):
        if any(not 0.001 <= x <= 2 for x in v):
            raise ValueError("size values must be in 0.001..2")
        return v

    @field_validator("center")
    @classmethod
    def _center(cls, v):
        if any(not -2 <= x <= 2 for x in v[:2]) or not -0.5 <= v[2] <= 2:
            raise ValueError("center x,y must be in -2..2 and z in -0.5..2")
        return v


class Brief(_Strict):
    subject: str = Field(min_length=1, max_length=200)
    view: View
    height_m: float = Field(ge=0.01, le=20)
    width_frac: float = Field(ge=0.05, le=5)
    depth_frac: float = Field(ge=0.05, le=5)
    parts: list[BriefPart] = Field(min_length=1, max_length=40)
    notes: list[str] = Field(default=[], max_length=10)

    @field_validator("notes")
    @classmethod
    def _notes(cls, v):
        if any(len(n) > 200 for n in v):
            raise ValueError("notes must be at most 200 characters each")
        return v


def parse_brief(obj):
    """Validate a brief from a dict or a JSON string (caller strips code fences)."""
    try:
        data = json.loads(obj) if isinstance(obj, str) else obj
        brief = Brief.model_validate(data)
    except (json.JSONDecodeError, ValidationError) as e:
        raise BriefError([f"invalid brief: {e}"])

    errors = []
    names = set()
    for p in brief.parts:
        if p.name in names:
            errors.append(f"duplicate part name: {p.name}")
        names.add(p.name)
    roots = [p.name for p in brief.parts if p.parent is None]
    if len(roots) != 1:
        errors.append(f"exactly one part must have parent null, got {len(roots)}")
    for p in brief.parts:
        if p.parent is not None and p.parent not in names:
            errors.append(f"{p.name}: parent '{p.parent}' does not exist")
    if not errors:
        by_name = {p.name: p for p in brief.parts}
        for p in brief.parts:
            seen = {p.name}
            cur = by_name.get(p.parent)
            while cur is not None:
                if cur.name in seen:
                    errors.append(f"{p.name}: parent cycle")
                    break
                seen.add(cur.name)
                cur = by_name.get(cur.parent)
    if errors:
        raise BriefError(errors)
    if len(render_brief(brief)) > MAX_BRIEF_CHARS:
        raise BriefError([f"rendered brief exceeds {MAX_BRIEF_CHARS} characters"])
    return brief


def _g(x):
    return f"{x:g}"


def render_brief(brief):
    """Deterministic plain-text form of a Brief."""
    v = brief.view
    lines = [
        f"Subject: {brief.subject}",
        f"Reference view: azimuth {_g(v.azimuth_deg)}, elevation {_g(v.elevation_deg)}, "
        f"{v.projection} fov {_g(v.fov_deg)}",
        f"Total height H = {brief.height_m:.2f} m; width {brief.width_frac:.2f} H; "
        f"depth {brief.depth_frac:.2f} H",
        "Axes: x right, y back, z up, base centre at origin, front faces -Y. "
        "Sizes (w x d x h) and centres are fractions of H.",
        "Parts:",
    ]
    for p in brief.parts:
        parent = p.parent if p.parent is not None else "root"
        s = "x".join(f"{x:.2f}" for x in p.size)
        c = ",".join(f"{x:.2f}" for x in p.center)
        fields = [p.shape, f"size {s}", f"centre {c}"]
        if p.pose:
            fields.append(f"pose: {p.pose}")
        fields.append(f"colour {p.color.upper()} ({p.finish})")
        lines.append(f"- {p.name} (parent {parent}): " + "; ".join(fields))
    if brief.notes:
        lines.append("Notes:")
        lines.extend(f"- {n}" for n in brief.notes)
    return "\n".join(lines)
