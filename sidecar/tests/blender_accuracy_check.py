"""Headless check: blender --background --factory-startup --online-mode --python <this file>"""
import base64
import json
import sys
import tempfile
from pathlib import Path

import bpy

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from extension import client, operators  # noqa: E402

fails = []


def check(name, cond):
    print(("ok   " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


CODE = '''def build_body(collection, anchors=None):
    import bpy
    import bmesh
    mesh = bpy.data.meshes.new("body_mesh")
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=0.4)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new("body_obj", mesh)
    collection.objects.link(obj)
'''
MANIFEST = {"asset_id": "boxy", "parts": [
    {"part_id": "body", "parent": None, "attach_to": [], "anchor_points": {}, "bpy_code": CODE}]}

captured = []


class FakeJob:
    def __init__(self):
        self.tick = lambda: None  # like client.Job: a stored plain function
        bpy.app.timers.register(self.tick, first_interval=3600.0)  # never fires; makes the job look alive

    def cancel(self):
        if bpy.app.timers.is_registered(self.tick):
            bpy.app.timers.unregister(self.tick)


def fake_start_job(repo, body, handler, interval=0.1, path="/api/generate", *, content_type, terminal=None):
    captured.append({"path": path, "body": json.loads(body), "handler": handler, "type": content_type})
    return FakeJob()


client.start_job = fake_start_job

for _ in range(2):
    operators.register()
    operators.unregister()
operators.register()
check("register/unregister twice", hasattr(bpy.types.WindowManager, "sallie_self_check"))
wm = bpy.context.window_manager
check("self_check default True", wm.sallie_self_check is True)

tmp = Path(tempfile.mkdtemp())
png = tmp / "a.png"
img = bpy.data.images.new("t", 4, 4)
img.filepath_raw = str(png)
img.file_format = 'PNG'
img.save()
operators._repo_path = lambda: str(tmp)
check("stage_file", operators.stage_file(str(png)) is None)

# describe
wm.sallie_prompt = "a toy"
check("describe starts", operators.start_describe() is None)
c = captured[-1]
check("describe path", c["path"] == "/api/describe" and c["type"] == "application/json")
check("describe body", len(c["body"]["images"]) == 1 and c["body"]["instruction"] == "a toy")
c["handler"]("status", {"state": "analysing"})
check("status text", wm.sallie_status == "Sidecar: analysing")
view = {"azimuth_deg": 0, "elevation_deg": 8, "projection": "perspective", "fov_deg": 35}
c["handler"]("brief", {"job_id": "j", "cost_usd": 0.1, "brief": "Subject: box\nParts:\n- body", "view": view})
check("brief stored", operators.get_brief() == "Subject: box\nParts:\n- body")
check("view stored", json.loads(bpy.data.texts[operators.BRIEF_TEXT]["view"]) == view)
check("status ready", wm.sallie_status.startswith("Brief ready - review it, then Generate 3D"))
check("job slot freed", operators._active["job"] is None)

operators.set_brief("x" * 9000)
check("brief trimmed", len(operators.get_brief()) == 8000)
operators.set_brief("Subject: box\nParts:\n- body", view)

check("describe needs images", (operators.clear_tray(), operators.start_describe())[1] == "Stage a reference image first")
check("clear_tray keeps brief", operators.get_brief() != "")

# staging clears brief
check("restage", operators.stage_file(str(png)) is None)
check("staging clears brief", operators.get_brief() == "")
operators.set_brief("again")
operators.remove_staged(0)
check("removing clears brief", operators.get_brief() == "")
operators.set_brief("again")
operators.clear_brief()
check("clear_brief", bpy.data.texts.get(operators.BRIEF_TEXT) is None)

# generate with brief
operators.stage_file(str(png))
operators.set_brief("Subject: box", view)
check("generate starts", operators.start_generate((0, 0, 0), use_clipboard=False) is None)
c = captured[-1]
check("generate body", c["path"] == "/api/generate" and c["body"]["brief"] == "Subject: box"
      and c["body"]["describe"] is True and c["body"]["instruction"] == "a toy")
check("busy while running", operators.start_describe() == "A Sallie job is already running")

# no brief -> no brief key; brief then manifest events build
operators._drop_job()
operators.clear_brief()
operators.stage_file(str(png))
operators.start_generate((0, 0, 0), use_clipboard=False)
c = captured[-1]
check("generate without brief", "brief" not in c["body"] and c["body"]["describe"] is True)
c["handler"]("status", {"state": "analysing"})
check("analysing status", wm.sallie_status == "Sidecar: analysing")
c["handler"]("brief", {"job_id": "j", "cost_usd": 0.2, "brief": "Subject: boxy", "view": view})
check("brief event keeps job", operators._active["job"] is not None and operators.get_brief() == "Subject: boxy")
c["handler"]("status", {"state": "thinking"})
wm.sallie_self_check = False  # self-check cases follow below
c["handler"]("manifest", {"job_id": "j", "cost_usd": 0.3, "manifest": MANIFEST, "refine": True})
check("asset built", "boxy" in bpy.data.collections and len(bpy.data.collections["boxy"].all_objects) == 1)
check("costs summed", "$0.50" in wm.sallie_status)
check("job cleared, brief kept", operators._active["job"] is None and operators.get_brief() == "Subject: boxy")
check("tray cleared after success", operators.staged() == [])

# ---------------- self-check loop ----------------
from mathutils import Vector  # noqa: E402

from extension import print_animator  # noqa: E402

wm.sallie_self_check = True
print_animator.shutdown()  # the generate checks above left a bed behind
CAM_LIGHT = len([o for o in bpy.data.objects if o.type in {'CAMERA', 'LIGHT'}])


def body_code(size):
    return f"""def build_body(collection):
    import bpy
    import bmesh
    mesh = bpy.data.meshes.new("body_mesh")
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size={size})
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new("body_obj", mesh)
    collection.objects.link(obj)
    top = bpy.data.objects.new("top", None)
    top.location = (0, 0, {size} / 2)
    collection.objects.link(top)
"""


def lid_code(size):
    return f"""def build_lid(collection, anchors):
    import bpy
    import bmesh
    mesh = bpy.data.meshes.new("lid_mesh")
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size={size})
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new("lid_obj", mesh)
    obj.location = anchors["top"]
    collection.objects.link(obj)
"""


def pm(pid, parent, code, anchors, attach):
    return {"part_id": pid, "parent": parent, "attach_to": attach,
            "anchor_points": {a: None for a in anchors}, "bpy_code": code}


LID_OLD = lid_code(0.1)
BAD_LID = "def build_lid(collection, anchors):\n    import os\n"


def two_part(asset_id):
    return {"asset_id": asset_id, "parts": [pm("body", None, body_code(0.4), ["top"], []),
                                            pm("lid", "body", LID_OLD, [], ["top"])]}


def drive_reveal():
    fn = print_animator._timers.get("reveal")
    n = 0
    while fn is not None and fn() is not None and n < 500:
        n += 1
    return n


def start_case(asset_id, job_id, refine=True):
    """Stage a ref, set the brief, deliver the manifest event and play the reveal to its natural end."""
    for old in [c for c in bpy.data.collections if c.name.startswith("chk_")]:
        operators._remove_asset(old)
    operators.clear_tray()
    operators.stage_file(str(png))
    operators.set_brief("Subject: box", view)
    operators._run["cost"] = 0.0
    operators._handle("manifest", {"job_id": job_id, "cost_usd": 0.1, "manifest": two_part(asset_id),
                                   "refine": refine}, Vector((0, 0, 0)))
    pending = operators._check["active"], list(operators.staged()), wm.sallie_status
    drive_reveal()
    return pending


def lid_z():
    return bpy.data.objects["lid_obj"].location.z


def part_code(asset_id, pid):
    return next(c["bpy_code"] for c in bpy.data.collections[asset_id].children if c.get("part_id") == pid)


n_before = len(captured)
active, tray_then, status_then = start_case("chk_a", "ja")
check("manifest keeps tray while check pending", active and len(tray_then) == 1 and "self-check" in status_then)
check("busy while check", operators._busy_error() and operators.is_working())
r1 = captured[-1]
check("refine round 1 sent", len(captured) == n_before + 1 and r1["path"] == "/api/refine"
      and r1["type"] == "application/json" and wm.sallie_status == "Checking... round 1/2")
b = r1["body"]
check("refine body shape", set(b) == {"job_id", "round", "render", "brief", "parts"}
      and b["job_id"] == "ja" and b["round"] == 1 and b["brief"] == "Subject: box")
check("refine render is a png", base64.b64decode(b["render"])[:8] == b"\x89PNG\r\n\x1a\n"
      and (tmp / "workspace" / "checks" / "ja_1.png").is_file())
parts = {p["part_id"]: p for p in b["parts"]}
check("refine parts", set(parts) == {"body", "lid"} and parts["body"]["parent"] is None
      and parts["body"]["anchor_names"] == ["top"] and parts["body"]["attach_to"] == []
      and parts["lid"]["parent"] == "body" and parts["lid"]["attach_to"] == ["top"]
      and parts["lid"]["anchor_names"] == [] and parts["lid"]["bpy_code"] == LID_OLD)
check("job slot taken during refine", operators._active["job"] is not None)
check("reveal modifiers gone", not print_animator.is_active())
check("no temp camera/light left", len([o for o in bpy.data.objects if o.type in {'CAMERA', 'LIGHT'}]) == CAM_LIGHT)
check("lid at old anchor", abs(lid_z() - 0.2) < 1e-6)

# round 1: patch only the parent -> child rebuilt on the new anchor (z = 0.4) from its stored code
patch1 = {"job_id": "ja", "round": 1, "cost_usd": 0.05, "match": False, "issues": ["too small"],
          "parts": [pm("body", None, body_code(0.8), ["top"], [])]}
r1["handler"]("status", {"state": "checking", "round": 1})
check("refine status keeps text", wm.sallie_status == "Checking... round 1/2")
r1["handler"]("patch", patch1)
check("patch moved child", abs(lid_z() - 0.4) < 1e-6 and part_code("chk_a", "body") == body_code(0.8)
      and part_code("chk_a", "lid") == LID_OLD)
check("patch has no reveal", not print_animator.is_active())
check("round 1 status", "Round 1: patched body" in wm.sallie_status and operators._active["job"] is None)
check("check goes on", operators._check["active"] and operators._check["timer"] is not None)
timer = operators._check["timer"]
check("next round timer registered", bpy.app.timers.is_registered(timer))
bpy.app.timers.unregister(timer)
timer()  # timers do not fire headless
r2 = captured[-1]
check("round 2 sent", r2 is not r1 and r2["body"]["round"] == 2 and wm.sallie_status == "Checking... round 2/2"
      and (tmp / "workspace" / "checks" / "ja_2.png").is_file())
check("round 2 sees patched code", {p["part_id"]: p for p in r2["body"]["parts"]}["body"]["bpy_code"] == body_code(0.8))

# round 2: failing lid patch keeps the old lid + its code; the loop ends after round 2
patch2 = {"job_id": "ja", "round": 2, "cost_usd": 0.05, "match": False, "issues": ["lid"],
          "parts": [pm("lid", "body", BAD_LID, [], ["top"])]}
r2["handler"]("patch", patch2)
check("failed part keeps old part and code", part_code("chk_a", "lid") == LID_OLD and abs(lid_z() - 0.4) < 1e-6
      and len(bpy.data.collections["chk_a"].all_objects) == 3)
check("failure listed", "kept old" in wm.sallie_status and "lid" in wm.sallie_status)
check("round 2 ends loop", not operators._check["active"] and operators._busy_error() is None
      and operators.staged() == [] and len(captured) == n_before + 2)
check("final status has built msg and cost", "Built chk_a" in wm.sallie_status and "$0.20" in wm.sallie_status)
check("asset kept", "chk_a" in bpy.data.collections)

# parent + child patched together, child code updated before the parent swap
start_case("chk_b", "jb")
r = captured[-1]
both = [pm("body", None, body_code(0.6), ["top"], []), pm("lid", "body", lid_code(0.3), [], ["top"])]
r["handler"]("patch", {"job_id": "jb", "round": 1, "cost_usd": 0, "match": False, "issues": [], "parts": both})
lid_obj = bpy.data.objects["lid_obj"]
check("child patched with parent", part_code("chk_b", "lid") == lid_code(0.3) and abs(lid_z() - 0.3) < 1e-6
      and abs(lid_obj.dimensions.x - 0.3) < 1e-6 and "body" in wm.sallie_status and "lid" in wm.sallie_status)
operators.cancel_job()

# failing parent patch: parent and the patched child keep old parts and old code
start_case("chk_c", "jc")
r = captured[-1]
bad_parent = [pm("body", None, "def build_body(collection):\n    import os\n", ["top"], []),
              pm("lid", "body", lid_code(0.3), [], ["top"])]
r["handler"]("patch", {"job_id": "jc", "round": 1, "cost_usd": 0, "match": False, "issues": [], "parts": bad_parent})
check("failed parent keeps all", part_code("chk_c", "body") == body_code(0.4) and part_code("chk_c", "lid") == LID_OLD
      and abs(lid_z() - 0.2) < 1e-6)
check("nothing applied ends loop", not operators._check["active"] and "patched nothing" in wm.sallie_status)

# tray is locked while a self-check runs
start_case("chk_c2", "jc2")
check("stage blocked in check", operators.stage_file(str(png)) is not None
      and operators.remove_staged(0) is not None and len(operators.staged()) == 1)
operators.cancel_job()

# match stops early
start_case("chk_d", "jd")
n = len(captured)
captured[-1]["handler"]("patch", {"job_id": "jd", "round": 1, "cost_usd": 0.05, "match": True, "issues": [], "parts": []})
check("match ends loop", not operators._check["active"] and len(captured) == n and operators.staged() == []
      and "matches" in wm.sallie_status and "$0.15" in wm.sallie_status and operators._active["job"] is None)

# no parts ends the loop too
start_case("chk_e", "je")
captured[-1]["handler"]("patch", {"job_id": "je", "round": 1, "cost_usd": 0, "match": False, "issues": ["x"], "parts": []})
check("no parts ends loop", not operators._check["active"] and "no changes" in wm.sallie_status)

# refine error leaves the asset intact
start_case("chk_f", "jf")
captured[-1]["handler"]("error", {"message": "round already attempted"})
check("refine error ends loop", not operators._check["active"] and operators.staged() == []
      and "round already attempted" in wm.sallie_status and operators._busy_error() is None)
check("refine error keeps asset", len(bpy.data.collections["chk_f"].all_objects) == 3
      and part_code("chk_f", "lid") == LID_OLD)

# cancel mid-check
start_case("chk_g", "jg")
r = captured[-1]
job = operators._active["job"]
operators.cancel_job()
check("cancel clears state", not operators._check["active"] and operators._active["job"] is None
      and wm.sallie_status == "Cancelled" and operators.staged() == [] and not operators.is_working())
check("cancel cancelled the job", not bpy.app.timers.is_registered(job.tick))
r["handler"]("patch", {"job_id": "jg", "round": 1, "cost_usd": 0, "match": False, "issues": [],
                       "parts": [pm("body", None, body_code(0.8), ["top"], [])]})
check("late event ignored", part_code("chk_g", "body") == body_code(0.4) and wm.sallie_status == "Cancelled")
check("cancel keeps asset", len(bpy.data.collections["chk_g"].all_objects) == 3)

# cancel while the reveal still runs (check pending), and load_pre / unregister stop the loop
operators.clear_tray()
operators.stage_file(str(png))
operators._handle("manifest", {"job_id": "jh", "cost_usd": 0, "manifest": two_part("chk_h"), "refine": True},
                  Vector((0, 0, 0)))
check("cancel visible while reveal runs", operators.is_working())
operators.cancel_job()
print_animator.finish()
check("cancel before reveal ends", not operators.is_working() and operators.staged() == [])
start_case("chk_i", "ji")
operators._on_load_pre()
check("load_pre stops loop", not operators._check["active"] and operators._busy_error() is None)

# self-check off / no refine flag: tray cleared at manifest, no refine call
for flag_on, refine in ((False, True), (True, False)):
    wm.sallie_self_check = flag_on
    n = len(captured)
    start_case(f"chk_j{int(flag_on)}", "jj", refine=refine)
    check(f"no check (self_check={flag_on}, refine={refine})", len(captured) == n and operators.staged() == []
          and not operators._check["active"])
wm.sallie_self_check = True

# reveal on_done: natural completion only
calls = []
coll = bpy.data.collections["chk_j1"]
print_animator.start_reveal(coll, on_done=lambda: calls.append(1))
print_animator.finish()
check("on_done not called by finish()", calls == [] and not print_animator.is_active())
print_animator.start_reveal(coll, on_done=lambda: calls.append(2))
print_animator.shutdown()
check("on_done not called by shutdown()", calls == [])
print_animator.start_reveal(coll, on_done=lambda: calls.append(3))
check("on_done waits for the animation", calls == [])
drive_reveal()
check("on_done after natural completion", calls == [3] and not print_animator.is_active())
empty = bpy.data.collections.new("empty_reveal")
check("on_done at once with nothing to reveal",
      print_animator.start_reveal(empty, on_done=lambda: calls.append(4)) is False and calls == [3, 4])
bpy.data.collections.remove(empty)

check("no temp camera/light at end", len([o for o in bpy.data.objects if o.type in {'CAMERA', 'LIGHT'}]) == CAM_LIGHT
      and set(bpy.data.cameras.keys()) <= {"Camera"} and set(bpy.data.lights.keys()) <= {"Light"})
check("cancel operator registered", hasattr(bpy.types, "SALLIE_OT_cancel_job"))


operators.unregister()
print("ALL OK" if not fails else f"FAILED: {fails}")
sys.exit(1 if fails else 0)
