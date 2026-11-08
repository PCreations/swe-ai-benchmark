"""sith - a small static Python code intelligence tool (autocompletion)."""

import ast
import builtins
import contextlib
import importlib
import inspect
import json
import keyword
import os
import re
import sys
import types

KEYWORDS = sorted(keyword.kwlist, key=str.lower)
KEYWORD_SET = set(keyword.kwlist)


class UsageError(Exception):
    pass


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

class Value:
    pass


class RuntimeObj(Value):
    """A real Python object obtained by importing/introspection."""

    def __init__(self, obj):
        self.obj = obj


class AstModule(Value):
    def __init__(self, path, name):
        self.path = path
        self.name = name
        self._scope = None

    @property
    def scope(self):
        if self._scope is None:
            try:
                with open(self.path, encoding="utf-8") as f:
                    src = f.read()
            except (OSError, UnicodeDecodeError):
                src = ""
            tree = tolerant_parse(src.replace("\r\n", "\n").split("\n"))
            self._scope = Scope("module", tree, None, os.path.dirname(self.path))
        return self._scope


class AstClass(Value):
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope  # scope in which the class is defined
        self._body = None

    @property
    def name(self):
        return self.node.name

    @property
    def body_scope(self):
        if self._body is None:
            self._body = Scope("class", self.node, self.scope, self.scope.base_dir)
        return self._body


class AstFunction(Value):
    def __init__(self, node, scope):
        self.node = node
        self.scope = scope


class Instance(Value):
    def __init__(self, cls):
        self.cls = cls  # RuntimeObj(type) or AstClass


def describe_value(name, value):
    if value is None:
        return "statement", "statement"
    if isinstance(value, (AstModule,)):
        return "module", "module " + name
    if isinstance(value, AstClass):
        return "class", "class " + name
    if isinstance(value, AstFunction):
        return "function", "def %s(...)" % name
    if isinstance(value, Instance):
        cls = value.cls
        if isinstance(cls, AstClass):
            return "instance", "instance of " + cls.name
        return "instance", "instance of " + getattr(cls.obj, "__name__", "object")
    if isinstance(value, RuntimeObj):
        obj = value.obj
        if inspect.ismodule(obj):
            return "module", "module " + name
        if inspect.isclass(obj):
            return "class", "class " + name
        if inspect.isroutine(obj) or isinstance(obj, (types.MethodType,)):
            return "function", "def %s(...)" % name
        return "instance", "instance of " + type(obj).__name__
    return "statement", "statement"


def runtime_to_value(obj):
    if inspect.isclass(obj) or inspect.ismodule(obj) or inspect.isroutine(obj):
        return RuntimeObj(obj)
    return Instance(RuntimeObj(type(obj)))


# ---------------------------------------------------------------------------
# Bindings & scopes
# ---------------------------------------------------------------------------

_IN_PROGRESS = set()


class Binding:
    def __init__(self, kind, scope, node=None, extra=None):
        self.kind = kind
        self.scope = scope
        self.node = node
        self.extra = extra
        self._resolved = False
        self._value = None

    def value(self):
        if self._resolved:
            return self._value
        key = id(self)
        if key in _IN_PROGRESS:
            return None
        _IN_PROGRESS.add(key)
        try:
            v = self._compute()
        except Exception:
            v = None
        finally:
            _IN_PROGRESS.discard(key)
        self._value = v
        self._resolved = True
        return v

    def _compute(self):
        k = self.kind
        if k == "def":
            return AstFunction(self.node, self.scope)
        if k == "class":
            return AstClass(self.node, self.scope)
        if k == "import":
            dotted, asname = self.extra
            if asname:
                return resolve_module(dotted, 0, self.scope.base_dir)
            return resolve_module(dotted.split(".")[0], 0, self.scope.base_dir)
        if k == "from":
            module, level, name = self.extra
            mod = resolve_module(module or "", level, self.scope.base_dir)
            if mod is None:
                return None
            v = get_attr(mod, name)
            if v is None:
                sub = (module + "." + name) if module else name
                v = resolve_module(sub, level, self.scope.base_dir)
            return v
        if k == "assign":
            return infer(self.node, self.scope)
        if k == "value":
            return self.extra
        if k == "param":
            return self._param_value()
        return None

    def _param_value(self):
        # First parameter of a method in a class: `self` / `cls`.
        scope = self.scope
        fn = scope.node if scope is not None else None
        if scope is None or scope.kind != "function" or scope.parent is None \
                or scope.parent.kind != "class":
            return None
        params = fn.args.posonlyargs + fn.args.args
        if not params or params[0].arg != self.extra:
            return None
        decos = {d.id for d in fn.decorator_list if isinstance(d, ast.Name)}
        if "staticmethod" in decos:
            return None
        cls_scope = scope.parent
        cls = AstClass(cls_scope.node, cls_scope.parent)
        if "classmethod" in decos:
            return cls
        return Instance(cls)

    def describe(self, name):
        if self.kind == "param":
            return "param", "param " + name
        if self.kind == "def":
            return "function", "def %s(...)" % name
        if self.kind == "class":
            return "class", "class " + name
        if self.kind == "import":
            return "module", "module " + name
        return describe_value(name, self.value())


class Scope:
    def __init__(self, kind, node, parent, base_dir):
        self.kind = kind
        self.node = node
        self.parent = parent
        self.base_dir = base_dir
        self._bindings = None

    @property
    def bindings(self):
        if self._bindings is None:
            self._bindings = {}
            try:
                self._collect()
            except Exception:
                pass
        return self._bindings

    def _collect(self):
        node = self.node
        if self.kind == "function":
            a = node.args
            for arg in a.posonlyargs + a.args + a.kwonlyargs:
                self._bind(arg.arg, Binding("param", self, extra=arg.arg))
            if a.vararg:
                self._bind(a.vararg.arg, Binding("param", self))
            if a.kwarg:
                self._bind(a.kwarg.arg, Binding("param", self))
        self._collect_stmts(node.body)

    def _bind(self, name, binding):
        self._bindings[name] = binding

    def _bind_target(self, t, value):
        if isinstance(t, ast.Name):
            if value is not None:
                self._bind(t.id, Binding("assign", self, node=value))
            else:
                self._bind(t.id, Binding("stmt", self))
        elif isinstance(t, (ast.Tuple, ast.List)):
            if (isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(t.elts)
                    and not any(isinstance(e, ast.Starred) for e in t.elts)):
                for te, ve in zip(t.elts, value.elts):
                    self._bind_target(te, ve)
            else:
                for te in t.elts:
                    self._bind_target(te, None)
        elif isinstance(t, ast.Starred):
            self._bind_target(t.value, None)

    def _walrus(self, expr):
        if expr is None:
            return
        for n in ast.walk(expr):
            if isinstance(n, ast.NamedExpr) and isinstance(n.target, ast.Name):
                self._bind(n.target.id, Binding("assign", self, node=n.value))

    def _collect_stmts(self, stmts):
        for st in stmts:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self._bind(st.name, Binding("def", self, node=st))
            elif isinstance(st, ast.ClassDef):
                self._bind(st.name, Binding("class", self, node=st))
            elif isinstance(st, ast.Assign):
                self._walrus(st.value)
                for t in st.targets:
                    self._bind_target(t, st.value)
            elif isinstance(st, ast.AnnAssign):
                if isinstance(st.target, ast.Name):
                    self._bind_target(st.target, st.value)
            elif isinstance(st, ast.AugAssign):
                if isinstance(st.target, ast.Name) and st.target.id not in self._bindings:
                    self._bind(st.target.id, Binding("stmt", self))
            elif isinstance(st, (ast.For, ast.AsyncFor)):
                self._bind_target(st.target, None)
                self._collect_stmts(st.body)
                self._collect_stmts(st.orelse)
            elif isinstance(st, (ast.While, ast.If)):
                self._walrus(st.test)
                self._collect_stmts(st.body)
                self._collect_stmts(st.orelse)
            elif isinstance(st, (ast.With, ast.AsyncWith)):
                for item in st.items:
                    if item.optional_vars is not None:
                        self._bind_target(item.optional_vars, None)
                self._collect_stmts(st.body)
            elif isinstance(st, (ast.Try, getattr(ast, "TryStar", ast.Try))):
                self._collect_stmts(st.body)
                for h in st.handlers:
                    if h.name:
                        if h.type is not None:
                            self._bind(h.name, Binding("value", self,
                                                       extra=_exc_instance(h.type, self)))
                        else:
                            self._bind(h.name, Binding("stmt", self))
                    self._collect_stmts(h.body)
                self._collect_stmts(st.orelse)
                self._collect_stmts(st.finalbody)
            elif isinstance(st, ast.Match):
                for case in st.cases:
                    self._collect_stmts(case.body)
            elif isinstance(st, ast.Import):
                for alias in st.names:
                    bound = alias.asname or alias.name.split(".")[0]
                    self._bind(bound, Binding("import", self,
                                              extra=(alias.name, alias.asname)))
            elif isinstance(st, ast.ImportFrom):
                for alias in st.names:
                    if alias.name == "*":
                        self._star_import(st.module, st.level)
                    else:
                        bound = alias.asname or alias.name
                        self._bind(bound, Binding("from", self,
                                                  extra=(st.module, st.level, alias.name)))
            elif isinstance(st, (ast.Expr, ast.Return)):
                self._walrus(st.value)

    def _star_import(self, module, level):
        mod = resolve_module(module or "", level, self.base_dir)
        if mod is None:
            return
        for name, ref in star_names(mod).items():
            if isinstance(ref, Binding):
                self._bind(name, ref)
            else:
                self._bind(name, Binding("value", self, extra=ref))


def _exc_instance(type_node, scope):
    try:
        v = infer(type_node, scope)
    except Exception:
        return None
    if isinstance(v, (AstClass,)) or (isinstance(v, RuntimeObj) and inspect.isclass(v.obj)):
        return Instance(v)
    return None


def lookup(name, scope):
    s = scope
    first = True
    while s is not None:
        if (first or s.kind != "class") and name in s.bindings:
            return s.bindings[name]
        first = False
        s = s.parent
    if hasattr(builtins, name):
        return Binding("value", None, extra=RuntimeObj(getattr(builtins, name)))
    return None


def visible_names(scope):
    result = {}
    s = scope
    first = True
    while s is not None:
        if first or s.kind != "class":
            for name, b in s.bindings.items():
                result.setdefault(name, b)
        first = False
        s = s.parent
    for name in dir(builtins):
        if name in KEYWORD_SET:
            continue
        if name not in result:
            result[name] = RuntimeObj(getattr(builtins, name))
    return result


# ---------------------------------------------------------------------------
# Module resolution
# ---------------------------------------------------------------------------

_MODULE_CACHE = {}


def _find_local(parts, base_dir):
    path = base_dir
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        pkg = os.path.join(path, part)
        if last:
            f = pkg + ".py"
            if os.path.isfile(f):
                return f
            init = os.path.join(pkg, "__init__.py")
            if os.path.isfile(init):
                return init
            return None
        if not os.path.isdir(pkg):
            return None
        path = pkg
    return None


def resolve_module(dotted, level, base_dir):
    key = (dotted, level, base_dir)
    if key in _MODULE_CACHE:
        return _MODULE_CACHE[key]
    _MODULE_CACHE[key] = None
    result = None
    parts = [p for p in dotted.split(".") if p] if dotted else []
    if base_dir is not None:
        if level > 0:
            d = base_dir
            for _ in range(level - 1):
                d = os.path.dirname(d)
            if parts:
                path = _find_local(parts, d)
            else:
                init = os.path.join(d, "__init__.py")
                path = init if os.path.isfile(init) else None
            if path:
                result = AstModule(path, dotted or os.path.basename(d))
        elif parts:
            path = _find_local(parts, base_dir)
            if path:
                result = AstModule(path, dotted)
    if result is None and level == 0 and parts:
        try:
            with contextlib.redirect_stdout(sys.stderr):
                mod = importlib.import_module(dotted)
            result = RuntimeObj(mod)
        except BaseException:
            result = None
    _MODULE_CACHE[key] = result
    return result


def star_names(mod):
    """Names exported by `from mod import *`."""
    out = {}
    if isinstance(mod, AstModule):
        bindings = mod.scope.bindings
        all_names = _ast_all(mod.scope)
        for name, b in bindings.items():
            if all_names is not None:
                if name in all_names:
                    out[name] = b
            elif not name.startswith("_"):
                out[name] = b
    elif isinstance(mod, RuntimeObj) and inspect.ismodule(mod.obj):
        m = mod.obj
        names = getattr(m, "__all__", None)
        if not isinstance(names, (list, tuple)):
            names = [n for n in dir(m) if not n.startswith("_")]
        for n in names:
            try:
                out[n] = runtime_to_value(getattr(m, n))
            except Exception:
                continue
    return out


def _ast_all(scope):
    b = scope.bindings.get("__all__")
    if b is None or b.kind != "assign":
        return None
    node = b.node
    if isinstance(node, (ast.List, ast.Tuple)):
        vals = [e.value for e in node.elts
                if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        return set(vals)
    return None


# ---------------------------------------------------------------------------
# Inference
# ---------------------------------------------------------------------------

def infer(node, scope):
    if isinstance(node, ast.Constant):
        return Instance(RuntimeObj(type(node.value)))
    if isinstance(node, (ast.List, ast.ListComp)):
        return Instance(RuntimeObj(list))
    if isinstance(node, (ast.Dict, ast.DictComp)):
        return Instance(RuntimeObj(dict))
    if isinstance(node, (ast.Set, ast.SetComp)):
        return Instance(RuntimeObj(set))
    if isinstance(node, ast.Tuple):
        return Instance(RuntimeObj(tuple))
    if isinstance(node, ast.JoinedStr):
        return Instance(RuntimeObj(str))
    if isinstance(node, ast.GeneratorExp):
        return Instance(RuntimeObj(types.GeneratorType))
    if isinstance(node, ast.Lambda):
        return Instance(RuntimeObj(types.FunctionType))
    if isinstance(node, ast.Name):
        b = lookup(node.id, scope)
        return b.value() if b is not None else None
    if isinstance(node, ast.Attribute):
        base = infer(node.value, scope)
        if base is None:
            return None
        return get_attr(base, node.attr)
    if isinstance(node, ast.Call):
        func = infer(node.func, scope)
        if isinstance(func, AstClass):
            return Instance(func)
        if isinstance(func, RuntimeObj) and inspect.isclass(func.obj):
            if func.obj is type:
                return None
            return Instance(func)
        return None
    return None


def _ref_value(ref):
    if isinstance(ref, Binding):
        return ref.value()
    return ref


def get_attr(value, name):
    ref = attributes(value).get(name)
    if ref is None:
        if isinstance(value, AstModule):
            # Submodule of a local package.
            if os.path.basename(value.path) == "__init__.py":
                return resolve_module(name, 1, os.path.dirname(value.path))
        return None
    return _ref_value(ref)


def _runtime_attrs(obj, public_only=False):
    out = {}
    try:
        names = dir(obj)
    except Exception:
        return out
    for n in names:
        if public_only and n.startswith("_"):
            continue
        try:
            out[n] = runtime_to_value(getattr(obj, n))
        except Exception:
            out[n] = None
    return out


def _class_attrs(cls, seen=None):
    """Attributes of an AST class, including inherited ones."""
    if seen is None:
        seen = set()
    if id(cls.node) in seen:
        return {}
    seen.add(id(cls.node))
    out = {}
    for base_node in cls.node.bases:
        try:
            base = infer(base_node, cls.scope)
        except Exception:
            base = None
        if isinstance(base, AstClass):
            for k, v in _class_attrs(base, seen).items():
                out.setdefault(k, v)
        elif isinstance(base, RuntimeObj) and inspect.isclass(base.obj):
            for k, v in _runtime_attrs(base.obj).items():
                out.setdefault(k, v)
    for k, v in _runtime_attrs(object).items():
        out.setdefault(k, v)
    # Own attributes override inherited ones.
    for k, v in cls.body_scope.bindings.items():
        out[k] = v
    return out


def _instance_attrs(cls, seen=None):
    if seen is None:
        seen = set()
    if id(cls.node) in seen:
        return {}
    seen.add(id(cls.node))
    out = {}
    for base_node in cls.node.bases:
        try:
            base = infer(base_node, cls.scope)
        except Exception:
            base = None
        if isinstance(base, AstClass):
            out.update(_instance_attrs(base, seen))
    for st in cls.node.body:
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)) and st.name == "__init__":
            params = st.args.posonlyargs + st.args.args
            if not params:
                continue
            self_name = params[0].arg
            fscope = Scope("function", st, cls.body_scope, cls.scope.base_dir)
            for n in ast.walk(st):
                targets = []
                value = None
                if isinstance(n, ast.Assign):
                    targets, value = n.targets, n.value
                elif isinstance(n, ast.AnnAssign):
                    targets, value = [n.target], n.value
                elif isinstance(n, ast.AugAssign):
                    targets, value = [n.target], None
                for t in targets:
                    if (isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name)
                            and t.value.id == self_name):
                        if value is not None:
                            out[t.attr] = Binding("assign", fscope, node=value)
                        else:
                            out.setdefault(t.attr, Binding("stmt", fscope))
    return out


def attributes(value):
    """Mapping of attribute name -> Binding | Value | None."""
    if value is None:
        return {}
    if isinstance(value, AstModule):
        return {k: v for k, v in value.scope.bindings.items() if not k.startswith("_")}
    if isinstance(value, AstClass):
        return _class_attrs(value)
    if isinstance(value, AstFunction):
        return _runtime_attrs(types.FunctionType)
    if isinstance(value, Instance):
        cls = value.cls
        if isinstance(cls, AstClass):
            out = _class_attrs(cls)
            for k, v in _instance_attrs(cls).items():
                out.setdefault(k, v)
            return out
        return _runtime_attrs(cls.obj)
    if isinstance(value, RuntimeObj):
        obj = value.obj
        if inspect.ismodule(obj):
            return _runtime_attrs(obj, public_only=True)
        return _runtime_attrs(obj)
    return {}


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

_INDENT_RE = re.compile(r"expected an indented block.*on line (\d+)")


def _indent_of(line):
    return line[: len(line) - len(line.lstrip(" \t"))]


def tolerant_parse(lines):
    lines = list(lines)
    for _ in range(len(lines) * 2 + 20):
        try:
            return ast.parse("\n".join(lines))
        except SyntaxError as e:
            ln = e.lineno
            msg = e.msg or ""
            m = _INDENT_RE.search(msg)
            if m:
                head = int(m.group(1))
                if 1 <= head <= len(lines):
                    # Keep line numbering stable: append the placeholder body
                    # to the header line itself (dropping a trailing comment).
                    hdr = re.sub(r"#[^'\"]*$", "", lines[head - 1]).rstrip()
                    if not hdr.endswith(" pass"):
                        lines[head - 1] = hdr + " pass"
                        continue
                    lines[head - 1] = ""
                    continue
            if ln is None or ln < 1 or ln > len(lines):
                # Blank the last non-empty line.
                for i in range(len(lines) - 1, -1, -1):
                    if lines[i].strip():
                        lines[i] = ""
                        break
                else:
                    break
                continue
            if not lines[ln - 1].strip():
                # Error reported on a blank line: blank the previous non-empty line.
                for i in range(ln - 2, -1, -1):
                    if lines[i].strip():
                        lines[i] = ""
                        break
                else:
                    break
                continue
            lines[ln - 1] = ""
        except Exception:
            break
    return ast.Module(body=[], type_ignores=[])


def find_scope(tree, line, base_dir):
    module_scope = Scope("module", tree, None, base_dir)
    scope = module_scope

    def contains(st):
        end = getattr(st, "end_lineno", None) or st.lineno
        return st.lineno <= line <= end

    def descend(stmts, scope):
        for st in stmts:
            if not hasattr(st, "lineno") or not contains(st):
                continue
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if st.body and st.body[0].lineno <= line or st.lineno < line:
                    inner = Scope("function", st, scope, base_dir)
                    return descend(st.body, inner)
                return scope
            if isinstance(st, ast.ClassDef):
                if st.lineno < line:
                    inner = Scope("class", st, scope, base_dir)
                    return descend(st.body, inner)
                return scope
            for field in ("body", "orelse", "finalbody"):
                sub = getattr(st, field, None)
                if isinstance(sub, list):
                    r = descend(sub, scope)
                    if r is not scope:
                        return r
            for h in getattr(st, "handlers", []) or []:
                r = descend(h.body, scope)
                if r is not scope:
                    return r
            for c in getattr(st, "cases", []) or []:
                r = descend(c.body, scope)
                if r is not scope:
                    return r
            return scope
        return scope

    return descend(tree.body, scope)


# ---------------------------------------------------------------------------
# Completion
# ---------------------------------------------------------------------------

_ID_CHARS = re.compile(r"\w")

_PRIMARY_NODES = (ast.Name, ast.Attribute, ast.Call, ast.Subscript, ast.Constant,
                  ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp,
                  ast.SetComp, ast.JoinedStr, ast.GeneratorExp, ast.Tuple)


def extract_receiver(text):
    """Find the expression immediately before the trailing '.' in `text`."""
    for start in range(len(text)):
        candidate = text[start:].strip()
        if not candidate:
            continue
        if start > 0 and _ID_CHARS.match(text[start - 1]) and _ID_CHARS.match(text[start]):
            continue
        try:
            expr = ast.parse(candidate, mode="eval").body
        except Exception:
            continue
        if not isinstance(expr, _PRIMARY_NODES):
            continue
        if isinstance(expr, ast.Tuple) and not candidate.startswith("("):
            continue
        return expr
    return None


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
    name = item["name"]
    if item["type"] == "keyword":
        group = 3
    elif name.startswith("__") and name.endswith("__"):
        group = 2
    elif name.startswith("_"):
        group = 1
    else:
        group = 0
    return (group, name.lower(), name)


def make_item(name, ref, prefix):
    if isinstance(ref, Binding):
        kind, desc = ref.describe(name)
    else:
        kind, desc = describe_value(name, ref)
    return {"name": name, "complete": name[len(prefix):], "type": kind, "description": desc}


def complete(source, line, col, fuzzy, base_dir):
    lines = source.split("\n")
    lines = [l[:-1] if l.endswith("\r") else l for l in lines]
    if line < 1 or line > len(lines):
        raise UsageError("line %d out of range (file has %d lines)" % (line, len(lines)))
    cur = lines[line - 1]
    if col < 0 or col > len(cur):
        raise UsageError("column %d out of range (line has %d characters)" % (col, len(cur)))
    before = cur[:col]
    i = col
    while i > 0 and _ID_CHARS.match(before[i - 1]):
        i -= 1
    prefix = before[i:]
    head = before[:i]
    attr_ctx = head.rstrip(" \t").endswith(".") if head.endswith(".") else False

    # Parse only the code before the cursor; replace the cursor line by a placeholder.
    parse_lines = lines[: line - 1] + [_indent_of(cur) + "pass"]
    tree = tolerant_parse(parse_lines)
    scope = find_scope(tree, line, base_dir)

    items = []
    if attr_ctx:
        receiver = extract_receiver(head[:-1])
        if receiver is not None:
            try:
                value = infer(receiver, scope)
            except Exception:
                value = None
            for name, ref in attributes(value).items():
                if matches(name, prefix, fuzzy):
                    items.append(make_item(name, ref, prefix))
    else:
        if prefix and prefix[0].isdigit():
            return []
        for name, ref in visible_names(scope).items():
            if matches(name, prefix, fuzzy):
                try:
                    items.append(make_item(name, ref, prefix))
                except Exception:
                    items.append({"name": name, "complete": name[len(prefix):],
                                  "type": "statement", "description": "statement"})
        for kw in KEYWORDS:
            if matches(kw, prefix, fuzzy):
                items.append({"name": kw, "complete": kw[len(prefix):],
                              "type": "keyword", "description": kw})
    items.sort(key=sort_key)
    return items


def main(argv):
    args = [a for a in argv if a != "--fuzzy"]
    fuzzy = len(args) != len(argv)
    if len(args) != 4 or args[0] != "complete":
        raise UsageError("usage: sith.py complete <file> <line> <col> [--fuzzy]")
    path = args[1]
    try:
        line = int(args[2])
        col = int(args[3])
    except ValueError:
        raise UsageError("line and col must be integers")
    if not os.path.isfile(path):
        raise UsageError("not a regular file: %s" % path)
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        raise UsageError("cannot read %s: %s" % (path, e))
    try:
        source = data.decode("utf-8")
    except UnicodeDecodeError:
        raise UsageError("file is not valid UTF-8: %s" % path)
    if source.startswith("﻿"):
        source = source[1:]
    base_dir = os.path.dirname(os.path.abspath(path))
    items = complete(source, line, col, fuzzy, base_dir)
    out = json.dumps({"completions": items}, separators=(",", ":"))
    sys.stdout.write(out + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except UsageError as e:
        sys.stderr.write("error: %s\n" % e)
        sys.exit(1)
    sys.exit(0)
