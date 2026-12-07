import bpy
from bpy.props import StringProperty

from . import operators, print_animator, ui_panel, web_bridge


class SallieAddonPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    repo_path: StringProperty(
        name="Repository Path",
        description="Repo folder containing workspace/session.json",
        subtype='DIR_PATH',
    )

    def draw(self, context):
        self.layout.prop(self, "repo_path")


_classes = (SallieAddonPreferences,)


def register():
    for cls in _classes:
        bpy.utils.register_class(cls)
    operators.register()
    web_bridge.register()
    ui_panel.register()


def unregister():
    ui_panel.unregister()
    web_bridge.unregister()
    operators.unregister()
    print_animator.shutdown()
    for cls in reversed(_classes):
        bpy.utils.unregister_class(cls)
