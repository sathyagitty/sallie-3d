"""Generate 3D operator: clipboard -> sidecar job -> build parts -> print reveal."""
from pathlib import Path

import base64
import json
import re
import shutil
import textwrap
import uuid

import bpy
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, CollectionProperty, FloatProperty, IntProperty, StringProperty
from bpy_extras.io_utils import ImportHelper
from mathutils import Vector

from . import builder, client, clipboard, lighting, part_manager, print_animator, self_check

_REPO_ROOT = Path(__file__).resolve().parent.parent
_active = {"job": None, "bed": None}
_pick_window = {"window": None}  # window opened by Pick Light; closed when the pick ends
MAX_STAGED = 4
_tray = []  # staged screenshots: {"name": bpy image name, "path": png file}
BRIEF_TEXT = "Sallie Brief"
MAX_BRIEF_CHARS = 8000
BRIEF_PREVIEW_LINES = 8
_run = {"cost": 0.0}  # summed cost_usd of the running generate job (brief + manifest + refine events)
MAX_CHECK_ROUNDS = 2
DEFAULT_VIEW = {"azimuth_deg": 0, "elevation_deg": 0, "projection": "perspective", "fov_deg": 35}
_check = {"active": False}  # self-check loop: job_id, asset, round, view, aspect, built_msg, timer


def get_brief():
    text = bpy.data.texts.get(BRIEF_TEXT)
    return text.as_string().strip() if text is not None else ""


def set_brief(text, view=None):
    """Store the build brief in the 'Sallie Brief' Text (trimmed) with the view JSON as a custom prop."""
    block = bpy.data.texts.get(BRIEF_TEXT) or bpy.data.texts.new(BRIEF_TEXT)
    block.clear()
    block.write(text.strip()[:MAX_BRIEF_CHARS])
    block["view"] = json.dumps(view) if view is not None else ""


def clear_brief():
    block = bpy.data.texts.get(BRIEF_TEXT)
    if block is not None:
        bpy.data.texts.remove(block)


def _repo_path():
    prefs = bpy.context.preferences.addons.get(__package__)
    path = prefs.preferences.repo_path if prefs else ""
    return bpy.path.abspath(path) if path else str(_REPO_ROOT)


def _set_status(text):
    print(f"[Sallie] {text}")
    wm = bpy.context.window_manager
    if wm is not None:
        wm.sallie_status = text
        for window in wm.windows:
            for area in window.screen.areas:
                if area.type == 'VIEW_3D':
                    area.tag_redraw()


def _remove_staged(entry):
    img = bpy.data.images.get(entry["name"])
    if img is not None:
        bpy.data.images.remove(img)
    try:
        Path(entry["path"]).unlink()
    except OSError:
        pass
    if entry in _tray:
        _tray.remove(entry)
    wm = bpy.context.window_manager
    if wm is not None and getattr(wm, "sallie_light_image", None) == entry["path"]:
        wm.sallie_light_picked = False


def clear_tray():
    for entry in list(_tray):
        _remove_staged(entry)


def staged():
    return list(_tray)


def _busy_error():
    """Error text if Sallie cannot start a job now (offline or the single job slot is taken), else None."""
    if not bpy.app.online_access:
        return "Online access is disabled in Blender preferences (System > Network)"
    job = _active["job"]
    if job is not None and not bpy.app.timers.is_registered(job.tick):
        _drop_job()  # timer was dropped (e.g. file load): job is dead
        job = None
    if job is not None:
        return "A Sallie job is already running"
    return _check_error()


def _check_error():
    """Error text while a self-check is running (it reads the tray and brief), else None."""
    return "A Sallie self-check is running" if _check["active"] else None


def remove_staged(index):
    """Remove staged image `index`. Returns an error string or None."""
    error = _check_error()
    if error:
        return error
    if 0 <= index < len(_tray):
        _remove_staged(_tray[index])
        clear_brief()  # the brief describes the old tray
    return None


def stage_file(png_path):
    """Copy a PNG into the tray (workspace/refs). Returns an error string or None."""
    error = _check_error()
    if error:
        return error
    if len(_tray) >= MAX_STAGED:
        return f"tray is full (max {MAX_STAGED} screenshots)"
    refs = Path(_repo_path()) / "workspace" / "refs"
    dest = refs / f"{uuid.uuid4().hex}.png"
    try:
        refs.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(png_path, dest)
        _stage_png(dest)
    except Exception as e:
        return f"{type(e).__name__}: {e}"
    return None


def set_light_point(index, u, v):
    """Set the light point on staged image `index` at UV (u, v). Returns an error string or None."""
    if not 0 <= index < len(_tray):
        return "No such staged image"
    if not (0.0 <= u <= 1.0 and 0.0 <= v <= 1.0):
        return "Light point must be inside the image (u, v in 0..1)"
    wm = bpy.context.window_manager
    wm.sallie_light_u, wm.sallie_light_v = u, v
    wm.sallie_light_image = _tray[index]["path"]
    wm.sallie_light_picked = True
    return None


def _stage_clipboard():
    """Grab the clipboard image into workspace/refs and stage it. Raises ClipboardError/OSError."""
    error = _check_error()
    if error:
        raise OSError(error)
    if len(_tray) >= MAX_STAGED:
        raise OSError(f"tray is full (max {MAX_STAGED} screenshots)")
    repo = Path(_repo_path())
    src = clipboard.grab_image(str(repo / "workspace"))
    refs = repo / "workspace" / "refs"
    refs.mkdir(parents=True, exist_ok=True)
    dest = refs / f"{uuid.uuid4().hex}.png"
    shutil.copyfile(src, dest)
    _stage_png(dest)


def _stage_png(dest):
    """Load a PNG already in workspace/refs and add it to the tray (removes the file on failure)."""
    img = None
    try:
        img = bpy.data.images.load(str(dest))
        img.preview_ensure()
    except Exception:
        if img is not None:
            bpy.data.images.remove(img)
        dest.unlink(missing_ok=True)
        raise
    _tray.append({"name": img.name, "path": str(dest)})
    clear_brief()  # the brief describes the old tray


def _staged_b64():
    return [base64.b64encode(Path(e["path"]).read_bytes()).decode("ascii") for e in _tray]


def draw_brief_section(layout, wm):
    """Describe button, first lines of the brief with Edit/Clear, and the self-check toggle."""
    layout.operator("sallie.describe", icon='VIEWZOOM')
    brief = get_brief()
    if brief:
        box = layout.box()
        lines = []
        for raw in brief.splitlines():
            lines.extend(textwrap.wrap(raw, 44) or [""])
        for line in lines[:BRIEF_PREVIEW_LINES]:
            box.label(text=line)
        if len(lines) > BRIEF_PREVIEW_LINES:
            box.label(text=f"... (+{len(lines) - BRIEF_PREVIEW_LINES} more lines)")
        row = layout.row(align=True)
        row.operator("sallie.edit_brief", icon='TEXT')
        row.operator("sallie.clear_brief", icon='X')
    layout.prop(wm, "sallie_self_check", text="Self-check (2 rounds)")


def _draw_prompt_dialog(layout, wm, empty_text, show_brief=False):
    """Body of the Paste/Swap popup: staged thumbnails (or a note) and the shared prompt box."""
    shown = False
    for entry in _tray:
        img = bpy.data.images.get(entry["name"])
        if img is not None:
            layout.template_icon(icon_value=img.preview_ensure().icon_id, scale=5.0)
            shown = True
    if not shown:
        layout.label(text=empty_text)
    row = layout.row(align=True)
    row.operator("sallie.add_screenshot", icon='IMAGE_DATA')
    row.operator("sallie.add_image_file", icon='FILEBROWSER')
    layout.prop(wm, "sallie_prompt", text="Prompt")
    if show_brief:
        draw_brief_section(layout, wm)


def _hide_bed():
    bed, _active["bed"] = _active["bed"], None
    if bed is not None:
        print_animator.hide_print_bed(bed)


def is_working():
    """True while a Sallie job or self-check runs (the Cancel button is shown)."""
    return _active["job"] is not None or _check["active"]


def _drop_job():
    job, _active["job"] = _active["job"], None
    if job is not None:
        job.cancel()
    _active["bed"] = None  # stale after a file load; datablocks are gone or orphaned


def _reset_pick():
    """Close a pending Pick Light window and clear the pick header text."""
    _close_pick_window()
    wm = bpy.context.window_manager
    if wm is None:
        return
    for window in wm.windows:
        for area in window.screen.areas:
            if area.type == 'IMAGE_EDITOR':
                area.header_text_set(None)


@persistent
def _on_load_pre(*_):
    _drop_job()
    _stop_check()
    _reset_pick()
    wm = bpy.context.window_manager
    if wm is not None and hasattr(wm, "sallie_light_picked"):
        wm.sallie_light_picked = False
    _tray.clear()  # the images vanish with the old file; files stay in workspace/refs


def _ordered_parts(parts):
    """Parents before children (manifest is already cycle-checked by the sidecar)."""
    ordered, seen = [], set()
    by_id = {p["part_id"]: p for p in parts}

    def visit(part):
        if part["part_id"] in seen:
            return
        seen.add(part["part_id"])
        parent = by_id.get(part.get("parent"))
        if parent is not None:
            visit(parent)
        ordered.append(part)

    for p in parts:
        visit(p)
    return ordered


def _remove_asset(asset):
    """Remove the asset collection tree with its objects and meshes."""
    for obj in list(asset.all_objects):
        data = obj.data
        bpy.data.objects.remove(obj)
        if isinstance(data, bpy.types.Mesh) and data.users == 0:
            bpy.data.meshes.remove(data)
    for child in list(asset.children_recursive):
        bpy.data.collections.remove(child)
    rig_name = asset.name + "_lighting"
    bpy.data.collections.remove(asset)
    lighting.remove_rig(rig_name)


def _build_manifest(manifest, location, job_id="", on_done=None):
    asset = bpy.data.collections.new(manifest["asset_id"])
    bpy.context.scene.collection.children.link(asset)
    asset["asset_id"] = manifest["asset_id"]
    asset["sallie_offset"] = list(location)  # root-part swaps rebuild at the origin and shift by this
    try:
        results, errors = {}, []  # part_id -> anchors for built parts
        for part in _ordered_parts(manifest["parts"]):
            pid, parent = part["part_id"], part.get("parent")
            anchors = {}
            if parent is not None:
                if parent not in results:
                    errors.append(f"part {pid} skipped: parent {parent} was not built")
                    continue
                missing = [n for n in part.get("attach_to", []) if n not in results[parent]]
                if missing:
                    errors.append(f"part {pid} skipped: parent {parent} has no anchor(s) {', '.join(missing)}")
                    continue
                anchors = {n: results[parent][n] for n in part.get("attach_to", [])}
            try:
                results[pid] = builder.build_part(part, asset, anchors)
                part_manager.tag_part(asset, asset.children[-1], part, job_id)
            except builder.BuildError as e:
                errors.append(str(e))
        # parts are built at the origin so anchors stay consistent; move the whole asset to the cursor
        for obj in asset.all_objects:
            if obj.parent is None:
                obj.location += location
                obj["sallie_home"] = list(obj.location)  # root swaps measure later user moves against this
        bpy.context.view_layer.update()
        if not results:
            raise RuntimeError("no part could be built: " + "; ".join(errors))
        print_animator.start_reveal(asset, on_done=(lambda: on_done(asset)) if on_done else None)
    except Exception:
        _remove_asset(asset)
        raise
    return asset, results, errors


def _handle(event, data, location):
    if event == "status":
        _set_status(f"Sidecar: {data.get('state', '')}")
        return
    if event == "brief":
        _run["cost"] += data.get("cost_usd") or 0.0
        set_brief(data.get("brief", ""), data.get("view"))
        _set_status("Sidecar: brief ready, building")
        return
    _active["job"] = None
    _hide_bed()
    if event == "error":
        _set_status(f"Error: {data.get('message', 'unknown error')}")
    elif event == "manifest":
        _run["cost"] += data.get("cost_usd") or 0.0
        wm = bpy.context.window_manager
        checking = bool(data.get("refine")) and wm.sallie_self_check and bool(_tray)
        gate = {"asset": None, "fired": False}
        if checking:
            _begin_check(data.get("job_id", ""))
        else:
            clear_tray()

        def reveal_done(asset):
            if gate["asset"] is None:  # nothing to reveal: fired inside the build, before the status is set
                gate["fired"] = True
            else:
                _after_reveal(asset)

        try:
            asset, built, errors = _build_manifest(data["manifest"], location, data.get("job_id", ""),
                                                   on_done=reveal_done if checking else None)
        except Exception as e:
            _stop_check()
            clear_tray()
            _set_status(f"Error building asset: {type(e).__name__}: {e}")
            return
        gate["asset"] = asset
        msg = f"Built {asset.name}: {len(built)} part(s)"
        if errors:
            msg += " | " + "; ".join(errors)
        if checking:
            _check["built_msg"] = msg
            if gate["fired"]:
                _after_reveal(asset)
            else:
                _set_status(msg + " | self-check starts after the reveal")
            return
        if _run["cost"]:
            msg += f" | ${_run['cost']:.2f}"
        _set_status(msg)


def _handle_describe(event, data):
    if event == "status":
        _set_status(f"Sidecar: {data.get('state', '')}")
        return
    _active["job"] = None
    if event == "error":
        _set_status(f"Error: {data.get('message', 'unknown error')}")
    elif event == "brief":
        set_brief(data.get("brief", ""), data.get("view"))
        cost = data.get("cost_usd")
        _set_status("Brief ready - review it, then Generate 3D" + (f" | ${cost:.2f}" if cost else ""))


def start_describe():
    """Analyse the staged images into a build brief. Returns an error string or None."""
    error = _busy_error()
    if error:
        return error
    if not _tray:
        return "Stage a reference image first"
    body = {"images": _staged_b64()}
    prompt = bpy.context.window_manager.sallie_prompt.strip()
    if prompt:
        body["instruction"] = prompt
    _set_status("Describing...")
    _active["job"] = client.start_job(
        _repo_path(), json.dumps(body).encode(), _handle_describe,
        path="/api/describe", content_type="application/json",
        terminal=client.TERMINAL + ("brief",))
    return None


def start_generate(location, use_clipboard=True):
    """Start a generate job from the tray (or clipboard) and the shared prompt. Returns an error string or None."""
    error = _busy_error()
    if error:
        return error
    repo = _repo_path()
    prompt = bpy.context.window_manager.sallie_prompt.strip()
    try:
        if not _tray and use_clipboard:
            try:
                _stage_clipboard()
            except (clipboard.ClipboardError, OSError):
                if not prompt:  # text-only is fine when there is a prompt
                    raise
        body = {"images": _staged_b64(), "describe": True}
    except (clipboard.ClipboardError, OSError) as e:
        return f"Clipboard: {e} (or type a prompt)"
    if prompt:
        body["instruction"] = prompt
    brief = get_brief()
    if brief:
        body["brief"] = brief
    _run["cost"] = 0.0
    body = json.dumps(body).encode()
    location = Vector(location)
    _active["bed"] = print_animator.show_print_bed(location)
    _set_status("Generating...")
    _active["job"] = client.start_job(
        repo, body, lambda ev, d: _handle(ev, d, location), content_type="application/json")
    return None


class SALLIE_OT_paste_screenshot(bpy.types.Operator):
    bl_idname = "sallie.paste_screenshot"
    bl_label = "Generate 3D"
    bl_description = "Generate a modular 3D asset from the staged screenshots (or clipboard) and the prompt"

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, confirm_text="Generate")

    def draw(self, context):
        _draw_prompt_dialog(self.layout, context.window_manager, "No screenshots: clipboard will be used",
                              show_brief=True)

    def execute(self, context):
        error = start_generate(context.scene.cursor.location.copy())
        if error:
            self.report({'ERROR'}, error)
            return {'CANCELLED'}
        return {'FINISHED'}


def _remove_part(coll):
    """Remove one part collection with its objects and now-orphan meshes (no bpy.ops)."""
    for obj in list(coll.all_objects):
        data = obj.data
        bpy.data.objects.remove(obj)
        if isinstance(data, bpy.types.Mesh) and data.users == 0:
            bpy.data.meshes.remove(data)
    for child in list(coll.children_recursive):
        bpy.data.collections.remove(child)
    bpy.data.collections.remove(coll)


def _replace_part(old, new, part, job_id):
    """Drop old and give new its names (old names are free once old is gone) and part metadata."""
    asset = next(c for c in bpy.data.collections if old.name in c.children)
    part_id = part["part_id"]
    _remove_part(old)
    for obj in new.all_objects:  # drop the ".001" suffixes
        base, _, suffix = obj.name.rpartition(".")
        if suffix.isdigit() and base and base not in bpy.data.objects:
            obj.name = base
    new.name = part_id
    part_manager.tag_part(asset, new, part, job_id)


def _rebuild_children(asset, part_id, new_coll):
    """Rebuild each descendant from its stored code against the new anchors. Returns (rebuilt colls, failures)."""
    current = {part_id: new_coll}  # part_id -> live collection
    rebuilt, failures = [], []
    for old in part_manager.descendants(asset, part_id):
        pid, parent = old["part_id"], old["parent"]
        if parent not in current:  # an ancestor kept its old version, so this one still fits it
            continue
        part = {"part_id": pid, "parent": parent, "bpy_code": old["bpy_code"],
                "attach_to": json.loads(old.get("attach_to", "[]"))}
        try:
            anchors = {}
            for name in part["attach_to"]:
                pos = part_manager.anchor_world(current[parent], name)
                if pos is None:
                    raise builder.BuildError(f"new {parent} has no anchor '{name}'")
                anchors[name] = pos
            builder.build_part(part, asset, anchors)
        except builder.BuildError as e:
            failures.append(f"{pid}: {e}")
            continue
        child = asset.children[-1]
        _replace_part(old, child, part, old.get("job_id", ""))
        current[pid] = child
        rebuilt.append(child)
    return rebuilt, failures


def _swap_built(part_coll, ctx, new_part, job_id, reveal=True):
    """Build new_part next to part_coll; only on success replace it. Returns a status string."""
    asset = next(c for c in bpy.data.collections if part_coll.name in c.children)
    part_id, parent = part_coll["part_id"], part_coll.get("parent", "") or None
    part = dict(new_part, part_id=part_id, parent=parent)
    names = list(part.get("attach_to") or [])
    missing = [n for n in names if n not in ctx["attach_to"]]
    if missing:
        raise builder.BuildError(f"new part uses unknown anchor(s) {', '.join(missing)}")
    anchors = {n: ctx["attach_to"][n] for n in names}
    builder.build_part(part, asset, anchors)  # raises BuildError and cleans up; old part stays
    new_coll = asset.children[-1]
    if parent is None:  # root: built at the origin, like the original build
        offset = Vector(asset.get("sallie_offset", (0.0, 0.0, 0.0)))
        old_root = next((o for o in part_coll.all_objects if o.parent is None and "sallie_home" in o), None)
        moved = old_root.location - Vector(old_root["sallie_home"]) if old_root else Vector()
        for obj in new_coll.all_objects:
            if obj.parent is None:
                obj.location += offset
                obj["sallie_home"] = list(obj.location)
                obj.location += moved  # keep the user's move of the asset since paste
    _replace_part(part_coll, new_coll, part, job_id)
    bpy.context.view_layer.update()
    rebuilt, failures = _rebuild_children(asset, part_id, new_coll)
    bpy.context.view_layer.update()
    if reveal:
        print_animator.start_reveal([new_coll, *rebuilt])
    msg = f"Swapped part {part_id}"
    if rebuilt:
        msg += f" | rebuilt {len(rebuilt)} child part(s)"
    if failures:
        msg += " | kept old child part(s), rebuild failed: " + "; ".join(failures)
    return msg


def _anchor_names(part_coll):
    return sorted({re.sub(r"\.\d+$", "", o.name) for o in part_coll.all_objects if o.type == 'EMPTY'})


def _refine_parts(asset):
    """Current parts of the asset in the /api/refine shape."""
    return [{"part_id": c["part_id"], "parent": c.get("parent") or None,
             "attach_to": json.loads(c.get("attach_to", "[]")), "anchor_names": _anchor_names(c),
             "bpy_code": c["bpy_code"]} for c in asset.children if "part_id" in c]


def apply_patch(asset, parts, job_id=""):
    """Apply critique patch parts in place (no reveal). Returns (applied ids, failed 'id: reason' strings).

    Descendants patched together with a patched ancestor get their stored code updated first and rebuild
    with the ancestor; a failed build keeps the old part and restores its old stored code.
    """
    live = {c["part_id"]: c for c in asset.children if "part_id" in c}
    patched = {p["part_id"]: p for p in parts if p["part_id"] in live}
    applied, failed = [], [f"{p['part_id']}: no such part" for p in parts if p["part_id"] not in live]

    def has_patched_ancestor(coll):
        parent = coll.get("parent")
        while parent:
            if parent in patched:
                return True
            parent = live[parent].get("parent") if parent in live else None
        return False

    for pid in [i for i in patched if not has_patched_ancestor(live[i])]:
        kids = [d for d in part_manager.descendants(asset, pid) if d["part_id"] in patched]
        old_code = {d["part_id"]: d["bpy_code"] for d in kids}
        for d in kids:
            d["bpy_code"] = patched[d["part_id"]]["bpy_code"]
            d["sallie_pending"] = True  # rebuilt children are new collections without this key
        try:
            _swap_built(live[pid], part_manager.part_context(live[pid]), patched[pid], job_id, reveal=False)
        except Exception as e:
            failed.append(f"{pid}: {e}")
            ok = False
        else:
            applied.append(pid)
            ok = True
        for d in [c for c in asset.children if c.get("part_id") in old_code]:
            if "sallie_pending" in d:  # not rebuilt: keep the old part with its old code
                d["bpy_code"] = old_code[d["part_id"]]
                del d["sallie_pending"]
                failed.append(f"{d['part_id']}: " + ("kept old part" if ok else "parent patch failed"))
            else:
                applied.append(d["part_id"])
    return applied, failed


def _begin_check(job_id):
    """Start tracking a self-check for the job being built; the first round runs after the reveal."""
    _stop_check()
    img = bpy.data.images.get(_tray[0]["name"])
    w, h = (img.size[0], img.size[1]) if img is not None else (0, 0)
    view = DEFAULT_VIEW
    block = bpy.data.texts.get(BRIEF_TEXT)
    if block is not None and block.get("view"):
        try:
            view = json.loads(block["view"])
        except ValueError:
            pass
    _check.update(active=True, job_id=job_id, asset="", round=0, view=view,
                  aspect=(w / h) if w and h else 1.0, built_msg="", timer=None)


def _stop_check():
    """Forget the loop without touching the status (load, unregister, cancel)."""
    timer = _check.get("timer")
    if timer is not None and bpy.app.timers.is_registered(timer):
        bpy.app.timers.unregister(timer)
    _check.clear()
    _check["active"] = False


def _end_check(outcome):
    built = _check.get("built_msg", "")
    _stop_check()
    clear_tray()
    parts = [built, outcome]
    if _run["cost"]:
        parts.append(f"${_run['cost']:.2f}")
    _set_status(" | ".join(p for p in parts if p))


def _after_reveal(asset):
    if not _check["active"] or _check["round"]:
        return
    try:
        _check["asset"] = asset.name
        _run_round()
    except Exception as e:
        _end_check(f"Self-check stopped: {type(e).__name__}: {e}")


def _run_round():
    """Render the asset and send the next /api/refine round."""
    n = _check["round"] + 1
    asset = bpy.data.collections.get(_check["asset"])
    if asset is None:
        _end_check("Self-check stopped: the asset was deleted")
        return
    _check["round"] = n
    _set_status(f"Checking... round {n}/{MAX_CHECK_ROUNDS}")
    repo = _repo_path()
    out = Path(repo) / "workspace" / "checks" / f"{_check['job_id']}_{n}.png"
    try:
        self_check.render_asset(asset, _check["view"], str(out), _check["aspect"])
        render = base64.b64encode(out.read_bytes()).decode("ascii")
    except (self_check.RenderError, OSError) as e:
        _end_check(f"Self-check stopped: {e}")
        return
    body = {"job_id": _check["job_id"], "round": n, "render": render,
            "parts": _refine_parts(asset)}
    brief = get_brief()
    if brief:
        body["brief"] = brief
    _active["job"] = client.start_job(
        repo, json.dumps(body).encode(), _handle_refine, path="/api/refine", content_type="application/json",
        terminal=client.TERMINAL + ("patch",))


def _next_round():
    _check["timer"] = None
    if not _check["active"]:
        return None
    try:
        _run_round()
    except Exception as e:
        _end_check(f"Self-check stopped: {type(e).__name__}: {e}")
    return None


def _handle_refine(event, data):
    if not _check["active"]:
        return
    if event == "status":
        return
    _drop_job()  # the stream ends after patch/error
    if event == "error":
        _end_check(f"Self-check stopped: {data.get('message', 'unknown error')}")
        return
    if event != "patch":
        return
    _run["cost"] += data.get("cost_usd") or 0.0
    n = _check["round"]
    if data.get("match"):
        _end_check("Self-check: matches the reference")
        return
    parts = data.get("parts") or []
    if not parts:
        _end_check("Self-check: no changes suggested")
        return
    asset = bpy.data.collections.get(_check["asset"])
    if asset is None:
        _end_check("Self-check stopped: the asset was deleted")
        return
    try:
        applied, failed = apply_patch(asset, parts, data.get("job_id", _check["job_id"]))
        bpy.context.view_layer.update()
        msg = f"Round {n}: patched {', '.join(applied) or 'nothing'}"
        if failed:
            msg += " | kept old: " + "; ".join(failed)
        if not applied or n >= MAX_CHECK_ROUNDS:  # nothing changed: another round would repeat the same critique
            _end_check(msg)
            return
        _set_status(msg)
        _check["built_msg"] = _check["built_msg"] + " | " + msg
        _check["timer"] = _next_round
        bpy.app.timers.register(_next_round, first_interval=0.1)
    except Exception as e:
        _end_check(f"Self-check stopped: {type(e).__name__}: {e}")


def cancel_job():
    """Stop the running job and/or self-check; the asset is kept."""
    was_checking = _check["active"]
    _hide_bed()
    _drop_job()
    _stop_check()
    if was_checking:
        clear_tray()
    _set_status("Cancelled")


def _handle_swap(event, data, coll_name, ctx):
    if event == "status":
        _set_status(f"Sidecar: {data.get('state', '')}")
        return
    _active["job"] = None
    _hide_bed()
    if event == "error":
        _set_status(f"Error: {data.get('message', 'unknown error')}")
        return
    clear_tray()
    part_coll = bpy.data.collections.get(coll_name)
    if part_coll is None:
        _set_status("Error: the part was deleted while swapping")
        return
    try:
        _set_status(_swap_built(part_coll, ctx, data["part"], data.get("job_id", "")))
    except (builder.BuildError, part_manager.PartError) as e:
        _set_status(f"Swap failed, old part kept: {e}")
    except Exception as e:
        _set_status(f"Swap failed: {type(e).__name__}: {e}")


def start_swap(part_coll):
    """Start a swap job for a part collection from the tray and the shared prompt. Returns an error string or None."""
    error = _busy_error()
    if error:
        return error
    try:
        ctx = part_manager.part_context(part_coll)
    except part_manager.PartError as e:
        return f"Part: {e}"
    instruction = bpy.context.window_manager.sallie_prompt.strip()
    try:
        images = _staged_b64()
    except OSError as e:
        return f"Staged screenshot: {e}"
    if not images and not instruction:
        return "Add a screenshot or type an instruction"
    body = dict(ctx, images=images)
    if instruction:
        body["instruction"] = instruction
    bbox = ctx["bbox"]
    center = Vector(((bbox["min"][0] + bbox["max"][0]) / 2, (bbox["min"][1] + bbox["max"][1]) / 2, bbox["min"][2]))
    _active["bed"] = print_animator.show_print_bed(center)
    _set_status("Swapping part...")
    name = part_coll.name
    _active["job"] = client.start_job(
        _repo_path(), json.dumps(body).encode(), lambda ev, d: _handle_swap(ev, d, name, ctx),
        path="/api/swap-part", content_type="application/json")
    return None


class SALLIE_OT_swap_part(bpy.types.Operator):
    bl_idname = "sallie.swap_part"
    bl_label = "Swap Selected Part"
    bl_description = "Regenerate only the selected part from the staged screenshots and/or the prompt"

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, confirm_text="Swap")

    def draw(self, context):
        _draw_prompt_dialog(self.layout, context.window_manager, "No screenshots")

    def execute(self, context):
        error = _busy_error()
        if error is None:
            obj = context.active_object
            part = part_manager.part_for_object(obj) if obj is not None else None
            error = ("Select an object that belongs to a Sallie part" if part is None
                     else start_swap(part))
        if error:
            self.report({'ERROR'}, error)
            return {'CANCELLED'}
        return {'FINISHED'}


class SALLIE_OT_cancel_job(bpy.types.Operator):
    bl_idname = "sallie.cancel_job"
    bl_label = "Cancel"
    bl_description = "Cancel the running Sallie job or self-check (the asset built so far is kept)"

    @classmethod
    def poll(cls, context):
        return is_working()

    def execute(self, context):
        cancel_job()
        return {'FINISHED'}


class SALLIE_OT_add_screenshot(bpy.types.Operator):
    bl_idname = "sallie.add_screenshot"
    bl_label = "Add Screenshot"
    bl_description = "Stage the clipboard image as a reference (up to 4)"

    def execute(self, context):
        try:
            _stage_clipboard()
        except (clipboard.ClipboardError, OSError) as e:
            self.report({'ERROR'}, f"Add screenshot: {e}")
            return {'CANCELLED'}
        return {'FINISHED'}


class SALLIE_OT_describe(bpy.types.Operator):
    bl_idname = "sallie.describe"
    bl_label = "Describe"
    bl_description = "Analyse the staged reference into an editable build brief (then review it and press Generate 3D)"

    def execute(self, context):
        error = start_describe()
        if error:
            self.report({'ERROR'}, error)
            return {'CANCELLED'}
        return {'FINISHED'}


class SALLIE_OT_edit_brief(bpy.types.Operator):
    bl_idname = "sallie.edit_brief"
    bl_label = "Edit Brief"
    bl_description = "Open the build brief in a Text Editor"

    def execute(self, context):
        text = bpy.data.texts.get(BRIEF_TEXT)
        if text is None:
            self.report({'ERROR'}, "No brief yet: press Describe")
            return {'CANCELLED'}
        window = context.window
        area = next((a for a in window.screen.areas if a.type == 'TEXT_EDITOR'), None)
        if area is None:
            before = set(context.window_manager.windows)
            with context.temp_override(window=window, area=context.area):
                bpy.ops.wm.window_new()
            new = [w for w in context.window_manager.windows if w not in before]
            if not new:
                self.report({'ERROR'}, "Could not open a Text Editor window")
                return {'CANCELLED'}
            area = new[0].screen.areas[0]
            area.ui_type = 'TEXT_EDITOR'
        area.spaces.active.text = text
        area.tag_redraw()
        return {'FINISHED'}


class SALLIE_OT_clear_brief(bpy.types.Operator):
    bl_idname = "sallie.clear_brief"
    bl_label = "Clear Brief"
    bl_description = "Discard the build brief"

    def execute(self, context):
        clear_brief()
        return {'FINISHED'}


class SALLIE_OT_remove_screenshot(bpy.types.Operator):
    bl_idname = "sallie.remove_screenshot"
    bl_label = "Remove Screenshot"
    bl_description = "Remove this staged screenshot"

    index: IntProperty()

    def execute(self, context):
        error = remove_staged(self.index)
        if error:
            self.report({'ERROR'}, error)
            return {'CANCELLED'}
        return {'FINISHED'}


class SALLIE_OT_clear_screenshots(bpy.types.Operator):
    bl_idname = "sallie.clear_screenshots"
    bl_label = "Clear"
    bl_description = "Remove all staged screenshots"

    def execute(self, context):
        clear_tray()
        clear_brief()
        return {'FINISHED'}


def _convert_to_png(src, dest):
    """Load any Blender-readable image and save it as PNG at dest. Raises on failure."""
    tmp = bpy.data.images.load(src, check_existing=False)
    try:
        tmp.pixels[0]  # force the pixel data to load; changing file_format first drops it
        tmp.filepath_raw = str(dest)
        tmp.file_format = 'PNG'
        tmp.save()
    finally:
        bpy.data.images.remove(tmp)


class SALLIE_OT_add_image_file(bpy.types.Operator, ImportHelper):
    bl_idname = "sallie.add_image_file"
    bl_label = "Add Image File"
    bl_description = "Stage one or more image files from disk as references (up to 4)"

    filter_glob: StringProperty(default="", options={'HIDDEN'})
    filter_image: bpy.props.BoolProperty(default=True, options={'HIDDEN'})
    files: CollectionProperty(type=bpy.types.OperatorFileListElement, options={'HIDDEN', 'SKIP_SAVE'})
    directory: StringProperty(subtype='DIR_PATH', options={'HIDDEN'})

    def execute(self, context):
        folder = Path(self.directory) if self.directory else Path(self.filepath).parent
        names = [f.name for f in self.files] or [Path(self.filepath).name]
        refs = Path(_repo_path()) / "workspace" / "refs"
        refs.mkdir(parents=True, exist_ok=True)
        failed, full, added = [], [], 0
        for name in names:
            if len(_tray) >= MAX_STAGED:
                full.append(name)
                continue
            dest = refs / f"{uuid.uuid4().hex}.png"
            try:
                _convert_to_png(str(folder / name), dest)
                _stage_png(dest)
                added += 1
            except Exception:
                dest.unlink(missing_ok=True)
                failed.append(name)
        if failed:
            self.report({'WARNING'}, "Could not load: " + ", ".join(failed))
        if full:
            self.report({'WARNING'}, f"Tray full (max {MAX_STAGED}), skipped: " + ", ".join(full))
        return {'FINISHED'} if added else {'CANCELLED'}


def uv_from_region(region, x, y):
    """Region pixel (x, y) -> image UV (0..1, origin bottom-left), or None outside the region or image."""
    if not (0 <= x < region.width and 0 <= y < region.height):
        return None
    u, v = region.view2d.region_to_view(x, y)
    if not (0.0 <= u <= 1.0 and 0.0 <= v <= 1.0):
        return None
    return u, v


def _window_region(area):
    return next(r for r in area.regions if r.type == 'WINDOW')


def _image_path(image):
    for entry in _tray:
        if entry["name"] == image.name:
            return entry["path"]
    return bpy.path.abspath(image.filepath)


def _close_pick_window():
    """Close the window Pick Light opened (deferred: not safe from inside the modal handler)."""
    window, _pick_window["window"] = _pick_window["window"], None
    if window is None:
        return

    def close():
        wm = bpy.context.window_manager
        if wm is not None and window in list(wm.windows):
            with bpy.context.temp_override(window=window):
                bpy.ops.wm.window_close()
        return None

    bpy.app.timers.register(close, first_interval=0.0)


class SALLIE_OT_pick_light_point(bpy.types.Operator):
    bl_idname = "sallie.pick_light_point"
    bl_label = "Pick Light Point"
    bl_description = "Click the image where the key light comes from (Esc or right-click cancels)"

    @classmethod
    def poll(cls, context):
        space = context.space_data
        return space is not None and space.type == 'IMAGE_EDITOR' and space.image is not None

    def invoke(self, context, event):
        context.area.header_text_set("Click where the light comes from on the image  |  Esc / right-click: cancel")
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            context.area.header_text_set(None)
            _close_pick_window()
            return {'CANCELLED'}
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            uv = uv_from_region(context.region, event.mouse_region_x, event.mouse_region_y)
            if uv is None:
                return {'RUNNING_MODAL'}  # outside the image: ignore, keep waiting
            wm = context.window_manager
            wm.sallie_light_u, wm.sallie_light_v = uv
            wm.sallie_light_image = _image_path(context.space_data.image)
            wm.sallie_light_picked = True
            context.area.header_text_set(None)
            _set_status(f"Light point set: u={uv[0]:.2f}, v={uv[1]:.2f}")
            _close_pick_window()
            return {'FINISHED'}
        return {'PASS_THROUGH'}


class SALLIE_OT_pick_light(bpy.types.Operator):
    bl_idname = "sallie.pick_light"
    bl_label = "Pick Light"
    bl_description = "Show the first staged reference in an Image Editor and click where the light comes from"

    def execute(self, context):
        picking = _pick_window["window"]
        if picking is not None:
            if picking in list(context.window_manager.windows):
                self.report({'ERROR'}, "A light pick is already in progress")
                return {'CANCELLED'}
            _pick_window["window"] = None  # stale reference
        img = bpy.data.images.get(_tray[0]["name"]) if _tray else None
        if img is None:
            self.report({'ERROR'}, "Stage a reference image first")
            return {'CANCELLED'}
        window = context.window
        area = next((a for a in window.screen.areas if a.type == 'IMAGE_EDITOR'), None)
        if area is None:
            before = set(context.window_manager.windows)
            with context.temp_override(window=window, area=context.area):
                bpy.ops.wm.window_new()
            new = [w for w in context.window_manager.windows if w not in before]
            if not new:
                self.report({'ERROR'}, "Could not open an Image Editor window")
                return {'CANCELLED'}
            window = new[0]
            _pick_window["window"] = window
            area = window.screen.areas[0]
            area.ui_type = 'IMAGE_EDITOR'
        area.spaces.active.image = img
        region = _window_region(area)
        try:
            with context.temp_override(window=window, area=area, region=region):
                bpy.ops.image.view_all(fit_view=True)
                result = bpy.ops.sallie.pick_light_point('INVOKE_DEFAULT')
        except Exception:
            _close_pick_window()
            raise
        if 'RUNNING_MODAL' not in result:
            _close_pick_window()
            self.report({'ERROR'}, "Could not start picking a light point")
            return {'CANCELLED'}
        return {'FINISHED'}


def _asset_for_object(obj):
    """Top-level Sallie asset collection of obj's part, else None."""
    part = part_manager.part_for_object(obj)
    if part is None:
        return None
    coll = part
    while coll is not None and "part_id" in coll:
        coll = part_manager._parent_collection(coll)
    return coll


def _view_rotation(context):
    cam = context.scene.camera
    if cam is not None:
        return cam.matrix_world.to_quaternion()
    rv3d = context.region_data
    return rv3d.view_rotation.copy() if rv3d is not None else None


def _handle_lighting(event, data, coll_name, u, v, view_rot):
    if event == "status":
        _set_status(f"Sidecar: {data.get('state', '')}")
        return
    _active["job"] = None
    if event == "error":
        _set_status(f"Error: {data.get('message', 'unknown error')}")
        return
    asset = bpy.data.collections.get(coll_name)
    if asset is None:
        _set_status("Error: the asset was deleted while generating lighting")
        return
    try:
        spec = lighting.clamp_spec(data["lighting"])
        lighting.apply_lighting(asset, spec, u, v, view_rot)
    except (lighting.LightingError, KeyError) as e:
        _set_status(f"Lighting failed: {e}")
        return
    except Exception as e:
        _set_status(f"Lighting failed: {type(e).__name__}: {e}")
        return
    note = spec.get("notes") or ""
    _set_status("Lighting applied" + (f": {note}" if note else ""))


def start_lighting(asset_coll, view_rot):
    """Start a lighting job for an asset collection using the sallie_light_* props. Returns an error string or None."""
    error = _busy_error()
    if error:
        return error
    wm = bpy.context.window_manager
    if not wm.sallie_light_picked:
        return "Pick a light point first"
    try:
        image = base64.b64encode(Path(wm.sallie_light_image).read_bytes()).decode()
    except OSError as e:
        return f"Light image: {e}"
    u, v = wm.sallie_light_u, wm.sallie_light_v
    body = {"image": image, "point": {"u": u, "v": v}}
    instruction = wm.sallie_prompt.strip()
    if instruction:
        body["instruction"] = instruction
    _set_status("Generating lighting...")
    name = asset_coll.name
    _active["job"] = client.start_job(
        _repo_path(), json.dumps(body).encode(),
        lambda ev, d: _handle_lighting(ev, d, name, u, v, view_rot),
        path="/api/lighting", content_type="application/json")
    return None


class SALLIE_OT_generate_lighting(bpy.types.Operator):
    bl_idname = "sallie.generate_lighting"
    bl_label = "Generate Lighting"
    bl_description = "Light the selected Sallie asset to match the picked light point on the reference image"

    @classmethod
    def poll(cls, context):
        return getattr(context.window_manager, "sallie_light_picked", False)

    def execute(self, context):
        error = _busy_error()
        if error is None:
            obj = context.active_object
            asset = _asset_for_object(obj) if obj is not None else None
            view_rot = _view_rotation(context)
            if asset is None:
                error = "Select an object that belongs to a Sallie asset"
            elif view_rot is None:
                error = "No camera and no 3D view to take the light direction from"
            else:
                error = start_lighting(asset, view_rot)
        if error:
            self.report({'ERROR'}, error)
            return {'CANCELLED'}
        return {'FINISHED'}


class SALLIE_OT_open_web_app(bpy.types.Operator):
    bl_idname = "sallie.open_web_app"
    bl_label = "Open Web App"
    bl_description = "Connect Blender to the local Sallie web app and open it in your browser"

    def execute(self, context):
        from . import web_bridge

        error = None
        if not bpy.app.online_access:
            error = "Online access is disabled in Blender preferences (System > Network)"
        elif not web_bridge.is_running():
            error = web_bridge.start(_repo_path())
        if error:
            self.report({'ERROR'}, error)
            return {'CANCELLED'}
        web_bridge.launch()
        return {'FINISHED'}


class SALLIE_OT_stop_web_app(bpy.types.Operator):
    bl_idname = "sallie.stop_web_app"
    bl_label = "Disconnect Web App"
    bl_description = "Stop syncing with the Sallie web app"

    @classmethod
    def poll(cls, context):
        from . import web_bridge

        return web_bridge.is_running()

    def execute(self, context):
        from . import web_bridge

        web_bridge.stop()
        return {'FINISHED'}


_CLASSES = (SALLIE_OT_paste_screenshot, SALLIE_OT_swap_part, SALLIE_OT_add_screenshot,
            SALLIE_OT_add_image_file, SALLIE_OT_remove_screenshot, SALLIE_OT_clear_screenshots,
            SALLIE_OT_pick_light, SALLIE_OT_pick_light_point, SALLIE_OT_generate_lighting,
            SALLIE_OT_open_web_app, SALLIE_OT_stop_web_app, SALLIE_OT_describe,
            SALLIE_OT_edit_brief, SALLIE_OT_clear_brief, SALLIE_OT_cancel_job)


def register():
    bpy.types.WindowManager.sallie_status = StringProperty(name="Sallie status")
    bpy.types.WindowManager.sallie_prompt = StringProperty(
        name="Prompt", description="What to generate or change (used by Generate 3D and Swap Selected Part)")
    WM = bpy.types.WindowManager
    WM.sallie_light_u = FloatProperty(name="Light U", min=0.0, max=1.0)
    WM.sallie_light_v = FloatProperty(name="Light V", min=0.0, max=1.0)
    WM.sallie_light_picked = BoolProperty(name="Light picked")
    WM.sallie_light_image = StringProperty(name="Light image", description="Staged PNG the light point was picked on")
    WM.sallie_self_check = BoolProperty(
        name="Self-check", default=True,
        description="After building, render the asset, compare it with the reference and fix differences (up to 2 rounds)")
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.app.handlers.load_pre.append(_on_load_pre)


def unregister():
    if _on_load_pre in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(_on_load_pre)
    job, _active["job"] = _active["job"], None
    if job is not None:
        job.cancel()
    _stop_check()
    _hide_bed()
    _reset_pick()
    clear_tray()
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
    WM = bpy.types.WindowManager
    del WM.sallie_light_image, WM.sallie_light_picked, WM.sallie_light_v, WM.sallie_light_u
    del WM.sallie_prompt, WM.sallie_self_check
    del bpy.types.WindowManager.sallie_status

