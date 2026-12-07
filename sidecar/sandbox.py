"""AST allowlist validator for AI-generated bpy code (stdlib only; vendored byte-identical).

Every node type must be in ALLOWED_NODES, and every identifier the code names (Name, Attribute,
keyword, arg, alias, ExceptHandler, FunctionDef) passes the dunder/builtin/banned-name rules.
"""
import ast
import builtins
import math
import types
from typing import NamedTuple

ALLOWED_MODULES = {"bpy", "bmesh", "mathutils", "math"}
FROM_IMPORT_MODULES = {"bmesh", "mathutils", "math"}  # `from bpy import x` would dodge chain checks
ALLOWED_BUILTINS = {
    "range", "len", "enumerate", "zip", "min", "max", "abs", "round", "int", "float", "bool", "str",
    "list", "dict", "tuple", "set", "frozenset", "sorted", "reversed", "sum", "any", "all",
    "isinstance", "print", "map", "filter", "pow", "divmod", "chr", "ord", "next", "iter",
    "True", "False", "None",
}
BUILTIN_NAMES = set(dir(builtins))  # every builtin not in ALLOWED_BUILTINS is rejected
EXCEPT_NAMES = {"Exception"}  # only valid as the type of an except clause

ALLOWED_NODES = (
    ast.Module, ast.FunctionDef, ast.arguments, ast.arg, ast.Return, ast.Assign, ast.AugAssign,
    ast.AnnAssign, ast.For, ast.While, ast.If, ast.Break, ast.Continue, ast.Pass, ast.Expr,
    ast.Try, ast.ExceptHandler, ast.Import, ast.ImportFrom, ast.alias,
    ast.Call, ast.keyword, ast.Starred, ast.Attribute, ast.Subscript, ast.Slice, ast.Name,
    ast.Load, ast.Store, ast.Constant, ast.List, ast.Tuple, ast.Dict, ast.Set,
    ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.comprehension, ast.Lambda,
    ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp,
    # f-strings: format(value, spec) never resolves names from strings; inner exprs are walked
    ast.JoinedStr, ast.FormattedValue,
    ast.Add, ast.Sub, ast.Mult, ast.MatMult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow,
    ast.LShift, ast.RShift, ast.BitOr, ast.BitXor, ast.BitAnd,
    ast.UAdd, ast.USub, ast.Not, ast.Invert, ast.And, ast.Or,
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Is, ast.IsNot, ast.In, ast.NotIn,
)
MAX_EXPONENT = 64  # right operand of ** / << / pow() must be a numeric constant within this bound

BANNED_ATTR_PREFIXES = ("gi_", "cr_", "ag_", "tb_", "f_", "co_", "func_", "bl_rna", "debug_")
# Any attr/keyword containing one of these "_"-separated tokens is rejected (file/dir/path/script
# props found by enumerating Blender 5.3 RNA string props of subtype FILE_PATH/DIR_PATH/FILE_NAME).
BANNED_TOKENS = {
    "path", "paths", "filepath", "filepaths", "file", "files", "filename", "directory", "dir",
    "url", "script", "scripts", "bytecode",
}
BANNED_ATTRS = {
    "mro", "with_traceback", "format", "format_map",  # introspection / str.format reaching dunders
    "load", "save", "save_render", "load_from_file", "pack", "unpack", "write", "reload",
    "batch_remove", "orphans_purge", "user_remap", "temp_data", "texts", "libraries", "library",
    "driver_add", "driver_remove", "drivers", "driver", "expression",
    "preferences", "window_manager", "blend_data", "temp_override",
    "remove", "clear",  # a bad generation must not delete the user's data
    "file_slots", "new_movie", "new_image", "new_sound", "new_clip", "sequence_editor",
    "sequence_editor_create", "compositing_node_group", "shading_system",
    "id_data", "rna_type", "as_pointer", "type_recast",
}
# Node types that read/write files (enumerated in Blender 5.3); rejected in any string literal.
BANNED_STRING_PREFIXES = (
    "GeometryNodeImport", "GeometryNodeExport", "ShaderNodeScript", "ShaderNodeTexIES", "CompositorNode",
)
# Collections whose .new() takes a node/modifier/tree type string, and that type's positional index.
# These collections may not be aliased, so every .new() on them is seen with its receiver.
TYPED_NEW = {"nodes": 0, "modifiers": 1, "node_groups": 1}
BPY_TOP = {"data", "context", "ops"}
BPY_CONTEXT = {"scene", "collection", "view_layer", "active_object", "object", "selected_objects", "mode"}
BPY_DATA = {
    "objects", "meshes", "materials", "collections", "curves", "cameras",
    "lights", "worlds", "scenes", "lattices", "shape_keys", "actions",
}
OPS_CATEGORIES = {"mesh", "transform"}
OPS_OBJECT = {
    "select_all", "shade_smooth", "shade_flat", "modifier_add", "modifier_apply", "mode_set",
    "empty_add", "join", "duplicate", "origin_set", "parent_set", "convert",
}
MODULE_ATTRS = {
    "bmesh": {"ops", "new", "from_edit_mesh", "update_edit_mesh"},
    "mathutils": {"Vector", "Matrix", "Euler", "Quaternion", "Color"},
    "math": {n for n in dir(math) if not n.startswith("_") and not isinstance(getattr(math, n), types.ModuleType)},
}


class Result(NamedTuple):
    ok: bool
    errors: list


def _chain(node):
    """For a pure Name.attr.attr chain return (root_name, [attrs]); else None."""
    attrs = []
    while isinstance(node, ast.Attribute):
        attrs.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        return node.id, attrs[::-1]
    return None


def _small_const(node):
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        node = node.operand
    return (isinstance(node, ast.Constant) and type(node.value) in (int, float)
            and abs(node.value) <= MAX_EXPONENT)


class _Checker:
    def __init__(self):
        self.errors = []

    def err(self, node, msg):
        self.errors.append(f"line {getattr(node, 'lineno', '?')}: {msg}")

    def check_name(self, node, name):
        """Rules for Name.id and every binding name (def, arg, except-as)."""
        if name.startswith("__") or name.endswith("__"):
            self.err(node, f"dunder name '{name}' not allowed")
        elif name in BUILTIN_NAMES and name not in ALLOWED_BUILTINS:
            self.err(node, f"builtin '{name}' not allowed")

    def check_attr(self, node, name):
        """Rules for Attribute.attr and keyword.arg."""
        if name.startswith("__") or name.endswith("__"):
            self.err(node, f"dunder name '{name}' not allowed")
        elif (name in BANNED_ATTRS or name.startswith(BANNED_ATTR_PREFIXES)
              or BANNED_TOKENS.intersection(name.split("_"))):
            self.err(node, f"attribute/keyword '{name}' not allowed")

    def run(self, tree):
        nodes = list(ast.walk(tree))
        inner = {id(n.value) for n in nodes if isinstance(n, ast.Attribute)}
        self.call_funcs = {id(n.func) for n in nodes if isinstance(n, ast.Call)}
        # where a typed collection (x.nodes) may appear: x.nodes.attr, x.nodes[i], for/comp iter, len()
        self.collection_ok = inner | {id(n.value) for n in nodes if isinstance(n, ast.Subscript)}
        self.collection_ok |= {id(n.iter) for n in nodes if isinstance(n, (ast.For, ast.comprehension))}
        self.collection_ok |= {id(n.args[0]) for n in nodes if isinstance(n, ast.Call)
                               and isinstance(n.func, ast.Name) and n.func.id == "len" and n.args}
        skip = set()  # except-clause type names, checked in ExceptHandler
        for n in nodes:
            if isinstance(n, ast.ExceptHandler) and isinstance(n.type, ast.Name):
                skip.add(id(n.type))
        for n in nodes:
            if not isinstance(n, ALLOWED_NODES):
                self.err(n, f"{type(n).__name__} not allowed")
                continue
            meth = getattr(self, "on_" + type(n).__name__, None)
            if meth is None:
                continue
            if isinstance(n, ast.Name):
                if id(n) not in skip:
                    meth(n, id(n) in inner)
            elif isinstance(n, ast.Attribute):
                meth(n, id(n) not in inner)
            else:
                meth(n)

    def on_FunctionDef(self, n):
        self.check_name(n, n.name)
        if n.decorator_list:
            self.err(n, "decorators not allowed")
        if getattr(n, "type_params", None):
            self.err(n, "type parameters not allowed")

    def on_arg(self, n):
        self.check_name(n, n.arg)

    def on_ExceptHandler(self, n):
        if not (isinstance(n.type, ast.Name) and n.type.id in EXCEPT_NAMES):
            self.err(n, "only 'except Exception' allowed (no bare except, no BaseException)")
        if n.name is not None:
            self.check_name(n, n.name)

    def on_comprehension(self, n):
        if n.is_async:
            self.err(n, "async comprehension not allowed")

    def on_Import(self, n):
        for a in n.names:
            if a.name not in ALLOWED_MODULES or a.asname:
                self.err(n, f"import '{a.name}' not allowed (no aliases, only {sorted(ALLOWED_MODULES)})")

    def on_ImportFrom(self, n):
        if n.level or n.module not in FROM_IMPORT_MODULES:
            self.err(n, f"from-import of '{n.module}' not allowed")
            return
        for a in n.names:
            if a.asname or a.name not in MODULE_ATTRS[n.module]:
                self.err(n, f"'from {n.module} import {a.name}' not allowed (no aliases or star)")

    def on_keyword(self, n):
        if n.arg is None:
            self.err(n, "**kwargs unpacking in calls not allowed")
        else:
            self.check_attr(n, n.arg)

    def on_Constant(self, n):
        v = n.value
        if isinstance(v, (str, bytes)) and ("__" in v if isinstance(v, str) else b"__" in v):
            self.err(n, "string containing '__' not allowed")
        if isinstance(v, str) and v.startswith(BANNED_STRING_PREFIXES):
            self.err(n, f"string '{v}' not allowed")

    def on_BinOp(self, n):
        if isinstance(n.op, (ast.Pow, ast.LShift)) and not _small_const(n.right):
            self.err(n, f"right operand of ** / << must be a number constant <= {MAX_EXPONENT}")

    def on_AugAssign(self, n):
        if isinstance(n.op, (ast.Pow, ast.LShift)) and not _small_const(n.value):
            self.err(n, f"right operand of **= / <<= must be a number constant <= {MAX_EXPONENT}")

    def on_Call(self, n):
        if isinstance(n.func, ast.Name) and n.func.id == "pow":
            if len(n.args) != 2 or n.keywords or not _small_const(n.args[1]):
                self.err(n, f"pow() needs exactly 2 args with a number constant exponent <= {MAX_EXPONENT}")
        if isinstance(n.func, ast.Attribute) and n.func.attr == "new":
            self.check_new(n)

    def check_new(self, n):
        """Type strings passed to .new() must be literals (runtime-built ones dodge on_Constant)."""
        if any(isinstance(a, ast.Starred) for a in n.args):
            self.err(n, "*args unpacking in .new() not allowed")
        types_ = [k.value for k in n.keywords if k.arg == "type"]
        recv = n.func.value
        if isinstance(recv, ast.Attribute) and recv.attr in TYPED_NEW:
            i = TYPED_NEW[recv.attr]
            if len(n.args) > i:
                types_.append(n.args[i])
        for t in types_:
            if not (isinstance(t, ast.Constant) and isinstance(t.value, str)):
                self.err(n, "type argument of .new() must be a string literal")

    def on_Name(self, n, chain_root):
        self.check_name(n, n.id)
        if n.id in ALLOWED_MODULES and not chain_root:
            self.err(n, f"bare '{n.id}' reference not allowed (use {n.id}.<attr> directly)")

    def on_Attribute(self, n, outermost):
        self.check_attr(n, n.attr)
        if n.attr == "new" and id(n) not in self.call_funcs:
            self.err(n, "'.new' may only be called directly (no aliasing or passing it)")
        if n.attr in TYPED_NEW and id(n) not in self.collection_ok:
            self.err(n, f"'.{n.attr}' collection may not be aliased or passed around")
        c = _chain(n) if outermost else None
        if c is None:
            return
        root, attrs = c
        if root in MODULE_ATTRS:
            if attrs[0] not in MODULE_ATTRS[root]:
                self.err(n, f"{root}.{attrs[0]} not allowed")
            return
        if root != "bpy":
            return
        top = attrs[0]
        if top not in BPY_TOP:
            self.err(n, f"bpy.{top} not allowed")
        elif top == "context" and (len(attrs) < 2 or attrs[1] not in BPY_CONTEXT):
            self.err(n, "bpy.context access limited to " + ", ".join(sorted(BPY_CONTEXT)))
        elif top == "data" and (len(attrs) < 2 or attrs[1] not in BPY_DATA):
            self.err(n, "bpy.data access limited to " + ", ".join(sorted(BPY_DATA)))
        elif top == "ops":
            ok = len(attrs) == 3 and (
                attrs[1] in OPS_CATEGORIES or (attrs[1] == "object" and attrs[2] in OPS_OBJECT)
            )
            if not ok:
                self.err(n, f"operator bpy.{'.'.join(attrs)} not in allowlist")


def validate(code, expected_func):
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError) as e:
        return Result(False, [f"syntax error: {e}"])
    errors = []
    body = tree.body
    if len(body) != 1 or not isinstance(body[0], ast.FunctionDef):
        errors.append("code must contain exactly one top-level function definition and nothing else")
    elif body[0].name != expected_func:
        errors.append(f"function must be named '{expected_func}', found '{body[0].name}'")
    checker = _Checker()
    checker.run(tree)
    errors += checker.errors
    return Result(not errors, errors)
