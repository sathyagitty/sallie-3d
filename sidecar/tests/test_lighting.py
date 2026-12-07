import copy
import json

import pytest

from sidecar.lighting import LightingError, parse_lighting

VALID = {
    "key": {"type": "AREA", "color": [1.0, 0.9, 0.8], "intensity": 1.2, "softness": 0.5},
    "fill": {"color": [0.7, 0.8, 1.0], "ratio": 0.3},
    "rim": {"color": [1, 1, 1], "ratio": 0.5},
    "world": {"color": [0.5, 0.5, 0.6], "strength": 0.4},
    "notes": "window light",
}


def spec():
    return copy.deepcopy(VALID)


def test_valid_dict_and_json_text():
    assert parse_lighting(spec())["key"]["type"] == "AREA"
    assert parse_lighting(json.dumps(VALID)) == parse_lighting(spec())


def test_rim_null_and_notes_optional():
    s = spec()
    s["rim"] = None
    del s["notes"]
    out = parse_lighting(s)
    assert out["rim"] is None and out["notes"] is None


def test_boundaries_accepted():
    s = spec()
    s["key"].update(type="SUN", intensity=0.1, softness=0.0)
    s["fill"]["ratio"] = 1.0
    s["rim"]["ratio"] = 2.0
    s["world"]["strength"] = 2.0
    s["key"]["color"] = [0, 0, 1]
    parse_lighting(s)


def mutate(fn):
    s = spec()
    fn(s)
    return s


BAD = {
    "extra_top": lambda s: s.update(extra=1),
    "extra_nested": lambda s: s["key"].update(direction=[0, 0, 1]),
    "missing_key": lambda s: s.pop("key"),
    "missing_world": lambda s: s.pop("world"),
    "missing_fill": lambda s: s.pop("fill"),
    "color_high": lambda s: s["key"].update(color=[1.1, 0, 0]),
    "color_negative": lambda s: s["fill"].update(color=[0, -0.1, 0]),
    "color_len": lambda s: s["world"].update(color=[0, 0]),
    "bad_type": lambda s: s["key"].update(type="SPOT"),
    "lower_type": lambda s: s["key"].update(type="area"),
    "string_number": lambda s: s["key"].update(intensity="1.0"),
    "string_channel": lambda s: s["key"].update(color=["1", 0, 0]),
    "bool_number": lambda s: s["key"].update(softness=True),
    "intensity_low": lambda s: s["key"].update(intensity=0.05),
    "intensity_high": lambda s: s["key"].update(intensity=5.1),
    "softness_high": lambda s: s["key"].update(softness=1.1),
    "fill_ratio_high": lambda s: s["fill"].update(ratio=1.5),
    "rim_ratio_high": lambda s: s["rim"].update(ratio=2.1),
    "world_strength_high": lambda s: s["world"].update(strength=2.5),
    "notes_long": lambda s: s.update(notes="x" * 201),
}


@pytest.mark.parametrize("name", list(BAD))
def test_rejected(name):
    with pytest.raises(LightingError) as e:
        parse_lighting(mutate(BAD[name]))
    assert e.value.errors


def test_bad_json_and_non_object():
    for bad in ("not json", "[1,2]", "null"):
        with pytest.raises(LightingError):
            parse_lighting(bad)
