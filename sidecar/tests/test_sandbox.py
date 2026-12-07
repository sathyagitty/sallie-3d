import pytest

from sidecar.sandbox import validate

GOOD = '''
def build_mug_body(collection):
    import bpy
    import bmesh
    import math
    from mathutils import Vector
    mesh = bpy.data.meshes.new("body")
    obj = bpy.data.objects.new("body", mesh)
    collection.objects.link(obj)
    bm = bmesh.new()
    bmesh.ops.create_cone(bm, segments=32, radius1=1.0, radius2=1.0, depth=2.0)
    bm.to_mesh(mesh)
    bm.free()
    obj.location = Vector((0, 0, math.pi))
    bpy.ops.object.select_all(action="DESELECT")
    bpy.ops.transform.translate(value=(0, 0, 1))
    bpy.ops.mesh.primitive_cube_add()
    return obj
'''


def body(*lines):
    return "def f(c):\n" + "".join(f"    {l}\n" for l in lines)


def test_accepts_sample():
    r = validate(GOOD, "build_mug_body")
    assert r.ok, r.errors
    assert r.errors == []


@pytest.mark.parametrize("code", [
    body("import os"),
    body("import bpy as b"),
    body("import bpy.app"),
    body("from os import path"),
    body("from sys import modules"),
    body("from subprocess import run"),
    body("from shutil import rmtree"),
    body("from socket import socket"),
    body("from urllib import request"),
    body("from bpy import app"),
    body("open('x')"),
    body("eval('1')"),
    body("exec('1')"),
    body("compile('1','x','exec')"),
    body("__import__('os')"),
    body("getattr(c, 'x')"),
    body("setattr(c, 'x', 1)"),
    body("delattr(c, 'x')"),
    body("globals()"),
    body("locals()"),
    body("vars(c)"),
    body("breakpoint()"),
    body("input()"),
    body("().__class__"),
    body("x = __builtins__"),
    body("x.__dict__"),
    body("'{0.__class__}'.format(c)"),
    body("'a'.format(c)"),
    body("import bpy", "bpy.app.binary_path"),
    body("import bpy", "bpy.utils.script_paths()"),
    body("import bpy", "bpy.data.texts.new('x')"),
    body("import bpy", "x = bpy.data", "x.texts"),
    body("import bpy", "x = bpy"),
    body("import bpy", "x = bpy.ops", "x.wm.quit_blender()"),
    body("import bpy", "bpy.ops.wm.quit_blender()"),
    body("import bpy", "bpy.ops.wm.save_mainfile()"),
    body("import bpy", "bpy.ops.mesh.primitive_cube_add.poll()"),
    body("import bpy", "bpy.types.Operator"),
    body("pass", "class A: pass"),
])
def test_rejects_body(code):
    r = validate(code, "f")
    assert not r.ok and r.errors


@pytest.mark.parametrize("code", [
    "import bpy\ndef f(c):\n    pass\n",
    "def f(c):\n    pass\nx = 1\n",
    "def f(c):\n    pass\nf(1)\n",
    "def f(c):\n    pass\ndef g(c):\n    pass\n",
    "x = 1\n",
    "",
    "def g(c):\n    pass\n",
    "def f(c:\n",
    "@dec\ndef f(c):\n    pass\n",
])
def test_rejects_structure(code):
    assert not validate(code, "f").ok


def test_allows_object_ops_allowlist():
    for op in ("select_all", "shade_smooth", "modifier_add"):
        assert validate(body("import bpy", f"bpy.ops.object.{op}()"), "f").ok


REVIEW_SNIPPETS = [
    # 1 frame escape
    body("g=(x for x in [1])", "b=g.gi_frame.f_builtins", "b['ex'+'ec']('1')"),
    body("try:", "    pass", "except ValueError as e:", "    e.with_traceback(None).tb_frame.f_builtins"),
    body("g().cr_frame.f_builtins"),
    body("x.f_back", ), body("x.co_code"), body("x.func_globals"), body("x.ag_frame"),
    # 2 prefs
    body("import bpy", "bpy.context.preferences.filepaths.use_scripts_auto_execute=True"),
    body("import bpy", "bpy.context.window_manager.windows"),
    # 3 texts/libraries bypass
    body("import bpy", "bpy.context.blend_data.texts.new('x')"),
    body("import bpy", "bpy.context.blend_data.libraries.load('x')"),
    body("import bpy", "bpy.context.space_data.text"),
    body("x.texts"),
    # 4 file io via data
    body("import bpy", "bpy.data.images.load('/etc/passwd')"),
    body("import bpy", "bpy.data.fonts.load('x')"),
    body("import bpy", "bpy.data.sounds.load('x')"),
    body("import bpy", "i=bpy.data.images.new('a',1,1)"),
    body("i.filepath_raw='/tmp/x.png'", "i.save()"),
    body("import bpy", "bpy.data.scenes[0].render.filepath='/tmp/x'"),
    body("import bpy", "bpy.data.filepath"),
    body("import bpy", "bpy.data.batch_remove([])"),
    body("import bpy", "bpy.data.orphans_purge()"),
    body("import bpy", "bpy.data.user_remap(1)"),
    body("import bpy", "bpy.data.scripts"),
    body("import bpy", "bpy.data.window_managers"),
    # 5 drivers
    body("import bpy", "bpy.data.objects[0].driver_add('location',0).driver.expression='1'"),
    # 6 builtins
    body("type(c)"), body("dir(c)"), body("help()"), body("exit()"), body("quit()"),
    body("object.mro"), body("memoryview(b'')"),
    body("type(c).mro()"), body("super()"), body("property()"),
    # 7 module attrs
    body("import math", "math.sys"),
    body("import mathutils", "mathutils.sys"),
    body("import bmesh", "bmesh.types"),
    body("from math import sys"),
    body("from mathutils import noise"),
    body("import math", "x = math"),
]


@pytest.mark.parametrize("code", REVIEW_SNIPPETS)
def test_review_snippets_rejected(code):
    r = validate(code, "f")
    assert not r.ok and r.errors


def test_modeling_basics_still_pass():
    code = body(
        "import bpy", "import bmesh", "from mathutils import Vector",
        "bpy.ops.object.mode_set(mode='EDIT')",
        "bm = bmesh.from_edit_mesh(c)", "bmesh.update_edit_mesh(c)",
        "m = bpy.data.materials.new('m')", "s = bpy.context.scene",
        "print(len(list(range(3))), sorted([1]), isinstance(1, int))",
    )
    assert validate(code, "f").ok


MUG_BODY = '''
def build_mug_body(collection):
    import bpy
    import bmesh
    import math
    from mathutils import Vector, Matrix
    mesh = bpy.data.meshes.new("mug_body")
    obj = bpy.data.objects.new("mug_body", mesh)
    collection.objects.link(obj)
    bm = bmesh.new()
    bmesh.ops.create_cone(bm, cap_ends=True, cap_tris=False, segments=48, radius1=0.04, radius2=0.042, depth=0.1)
    bmesh.ops.translate(bm, vec=Vector((0, 0, 0.05)), verts=bm.verts[:])
    top = [f for f in bm.faces if f.normal.z > 0.5 and f.calc_center_median().z > 0.09]
    bmesh.ops.delete(bm, geom=top, context="FACES_ONLY")
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.to_mesh(mesh)
    bm.free()
    for p in mesh.polygons:
        p.use_smooth = True
    mat = bpy.data.materials.new("ceramic")
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf is None:
        bsdf = mat.node_tree.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Base Color"].default_value = (0.9, 0.9, 0.88, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.35
    obj.data.materials.append(mat)
    sol = obj.modifiers.new("solidify", "SOLIDIFY")
    sol.thickness = 0.004
    bev = obj.modifiers.new(name="bevel", type="BEVEL")
    bev.width = 0.001
    bev.segments = 3
    sub = obj.modifiers.new("subsurf", "SUBSURF")
    sub.levels = 2
    sub.render_levels = 2
    anchors = {}
    for i, z in enumerate([0.08, 0.025]):
        e = bpy.data.objects.new(f"anchor_handle_{i}", None)
        e.empty_display_type = "PLAIN_AXES"
        e.empty_display_size = 0.01
        e.location = Vector((0.04, 0.0, z))
        e.parent = obj
        collection.objects.link(e)
        anchors["handle_" + str(i)] = e
    radius = max([abs(v.co.x) for v in mesh.vertices])
    obj["radius"] = round(radius * 1000) / 1000 + math.pi * 0
    try:
        obj.rotation_euler = (0.0, 0.0, math.radians(0))
    except Exception as err:
        print("rotation failed", err)
    return obj
'''

MUG_HANDLE = '''
def build_mug_handle(collection, anchors):
    import bpy
    import bmesh
    import math
    from mathutils import Vector
    mesh = bpy.data.meshes.new("mug_handle")
    obj = bpy.data.objects.new("mug_handle", mesh)
    collection.objects.link(obj)
    top = anchors["handle_0"].location
    low = anchors["handle_1"].location
    bm = bmesh.new()
    ring = []
    steps = 16
    for i in range(steps + 1):
        t = i / steps
        a = math.pi * t
        z = low.z + (top.z - low.z) * (1 - t)
        x = top.x + 0.025 * math.sin(a)
        ring.append(bm.verts.new(Vector((x, 0.0, z))))
    for a, b in zip(ring, ring[1:]):
        bm.edges.new((a, b))
    bm.to_mesh(mesh)
    bm.free()
    obj.data.materials.append(bpy.data.materials.get("ceramic"))
    skin = obj.modifiers.new("skin", "SKIN")
    for v in obj.data.skin_vertices[0].data:
        v.radius = (0.004, 0.004)
    sub = obj.modifiers.new("subsurf", "SUBSURF")
    sub.levels = 2
    total = sum([v.co.x ** 2 for v in mesh.vertices])
    print(f"handle verts {len(mesh.vertices)} {total:.3f}", list(map(round, [1.2, 2.7])))
    return obj
'''


@pytest.mark.parametrize("code,func", [(MUG_BODY, "build_mug_body"), (MUG_HANDLE, "build_mug_handle")])
def test_realistic_mug_passes(code, func):
    r = validate(code, func)
    assert r.ok, r.errors


REVIEW2_SNIPPETS = [
    # 1 match class patterns reach dunders via kwd_attrs
    body("match 'x':", "    case str(__class__=T):", "        match T:",
         "            case T(__base__=O):", "                match O:",
         "                    case O(__subclasses__=s):", "                        subs = s()"),
    body("match c:", "    case str(real=r):", "        pass"),
    # 2 unchecked name-carrying nodes
    body("print(1, __x=2)"),
    body("try:", "    pass", "except Exception as __e:", "    pass"),
    body("match c:", "    case [*__rest]:", "        pass"),
    body("match c:", "    case {'a': 1, **__rest}:", "        pass"),
    body("match c:", "    case __x:", "        pass"),
    body("type X = int"),
    body("def g[T]():", "    pass"),
    # 3 file read/write properties
    body("n.base_path='/home/u/.config/autostart'"),
    body("n.file_slots[0].path='x'"),
    body("n.directory='/tmp'"), body("n.file_name='x'"),
    body("s.sequences.new_movie('a','/x',1,1)"),
    body("s.sequences.new_image('a','/x',1,1)"),
    body("s.sequences.new_sound('a','/x',1,1)"),
    body("s.strips.new_clip('a',1,1,1)"),
    body("import bpy", "bpy.context.scene.sequence_editor_create()"),
    body("import bpy", "bpy.context.scene.sequence_editor.proxy_dir='x'"),
    body("c.modifiers.new('f','FLUID').domain_settings.cache_directory='/x'"),
    body("b.icon_filepath='/x'"),
    body("import bpy", "bpy.context.scene.path_resolve('render.filepath')"),
    body("import bpy", "bpy.context.scene.compositing_node_group = c"),
    body("import bpy", "g = bpy.data.node_groups.new('c', 'CompositorNodeTree')"),
    body("t.nodes.new('CompositorNodeOutputFile')"),
    body("import bpy", "bpy.context.view_layer.depsgraph.debug_relations_graphviz('/x')"),
    body("d.debug_stats_gnuplot('/x', '/y')"),
    body("m.bake_directory='/x'"), body("s.image_output_path='/x'"),
    body("cam.custom_filepath='/x'"), body("n.bytecode='x'"), body("n.script = c"),
    body("print(1, file=c)"),
    body("c.keyframe_insert(data_path='location')"),
    # 4 RNA reflection
    body("c.id_data"), body("c.rna_type"), body("c.bl_rna"), body("c.bl_rna_get_subclass_py('x')"),
    body("c.as_pointer()"), body("c.library"), body("c.reload()"), body("c.type_recast()"),
    # 5 DoS
    body("x=2**10**10"), body("x=2**100"), body("x=c**c"), body("x=1<<c"), body("x=2", "x**=c"),
    body("x=pow(10, 10**8)"), body("x=pow(10, c)"), body("x=pow(2, 3, 5)"), body("x=pow(2, exp=3)"),
    # other bypass attempts
    body("c.foo(**{'filepath': '/x'})"),
    body("try:", "    pass", "except ValueError:", "    pass"),
    body("try:", "    pass", "except (Exception, ValueError):", "    pass"),
    body("x = Exception"),
    body("try:", "    pass", "except:", "    pass"),
    body("try:", "    pass", "except Exception:", "    pass", "except:", "    pass"),
    body("try:", "    pass", "except BaseException:", "    pass"),
    body("try:", "    pass", "except BaseException as e:", "    pass"),
    body("x = b'__class__'"),
    body("def __init__():", "    pass"),
    body("def g(__a):", "    pass"),
    body("def g(type):", "    pass"),
    body("hasattr(c, 'x')"),
    body("import bpy", "bpy.data.images.new('a',1,1)"),
    body("import bpy", "bpy.data"),
    body("import bpy", "bpy.context"),
]


@pytest.mark.parametrize("code", REVIEW2_SNIPPETS)
def test_review2_snippets_rejected(code):
    r = validate(code, "f")
    assert not r.ok and r.errors


REJECTED_NODES = {
    "Match": body("match c:", "    case 1:", "        pass"),
    "TypeAlias": body("type X = int"),
    "type_params": body("def g[T](x):", "    pass"),
    "Yield": body("yield 1"),
    "YieldFrom": body("yield from [1]"),
    "Await": "async def f(c):\n    await c\n",
    "AsyncFunctionDef": body("async def g():", "    pass"),
    "AsyncFor": "async def f(c):\n    async for x in c:\n        pass\n",
    "AsyncWith": "async def f(c):\n    async with c:\n        pass\n",
    "async comprehension": "async def f(c):\n    return [x async for x in c]\n",
    "Global": body("global x"),
    "Nonlocal": body("def g():", "    nonlocal c"),
    "ClassDef": body("class A:", "    pass"),
    "With": body("with c:", "    pass"),
    "Delete": body("del c"),
    "NamedExpr": body("if (x := 1):", "    pass"),
    "Raise": body("raise c"),
    "Assert": body("assert c"),
    "TryStar": body("try:", "    pass", "except* Exception:", "    pass"),
    "decorator": body("@c", "def g():", "    pass"),
    "kwargs splat": body("c(**c)"),
}


@pytest.mark.parametrize("code", REJECTED_NODES.values(), ids=REJECTED_NODES.keys())
def test_rejected_node_types(code):
    r = validate(code, "f")
    assert not r.ok and r.errors


ALLOWED_NOW = [
    body("x = list(map(abs, [1, -2]))", "y = list(filter(None, [0, 1]))"),
    body("x = pow(2, 3) + divmod(7, 2)[0] + ord(chr(65))", "y = frozenset([1])"),
    body("it = iter([1, 2])", "z = next(it)"),
    body("try:", "    pass", "except Exception as e:", "    print(e)"),
    body("x = c ** 2 + c ** 0.5 + c ** -1 + (1 << 4)", "c **= 2"),
    body("import bpy", "m = bpy.context.mode", "l = bpy.data.lattices", "a = bpy.data.actions",
         "k = bpy.data.shape_keys"),
    body("s = f'part_{c:03d}'", "v = [*c, 0]", "print(*c)", "x: int = 1"),
] + [body("import bpy", f"bpy.ops.object.{op}()")
     for op in ("empty_add", "join", "duplicate", "origin_set", "parent_set", "convert", "mode_set")]


@pytest.mark.parametrize("code", ALLOWED_NOW)
def test_reduced_false_rejections(code):
    r = validate(code, "f")
    assert r.ok, r.errors


GN_IMPORT = [
    "t = c.modifiers[0].node_group",
    "t.interface.new_socket('Geometry', in_out='OUTPUT', socket_type='NodeSocketGeometry')",
]
REVIEW3_SNIPPETS = {
    "concat": body(*GN_IMPORT, "imp = t.nodes.new('GeometryNode' + 'Import' + 'OBJ')"),
    "fstring": body(*GN_IMPORT, "a = 'Import'", "imp = t.nodes.new(f'GeometryNode{a}OBJ')"),
    "join": body(*GN_IMPORT, "imp = t.nodes.new(''.join(['Geometry', 'NodeImportText']))"),
    "chr": body(*GN_IMPORT, "imp = t.nodes.new('GeometryNode' + chr(73) + 'mportOBJ')"),
    "variable": body(*GN_IMPORT, "s = 'Geometry' + 'NodeImportCSV'", "imp = t.nodes.new(s)"),
    "alias new": body(*GN_IMPORT, "f = t.nodes.new", "f('Geometry' + 'NodeImportPLY')"),
    "map new": body(*GN_IMPORT, "x = list(map(t.nodes.new, ['Geometry' + 'NodeImportSTL']))"),
    "alias nodes": body(*GN_IMPORT, "n = t.nodes", "n.new('Geometry' + 'NodeImportVDB')"),
    "pass nodes": body("def g(n, s):", "    return n.new(s)", "g(c.node_group.nodes, 'GeometryNode' + 'ImportOBJ')"),
    "nodes in list": body("[c.node_group.nodes][0].new('GeometryNode' + 'ImportOBJ')"),
    "type kwarg": body(*GN_IMPORT, "imp = t.nodes.new(type='GeometryNode' + 'ImportOBJ')"),
    "type kwarg var": body("s = 'x'", "c.modifiers.new('n', type=s)"),
    "star args": body(*GN_IMPORT, "imp = t.nodes.new(*['GeometryNode' + 'ImportOBJ'])"),
    "star args mod": body("c.modifiers.new(*['n', 'NO' + 'DES'])"),
    "kwargs": body(*GN_IMPORT, "imp = t.nodes.new(**{'type': 'GeometryNodeImportOBJ'})"),
    "literal import": body(*GN_IMPORT, "imp = t.nodes.new('GeometryNodeImportOBJ')"),
    "literal export": body("c.node_group.nodes.new('GeometryNodeExportOBJ')"),
    "literal script": body("c.node_tree.nodes.new('ShaderNodeScript')"),
    "literal ies": body("c.node_tree.nodes.new('ShaderNodeTexIES')"),
    "literal compositor": body("c.node_group.nodes.new('CompositorNodeOutputFile')"),
    "mod second arg": body("s = 'NO' + 'DES'", "c.modifiers.new('n', s)"),
    "alias modifiers": body("m = c.modifiers", "m.new('n', 'NODES')"),
    "node_groups data": body("import bpy", "t = bpy.data.node_groups.new('g', 'GeometryNodeTree')"),
    "node_groups compositor": body("import bpy", "bpy.data.node_groups.new('x', 'Compositor' + 'NodeTree')"),
    "node_groups literal": body("t = c.node_groups.new('x', 'CompositorNodeTree')"),
    "node_groups var": body("s = 'Geometry' + 'NodeTree'", "t = c.node_groups.new('x', s)"),
    "full review exploit": body(
        "import bpy",
        "t = bpy.data.node_groups.new('g', 'GeometryNodeTree')",
        "imp = t.nodes.new('GeometryNode' + 'Import' + 'OBJ')",
        "imp.inputs['Path'].default_value = '/any/local/file.obj'",
    ),
    # destructive (review 3 finding 2)
    "objects.remove": body("import bpy", "bpy.data.objects.remove(c)"),
    "scenes.remove": body("import bpy", "bpy.data.scenes.remove(bpy.context.scene)"),
    "collections.remove": body("import bpy", "bpy.data.collections.remove(c)"),
    "meshes.clear": body("import bpy", "bpy.data.meshes.clear()"),
    "nodes.clear": body("c.node_tree.nodes.clear()"),
    "ops delete": body("import bpy", "bpy.ops.object.delete()"),
}


@pytest.mark.parametrize("code", REVIEW3_SNIPPETS.values(), ids=REVIEW3_SNIPPETS.keys())
def test_review3_snippets_rejected(code):
    r = validate(code, "f")
    assert not r.ok and r.errors


ALLOWED_ROUND4 = [
    body("x = sorted(c, key=lambda v: v.co.z)", "y = max(v.co.x for v in c)", "z = sum(i * i for i in range(3))"),
    body("import bpy", "e = bpy.ops.object.empty_add(type='PLAIN_AXES')"),
    body("import bpy", "m = bpy.data.materials.new('m')", "n = m.node_tree.nodes.new('ShaderNodeTexNoise')",
         "for k in m.node_tree.nodes:", "    print(k.name, len(m.node_tree.nodes))",
         "b = m.node_tree.nodes['Principled BSDF']",
         "m.node_tree.links.new(n.outputs[0], b.inputs[0])"),
    body("import bmesh", "bm = bmesh.new()", "v = bm.verts.new((0, 0, 0))", "w = bm.verts.new(c)",
         "bm.edges.new((v, w))", "g = c.vertex_groups.new(name='g')", "u = c.uv_layers.new(name='uv')"),
    body("m = c.modifiers.new(name='b', type='BEVEL')", "a = c.data.attributes.new('w', 'FLOAT', 'POINT')"),
]


@pytest.mark.parametrize("code", ALLOWED_ROUND4)
def test_round4_allowed(code):
    r = validate(code, "f")
    assert r.ok, r.errors
