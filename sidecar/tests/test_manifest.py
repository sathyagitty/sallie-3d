import copy
import json

import pytest

from sidecar.manifest import ManifestError, parse_manifest

BODY = '''
def build_mug_body(collection):
    import bpy
    mesh = bpy.data.meshes.new("body")
    obj = bpy.data.objects.new("body", mesh)
    collection.objects.link(obj)
    return obj
'''
HANDLE = '''
def build_mug_handle(collection, anchors):
    import bpy
    mesh = bpy.data.meshes.new("handle")
    obj = bpy.data.objects.new("handle", mesh)
    collection.objects.link(obj)
    return obj
'''
VALID = {
    "asset_id": "ceramic_mug_01",
    "parts": [
        {"part_id": "mug_body", "parent": None,
         "anchor_points": {"handle_top": [0.045, 0.0, 0.075], "handle_bottom": None},
         "material": "matte_ceramic_white", "bpy_code": BODY},
        {"part_id": "mug_handle", "parent": "mug_body",
         "attach_to": ["handle_top", "handle_bottom"],
         "material": "matte_ceramic_white", "bpy_code": HANDLE},
    ],
}


def run(mutate=None):
    d = copy.deepcopy(VALID)
    if mutate:
        mutate(d)
    return parse_manifest(json.dumps(d))


def fails(mutate, fragment):
    with pytest.raises(ManifestError) as e:
        run(mutate)
    assert fragment in str(e.value)


def test_valid():
    m = run()
    assert [p.part_id for p in m.parts] == ["mug_body", "mug_handle"]


def test_bad_json():
    with pytest.raises(ManifestError):
        parse_manifest("{nope")


def test_missing_field():
    fails(lambda d: d["parts"][0].pop("material"), "invalid manifest")


def test_duplicate_part_id():
    def m(d):
        d["parts"][1]["part_id"] = "mug_body"
    fails(m, "duplicate part_id")


def test_missing_parent():
    fails(lambda d: d["parts"][1].update(parent="ghost"), "parent 'ghost'")


def test_bad_attach_to():
    fails(lambda d: d["parts"][1].update(attach_to=["nope"]), "attach_to 'nope'")


def test_wrong_function_name():
    fails(lambda d: d["parts"][1].update(bpy_code=HANDLE.replace("build_mug_handle", "build_other")),
          "mug_handle:")


def test_sandbox_violation():
    fails(lambda d: d["parts"][0].update(bpy_code=BODY.replace("return obj", "open('x')")),
          "mug_body:")


def test_self_parent():
    fails(lambda d: d["parts"][0].update(parent="mug_body"), "parent cycle")


def test_parent_cycle():
    fails(lambda d: d["parts"][0].update(parent="mug_handle"), "parent cycle")
