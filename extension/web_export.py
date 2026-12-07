"""Atomic GLB export of the scene for the web viewer, plus a pure-Python debouncer."""
import os
import time
from pathlib import Path

import bpy

from . import print_animator

_exporting = False


def is_exporting():
    return _exporting


def is_quiet_for_export():
    """False while a print reveal / print bed is active or an export is already running."""
    return not _exporting and not print_animator.is_active()


def export_glb(dest):
    """Export visible objects to dest (must end in .glb) via dest.tmp.glb + os.replace.

    Returns (ok, error, seconds). The exporter appends .glb unless the path ends in it,
    so the temp name is '<stem>.tmp.glb' in the same directory.
    """
    global _exporting
    dest = Path(dest)
    if dest.suffix != ".glb":
        return False, "destination must end in .glb", 0.0
    if _exporting:
        return False, "export already running", 0.0
    if bpy.context.mode != 'OBJECT':
        return False, "not in object mode", 0.0
    tmp = dest.with_name(dest.stem + ".tmp.glb")
    start = time.perf_counter()
    _exporting = True
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        result = bpy.ops.export_scene.gltf(
            filepath=str(tmp), export_format='GLB', use_visible=True, export_apply=True,
            export_lights=False, export_import_convert_lighting_mode='SPEC',
            export_cameras=False, export_animations=False, export_extras=False,
            export_yup=True, export_image_format='AUTO')
        if 'FINISHED' not in result:
            raise RuntimeError(f"glTF export returned {sorted(result)}")
        os.replace(tmp, dest)
    except Exception as e:
        try:
            tmp.unlink()
        except OSError:
            pass
        return False, str(e) or type(e).__name__, time.perf_counter() - start
    finally:
        _exporting = False
    return True, None, time.perf_counter() - start


class Debouncer:
    """Trailing-edge debounce: due once `delay` seconds passed since the last mark_dirty()."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._last = None

    def mark_dirty(self):
        self._last = self._clock()

    def due(self, now, delay):
        return self._last is not None and now - self._last >= delay

    def clear(self):
        self._last = None
