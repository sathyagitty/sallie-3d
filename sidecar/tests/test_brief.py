import copy
import json

import pytest

from sidecar.brief import MAX_BRIEF_CHARS, BriefError, parse_brief, render_brief

VALID = {
    "subject": "chibi Santa holding an ice cream cone",
    "view": {"azimuth_deg": 0, "elevation_deg": 8, "projection": "perspective", "fov_deg": 35},
    "height_m": 0.3,
    "width_frac": 0.8,
    "depth_frac": 0.6,
    "parts": [
        {"name": "body", "parent": None, "shape": "pear-shaped torso", "size": [0.6, 0.5, 0.5],
         "center": [0, 0, 0.25], "pose": "", "color": "#D4202A", "finish": "felt"},
        {"name": "head", "parent": "body", "shape": "round, slightly wide",
         "size": [0.46, 0.42, 0.4], "center": [0, 0, 0.58],
         "pose": "", "color": "#F4C7A1", "finish": "matte skin"},
        {"name": "left_arm", "parent": "body", "shape": "tapered capsule",
         "size": [0.12, 0.12, 0.3], "center": [0.3, 0, 0.4],
         "pose": "upper arm raised 60 deg forward, hand at shoulder height",
         "color": "#D4202A", "finish": "felt"},
    ],
    "notes": ["head+hat = 55% of H"],
}

SNAPSHOT = """Subject: chibi Santa holding an ice cream cone
Reference view: azimuth 0, elevation 8, perspective fov 35
Total height H = 0.30 m; width 0.80 H; depth 0.60 H
Axes: x right, y back, z up, base centre at origin, front faces -Y. Sizes (w x d x h) and centres are fractions of H.
Parts:
- body (parent root): pear-shaped torso; size 0.60x0.50x0.50; centre 0.00,0.00,0.25; colour #D4202A (felt)
- head (parent body): round, slightly wide; size 0.46x0.42x0.40; centre 0.00,0.00,0.58; colour #F4C7A1 (matte skin)
- left_arm (parent body): tapered capsule; size 0.12x0.12x0.30; centre 0.30,0.00,0.40; pose: upper arm raised 60 deg forward, hand at shoulder height; colour #D4202A (felt)
Notes:
- head+hat = 55% of H"""


def run(mutate=None):
    d = copy.deepcopy(VALID)
    if mutate:
        mutate(d)
    return parse_brief(d)


def fails(mutate, fragment=""):
    with pytest.raises(BriefError) as e:
        run(mutate)
    assert fragment in str(e.value)


def test_valid_and_render_snapshot():
    assert render_brief(run()) == SNAPSHOT


def test_string_input():
    assert parse_brief(json.dumps(VALID)).subject == VALID["subject"]
    with pytest.raises(BriefError):
        parse_brief("{nope")


def test_extra_key():
    fails(lambda d: d.update(extra=1), "extra")
    fails(lambda d: d["parts"][0].update(extra=1), "extra")


def test_bad_colour():
    fails(lambda d: d["parts"][0].update(color="red"), "color")
    fails(lambda d: d["parts"][0].update(color="#12345"), "color")


def test_size_out_of_range():
    fails(lambda d: d["parts"][0].update(size=[0.0001, 0.5, 0.5]), "size")
    fails(lambda d: d["parts"][0].update(size=[0.5, 2.5, 0.5]), "size")


def test_center_out_of_range():
    fails(lambda d: d["parts"][0].update(center=[3, 0, 0]), "center")
    fails(lambda d: d["parts"][0].update(center=[0, 0, -1]), "center")


def test_view_out_of_range():
    fails(lambda d: d["view"].update(elevation_deg=90), "elevation")
    fails(lambda d: d.update(height_m=0.001), "height")


def test_bad_part_name():
    fails(lambda d: d["parts"][1].update(name="Head"), "name")


def test_two_roots():
    fails(lambda d: d["parts"][1].update(parent=None), "exactly one")


def test_no_root_cycle():
    def m(d):
        d["parts"][0]["parent"] = "head"
    fails(m, "exactly one")


def test_unknown_parent():
    fails(lambda d: d["parts"][1].update(parent="ghost"), "parent 'ghost'")


def test_duplicate_name():
    fails(lambda d: d["parts"][2].update(name="head"), "duplicate part name")


def test_parent_cycle():
    def m(d):
        d["parts"].append(dict(d["parts"][1], name="a", parent="b"))
        d["parts"].append(dict(d["parts"][1], name="b", parent="a"))
    fails(m, "cycle")


def test_empty_parts_and_too_many():
    fails(lambda d: d.update(parts=[]), "parts")
    fails(lambda d: d.update(notes=["x"] * 11), "notes")
    fails(lambda d: d.update(notes=["x" * 201]), "notes")


def test_forty_part_brief_fits():
    def m(d):
        d["parts"] = [d["parts"][0]] + [
            dict(d["parts"][2], name=f"part_{i}", parent="body", shape="s" * 40,
                 pose="p" * 20, finish="f" * 15) for i in range(39)]
    brief = run(m)
    assert len(brief.parts) == 40
    assert len(render_brief(brief)) <= MAX_BRIEF_CHARS


def test_oversized_render_rejected():
    def m(d):
        d["parts"] = [d["parts"][0]] + [
            dict(d["parts"][2], name=f"part_{i}", parent="body", shape="s" * 160,
                 pose="p" * 160, finish="f" * 60) for i in range(39)]
    fails(m, "exceeds")
