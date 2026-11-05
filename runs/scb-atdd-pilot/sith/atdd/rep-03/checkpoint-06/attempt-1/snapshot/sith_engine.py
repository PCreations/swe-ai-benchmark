"""Static analysis / inference engine for sith."""

import ast
import builtins
import contextlib
import importlib
import inspect
import io
import os
import re
import sys
import tokenize
import types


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
        self.obj = obj          # python object / Analysis
        self.node = node        # ast node for local defs
        self.scope = scope      # Analysis the node belongs to

    def key(self):
        if self.node is not None:
            return (self.kind, id(self.node))
        return (self.kind, id(self.obj))


NONE_VALUE = Value("pyinstance", obj=type(None))


def unique_values(values):
    out, seen = [], set()
    for v in values:
        if v is None:
            continue
        k = v.key()
        if k not in seen:
            seen.add(k)
            out.append(v)
    return out


class Binding:
    def __init__(self, kind, name, lineno=0, node=None, value_node=None,
                 module=None, attr=None, level=0, obj=None, target=None,
                 stmt=None, annotation=None, pos=None, analysis=None):
        self.kind = kind  # def|class|assign|param|import|from_import|pyobj|binding
        self.name = name
        self.lineno = lineno
        self.node = node
        self.value_node = value_node
        self.module = module
        self.attr = attr
        self.level = level
        self.obj = obj
        self.target = target          # Name / arg / Attribute node
        self.stmt = stmt              # statement node
        self.annotation = annotation
        self.pos = pos                # (line, char col) for imports
        self.analysis = analysis
        self.default = None
        self.first_param = None       # "self" | "cls" | None


def _collect_targets(target, out):
    if isinstance(target, ast.Name):
        out.append(target)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            _collect_targets(elt, out)
    elif isinstance(target, ast.Starred):
        _collect_targets(target.value, out)


def _assign_pairs(target, value):
    """Yield (Name, value_node or None) for an assignment target."""
    if isinstance(target, ast.Name):
        yield target, value
    elif isinstance(target, (ast.Tuple, ast.List)):
        if isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(target.elts) \
                and not any(isinstance(e, ast.Starred) for e in target.elts + value.elts):
            for t, v in zip(target.elts, value.elts):
                yield from _assign_pairs(t, v)
        else:
            names = []
            _collect_targets(target, names)
            for n in names:
                yield n, None
    elif isinstance(target, ast.Starred):
        names = []
        _collect_targets(target, names)
        for n in names:
            yield n, None


def import_positions(analysis, st):
    """(line, col) of the bound name for each alias of an import statement."""
    res = [None] * len(st.names)
    if analysis is None:
        return res
    try:
        text = "\n".join(analysis.lines[st.lineno - 1:st.end_lineno]) + "\n"
        toks = []
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.NAME:
                toks.append((tok.string, tok.start[0] + st.lineno - 1, tok.start[1]))
    except Exception:
        return res
    start_col = analysis.char_col(st.lineno, st.col_offset)
    toks = [t for t in toks if (t[1], t[2]) >= (st.lineno, start_col)]
    i = 0
    if isinstance(st, ast.ImportFrom):
        while i < len(toks) and toks[i][0] != "import":
            i += 1
    i += 1
    for k, a in enumerate(st.names):
        if a.name == "*":
            continue
        parts = a.name.split(".")
        while i < len(toks) and toks[i][0] != parts[0]:
            i += 1
        if i >= len(toks):
            break
        first = toks[i]
        i += len(parts)
        pos = first
        if a.asname and i + 1 < len(toks) and toks[i][0] == "as":
            pos = toks[i + 1]
            i += 2
        res[k] = (pos[1], pos[2])
    return res


def simple_bindings(st, analysis):
    """Bindings created directly by a (non-compound) statement."""
    out = []
    if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
        out.append(Binding("def", st.name, st.lineno, node=st, stmt=st))
    elif isinstance(st, ast.ClassDef):
        out.append(Binding("class", st.name, st.lineno, node=st, stmt=st))
    elif isinstance(st, ast.Assign):
        for t in st.targets:
            for n, v in _assign_pairs(t, st.value):
                out.append(Binding("assign", n.id, st.lineno, value_node=v,
                                   target=n, stmt=st))
    elif isinstance(st, ast.AnnAssign):
        if isinstance(st.target, ast.Name):
            out.append(Binding("assign", st.target.id, st.lineno, value_node=st.value,
                               target=st.target, stmt=st, annotation=st.annotation))
    elif isinstance(st, ast.AugAssign):
        if isinstance(st.target, ast.Name):
            left = ast.Name(id=st.target.id, ctx=ast.Load())
            ast.copy_location(left, st.target)
            val = ast.BinOp(left=left, op=st.op, right=st.value)
            ast.copy_location(val, st)
            out.append(Binding("assign", st.target.id, st.lineno, value_node=val,
                               target=st.target, stmt=st))
    elif isinstance(st, ast.Import):
        positions = import_positions(analysis, st)
        for a, pos in zip(st.names, positions):
            if a.asname:
                out.append(Binding("import", a.asname, st.lineno, module=a.name,
                                   stmt=st, pos=pos))
            else:
                top = a.name.split(".")[0]
                out.append(Binding("import", top, st.lineno, module=top, stmt=st, pos=pos))
    elif isinstance(st, ast.ImportFrom):
        positions = None
        for k, a in enumerate(st.names):
            if a.name == "*":
                if analysis is not None:
                    for b in analysis.star_import(st.module, st.level):
                        b.lineno = st.lineno
                        out.append(b)
            else:
                if positions is None:
                    positions = import_positions(analysis, st)
                out.append(Binding("from_import", a.asname or a.name, st.lineno,
                                   module=st.module, attr=a.name, level=st.level,
                                   stmt=st, pos=positions[k]))
    return out


def header_bindings(st):
    """Bindings created by the header of a compound statement."""
    out = []
    if isinstance(st, (ast.For, ast.AsyncFor)):
        names = []
        _collect_targets(st.target, names)
        for n in names:
            out.append(Binding("assign", n.id, st.lineno, target=n, stmt=st))
    elif isinstance(st, (ast.With, ast.AsyncWith)):
        for item in st.items:
            if item.optional_vars is not None:
                names = []
                _collect_targets(item.optional_vars, names)
                for n in names:
                    out.append(Binding("assign", n.id, st.lineno, target=n, stmt=st))
    return out


def handler_binding(h):
    if h.name:
        return Binding("assign", h.name, h.lineno, stmt=h)
    return None


COMPOUND = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try)


def collect_bindings(body, analysis, max_line=None):
    """Collect bindings of a scope body (not descending into nested scopes)."""
    result = []

    def add(b):
        if max_line is None or b.lineno < max_line:
            result.append(b)

    def visit(stmts):
        for st in stmts:
            if isinstance(st, COMPOUND) or hasattr(st, "body") and not isinstance(
                    st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                for b in header_bindings(st):
                    add(b)
                for h in getattr(st, "handlers", []) or []:
                    b = handler_binding(h)
                    if b:
                        add(b)
                for field in ("body", "orelse", "finalbody"):
                    sub = getattr(st, field, None)
                    if isinstance(sub, list):
                        visit(sub)
                for h in getattr(st, "handlers", []) or []:
                    visit(h.body)
            else:
                for b in simple_bindings(st, analysis):
                    add(b)

    visit(body)
    return result


def _merge(*states):
    out, seen = [], set()
    for s in states:
        for b in s:
            if id(b) not in seen:
                seen.add(id(b))
                out.append(b)
    return out


def _body_end(stmts):
    return max((getattr(s, "end_lineno", s.lineno) or s.lineno) for s in stmts) if stmts else 0


def flow_lookup(stmts, name, line, state, analysis, constraints):
    """Reaching bindings of `name` before `line` (None: end of block).

    `line` may also be a (line, col) position.  Returns (state, stopped)."""
    line_arg = line
    if line is None:
        pos = None
    else:
        pos = tuple(line) if isinstance(line, tuple) else (line, -1)
        line = pos[0]
    for st in stmts:
        if pos is not None and (st.lineno, st.col_offset) >= pos:
            return state, True
        end = getattr(st, "end_lineno", st.lineno) or st.lineno
        inside = pos is not None and pos <= (end, getattr(st, "end_col_offset", 0) or 0)
        if isinstance(st, ast.If):
            if inside:
                if st.orelse and line > _body_end(st.body):
                    constraints.append((st.test, False))
                    return flow_lookup(st.orelse, name, line_arg, state, analysis, constraints)
                constraints.append((st.test, True))
                return flow_lookup(st.body, name, line_arg, state, analysis, constraints)
            s1, _ = flow_lookup(st.body, name, None, state, analysis, constraints)
            s2, _ = flow_lookup(st.orelse, name, None, state, analysis, constraints)
            state = _merge(s1, s2)
        elif isinstance(st, (ast.For, ast.AsyncFor, ast.While)):
            tb = [b for b in header_bindings(st) if b.name == name]
            s_in = _merge(state, tb[-1:]) if tb else state
            if inside:
                if st.orelse and line > _body_end(st.body):
                    s_body, _ = flow_lookup(st.body, name, None, tb[-1:] or state,
                                            analysis, [])
                    return flow_lookup(st.orelse, name, line_arg, _merge(s_in, s_body),
                                       analysis, constraints)
                return flow_lookup(st.body, name, line_arg, s_in, analysis, constraints)
            s_body, _ = flow_lookup(st.body, name, None, tb[-1:] or state, analysis, [])
            state = _merge(state, s_body)
            if st.orelse:
                state, _ = flow_lookup(st.orelse, name, None, state, analysis, [])
        elif isinstance(st, (ast.With, ast.AsyncWith)):
            tb = [b for b in header_bindings(st) if b.name == name]
            if tb:
                state = tb[-1:]
            st_state, stopped = flow_lookup(st.body, name, line_arg if inside else None,
                                            state, analysis, constraints)
            if inside:
                return st_state, True
            state = st_state
        elif isinstance(st, ast.Try):
            if inside:
                if line <= _body_end(st.body):
                    return flow_lookup(st.body, name, line_arg, state, analysis, constraints)
                sb, _ = flow_lookup(st.body, name, None, state, analysis, [])
                for h in st.handlers:
                    if h.lineno <= line <= (h.end_lineno or h.lineno):
                        hs = _merge(state, sb)
                        hb = handler_binding(h)
                        if hb and hb.name == name:
                            hs = [hb]
                        return flow_lookup(h.body, name, line_arg, hs, analysis, constraints)
                if st.orelse and st.orelse[0].lineno <= line <= _body_end(st.orelse):
                    return flow_lookup(st.orelse, name, line_arg, sb, analysis, constraints)
                pre = _merge(state, sb)
                return flow_lookup(st.finalbody, name, line_arg, pre, analysis, constraints)
            sb, _ = flow_lookup(st.body, name, None, state, analysis, [])
            so, _ = flow_lookup(st.orelse, name, None, sb, analysis, [])
            outs = [so]
            for h in st.handlers:
                hs = _merge(state, sb)
                hb = handler_binding(h)
                if hb and hb.name == name:
                    hs = [hb]
                r, _ = flow_lookup(h.body, name, None, hs, analysis, [])
                outs.append(r)
            state = _merge(*outs)
            state, _ = flow_lookup(st.finalbody, name, None, state, analysis, [])
        elif hasattr(st, "body") and isinstance(getattr(st, "body"), list) and \
                not isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            # other compound statements (e.g. match)
            if inside:
                return state, True
            s_body, _ = flow_lookup(st.body, name, None, state, analysis, [])
            state = _merge(state, s_body)
        else:
            if inside:
                return state, True
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if st.name != name:
                    continue
            elif isinstance(st, (ast.Expr, ast.Return, ast.Pass, ast.Raise, ast.Assert,
                                 ast.Delete, ast.Global, ast.Nonlocal, ast.Break,
                                 ast.Continue)):
                continue
            bs = [b for b in simple_bindings(st, analysis) if b.name == name]
            if bs:
                state = bs[-1:]
    return state, False


def function_params(node, analysis=None, parent=None):
    a = node.args
    positional = list(getattr(a, "posonlyargs", [])) + list(a.args)
    params = list(positional)
    if a.vararg:
        params.append(a.vararg)
    params.extend(a.kwonlyargs)
    if a.kwarg:
        params.append(a.kwarg)
    defaults = {}
    for p, d in zip(reversed(positional), reversed(a.defaults)):
        defaults[id(p)] = d
    for p, d in zip(a.kwonlyargs, a.kw_defaults):
        if d is not None:
            defaults[id(p)] = d
    out = []
    for p in params:
        b = Binding("param", p.arg, node.lineno, target=p, stmt=node,
                    annotation=p.annotation, analysis=analysis)
        b.default = defaults.get(id(p))
        out.append(b)
    if isinstance(parent, ast.ClassDef) and positional and not isinstance(node, ast.Lambda):
        decos = {decorator_name(d) for d in node.decorator_list}
        if "staticmethod" not in decos:
            out[0].node = parent
            out[0].first_param = "cls" if "classmethod" in decos else "self"
    return out


def decorator_name(d):
    if isinstance(d, ast.Call):
        d = d.func
    if isinstance(d, ast.Name):
        return d.id
    if isinstance(d, ast.Attribute):
        return d.attr
    return None


# --------------------------------------------------------------------------- analysis

class Analysis:
    """Static analysis of one source file."""

    def __init__(self, source, path, loader, max_line=None, namespace=False):
        self.path = path
        self.namespace = namespace
        if namespace:
            self.dir = os.path.abspath(path)
            self.pkg_dir = self.dir
        else:
            self.dir = os.path.dirname(os.path.abspath(path)) if path else os.getcwd()
            self.pkg_dir = self.dir if path and os.path.basename(path) == "__init__.py" \
                else None
        self.loader = loader
        self.source = source
        self.lines = source.split("\n")
        self.tree = tolerant_parse(source)
        self.max_line = max_line
        self._parents = None
        self.stub = None        # Analysis of the matching .pyi stub, if any
        self.modname = None     # module name override (stubs/ directory)

    @property
    def parents(self):
        if self._parents is None:
            self._parents = {}
            for n in ast.walk(self.tree):
                for c in ast.iter_child_nodes(n):
                    self._parents[id(c)] = n
        return self._parents

    def parent(self, node):
        return self.parents.get(id(node))

    def char_col(self, lineno, byte_col):
        if lineno < 1 or lineno > len(self.lines):
            return byte_col
        line = self.lines[lineno - 1]
        return len(line.encode("utf-8")[:byte_col].decode("utf-8", "ignore"))

    def module_name(self):
        if self.modname:
            return self.modname
        root = self.loader.root
        path = os.path.abspath(self.path)
        rel = os.path.relpath(path, root)
        if rel.startswith(".."):
            rel = os.path.basename(path)
        if rel.endswith(".pyi"):
            rel = rel[:-4]
        elif rel.endswith(".py"):
            rel = rel[:-3]
        parts = [p for p in rel.replace("\\", "/").split("/") if p]
        if len(parts) > 1 and parts[-1] == "__init__":
            parts = parts[:-1]
        return ".".join(parts)

    def rel_path(self):
        path = os.path.abspath(self.path)
        rel = os.path.relpath(path, self.loader.root)
        if rel.startswith(".."):
            rel = os.path.basename(path)
        return rel.replace(os.sep, "/").replace("\\", "/")

    def qualname(self, node, name=None):
        parts = [name or node.name]
        p = self.parent(node)
        while p is not None and not isinstance(p, ast.Module):
            if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                parts.append(p.name)
            p = self.parent(p)
        parts.append(self.module_name())
        return ".".join(reversed(parts))

    def enclosing_def(self, node):
        p = self.parent(node)
        while p is not None and not isinstance(p, ast.Module):
            if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                return p
            p = self.parent(p)
        return None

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
            key = os.path.abspath(local.path)
            if key in self.loader.star_active:
                return out
            self.loader.star_active.add(key)
            try:
                gbs = local.global_bindings()
            finally:
                self.loader.star_active.discard(key)
            for b in gbs:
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
        names = self.all_names_list()
        return None if names is None else set(names)

    def all_names_list(self):
        for st in self.tree.body:
            if isinstance(st, ast.Assign):
                for t in st.targets:
                    if isinstance(t, ast.Name) and t.id == "__all__" and \
                            isinstance(st.value, (ast.List, ast.Tuple)):
                        return [e.value for e in st.value.elts
                                if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        return None


_STDLIB = set(getattr(sys, "stdlib_module_names", ())) | set(sys.builtin_module_names)


def is_stdlib(module):
    return bool(module) and module.split(".")[0] in _STDLIB


def _within(path, root):
    try:
        return os.path.commonpath([os.path.abspath(path), os.path.abspath(root)]) == \
            os.path.abspath(root)
    except ValueError:
        return False


# Global, per-invocation configuration (set by the CLI before analysis).
SETTINGS = {"case_insensitive": True, "dynamic_params": True, "smart_sys_path": True,
            "add_bracket": False}
PATHS = {"sys_path": [], "added_sys_path": []}


class Loader:
    def search_paths(self):
        """Import roots, in order: explicit/auto-detected paths, then added ones."""
        explicit = [os.path.abspath(p) for p in PATHS["sys_path"]]
        if explicit:
            paths = explicit
        elif SETTINGS["smart_sys_path"]:
            paths = [self.root]
        else:
            paths = []
        for p in PATHS["added_sys_path"]:
            p = os.path.abspath(p)
            if p not in paths:
                paths.append(p)
        return paths

    def __init__(self, root=None):
        self.cache = {}
        self.files = {}
        self.loading = set()
        self.star_active = set()
        self.root = os.path.abspath(root or os.getcwd())

    @staticmethod
    def find_in(base, parts):
        """Path of module `parts` under directory `base`: a .py file, a package
        __init__.py, or a namespace package directory.  None if not found."""
        cur = base
        for i, part in enumerate(parts):
            p = os.path.join(cur, part)
            last = i == len(parts) - 1
            if os.path.isdir(p):
                init = os.path.join(p, "__init__.py")
                if last:
                    if os.path.isfile(init):
                        return init
                    if os.path.isfile(p + ".py"):
                        return p + ".py"
                    return p
                cur = p
                continue
            if last and os.path.isfile(p + ".py"):
                return p + ".py"
            return None
        return None

    def load_file(self, path):
        path = os.path.abspath(path)
        if path in self.files:
            return self.files[path]
        result = None
        try:
            if os.path.isdir(path):
                result = Value("module", obj=Analysis("", path, self, namespace=True))
            else:
                with open(path, "rb") as f:
                    src = f.read().decode("utf-8", "replace")
                src = src.replace("\r\n", "\n").replace("\r", "\n")
                result = Value("module", obj=Analysis(src, path, self))
                if path.endswith(".py"):
                    self._attach_stub(result.obj)
        except Exception:
            result = None
        self.files[path] = result
        return result

    def find_stub(self, analysis):
        """Path of the .pyi stub for a module: adjacent first, then stubs/."""
        path = os.path.abspath(analysis.path)
        adjacent = path[:-3] + ".pyi"
        if os.path.isfile(adjacent):
            return adjacent
        parts = [p for p in analysis.module_name().split(".") if p]
        if not parts:
            return None
        base = os.path.join(self.root, "stubs", *parts)
        for cand in (base + ".pyi", os.path.join(base, "__init__.pyi")):
            if os.path.isfile(cand):
                return cand
        return None

    def _attach_stub(self, analysis):
        stub = self.find_stub(analysis)
        if not stub:
            return
        try:
            with open(stub, "rb") as f:
                src = f.read().decode("utf-8", "replace")
        except OSError:
            return
        src = src.replace("\r\n", "\n").replace("\r", "\n")
        sa = Analysis(src, stub, self)
        sa.modname = analysis.module_name()
        analysis.stub = sa

    def load(self, module, level, base_dir):
        """Return a module Value (local static or stdlib module) or None.

        `base_dir` is the directory of the importing file (for relative imports)."""
        key = (module, level, base_dir if level else None)
        if key in self.cache:
            return self.cache[key]
        if key in self.loading:
            return None
        self.loading.add(key)
        result = None
        try:
            parts = module.split(".") if module else []
            if level:
                base = os.path.abspath(base_dir or self.root)
                for _ in range(level - 1):
                    base = os.path.dirname(base)
                if _within(base, self.root):
                    if parts:
                        local = self.find_in(base, parts)
                    else:
                        init = os.path.join(base, "__init__.py")
                        local = init if os.path.isfile(init) else base
                    if local:
                        result = self.load_file(local)
            elif parts:
                local = None
                for sp in self.search_paths():
                    local = self.find_in(sp, parts)
                    if local:
                        break
                if local:
                    result = self.load_file(local)
                elif is_stdlib(module):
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

    def submodule(self, mod, name):
        """Submodule `name` of a module Value (package), or None."""
        if mod is None:
            return None
        if mod.kind == "module":
            d = mod.obj.pkg_dir
            if d is None:
                return None
            local = self.find_in(d, [name])
            return self.load_file(local) if local else None
        if mod.kind == "pymodule" and hasattr(mod.obj, "__path__"):
            return self.load(mod.obj.__name__ + "." + name, 0, None)
        return None


# --------------------------------------------------------------------------- scopes

class Scope:
    """A scope: module (node None), function or class body.

    `line` limits flow-sensitive lookup (None: end of scope);
    `list_line` limits the bindings listed for completion."""

    def __init__(self, analysis, node, line=None, params=None, list_line="same"):
        self.analysis = analysis
        self.node = node
        self.line = line
        self.list_line = line if list_line == "same" else list_line
        self.params = params or []
        self.body = node.body if node is not None else analysis.tree.body
        self._bindings = None

    @property
    def bindings(self):
        if self._bindings is None:
            self._bindings = self.params + collect_bindings(self.body, self.analysis,
                                                            self.list_line)
        return self._bindings

    def at(self, line):
        return Scope(self.analysis, self.node, line, self.params)

    def lookup_all(self, name):
        constraints = []
        init = [p for p in self.params if p.name == name][-1:]
        state, _ = flow_lookup(self.body, name, self.line, init, self.analysis, constraints)
        return state, constraints

    def lookup(self, name):
        state, _ = self.lookup_all(name)
        return state[-1] if state else None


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
    """Scopes from innermost to outermost (excluding builtins), by indentation."""
    chain = enclosing_nodes(analysis.tree, lines, line_no, indent)
    scopes = [Scope(analysis, None, line_no)]
    for i, node in enumerate(chain):
        innermost = i == len(chain) - 1
        if isinstance(node, ast.ClassDef):
            if innermost:
                scopes.append(Scope(analysis, node, line_no))
        else:
            parent = chain[i - 1] if i > 0 else None
            scopes.append(Scope(analysis, node, line_no,
                                params=function_params(node, analysis, parent)))
    for s in scopes[:-1]:
        s.line = None
    scopes.reverse()
    return scopes


def scopes_for_node(analysis, node, line_no):
    """Scopes (innermost first) visible from an AST node located at line_no."""
    scopes = []
    innermost = True
    child = node
    p = analysis.parent(node)
    while p is not None and not isinstance(p, ast.Module):
        if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if any(c is child for c in p.body):
                scopes.append(Scope(analysis, p, line_no if innermost else None,
                                    params=function_params(p, analysis, analysis.parent(p)),
                                    list_line=line_no))
                innermost = False
        elif isinstance(p, ast.ClassDef):
            if any(c is child for c in p.body):
                if innermost:
                    scopes.append(Scope(analysis, p, line_no))
                innermost = False
        child = p
        p = analysis.parent(p)
    scopes.append(Scope(analysis, None, line_no if innermost else None, list_line=line_no))
    return scopes


def own_nodes(func):
    """Walk the body of a function without descending into nested scopes."""
    stack = list(func.body)
    while stack:
        n = stack.pop()
        yield n
        for c in ast.iter_child_nodes(n):
            if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                              ast.Lambda)):
                continue
            stack.append(c)


# --------------------------------------------------------------------------- inference

class Inferer:
    MAX_DEPTH = 40

    def __init__(self, loader):
        self.loader = loader
        self.depth = 0
        self.active = set()

    # -- scopes
    def module_scopes(self, analysis):
        return [Scope(analysis, None)]

    def function_scopes(self, analysis, func):
        scopes = [Scope(analysis, func, None,
                        params=function_params(func, analysis, analysis.parent(func)))]
        p = analysis.parent(func)
        while p is not None and not isinstance(p, ast.Module):
            if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef)):
                scopes.append(Scope(analysis, p, None,
                                    params=function_params(p, analysis, analysis.parent(p))))
            p = analysis.parent(p)
        scopes.append(Scope(analysis, None))
        return scopes

    # -- name lookup
    def lookup_bindings(self, name, scopes):
        """(bindings, scope_index or None, constraints)."""
        constraints = []
        for i, s in enumerate(scopes):
            bs, cons = s.lookup_all(name)
            constraints.extend(cons)
            if bs:
                return bs, i, constraints
        if hasattr(builtins, name):
            return [Binding("pyobj", name, obj=getattr(builtins, name))], None, constraints
        return [], None, constraints

    def lookup(self, name, scopes):
        bs, idx, _ = self.lookup_bindings(name, scopes)
        if not bs:
            return None, None
        return bs[-1], (scopes[idx] if idx is not None else None)

    # -- binding values
    def binding_values(self, b, scopes):
        if self.depth > self.MAX_DEPTH or id(b) in self.active:
            return []
        self.depth += 1
        self.active.add(id(b))
        try:
            return unique_values(self._binding_values(b, scopes or []))
        finally:
            self.depth -= 1
            self.active.discard(id(b))

    def binding_value(self, b, scopes):
        vals = self.binding_values(b, scopes)
        return vals[0] if vals else None

    def _annotation_instances(self, ann, scopes):
        out = []
        if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
            try:
                ann = ast.parse(ann.value, mode="eval").body
            except SyntaxError:
                return []
        if isinstance(ann, ast.Constant) and ann.value is None:
            return [NONE_VALUE]
        if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
            return self._annotation_instances(ann.left, scopes) + \
                self._annotation_instances(ann.right, scopes)
        for v in self.infer_values(ann, scopes):
            inst = self.instantiate(v)
            if inst is not None:
                out.append(inst)
        return out

    def instantiate(self, v):
        if v.kind == "class":
            return Value("instance", node=v.node, scope=v.scope)
        if v.kind == "pyclass":
            if v.obj is type(None):
                return NONE_VALUE
            return Value("pyinstance", obj=v.obj)
        return None

    def _binding_values(self, b, scopes):
        analysis = scopes[0].analysis if scopes else b.analysis
        if b.kind == "def":
            return [Value("function", node=b.node, scope=analysis)]
        if b.kind == "class":
            return [Value("class", node=b.node, scope=analysis)]
        if b.kind == "assign":
            sc = scopes
            if scopes and b.lineno:
                at = (b.stmt.lineno, b.stmt.col_offset) if isinstance(b.stmt, ast.stmt) \
                    else b.lineno
                sc = [scopes[0].at(at)] + list(scopes[1:])
            if b.value_node is not None:
                vals = self.infer_values(b.value_node, sc)
                if vals:
                    return vals
            if b.annotation is not None:
                return self._annotation_instances(b.annotation, sc)
            return []
        if b.kind == "param":
            if b.node is not None:
                a = b.analysis or analysis
                if b.first_param == "cls":
                    return [Value("class", node=b.node, scope=a)]
                return [Value("instance", node=b.node, scope=a)]
            outer = list(scopes[1:]) if scopes else []
            vals = []
            if b.annotation is not None:
                vals = self._annotation_instances(b.annotation, outer)
            if not vals and b.default is not None:
                vals = self.infer_values(b.default, outer)
            if not vals and b.annotation is None:
                vals = self.call_site_values(b)
            return vals
        if b.kind == "import":
            v = self.loader.load(b.module, 0, analysis.dir if analysis else os.getcwd())
            return [v] if v else []
        if b.kind == "from_import":
            base = analysis.dir if analysis else os.getcwd()
            mod = self.loader.load(b.module, b.level, base)
            if mod is not None:
                vals = self.attribute_values(mod, b.attr)
                if vals:
                    return vals
            v = self.loader.submodule(mod, b.attr)
            return [v] if v else []
        if b.kind == "pyobj":
            return [py_value(b.obj)]
        if b.kind == "binding":
            local, inner = b.obj
            return self.binding_values(inner, self.module_scopes(local))
        return []

    def call_site_values(self, b):
        """Infer an unannotated parameter from call sites in its own file."""
        if not SETTINGS["dynamic_params"]:
            return []
        func, analysis = b.stmt, b.analysis
        if analysis is None or not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return []
        a = func.args
        if b.target is a.vararg or b.target is a.kwarg:
            return []
        key = ("callsite", id(b.target))
        if key in self.active:
            return []
        posonly = list(getattr(a, "posonlyargs", []))
        positional = posonly + list(a.args)
        pos_index = next((i for i, p in enumerate(positional) if p is b.target), None)
        kwable = not any(p is b.target for p in posonly)
        parent = analysis.parent(func)
        is_method = isinstance(parent, ast.ClassDef) and \
            "staticmethod" not in {decorator_name(d) for d in func.decorator_list}
        is_init = is_method and func.name == "__init__"
        name = parent.name if is_init else func.name
        self.active.add(key)
        out = []
        try:
            for call in ast.walk(analysis.tree):
                if not isinstance(call, ast.Call):
                    continue
                f = call.func
                if isinstance(f, ast.Name) and f.id == name:
                    offset = 1 if is_init else 0
                elif isinstance(f, ast.Attribute) and f.attr == name:
                    offset = 1 if is_method else 0
                else:
                    continue
                arg = None
                if kwable:
                    for kw in call.keywords:
                        if kw.arg == b.name:
                            arg = kw.value
                if arg is None and pos_index is not None:
                    i = pos_index - offset
                    if 0 <= i < len(call.args) and not any(
                            isinstance(x, ast.Starred) for x in call.args[:i + 1]):
                        arg = call.args[i]
                if arg is None:
                    continue
                scopes = scopes_for_node(analysis, call, call.lineno)
                out.extend(self.infer_values(arg, scopes))
        finally:
            self.active.discard(key)
        return out

    # -- expressions
    def infer_expr(self, node, scopes):
        vals = self.infer_values(node, scopes)
        return vals[0] if vals else None

    def infer_values(self, node, scopes):
        if node is None or self.depth > self.MAX_DEPTH:
            return []
        self.depth += 1
        try:
            return unique_values(self._infer(node, scopes))
        finally:
            self.depth -= 1

    def _infer(self, node, scopes):
        if isinstance(node, ast.Constant):
            return [Value("pyinstance", obj=type(node.value))]
        if isinstance(node, (ast.List, ast.ListComp)):
            return [Value("pyinstance", obj=list)]
        if isinstance(node, (ast.Dict, ast.DictComp)):
            return [Value("pyinstance", obj=dict)]
        if isinstance(node, (ast.Set, ast.SetComp)):
            return [Value("pyinstance", obj=set)]
        if isinstance(node, ast.Tuple):
            return [Value("pyinstance", obj=tuple)]
        if isinstance(node, ast.JoinedStr):
            return [Value("pyinstance", obj=str)]
        if isinstance(node, ast.GeneratorExp):
            return [Value("pyinstance", obj=types.GeneratorType)]
        if isinstance(node, ast.Lambda):
            return [Value("pyinstance", obj=types.FunctionType)]
        if isinstance(node, ast.Compare):
            return [Value("pyinstance", obj=bool)]
        if isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.Not):
                return [Value("pyinstance", obj=bool)]
            return [v for v in self.infer_values(node.operand, scopes)
                    if v.kind == "pyinstance"]
        if isinstance(node, ast.BinOp):
            left = self.infer_values(node.left, scopes)
            right = self.infer_values(node.right, scopes)
            out = [v for v in left if v.kind == "pyinstance" and v.obj is not type(None)]
            if out and right and all(r.kind == "pyinstance" for r in right):
                if any(v.obj is float for v in right) and all(v.obj is int for v in out):
                    return [Value("pyinstance", obj=float)]
                return out
            return out if not right else [v for v in out if any(
                r.kind == "pyinstance" and r.obj is v.obj for r in right)]
        if isinstance(node, ast.BoolOp):
            out = []
            for v in node.values:
                out.extend(self.infer_values(v, scopes))
            return out
        if isinstance(node, ast.IfExp):
            return self.infer_values(node.body, scopes) + \
                self.infer_values(node.orelse, scopes)
        if isinstance(node, ast.NamedExpr):
            return self.infer_values(node.value, scopes)
        if isinstance(node, ast.Name):
            bs, idx, constraints = self.lookup_bindings(node.id, scopes)
            sub = scopes[idx:] if idx is not None else scopes
            vals = []
            for b in bs:
                vals.extend(self.binding_values(b, sub))
            vals = unique_values(vals)
            for test, positive in constraints:
                vals = self.narrow(vals, node.id, test, positive, scopes)
            return vals
        if isinstance(node, ast.Attribute):
            out = []
            for base in self.infer_values(node.value, scopes):
                out.extend(self.attribute_values(base, node.attr))
            return out
        if isinstance(node, ast.Call):
            out = []
            for f in self.infer_values(node.func, scopes):
                out.extend(self.call_values(f))
            return out
        return []

    def call_values(self, f):
        if f.kind == "class":
            return [Value("instance", node=f.node, scope=f.scope)]
        if f.kind == "pyclass":
            if f.obj is type(None):
                return [NONE_VALUE]
            return [Value("pyinstance", obj=f.obj)]
        if f.kind == "function":
            return self.return_values(f)
        return []

    def return_values(self, f):
        node, analysis = f.node, f.scope
        key = ("ret", id(node))
        if key in self.active or analysis is None:
            return []
        self.active.add(key)
        try:
            if getattr(node, "returns", None) is not None:
                fs = self.function_scopes(analysis, node)[1:]
                ann = self._annotation_instances(node.returns, fs)
                if ann:
                    return ann
            nodes = list(own_nodes(node))
            if any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in nodes):
                return [Value("pyinstance", obj=types.GeneratorType)]
            rets = sorted((n for n in nodes if isinstance(n, ast.Return)),
                          key=lambda n: (n.lineno, n.col_offset))
            if not rets:
                return [NONE_VALUE]
            fscopes = self.function_scopes(analysis, node)
            out = []
            for r in rets:
                if r.value is None:
                    out.append(NONE_VALUE)
                else:
                    out.extend(self.infer_values(
                        r.value, [fscopes[0].at(r.lineno)] + fscopes[1:]))
            return out
        finally:
            self.active.discard(key)

    # -- narrowing
    def _matches_class(self, v, cls):
        if v.kind == "instance":
            for c in self.class_bases(Value("class", node=v.node, scope=v.scope)):
                if cls.kind == "class" and c.kind == "class" and c.node is cls.node:
                    return True
                if cls.kind == "pyclass" and c.kind == "pyclass":
                    try:
                        if issubclass(c.obj, cls.obj):
                            return True
                    except TypeError:
                        pass
            if cls.kind == "pyclass" and cls.obj is object:
                return True
            return False
        if v.kind == "pyinstance" and cls.kind == "pyclass":
            try:
                return issubclass(v.obj, cls.obj)
            except TypeError:
                return False
        return False

    def narrow(self, vals, name, test, positive, scopes):
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            return self.narrow(vals, name, test.operand, not positive, scopes)
        if isinstance(test, ast.BoolOp):
            if isinstance(test.op, ast.And) and positive:
                for t in test.values:
                    vals = self.narrow(vals, name, t, True, scopes)
                return vals
            if isinstance(test.op, ast.Or) and not positive:
                for t in test.values:
                    vals = self.narrow(vals, name, t, False, scopes)
                return vals
            return vals
        if isinstance(test, ast.Call) and isinstance(test.func, ast.Name) \
                and test.func.id == "isinstance" and len(test.args) == 2 \
                and isinstance(test.args[0], ast.Name) and test.args[0].id == name:
            cls_nodes = test.args[1].elts if isinstance(test.args[1], ast.Tuple) \
                else [test.args[1]]
            classes = []
            for cn in cls_nodes:
                classes.extend(c for c in self.infer_values(cn, scopes)
                               if c.kind in ("class", "pyclass"))
            if not classes:
                return vals
            if positive:
                kept = [v for v in vals if any(self._matches_class(v, c) for c in classes)]
                if not kept:
                    kept = [x for x in (self.instantiate(c) for c in classes) if x]
                return kept
            return [v for v in vals if not any(self._matches_class(v, c) for c in classes)]
        if isinstance(test, ast.Compare) and len(test.ops) == 1 \
                and isinstance(test.left, ast.Name) and test.left.id == name \
                and isinstance(test.comparators[0], ast.Constant) \
                and test.comparators[0].value is None \
                and isinstance(test.ops[0], (ast.Is, ast.IsNot)):
            want_none = isinstance(test.ops[0], ast.Is) == positive
            is_none = lambda v: v.kind == "pyinstance" and v.obj is type(None)
            if want_none:
                return [NONE_VALUE]
            return [v for v in vals if not is_none(v)]
        if isinstance(test, ast.Name) and test.id == name and positive:
            return [v for v in vals if not (v.kind == "pyinstance" and v.obj is type(None))]
        return vals

    # -- attributes
    def class_bases(self, value, seen=None):
        """Yield the class value and its bases (local class Values or pyclass)."""
        seen = seen if seen is not None else set()
        if id(value.node) in seen:
            return
        seen.add(id(value.node))
        yield value
        scopes = self.module_scopes(value.scope)
        for base in value.node.bases:
            for bv in self.infer_values(base, scopes):
                if bv.kind == "class":
                    yield from self.class_bases(bv, seen)
                elif bv.kind == "pyclass":
                    yield bv

    def class_members(self, value, instance):
        """dict name -> (Binding, scopes) for a local class value."""
        members = {}
        bases = list(self.class_bases(value))
        for cls in reversed(bases):
            if cls.kind == "pyclass":
                for n in dir(cls.obj):
                    try:
                        members[n] = (Binding("pyobj", n, obj=getattr(cls.obj, n)), None)
                    except Exception:
                        pass
                continue
            scopes = self.module_scopes(cls.scope)
            body_scope = Scope(cls.scope, cls.node)
            local = {}
            for b in body_scope.bindings:
                local[b.name] = (b, [body_scope] + scopes)
            if instance:
                inits = [st for st in cls.node.body
                         if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef))
                         and st.name == "__init__"]
                for st in inits:
                    self._self_attrs(cls.scope, st, local)
            members.update(local)
        if not any(c.kind == "pyclass" for c in bases):
            for n in dir(object):
                if n not in members:
                    members[n] = (Binding("pyobj", n, obj=getattr(object, n)), None)
        return members

    def _self_attrs(self, analysis, func, members):
        params = func.args.args
        if not params:
            return
        selfname = params[0].arg
        fscopes = self.function_scopes(analysis, func)
        for node in own_nodes(func):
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
                    members[t.attr] = (Binding(
                        "assign", t.attr, node.lineno, value_node=value, target=t,
                        stmt=node, annotation=getattr(node, "annotation", None)),
                        fscopes)

    def attributes(self, value):
        """dict name -> (Binding, scopes)"""
        if value is None:
            return {}
        if value.kind == "module":
            out = {}
            for local in (value.obj, value.obj.stub):
                if local is None:
                    continue
                scopes = self.module_scopes(local)
                for b in scopes[0].bindings:
                    if not b.name.startswith("_"):
                        out[b.name] = (b, scopes)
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
            if value.kind in ("pyinstance", "pyclass"):
                target = value.obj
            elif value.kind == "function":
                target = types.FunctionType
            else:
                target = value.obj
            out = {}
            for n in dir(target):
                try:
                    out[n] = (Binding("pyobj", n, obj=getattr(target, n)), None)
                except Exception:
                    pass
            return out
        return {}

    def union_attributes(self, values):
        out = {}
        for v in values:
            for n, item in self.attributes(v).items():
                out.setdefault(n, item)
        return out

    def member_bindings(self, value, name):
        """[(Binding, scopes)] for attribute `name` of value."""
        if value.kind == "module":
            scopes = self.module_scopes(value.obj)
            bs, _ = scopes[0].lookup_all(name)
            if not bs:
                return self.stub_member_bindings(value, name)
            return [(b, scopes) for b in bs]
        if value.kind == "pymodule":
            try:
                return [(Binding("pyobj", name, obj=getattr(value.obj, name)), None)]
            except Exception:
                return []
        attrs = self.attributes(value)
        if name in attrs:
            return [attrs[name]]
        return []

    def stub_member_bindings(self, value, name):
        """[(Binding, scopes)] for `name` in the stub of a module Value."""
        stub = value.obj.stub if value.kind == "module" else None
        if stub is None:
            return []
        scopes = self.module_scopes(stub)
        bs, _ = scopes[0].lookup_all(name)
        return [(b, scopes) for b in bs]

    def attribute_values(self, value, name):
        if value.kind == "pymodule":
            try:
                return [py_value(getattr(value.obj, name))]
            except Exception:
                pass
            v = self.loader.submodule(value, name)
            return [v] if v else []
        if value.kind == "module":
            out = []
            pairs = self.stub_member_bindings(value, name) or \
                self.member_bindings(value, name)
            for b, scopes in pairs:
                out.extend(self.binding_values(b, scopes))
            if out:
                return out
            v = self.loader.submodule(value, name)
            return [v] if v else []
        out = []
        for b, scopes in self.member_bindings(value, name):
            vals = self.binding_values(b, scopes or [])
            if value.kind == "instance" and b.kind == "def" and \
                    "property" in {decorator_name(d) for d in b.node.decorator_list}:
                res = []
                for v in vals:
                    res.extend(self.return_values(v))
                vals = res
            out.extend(vals)
        return out

    # -- description (completion)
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


# --------------------------------------------------------------------------- text helpers

def is_ident_char(ch):
    return ch == "_" or ch.isalnum()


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
