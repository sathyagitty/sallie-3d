"""Lighting spec schema: strict validation of the model's JSON-only lighting estimate."""
import json
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, ValidationError

Number = StrictInt | StrictFloat
Channel = Annotated[Number, Field(ge=0.0, le=1.0)]
Color = Annotated[list[Channel], Field(min_length=3, max_length=3)]


class LightingError(ValueError):
    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Key(_Strict):
    type: Literal["AREA", "SUN"]
    color: Color
    intensity: Annotated[Number, Field(ge=0.1, le=5.0)]
    softness: Annotated[Number, Field(ge=0.0, le=1.0)]


class Fill(_Strict):
    color: Color
    ratio: Annotated[Number, Field(ge=0.0, le=1.0)]


class Rim(_Strict):
    color: Color
    ratio: Annotated[Number, Field(ge=0.0, le=2.0)]


class World(_Strict):
    color: Color
    strength: Annotated[Number, Field(ge=0.0, le=2.0)]


class LightingSpec(_Strict):
    key: Key
    fill: Fill
    rim: Optional[Rim] = None
    world: World
    notes: Optional[Annotated[str, Field(max_length=200)]] = None


def parse_lighting(obj):
    """Validate a lighting spec (dict or JSON text); return a normalized dict or raise LightingError."""
    try:
        if isinstance(obj, str):
            obj = json.loads(obj)
        return LightingSpec.model_validate(obj).model_dump()
    except (json.JSONDecodeError, ValidationError) as e:
        raise LightingError([f"invalid lighting: {e}"])
