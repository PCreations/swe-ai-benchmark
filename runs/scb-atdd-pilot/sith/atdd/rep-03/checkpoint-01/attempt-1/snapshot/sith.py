"""sith - a small static Python code intelligence tool.

Usage:
    python sith.py complete <file> <line> <col> [--fuzzy]
"""

import ast
import builtins
import contextlib
import importlib
import inspect
import io
import json
import keyword
import os
import sys
import types

KEYWORDS = sorted(k for k in keyword.kwlist if not k.startswith("_"))


class SithError(Exception):
    pass


# --------------------------------------------------------------------------- parsing

def _indent_of(line):
    return len(line) - len(line.lstrip(" \t"))


def _is_blank(line):
    s = line.strip()
    return not s or s.startswith("#")


def tolerant_parse(source):
    """Parse source, blanking out offending lines until it parses."""
    lines = source.split("\n")
    for _ in range(len(lines) * 2 + 10):
        try:
            return ast.parse("\n".join(lines))
        except (SyntaxError, ValueError) as exc:
            lineno = getattr(exc, "lineno", None) or len(lines)
            idx = min(max(lineno, 1), len(lines)) - 1
            if _is_blank(lines[idx]):
                j = idx
                while j >= 0 and _is_blank(lines[j]):
                    j -= 1
                if j < 0:
                    return ast.Module(body=[], type_ignores=[])
                idx = j
            lines[idx] = ""
    return ast.Module(body=[], type_ignores=[])


# --------------------------------------------------------------------------- values

class Value:
    """Inferred value. kind: module | pymodule | class | pyclass | instance |
    pyinstance | function | pyobj."""

    def __init__(self, kind, obj=None, node=None, scope=None):
        self.kind = kind
        self.obj = obj          # python object / LocalModule
        self.node = node        # ast node for local defs
        self.scope = scope      # Module analysis the node belongs to


class Binding:
    def __init__(self, kind, name, lineno=0, node=None, value_node=None,
                 module=None, attr=None, level=0, obj=None, scope_info=None):
        self.kind = kind  # def|class|assign|param|import|from_import|pyobj|binding
        self.name = name
        self.lineno = lineno
        self.node = node
        self.value_node = value_node
        self.module = module
        self.attr = attr
        self.level = level
        self.obj = obj
        self.scope_info = scope_info  # (Analysis, ScopeChain-at-binding)


def _collect_targets(target, out):
    if isinstance(target, ast.Name):
        out.append(target)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            _collect_targets(elt, out)
    elif isinstance(target, ast.Starred):
        _collect_targets(target.value, out)


def collect_bindings(body, analysis, max_line=None):
    """Collect bindings of a scope body (not descending into nested scopes)."""
    result = []

    def add(b):
        if max_line is None or b.lineno < max_line:
            result.append(b)

    def visit(stmts):
        for st in stmts:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                add(Binding("def", st.name, st.lineno, node=st))
            elif isinstance(st, ast.ClassDef):
                add(Binding("class", st.name, st.lineno, node=st))
            elif isinstance(st, ast.Assign):
                for t in st.targets:
                    names = []
                    _collect_targets(t, names)
                    single = isinstance(t, ast.Name)
                    for n in names:
                        add(Binding("assign", n.id, st.lineno,
                                    value_node=st.value if single else None))
            elif isinstance(st, ast.AnnAssign):
                if isinstance(st.target, ast.Name):
                    add(Binding("assign", st.target.id, st.lineno,
                                value_node=st.value))
            elif isinstance(st, ast.AugAssign):
                if isinstance(st.target, ast.Name):
                    add(Binding("assign", st.target.id, st.lineno))
            elif isinstance(st, ast.Import):
                for a in st.names:
                    if a.asname:
                        add(Binding("import", a.asname, st.lineno, module=a.name))
                    else:
                        top = a.name.split(".")[0]
                        add(Binding("import", top, st.lineno, module=top))
            elif isinstance(st, ast.ImportFrom):
                for a in st.names:
                    if a.name == "*":
                        for b in analysis.star_import(st.module, st.level):
                            b.lineno = st.lineno
                            add(b)
                    else:
                        add(Binding("from_import", a.asname or a.name, st.lineno,
                                    module=st.module, attr=a.name, level=st.level))
            else:
                if isinstance(st, (ast.For, ast.AsyncFor)):
                    names = []
                    _collect_targets(st.target, names)
                    for n in names:
                        add(Binding("assign", n.id, st.lineno))
                if isinstance(st, (ast.With, ast.AsyncWith)):
                    for item in st.items:
                        if item.optional_vars is not None:
                            names = []
                            _collect_targets(item.optional_vars, names)
                            for n in names:
                                add(Binding("assign", n.id, st.lineno))
                if isinstance(st, ast.Try):
                    for h in st.handlers:
                        if h.name:
                            add(Binding("assign", h.name, h.lineno))
                for field in ("body", "orelse", "finalbody"):
                    sub = getattr(st, field, None)
                    if isinstance(sub, list):
                        visit(sub)
                for h in getattr(st, "handlers", []) or []:
                    visit(h.body)

    visit(body)
    return result


def function_params(node):
    a = node.args
    params = list(getattr(a, "posonlyargs", [])) + list(a.args)
    if a.vararg:
        params.append(a.vararg)
    params.extend(a.kwonlyargs)
    if a.kwarg:
        params.append(a.kwarg)
    return [Binding("param", p.arg, node.lineno) for p in params]


# --------------------------------------------------------------------------- analysis

class Analysis:
    """Static analysis of one source file."""

    def __init__(self, source, path, loader, max_line=None):
        self.path = path
        self.dir = os.path.dirname(os.path.abspath(path)) if path else os.getcwd()
        self.loader = loader
        self.tree = tolerant_parse(source)
        self._global_cache = None
        self.max_line = max_line

    def global_bindings(self, max_line=None):
        return collect_bindings(self.tree.body, self, max_line)

    def star_import(self, module, level):
        mod = self.loader.load(module, level, self.dir)
        out = []
        if mod is None:
            return out
        if mod.kind == "module":
            local = mod.obj
            allnames = local.all_names()
            for b in local.global_bindings():
                if (allnames is not None and b.name in allnames) or \
                        (allnames is None and not b.name.startswith("_")):
                    out.append(Binding("binding", b.name, 0, obj=(local, b)))
        else:
            m = mod.obj
            names = getattr(m, "__all__", None)
            if not isinstance(names, (list, tuple)):
                names = [n for n in dir(m) if not n.startswith("_")]
            for n in names:
                try:
                    out.append(Binding("pyobj", n, 0, obj=getattr(m, n)))
                except Exception:
                    pass
        return out

    def all_names(self):
        for st in self.tree.body:
            if isinstance(st, ast.Assign):
                for t in st.targets:
                    if isinstance(t, ast.Name) and t.id == "__all__" and \
                            isinstance(st.value, (ast.List, ast.Tuple)):
                        return {e.value for e in st.value.elts
                                if isinstance(e, ast.Constant) and isinstance(e.value, str)}
        return None

    def lookup_global(self, name):
        found = None
        for b in self.global_bindings():
            if b.name == name:
                found = b
        return found


class Loader:
    def __init__(self):
        self.cache = {}
        self.loading = set()

    def _local_path(self, parts, base):
        p = os.path.join(base, *parts)
        if os.path.isfile(p + ".py"):
            return p + ".py"
        if os.path.isfile(os.path.join(p, "__init__.py")):
            return os.path.join(p, "__init__.py")
        return None

    def load(self, module, level, base_dir):
        """Return a module Value (local static or real python module) or None."""
        key = (module, level, base_dir)
        if key in self.cache:
            return self.cache[key]
        if key in self.loading:
            return None
        self.loading.add(key)
        result = None
        try:
            base = base_dir
            for _ in range(max(level - 1, 0)):
                base = os.path.dirname(base)
            parts = module.split(".") if module else []
            local = self._local_path(parts, base) if parts else (
                os.path.join(base, "__init__.py")
                if os.path.isfile(os.path.join(base, "__init__.py")) else None)
            if local:
                try:
                    with open(local, encoding="utf-8") as f:
                        src = f.read()
                    result = Value("module", obj=Analysis(src, local, self))
                except Exception:
                    result = None
            elif level == 0 and module:
                try:
                    with contextlib.redirect_stdout(io.StringIO()), \
                            contextlib.redirect_stderr(io.StringIO()):
                        m = importlib.import_module(module)
                    result = Value("pymodule", obj=m)
                except BaseException:
                    result = None
        finally:
            self.loading.discard(key)
        self.cache[key] = result
        return result


# --------------------------------------------------------------------------- scopes

class Scope:
    def __init__(self, analysis, node, bindings):
        self.analysis = analysis
        self.node = node  # None for module
        self.bindings = bindings  # list of Binding (ordered)

    def lookup(self, name):
        found = None
        for b in self.bindings:
            if b.name == name:
                found = b
        return found


def enclosing_nodes(tree, lines, line_no, indent):
    """Return list of enclosing def/class nodes (outermost first)."""
    chain = []

    def contains(node):
        if node.lineno >= line_no or node.col_offset >= indent:
            return False
        end = getattr(node, "end_lineno", node.lineno) or node.lineno
        if end >= line_no:
            return True
        for i in range(end, line_no - 1):  # lines end+1 .. line_no-1 (1-based)
            ln = lines[i] if i < len(lines) else ""
            if not _is_blank(ln) and _indent_of(ln) <= node.col_offset:
                return False
        return True

    def walk(stmts):
        for st in stmts:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if contains(st):
                    chain.append(st)
                    walk(st.body)
                    return
            else:
                for field in ("body", "orelse", "finalbody"):
                    sub = getattr(st, field, None)
                    if isinstance(sub, list):
                        walk(sub)
                for h in getattr(st, "handlers", []) or []:
                    walk(h.body)

    walk(tree.body)
    return chain


def build_scopes(analysis, lines, line_no, indent):
    """Scopes from innermost to outermost (excluding builtins)."""
    chain = enclosing_nodes(analysis.tree, lines, line_no, indent)
    scopes = [Scope(analysis, None, analysis.global_bindings(line_no))]
    for i, node in enumerate(chain):
        innermost = i == len(chain) - 1
        if isinstance(node, ast.ClassDef):
            if innermost:
                scopes.append(Scope(analysis, node,
                                    collect_bindings(node.body, analysis, line_no)))
        else:
            params = function_params(node)
            parent = chain[i - 1] if i > 0 else None
            if isinstance(parent, ast.ClassDef) and params and node.args.args \
                    and not any(isinstance(d, ast.Name) and d.id == "staticmethod"
                                for d in node.decorator_list):
                params[0].node = parent
            bs = params + collect_bindings(node.body, analysis, line_no)
            scopes.append(Scope(analysis, node, bs))
    scopes.reverse()
    return scopes


# --------------------------------------------------------------------------- inference

class Inferer:
    def __init__(self, loader):
        self.loader = loader
        self.depth = 0

    # -- name lookup
    def lookup(self, name, scopes):
        for s in scopes:
            b = s.lookup(name)
            if b is not None:
                return b, s
        if hasattr(builtins, name):
            return Binding("pyobj", name, obj=getattr(builtins, name)), None
        return None, None

    def module_scopes(self, analysis):
        return [Scope(analysis, None, analysis.global_bindings())]

    def binding_value(self, b, scopes):
        if self.depth > 30:
            return None
        self.depth += 1
        try:
            return self._binding_value(b, scopes)
        finally:
            self.depth -= 1

    def _binding_value(self, b, scopes):
        analysis = scopes[-1].analysis if scopes else None
        if b.kind == "def":
            return Value("function", node=b.node, scope=analysis)
        if b.kind == "class":
            return Value("class", node=b.node, scope=analysis)
        if b.kind == "assign":
            if b.value_node is None:
                return None
            return self.infer_expr(b.value_node, scopes)
        if b.kind == "param":
            if b.node is not None:
                return Value("instance", node=b.node, scope=analysis)
            return None
        if b.kind == "import":
            return self.loader.load(b.module, 0, analysis.dir if analysis else os.getcwd())
        if b.kind == "from_import":
            base = analysis.dir if analysis else os.getcwd()
            # submodule?
            mod = self.loader.load(b.module, b.level, base)
            if mod is not None:
                v = self.attribute_value(mod, b.attr)
                if v is not None:
                    return v
            sub = ((b.module + ".") if b.module else "") + b.attr
            return self.loader.load(sub, b.level, base)
        if b.kind == "pyobj":
            return py_value(b.obj)
        if b.kind == "binding":
            local, inner = b.obj
            return self.binding_value(inner, self.module_scopes(local))
        return None

    def infer_expr(self, node, scopes):
        if isinstance(node, ast.Constant):
            return Value("pyinstance", obj=type(node.value))
        if isinstance(node, (ast.List, ast.ListComp)):
            return Value("pyinstance", obj=list)
        if isinstance(node, (ast.Dict, ast.DictComp)):
            return Value("pyinstance", obj=dict)
        if isinstance(node, (ast.Set, ast.SetComp)):
            return Value("pyinstance", obj=set)
        if isinstance(node, ast.Tuple):
            return Value("pyinstance", obj=tuple)
        if isinstance(node, ast.JoinedStr):
            return Value("pyinstance", obj=str)
        if isinstance(node, ast.GeneratorExp):
            return Value("pyinstance", obj=types.GeneratorType)
        if isinstance(node, ast.Lambda):
            return Value("pyinstance", obj=types.FunctionType)
        if isinstance(node, ast.Name):
            b, s = self.lookup(node.id, scopes)
            if b is None:
                return None
            if s is not None:
                idx = scopes.index(s)
                return self.binding_value(b, scopes[idx:])
            return self.binding_value(b, scopes)
        if isinstance(node, ast.Attribute):
            base = self.infer_expr(node.value, scopes)
            if base is None:
                return None
            return self.attribute_value(base, node.attr)
        if isinstance(node, ast.Call):
            f = self.infer_expr(node.func, scopes)
            if f is None:
                return None
            if f.kind == "class":
                return Value("instance", node=f.node, scope=f.scope)
            if f.kind == "pyclass":
                return Value("pyinstance", obj=f.obj)
            return None
        return None

    # -- attributes
    def class_bases(self, value, seen=None):
        """Yield (kind, payload) for class and its bases; local ClassDef or py class."""
        seen = seen or set()
        if id(value.node) in seen:
            return
        seen.add(id(value.node))
        yield value
        scopes = self.module_scopes(value.scope)
        for base in value.node.bases:
            bv = self.infer_expr(base, scopes)
            if bv is None:
                continue
            if bv.kind == "class":
                yield from self.class_bases(bv, seen)
            elif bv.kind == "pyclass":
                yield bv

    def class_members(self, value, instance):
        """dict name -> (Binding, scopes) for a local class value."""
        members = {}
        for cls in reversed(list(self.class_bases(value))):
            if cls.kind == "pyclass":
                for n in dir(cls.obj):
                    try:
                        members[n] = (Binding("pyobj", n, obj=getattr(cls.obj, n)), None)
                    except Exception:
                        pass
                continue
            scopes = self.module_scopes(cls.scope)
            body_scope = Scope(cls.scope, cls.node,
                               collect_bindings(cls.node.body, cls.scope))
            for b in body_scope.bindings:
                members[b.name] = (b, [body_scope] + scopes)
            if instance:
                for st in cls.node.body:
                    if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                            and st.name == "__init__":
                        self._self_attrs(st, members, scopes)
        if not any(c.kind == "pyclass" for c in self.class_bases(value)):
            for n in dir(object):
                if n not in members:
                    members[n] = (Binding("pyobj", n, obj=getattr(object, n)), None)
        return members

    def _self_attrs(self, func, members, scopes):
        params = func.args.args
        if not params:
            return
        selfname = params[0].arg
        fscope = Scope(None, func, function_params(func) +
                       collect_bindings(func.body, scopes[-1].analysis))
        for node in ast.walk(func):
            targets = []
            value = None
            if isinstance(node, ast.Assign):
                targets = node.targets
                value = node.value if len(node.targets) == 1 else None
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
                targets = [node.target]
                value = getattr(node, "value", None) if isinstance(node, ast.AnnAssign) else None
            for t in targets:
                if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) \
                        and t.value.id == selfname and t.attr not in members:
                    members[t.attr] = (Binding("assign", t.attr, node.lineno,
                                               value_node=value), [fscope] + scopes)

    def attributes(self, value):
        """dict name -> (Binding, scopes)"""
        if value is None:
            return {}
        if value.kind == "module":
            local = value.obj
            scopes = self.module_scopes(local)
            out = {}
            for b in scopes[0].bindings:
                if not b.name.startswith("_"):
                    out[b.name] = (b, scopes)
            # submodules in package directory
            return out
        if value.kind == "pymodule":
            out = {}
            for n in dir(value.obj):
                if n.startswith("_"):
                    continue
                try:
                    out[n] = (Binding("pyobj", n, obj=getattr(value.obj, n)), None)
                except Exception:
                    pass
            return out
        if value.kind in ("class", "instance"):
            return self.class_members(value, value.kind == "instance")
        if value.kind in ("pyclass", "pyinstance", "pyobj", "function"):
            obj = value.obj if value.kind != "function" else types.FunctionType
            if value.kind == "pyinstance" or value.kind == "pyclass":
                target = value.obj
            else:
                target = obj
            out = {}
            for n in dir(target):
                try:
                    out[n] = (Binding("pyobj", n, obj=getattr(target, n)), None)
                except Exception:
                    pass
            return out
        return {}

    def attribute_value(self, value, name):
        if value.kind == "pymodule":
            try:
                return py_value(getattr(value.obj, name))
            except Exception:
                pass
            return self.loader.load(value.obj.__name__ + "." + name, 0, os.getcwd())
        if value.kind == "module":
            b = value.obj.lookup_global(name)
            if b is not None:
                return self.binding_value(b, self.module_scopes(value.obj))
            path = value.obj.path
            if path and os.path.basename(path) == "__init__.py":
                return self.loader.load(name, 1, os.path.dirname(path))
            return None
        attrs = self.attributes(value)
        if name in attrs:
            b, scopes = attrs[name]
            return self.binding_value(b, scopes or [])
        return None

    # -- description
    def describe(self, name, b, scopes):
        if b.kind == "keyword":
            return "keyword", name
        if b.kind == "param":
            return "param", "param " + name
        if b.kind == "def":
            return "function", "def %s(...)" % name
        if b.kind == "class":
            return "class", "class %s" % name
        try:
            v = self.binding_value(b, scopes or [])
        except Exception:
            v = None
        if v is None:
            return "statement", "statement"
        return describe_value(name, v, imported=b.kind in ("import", "from_import"))


def py_value(obj):
    if isinstance(obj, types.ModuleType):
        return Value("pymodule", obj=obj)
    if isinstance(obj, type):
        return Value("pyclass", obj=obj)
    if callable(obj) and (inspect.isroutine(obj) or inspect.isfunction(obj)):
        return Value("pyobj", obj=obj)
    return Value("pyinstance", obj=type(obj))


def describe_value(name, v, imported=False):
    if v.kind in ("module", "pymodule"):
        return "module", "module %s" % name
    if v.kind in ("class", "pyclass"):
        return "class", "class %s" % name
    if v.kind == "function":
        return "function", "def %s(...)" % name
    if v.kind == "pyobj":
        if callable(v.obj):
            return "function", "def %s(...)" % name
        return "instance", "instance of %s" % type(v.obj).__name__
    if v.kind == "instance":
        return "instance", "instance of %s" % v.node.name
    if v.kind == "pyinstance":
        return "instance", "instance of %s" % v.obj.__name__
    return "statement", "statement"


# --------------------------------------------------------------------------- completion

def is_ident_char(ch):
    return ch == "_" or ch.isalnum()


def matches(name, prefix, fuzzy):
    if not prefix:
        return True
    n = name.lower()
    p = prefix.lower()
    if not fuzzy:
        return n.startswith(p)
    i = 0
    for ch in n:
        if i < len(p) and ch == p[i]:
            i += 1
    return i == len(p)


def sort_key(item):
    name, typ = item["name"], item["type"]
    if typ == "keyword":
        group = 3
    elif name.startswith("__") and name.endswith("__") and len(name) > 4:
        group = 2
    elif name.startswith("_"):
        group = 1
    else:
        group = 0
    return (group, name.lower(), name)


ATOM_TYPES = (ast.Name, ast.Attribute, ast.Call, ast.Subscript, ast.Constant,
              ast.List, ast.Dict, ast.Set, ast.Tuple, ast.ListComp, ast.DictComp,
              ast.SetComp, ast.GeneratorExp, ast.JoinedStr)


def extract_receiver(text):
    """Find the longest trailing expression of text that parses as an atom."""
    text = text.rstrip()
    best = None
    for i in range(len(text)):
        if i > 0 and is_ident_char(text[i - 1]) and is_ident_char(text[i]):
            continue
        frag = text[i:].strip()
        if not frag:
            continue
        try:
            node = ast.parse(frag, mode="eval").body
        except (SyntaxError, ValueError):
            continue
        if isinstance(node, ATOM_TYPES):
            if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, complex)) \
                    and not isinstance(node.value, bool) and frag[-1:].isdigit():
                # "1." would be a float literal; still allow int receiver
                pass
            best = node
            break
    return best


def complete(path, line_no, col, fuzzy):
    if not os.path.exists(path):
        raise SithError("file not found: %s" % path)
    if not os.path.isfile(path):
        raise SithError("not a regular file: %s" % path)
    try:
        with open(path, "rb") as f:
            raw = f.read()
        source = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise SithError("file is not valid UTF-8: %s" % path)
    except OSError as exc:
        raise SithError("cannot read %s: %s" % (path, exc))

    lines = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if line_no < 1 or line_no > len(lines):
        raise SithError("line %d out of range" % line_no)
    cur = lines[line_no - 1]
    if col < 0 or col > len(cur):
        raise SithError("column %d out of range" % col)

    before = cur[:col]
    start = col
    while start > 0 and is_ident_char(before[start - 1]):
        start -= 1
    prefix = before[start:]
    if prefix and prefix[0].isdigit():
        # numbers are not identifiers
        return []

    if before.strip() == "":
        indent = len(before.expandtabs())
    else:
        indent = _indent_of(cur)
    patched = list(lines)
    patched[line_no - 1] = " " * indent + "pass"

    loader = Loader()
    analysis = Analysis("\n".join(patched), path, loader)
    inferer = Inferer(loader)
    scopes = build_scopes(analysis, lines, line_no, indent)

    results = []
    seen = set()

    def add(name, typ, desc):
        if name in seen or not matches(name, prefix, fuzzy):
            return
        seen.add(name)
        results.append({"name": name, "complete": name[len(prefix):],
                        "type": typ, "description": desc})

    is_attr = start > 0 and before[start - 1] == "."
    if is_attr:
        receiver_text = before[:start - 1]
        node = extract_receiver(receiver_text)
        value = inferer.infer_expr(node, scopes) if node is not None else None
        for name, (b, bscopes) in inferer.attributes(value).items():
            if not matches(name, prefix, fuzzy):
                continue
            typ, desc = inferer.describe(name, b, bscopes)
            add(name, typ, desc)
    else:
        for i, s in enumerate(scopes):
            for b in reversed(s.bindings):
                if b.name in seen or not matches(b.name, prefix, fuzzy):
                    continue
                typ, desc = inferer.describe(b.name, b, scopes[i:])
                add(b.name, typ, desc)
        kwset = set(keyword.kwlist)
        for n in dir(builtins):
            if n in kwset or n in seen or not matches(n, prefix, fuzzy):
                continue
            typ, desc = describe_value(n, py_value(getattr(builtins, n)))
            add(n, typ, desc)
        for kw in KEYWORDS:
            if matches(kw, prefix, fuzzy):
                results.append({"name": kw, "complete": kw[len(prefix):],
                                "type": "keyword", "description": kw})

    results.sort(key=sort_key)
    return results


def main(argv):
    args = [a for a in argv if a != "--fuzzy"]
    fuzzy = len(args) != len(argv)
    if len(args) != 4 or args[0] != "complete":
        sys.stderr.write("usage: sith.py complete <file> <line> <col> [--fuzzy]\n")
        return 1
    try:
        line_no = int(args[2])
        col = int(args[3])
    except ValueError:
        sys.stderr.write("error: line and column must be integers\n")
        return 1
    try:
        comps = complete(args[1], line_no, col, fuzzy)
    except SithError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 1
    sys.stdout.write(json.dumps({"completions": comps}, separators=(",", ":")) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
