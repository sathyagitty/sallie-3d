import bpy

# (operator class name, bl_idname, label); drawn only once the operator is registered.
_BUTTONS = (
    ("SALLIE_OT_paste_screenshot", "sallie.paste_screenshot", "Generate 3D"),
    ("SALLIE_OT_swap_part", "sallie.swap_part", "Swap Selected Part"),
    ("SALLIE_OT_pick_light", "sallie.pick_light", "Pick Light"),
)


class SALLIE_PT_main(bpy.types.Panel):
    bl_label = "Sallie 3D"
    bl_idname = "SALLIE_PT_main"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Sallie 3D"

    def draw(self, context):
        if hasattr(bpy.types, "SALLIE_OT_add_screenshot"):
            self._draw_tray()
        if hasattr(bpy.types.WindowManager, "sallie_prompt"):
            self.layout.prop(context.window_manager, "sallie_prompt", text="Prompt")
        if hasattr(bpy.types, "SALLIE_OT_describe"):
            from . import operators

            operators.draw_brief_section(self.layout, context.window_manager)
        for cls_name, idname, label in _BUTTONS:
            if hasattr(bpy.types, cls_name):
                self.layout.operator(idname, text=label)
        wm = context.window_manager
        if getattr(wm, "sallie_light_picked", False):
            self.layout.label(text=f"Light point: u={wm.sallie_light_u:.2f}, v={wm.sallie_light_v:.2f}")
        if hasattr(bpy.types, "SALLIE_OT_generate_lighting"):
            row = self.layout.row()
            row.enabled = getattr(wm, "sallie_light_picked", False)
            row.operator("sallie.generate_lighting", text="Generate Lighting")
        if hasattr(bpy.types, "SALLIE_OT_open_web_app"):
            from . import web_bridge

            box = self.layout.box()
            box.label(text=web_bridge.status_text())
            box.operator("sallie.open_web_app", text="Open Web App")
            box.operator("sallie.stop_web_app", text="Disconnect Web App")
        if hasattr(bpy.types, "SALLIE_OT_cancel_job"):
            from . import operators

            if operators.is_working():
                self.layout.operator("sallie.cancel_job", text="Cancel")
        status = getattr(context.window_manager, "sallie_status", "")
        if status:
            self.layout.label(text=status)

    def _draw_tray(self):
        from . import operators

        layout = self.layout
        row = layout.row(align=True)
        row.operator("sallie.add_screenshot", icon='IMAGE_DATA')
        row.operator("sallie.add_image_file", icon='FILEBROWSER')
        row.operator("sallie.clear_screenshots")
        for i, entry in enumerate(operators.staged()):
            img = bpy.data.images.get(entry["name"])
            if img is None:
                continue
            row = layout.row(align=True)
            row.template_icon(icon_value=img.preview_ensure().icon_id, scale=5.0)
            row.operator("sallie.remove_screenshot", text="", icon='X').index = i


class SALLIE_PT_image_pick(bpy.types.Panel):
    bl_label = "Sallie 3D"
    bl_idname = "SALLIE_PT_image_pick"
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'
    bl_category = "Sallie 3D"

    def draw(self, context):
        if hasattr(bpy.types, "SALLIE_OT_pick_light_point"):
            self.layout.operator("sallie.pick_light_point", text="Pick Light Point")
        wm = context.window_manager
        if getattr(wm, "sallie_light_picked", False):
            self.layout.label(text=f"Light point: u={wm.sallie_light_u:.2f}, v={wm.sallie_light_v:.2f}")


_CLASSES = (SALLIE_PT_main, SALLIE_PT_image_pick)


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
