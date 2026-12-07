import copy

import pytest

from sidecar.critique import PatchError, parse_patch

ROOT = '''
def build_body(collection):
    import bpy
    mesh = bpy.data.meshes.new("body")
    obj = bpy.data.objects.new("body", mesh)
    collection.objects.link(obj)
    return obj
'''
ARM = '''
def build_arm(collection, anchors):
    import bpy
    mesh = bpy.data.meshes.new("arm")
    obj = bpy.data.objects.new("arm", mesh)
    collection.objects.link(obj)
    return obj
'''
CURRENT = [
    {"part_id": "body", "parent": None, "attach_to": [], "anchor_names": ["shoulder"],
     "bpy_code": ROOT},
    {"part_id": "arm", "parent": "body", "attach_to": ["shoulder"], "anchor_names": [],
     "bpy_code": ARM},
]
ARM_PART = {"part_id": "arm", "parent": "body", "anchor_points": {}, "attach_to": ["shoulder"],
            "material": "red", "bpy_code": ARM.replace('"arm", mesh', '"arm2", mesh')}
BODY_PART = {"part_id": "body", "parent": None, "anchor_points": {"shoulder": None},
             "attach_to": [], "material": "red", "bpy_code": ROOT}


def run(patch):
    return parse_patch(copy.deepcopy(patch), CURRENT)


def fails(patch, fragment):
    with pytest.raises(PatchError) as e:
        run(patch)
    assert fragment in str(e.value)


def test_valid_patch():
    p = run({"match": False, "issues": ["arm too low"], "parts": [ARM_PART, BODY_PART]})
    assert [x.part_id for x in p.parts] == ["arm", "body"]


def test_valid_json_string_and_match():
    import json
    assert parse_patch(json.dumps({"match": True, "issues": [], "parts": []}), CURRENT).match
    assert not parse_patch({"match": False, "issues": ["x"], "parts": []}, CURRENT).parts


def test_bad_json_and_extra_key():
    with pytest.raises(PatchError):
        parse_patch("{nope", CURRENT)
    fails({"match": False, "extra": 1}, "extra")


def test_renamed_part():
    fails({"match": False, "parts": [dict(ARM_PART, part_id="arm_new")]}, "unknown part_id")


def test_changed_parent():
    fails({"match": False, "parts": [dict(ARM_PART, parent=None)]}, "parent must stay")


def test_changed_attach_to():
    fails({"match": False, "parts": [dict(ARM_PART, attach_to=[])]}, "attach_to must stay")


def test_changed_anchor_names():
    fails({"match": False, "parts": [dict(BODY_PART, anchor_points={"neck": None})]},
          "anchor_points keys")


def test_wrong_arity():
    code = ARM.replace("(collection, anchors)", "(collection)")
    fails({"match": False, "parts": [dict(ARM_PART, bpy_code=code)]}, "must take 2 parameters")


def test_sandbox_violation():
    code = ARM.replace("return obj", "import os\n    return obj")
    fails({"match": False, "parts": [dict(ARM_PART, bpy_code=code)]}, "arm:")


def test_match_true_with_parts():
    fails({"match": True, "parts": [ARM_PART]}, "match=true")


def test_duplicate_part():
    fails({"match": False, "parts": [ARM_PART, ARM_PART]}, "duplicate part_id")


def test_too_many_parts_and_issues():
    fails({"match": False, "parts": [ARM_PART] * 13}, "parts")
    fails({"match": False, "issues": ["x"] * 11}, "issues")
    fails({"match": False, "issues": ["x" * 201]}, "200")
