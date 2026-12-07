"""Clipboard image grab: Blender operator first, CLI tools as fallback."""

import os
import shutil
import subprocess
import sys

import bpy

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class ClipboardError(RuntimeError):
    """Raised when no clipboard image can be obtained (message is user-facing)."""


def _find_image_editor_window():
    """Return (window, area) for an existing IMAGE_EDITOR area, or (None, None)."""
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'IMAGE_EDITOR':
                return window, area
    return None, None


def _paste_with_operator(dest_path):
    """Paste via bpy.ops.image.clipboard_paste and save as PNG. Raises ClipboardError."""
    window, area = _find_image_editor_window()
    restore = None
    if area is None:
        windows = list(bpy.context.window_manager.windows)
        if not windows:
            raise ClipboardError("no Image Editor available (no window)")
        window = windows[0]
        area = max(window.screen.areas, key=lambda a: a.width * a.height)
        restore = (area, area.ui_type)
        area.ui_type = 'IMAGE_EDITOR'

    before = set(bpy.data.images)
    try:
        region = next((r for r in area.regions if r.type == 'WINDOW'), None)
        if region is None:
            raise ClipboardError("Image Editor has no main region")
        with bpy.context.temp_override(window=window, area=area, region=region):
            try:
                result = bpy.ops.image.clipboard_paste()
            except RuntimeError as exc:
                raise ClipboardError("clipboard paste failed: %s" % exc)
        new_images = [i for i in bpy.data.images if i not in before]
        if 'FINISHED' not in result or not new_images:
            raise ClipboardError("clipboard has no image")
        img = new_images[-1]
        img.filepath_raw = dest_path
        img.file_format = 'PNG'
        img.save()
    finally:
        for img in [i for i in bpy.data.images if i not in before]:
            bpy.data.images.remove(img)
        if restore is not None:
            try:
                restore[0].ui_type = restore[1]
            except ReferenceError:
                pass


def _fallback_command():
    """Return the argv list for an available external clipboard tool, or None."""
    if sys.platform.startswith("linux"):
        if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-paste"):
            return ["wl-paste", "--type", "image/png"]
        if shutil.which("xclip"):
            return ["xclip", "-selection", "clipboard", "-t", "image/png", "-o"]
        if shutil.which("wl-paste"):
            return ["wl-paste", "--type", "image/png"]
    elif sys.platform == "darwin":
        if shutil.which("pngpaste"):
            return ["pngpaste", "-"]
    return None


def _paste_with_cli(dest_path):
    """Write clipboard PNG bytes to dest_path using an external tool. Raises ClipboardError."""
    cmd = _fallback_command()
    if cmd is None:
        raise ClipboardError("no clipboard tool found (need wl-paste or xclip)")
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=3)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ClipboardError("clipboard tool failed: %s" % exc)
    if proc.returncode != 0 or not proc.stdout.startswith(PNG_MAGIC):
        raise ClipboardError("clipboard has no image")
    with open(dest_path, "wb") as fh:
        fh.write(proc.stdout)


def grab_image(dest_dir):
    """Save the clipboard image as a PNG in dest_dir and return its path.

    Raises ClipboardError with a user-readable message if no image is available.
    """
    os.makedirs(dest_dir, exist_ok=True)
    dest_path = os.path.join(dest_dir, "clipboard.png")

    try:
        _paste_with_operator(dest_path)
        return dest_path
    except ClipboardError as op_err:
        op_msg = str(op_err)
    except Exception as exc:  # operator path must never leak a raw crash
        op_msg = "operator error: %s" % exc

    try:
        _paste_with_cli(dest_path)
    except ClipboardError as cli_err:
        raise ClipboardError(
            "No image on the clipboard (Image Editor paste: %s; fallback: %s)" % (op_msg, cli_err)
        )
    return dest_path
