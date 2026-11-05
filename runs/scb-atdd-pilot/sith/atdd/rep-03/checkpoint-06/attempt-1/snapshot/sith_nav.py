"""`infer` and `goto` support for sith."""

import ast
import inspect
import io
import json
import keyword
import os
import re
import tokenize

from sith_engine import (SithError, Analysis, Binding, Inferer, Loader, Scope, Value,
                         NONE_VALUE, build_scopes, function_params, py_value,
                         scopes_for_node, simple_bindings, _indent_of, extract_receiver,
                         is_ident_char)


# --------------------------------------------------------------------------- input

def read_source(path, line_no, col):
    """Read a file and validate the cursor; return the list of lines."""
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
    if col < 0 or col > len(lines[line_no - 1]):
        raise SithError("column %d out of range" % col)
    return lines


def _in_string_or_comment(source, line_no, col):
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type in (tokenize.STRING, tokenize.COMMENT):
                if tok.start <= (line_no, col) < tok.end:
                    return True
            if tok.start[0] > line_no:
                break
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    return False


# --------------------------------------------------------------------------- definitions

_DEF_RE = {}


def def_name_pos(analysis, node):
    kw = "class" if isinstance(node, ast.ClassDef) else "def"
    line = analysis.lines[node.lineno - 1] if node.lineno <= len(analysis.lines) else ""
    start = analysis.char_col(node.lineno, node.col_offset)
    m = re.compile(r"\b%s\s+(%s)\b" % (kw, re.escape(node.name))).search(line, start)
    if m:
        return node.lineno, m.start(1)
    return node.lineno, start


def _segment(analysis, node):
    try:
        seg = ast.get_source_segment(analysis.source, node)
    except Exception:
        seg = None
    if not seg:
        seg = analysis.lines[node.lineno - 1].strip() if node.lineno <= len(analysis.lines) else ""
    return seg


def _first_line(text):
    return text.split("\n")[0].strip()


def _signature(node):
    try:
        return ast.unparse(node.args)
    except Exception:
        return "..."


def node_definition(analysis, node, typ=None):
    line, col = def_name_pos(analysis, node)
    is_class = isinstance(node, ast.ClassDef)
    typ = typ or ("class" if is_class else "function")
    if typ == "instance":
        desc = "instance of %s" % node.name
    elif is_class:
        desc = "class %s" % node.name
    else:
        desc = "def %s(%s)" % (node.name, _signature(node))
    return {
        "name": node.name,
        "type": typ,
        "full_name": analysis.qualname(node),
        "module_path": analysis.rel_path(),
        "line": line,
        "column": col,
        "description": desc,
        "docstring": ast.get_docstring(node) or "",
    }


def _py_full_name(obj):
    name = getattr(obj, "__qualname__", None) or getattr(obj, "__name__", None) or \
        type(obj).__name__
    mod = getattr(obj, "__module__", None)
    if not mod:
        owner = getattr(obj, "__objclass__", None) or getattr(obj, "__self__", None)
        if owner is not None and not isinstance(owner, type):
            owner = type(owner)
        mod = getattr(owner, "__module__", None) if owner is not None else None
        if owner is not None and "." not in name:
            name = owner.__qualname__ + "." + name
    return "%s.%s" % (mod or "builtins", name)


def _py_doc(obj):
    try:
        return inspect.getdoc(obj) or ""
    except Exception:
        return ""


def _builtin_def(name, typ, full_name, desc, doc):
    return {"name": name, "type": typ, "full_name": full_name, "module_path": "",
            "line": 0, "column": 0, "description": desc, "docstring": doc}


def value_definition(v):
    if v.kind == "function":
        return node_definition(v.scope, v.node)
    if v.kind == "class":
        # `infer` on a class reports the position of the class statement itself
        d = node_definition(v.scope, v.node)
        d["column"] = v.scope.char_col(v.node.lineno, v.node.col_offset)
        return d
    if v.kind == "instance":
        return node_definition(v.scope, v.node, "instance")
    if v.kind == "module":
        a = v.obj
        full = a.module_name()
        short = full.split(".")[-1]
        return {"name": short, "type": "module", "full_name": full,
                "module_path": a.rel_path(), "line": 1, "column": 0,
                "description": "module %s" % short,
                "docstring": ast.get_docstring(a.tree) or ""}
    if v.kind == "pymodule":
        full = v.obj.__name__
        short = full.split(".")[-1]
        return _builtin_def(short, "module", full, "module %s" % short, _py_doc(v.obj))
    if v.kind == "pyclass":
        n = v.obj.__name__
        return _builtin_def(n, "class", _py_full_name(v.obj), "class %s" % n, _py_doc(v.obj))
    if v.kind == "pyinstance":
        n = v.obj.__name__
        return _builtin_def(n, "instance", _py_full_name(v.obj), "instance of %s" % n,
                            _py_doc(v.obj))
    if v.kind == "pyobj":
        obj = v.obj
        n = getattr(obj, "__name__", None) or type(obj).__name__
        if callable(obj):
            try:
                sig = str(inspect.signature(obj))
            except (TypeError, ValueError):
                sig = "(...)"
            return _builtin_def(n, "function", _py_full_name(obj), "def %s%s" % (n, sig),
                                _py_doc(obj))
        t = type(obj)
        return _builtin_def(t.__name__, "instance", _py_full_name(t),
                            "instance of %s" % t.__name__, _py_doc(t))
    return None


TYPE_OF_KIND = {"module": "module", "pymodule": "module", "class": "class",
                "pyclass": "class", "function": "function", "pyobj": "function",
                "instance": "instance", "pyinstance": "instance"}


def binding_definition(inferer, b, analysis, scopes):
    if b.kind == "binding":
        local, inner = b.obj
        return binding_definition(inferer, inner, local, [Scope(local, None)])
    if b.kind in ("def", "class"):
        return node_definition(b.analysis or analysis, b.node)
    if b.kind == "pyobj":
        return value_definition(py_value(b.obj))
    if analysis is None:
        return None
    if b.kind == "param":
        t = b.target
        func = b.stmt
        owner = func if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)) \
            else analysis.enclosing_def(func)
        full = analysis.qualname(owner, None) + "." + b.name if owner is not None \
            else analysis.module_name() + "." + b.name
        return {"name": b.name, "type": "param", "full_name": full,
                "module_path": analysis.rel_path(), "line": t.lineno,
                "column": analysis.char_col(t.lineno, t.col_offset),
                "description": "param %s" % b.name, "docstring": ""}
    if b.kind in ("import", "from_import"):
        line, col = b.pos or (b.lineno, analysis.char_col(b.stmt.lineno, b.stmt.col_offset))
        try:
            vals = inferer.binding_values(b, scopes)
        except Exception:
            vals = []
        typ = TYPE_OF_KIND.get(vals[0].kind, "statement") if vals else \
            ("module" if b.kind == "import" else "statement")
        if b.kind == "import":
            full = b.module
        else:
            full = "." * b.level + ((b.module + ".") if b.module else "") + b.attr
        return {"name": b.name, "type": typ, "full_name": full,
                "module_path": analysis.rel_path(), "line": line, "column": col,
                "description": " ".join(_segment(analysis, b.stmt).split()),
                "docstring": ""}
    # assignment-like
    t = b.target
    stmt = b.stmt
    if isinstance(t, ast.Name):
        line, col = t.lineno, analysis.char_col(t.lineno, t.col_offset)
    elif isinstance(t, ast.Attribute):
        line = t.end_lineno
        col = analysis.char_col(t.end_lineno, t.end_col_offset) - len(t.attr)
    else:
        line = stmt.lineno if stmt is not None else b.lineno
        text = analysis.lines[line - 1] if 0 < line <= len(analysis.lines) else ""
        m = re.search(r"\b%s\b" % re.escape(b.name), text)
        col = m.start() if m else 0
    owner = analysis.enclosing_def(stmt) if stmt is not None else None
    if isinstance(t, ast.Attribute) and owner is not None and \
            not isinstance(owner, ast.ClassDef):
        cls = analysis.enclosing_def(owner)
        if isinstance(cls, ast.ClassDef):
            owner = cls
    full = analysis.qualname(owner, None) + "." + b.name if owner is not None \
        else analysis.module_name() + "." + b.name
    desc = _first_line(_segment(analysis, stmt)) if stmt is not None else b.name
    return {"name": b.name, "type": "statement", "full_name": full,
            "module_path": analysis.rel_path(), "line": line, "column": col,
            "description": desc, "docstring": ""}


# --------------------------------------------------------------------------- targets

def find_target(analysis, line_no, s, e, word):
    for n in ast.walk(analysis.tree):
        lineno = getattr(n, "lineno", None)
        if lineno is None:
            continue
        if isinstance(n, ast.Name):
            if lineno == line_no and n.id == word and \
                    analysis.char_col(lineno, n.col_offset) == s:
                return "name", n
        elif isinstance(n, ast.Attribute):
            if n.end_lineno == line_no and n.attr == word and \
                    analysis.char_col(line_no, n.end_col_offset) == e:
                return "attr", n
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if n.name == word and def_name_pos(analysis, n) == (line_no, s):
                return "def", n
        elif isinstance(n, ast.arg):
            if lineno == line_no and n.arg == word and \
                    analysis.char_col(lineno, n.col_offset) == s:
                return "arg", n
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            if lineno <= line_no <= (n.end_lineno or lineno):
                for b in simple_bindings(n, analysis):
                    if b.kind in ("import", "from_import") and b.pos == (line_no, s):
                        return "import", b
    return None, None


COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _local_binding(analysis, node, name):
    """Binding from an enclosing comprehension or lambda, if any."""
    child = node
    in_iter = None
    p = analysis.parent(node)
    while p is not None and not isinstance(p, (ast.Module, ast.FunctionDef,
                                               ast.AsyncFunctionDef, ast.ClassDef)):
        if isinstance(p, ast.comprehension) and child is p.iter:
            in_iter = p
        if isinstance(p, COMPREHENSIONS):
            for gen in p.generators:
                if in_iter is p.generators[0]:
                    # the outermost iterable is evaluated in the enclosing scope
                    break
                for t in ast.walk(gen.target):
                    if isinstance(t, ast.Name) and t.id == name:
                        return Binding("assign", name, t.lineno, target=t, stmt=p)
        if isinstance(p, ast.Lambda):
            for b in function_params(p, analysis):
                if b.name == name:
                    return b
        child = p
        p = analysis.parent(p)
    return None


# --------------------------------------------------------------------------- navigate

def _sorted_unique(defs):
    out, seen = [], set()
    for d in defs:
        if d is None:
            continue
        k = json.dumps(d, sort_keys=True)
        if k not in seen:
            seen.add(k)
            out.append(d)
    out.sort(key=lambda d: (d["module_path"], d["line"], d["column"]))
    return out


def follow_binding(inf, b, analysis, scopes, seen):
    """Definitions at the end of the import chain of `b`, or None if unresolvable."""
    if b.kind == "binding":
        local, inner = b.obj
        return follow_binding(inf, inner, local, [Scope(local, None)], seen)
    if b.kind not in ("import", "from_import"):
        if analysis is None and b.kind != "pyobj":
            return None
        d = binding_definition(inf, b, analysis, scopes)
        return [d] if d else None
    if analysis is None:
        return None
    key = (os.path.abspath(analysis.path), b.name, b.lineno, b.kind)
    if key in seen:
        return None
    seen = seen | {key}
    loader = inf.loader
    if b.kind == "import":
        mod = loader.load(b.module, 0, analysis.dir)
        if mod is None or mod.kind != "module":
            return None
        return [value_definition(mod)]
    mod = loader.load(b.module, b.level, analysis.dir)
    if mod is None or mod.kind != "module":
        return None
    local = mod.obj
    mscopes = [Scope(local, None)]
    bs, _ = mscopes[0].lookup_all(b.attr)
    if bs:
        out = []
        for x in bs:
            r = follow_binding(inf, x, local, mscopes, seen)
            if r is None:
                return None
            out.extend(r)
        return out
    sub = loader.submodule(mod, b.attr)
    if sub is not None and sub.kind == "module":
        return [value_definition(sub)]
    if local.stub is not None:
        sscopes = [Scope(local.stub, None)]
        bs, _ = sscopes[0].lookup_all(b.attr)
        out = []
        for x in bs:
            r = follow_binding(inf, x, local.stub, sscopes, seen)
            if r:
                out.extend(r)
        if out:
            return out
    return None


def goto_binding(inf, b, analysis, scopes, follow):
    d = binding_definition(inf, b, analysis, scopes)
    if follow and b.kind in ("import", "from_import", "binding"):
        r = follow_binding(inf, b, analysis, scopes, frozenset())
        if r:
            return r
        if b.kind == "binding":
            # star import: fall back to the import site in the current file
            return [d]
    return [d]


def navigate(mode, path, line_no, col, root=None, follow=False, namespaces=None):
    lines = read_source(path, line_no, col)
    source = "\n".join(lines)
    cur = lines[line_no - 1]
    s = col
    while s > 0 and is_ident_char(cur[s - 1]):
        s -= 1
    e = col
    while e < len(cur) and is_ident_char(cur[e]):
        e += 1
    word = cur[s:e]
    if not word:
        raise SithError("cursor is not on a name")
    if word[0].isdigit():
        return []  # numeric literal: nothing to resolve
    if keyword.iskeyword(word) and word not in ("True", "False", "None"):
        raise SithError("cursor is on a keyword")
    if _in_string_or_comment(source, line_no, s):
        raise SithError("cursor is not on a name")

    loader = Loader(root or os.path.dirname(os.path.abspath(path)))
    analysis = Analysis(source, path, loader)
    inf = Inferer(loader)

    if word in ("True", "False", "None"):
        if mode == "goto":
            return []
        v = NONE_VALUE if word == "None" else Value("pyinstance", obj=bool)
        return [value_definition(v)]

    defs = []
    kind, node = find_target(analysis, line_no, s, e, word)

    if kind is None:
        # unparsable or unusual position: fall back to text analysis
        scopes = build_scopes(analysis, lines, line_no, _indent_of(cur))
        if s > 0 and cur[s - 1] == ".":
            recv = extract_receiver(cur[:s - 1])
            if recv is None:
                return []
            node = ast.Attribute(value=recv, attr=word, ctx=ast.Load())
            kind = "attr_scoped"
        else:
            node = ast.Name(id=word, ctx=ast.Load())
            kind = "name_scoped"
    else:
        scopes = None

    if kind == "def":
        if mode == "infer":
            kind_ = "class" if isinstance(node, ast.ClassDef) else "function"
            return [value_definition(Value(kind_, node=node, scope=analysis))]
        return [node_definition(analysis, node)]

    if kind == "import":
        b = node
        scopes = scopes_for_node(analysis, b.stmt, line_no)
        if mode == "goto":
            return _sorted_unique(goto_binding(inf, b, analysis, scopes, follow))
        return _sorted_unique(value_definition(v) for v in inf.binding_values(b, scopes))

    if kind == "arg":
        func = analysis.parent(analysis.parent(node))
        if func is None:
            return []
        params = function_params(func, analysis, analysis.parent(func))
        b = next((p for p in params if p.target is node), None)
        if b is None:
            return []
        if mode == "goto":
            return [binding_definition(inf, b, analysis, None)]
        outer = scopes_for_node(analysis, func, func.lineno)
        return _sorted_unique(value_definition(v)
                              for v in inf.binding_values(b, outer[:1] + outer))

    if kind in ("attr", "attr_scoped"):
        if scopes is None:
            scopes = scopes_for_node(analysis, node, line_no)
        receivers = inf.infer_values(node.value, scopes)
        if mode == "goto":
            for r in receivers:
                for b, bscopes in inf.member_bindings(r, node.attr):
                    a = bscopes[0].analysis if bscopes else None
                    defs.extend(goto_binding(inf, b, a, bscopes, follow))
            return _sorted_unique(defs)
        vals = []
        for r in receivers:
            vals.extend(inf.attribute_values(r, node.attr))
        return _sorted_unique(value_definition(v) for v in vals)

    # names
    if scopes is None:
        scopes = scopes_for_node(analysis, node, line_no)
        if isinstance(node.ctx, ast.Store):
            sc = scopes[0]
            full = Scope(analysis, sc.node, None, sc.params)
            b = next((x for x in full.bindings if x.target is node), None)
            if b is not None:
                if mode == "goto":
                    return [binding_definition(inf, b, analysis, scopes)]
                return _sorted_unique(value_definition(v)
                                      for v in inf.binding_values(b, scopes))
        local = _local_binding(analysis, node, word)
        if local is not None:
            if mode == "goto":
                return [binding_definition(inf, local, analysis, scopes)]
            if local.kind == "param":
                return _sorted_unique(value_definition(v)
                                      for v in inf.binding_values(local, scopes[:1] + scopes))
            return []
    bs, idx, _ = inf.lookup_bindings(word, scopes)
    if not bs and namespaces:
        # interpreter mode: runtime namespaces are a fallback for unresolved names
        from sith_env import ns_lookup, ns_definition
        entry = ns_lookup(namespaces, word)
        if entry is not None:
            return [ns_definition(word, entry)]
    if mode == "goto":
        for b in bs:
            bscopes = scopes[idx:] if idx is not None else None
            defs.extend(goto_binding(inf, b, analysis, bscopes, follow))
        return _sorted_unique(defs)
    return _sorted_unique(value_definition(v) for v in inf.infer_values(node, scopes))
