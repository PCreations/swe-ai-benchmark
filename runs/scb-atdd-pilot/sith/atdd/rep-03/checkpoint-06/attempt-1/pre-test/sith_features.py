"""`signatures`, `references`, `search` and `names` support for sith."""

import ast
import inspect
import os
import re

from sith_engine import (SithError, Analysis, Inferer, Loader, Scope, build_scopes,
                         collect_bindings, decorator_name, function_params,
                         scopes_for_node, simple_bindings, _indent_of, is_ident_char)
from sith_nav import (read_source, binding_definition, node_definition, def_name_pos,
                      _in_string_or_comment)

FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)
SCOPE_NODES = FUNCS + (ast.ClassDef,)


# =========================================================================== signatures

_STR_START = re.compile(r"""(?i)(?:rb|br|fr|rf|b|r|u|f)?('''|\"\"\"|'|")""")


def scan_brackets(text):
    """Scan Python text; return the stack of unclosed brackets [(char, offset)]
    and a list of (offset, char) of top-level-relevant tokens (brackets/commas)
    outside strings and comments."""
    stack = []
    marks = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "#":
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if ch in "'\"" or (ch.isalpha() and (i == 0 or not is_ident_char(text[i - 1]))):
            m = _STR_START.match(text, i)
            if m:
                q = m.group(1)
                j = m.end()
                raw = "r" in m.group(0)[:-len(q)].lower()
                while j < n:
                    if text[j] == "\\" and not raw:
                        j += 2
                        continue
                    if text.startswith(q, j):
                        j += len(q)
                        break
                    if len(q) == 1 and text[j] == "\n":
                        break
                    if raw and text[j] == "\\":
                        j += 2
                        continue
                    j += 1
                i = j
                continue
        if ch in "([{":
            stack.append((ch, i))
            marks.append((i, ch))
        elif ch in ")]}":
            if stack:
                stack.pop()
            marks.append((i, ch))
        elif ch in ",=":
            marks.append((i, ch))
        i += 1
    return stack, marks


def _callee_start(text, end):
    """Start offset of the callee expression ending at `end` (exclusive)."""
    j = end
    while True:
        k = j
        while k > 0 and is_ident_char(text[k - 1]):
            k -= 1
        if k == j and j > 0 and text[j - 1] in ")]":
            depth = 0
            k = j - 1
            while k >= 0:
                if text[k] in ")]":
                    depth += 1
                elif text[k] in "([":
                    depth -= 1
                    if depth == 0:
                        break
                k -= 1
            if k < 0:
                return j
            j = k
            continue
        if k == j:
            return j
        j = k
        if j > 0 and text[j - 1] == ".":
            j -= 1
            continue
        return j


def split_args(text):
    """Split call argument text into top-level segments."""
    segs, depth, start = [], 0, 0
    _, marks = scan_brackets(text)
    for off, ch in marks:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "," and depth == 0:
            segs.append(text[start:off])
            start = off + 1
    segs.append(text[start:])
    return segs


_KW_RE = re.compile(r"^\s*([A-Za-z_]\w*)\s*=(?!=)")


class Param:
    POS_ONLY, POS_OR_KW, VAR_POS, KW_ONLY, VAR_KW = range(5)

    def __init__(self, name, kind, text):
        self.name, self.kind, self.text = name, kind, text


def _unparse(node):
    try:
        return ast.unparse(node)
    except Exception:
        return "..."


def ast_params(func):
    a = func.args
    posonly = list(getattr(a, "posonlyargs", []))
    positional = posonly + list(a.args)
    defaults = {}
    for p, d in zip(reversed(positional), reversed(a.defaults)):
        defaults[id(p)] = d
    for p, d in zip(a.kwonlyargs, a.kw_defaults):
        if d is not None:
            defaults[id(p)] = d

    def render(p, prefix=""):
        s = prefix + p.arg
        if p.annotation is not None:
            s += ": " + _unparse(p.annotation)
        d = defaults.get(id(p))
        if d is not None:
            s += "=" + _unparse(d)
        return s

    out = []
    for p in positional:
        kind = Param.POS_ONLY if any(p is q for q in posonly) else Param.POS_OR_KW
        out.append(Param(p.arg, kind, render(p)))
    if a.vararg:
        out.append(Param(a.vararg.arg, Param.VAR_POS, render(a.vararg, "*")))
    for p in a.kwonlyargs:
        out.append(Param(p.arg, Param.KW_ONLY, render(p)))
    if a.kwarg:
        out.append(Param(a.kwarg.arg, Param.VAR_KW, render(a.kwarg, "**")))
    return out


_INSPECT_KINDS = {
    inspect.Parameter.POSITIONAL_ONLY: Param.POS_ONLY,
    inspect.Parameter.POSITIONAL_OR_KEYWORD: Param.POS_OR_KW,
    inspect.Parameter.VAR_POSITIONAL: Param.VAR_POS,
    inspect.Parameter.KEYWORD_ONLY: Param.KW_ONLY,
    inspect.Parameter.VAR_KEYWORD: Param.VAR_KW,
}


def _ann_text(a):
    if isinstance(a, type):
        return a.__name__ if a.__module__ == "builtins" else a.__qualname__
    return inspect.formatannotation(a)


def inspect_params(obj):
    """(params, return text or None) from a runtime callable, or None."""
    try:
        sig = inspect.signature(obj)
    except (TypeError, ValueError):
        return None
    out = []
    for p in sig.parameters.values():
        kind = _INSPECT_KINDS[p.kind]
        s = ("*" if kind == Param.VAR_POS else "**" if kind == Param.VAR_KW else "") + p.name
        if p.annotation is not inspect.Parameter.empty:
            s += ": " + _ann_text(p.annotation)
        if p.default is not inspect.Parameter.empty:
            s += "=" + repr(p.default)
        out.append(Param(p.name, kind, s))
    ret = None
    if sig.return_annotation is not inspect.Signature.empty:
        ret = _ann_text(sig.return_annotation)
    return out, ret


def param_index(params, args_text):
    """Python-style binding of the argument under the cursor to a parameter."""
    segs = split_args(args_text)
    done, cur = segs[:-1], segs[-1]
    npos = 0
    for s in done:
        st = s.strip()
        if _KW_RE.match(s) or st.startswith("*"):
            continue
        npos += 1
    m = _KW_RE.match(cur)
    if m:
        name = m.group(1)
        for i, p in enumerate(params):
            if p.name == name and p.kind in (Param.POS_OR_KW, Param.KW_ONLY):
                return i
        for i, p in enumerate(params):
            if p.kind == Param.VAR_KW:
                return i
        return None
    if cur.strip().startswith("**"):
        return next((i for i, p in enumerate(params) if p.kind == Param.VAR_KW), None)
    if cur.strip().startswith("*"):
        return next((i for i, p in enumerate(params) if p.kind == Param.VAR_POS), None)
    positional = [i for i, p in enumerate(params)
                  if p.kind in (Param.POS_ONLY, Param.POS_OR_KW)]
    if npos < len(positional):
        return positional[npos]
    return next((i for i, p in enumerate(params) if p.kind == Param.VAR_POS), None)


def _overloads(analysis, func):
    """Sibling @overload definitions of `func` in the same scope body (or [])."""
    parent = analysis.parent(func)
    body = parent.body if parent is not None and hasattr(parent, "body") else []
    return [st for st in body if isinstance(st, FUNCS) and st.name == func.name and
            "overload" in {decorator_name(d) for d in st.decorator_list}]


def _is_method(analysis, func):
    return isinstance(analysis.parent(func), ast.ClassDef) and \
        "staticmethod" not in {decorator_name(d) for d in func.decorator_list}


def _func_signature(analysis, func, name, drop_first):
    params = ast_params(func)
    if drop_first and params and params[0].kind in (Param.POS_ONLY, Param.POS_OR_KW):
        params = params[1:]
    ret = _unparse(func.returns) if func.returns is not None else None
    return {"name": name, "params": params, "ret": ret,
            "docstring": ast.get_docstring(func) or "",
            "_key": (analysis.rel_path(), func.lineno)}


def _signatures_for(inf, v, bound):
    out = []
    if v.kind == "function":
        a, func = v.scope, v.node
        funcs = _overloads(a, func) or [func]
        for fn in funcs:
            drop = _is_method(a, fn) and (bound or "classmethod" in
                                          {decorator_name(d) for d in fn.decorator_list})
            out.append(_func_signature(a, fn, fn.name, drop))
    elif v.kind == "class":
        cls_doc = ast.get_docstring(v.node) or ""
        init = None
        for c in inf.class_bases(v):
            if c.kind == "class":
                init = next((st for st in c.node.body if isinstance(st, FUNCS)
                             and st.name == "__init__"), None)
                if init is not None:
                    a = c.scope
                    break
            elif c.kind == "pyclass":
                break
        if init is not None:
            for fn in _overloads(a, init) or [init]:
                s = _func_signature(a, fn, v.node.name, True)
                s["ret"] = None
                s["docstring"] = cls_doc or s["docstring"]
                out.append(s)
        else:
            out.append({"name": v.node.name, "params": [], "ret": None,
                        "docstring": cls_doc,
                        "_key": (v.scope.rel_path(), v.node.lineno)})
    elif v.kind in ("pyobj", "pyclass"):
        obj = v.obj
        r = inspect_params(obj)
        if r is None:
            return out
        params, ret = r
        if v.kind == "pyobj" and bound and params and \
                params[0].kind in (Param.POS_ONLY, Param.POS_OR_KW) and \
                not inspect.ismethod(obj) and getattr(obj, "__self__", None) is None:
            params = params[1:]
        if v.kind == "pyclass":
            ret = None
        try:
            doc = inspect.getdoc(obj) or ""
        except Exception:
            doc = ""
        name = getattr(obj, "__name__", None) or type(obj).__name__
        out.append({"name": name, "params": params, "ret": ret, "docstring": doc,
                    "_key": ("", 0)})
    return out


def signatures(path, line_no, col, root=None):
    lines = read_source(path, line_no, col)
    offset = sum(len(l) + 1 for l in lines[:line_no - 1]) + col
    source = "\n".join(lines)
    text = source[:offset]
    stack, _ = scan_brackets(text)
    paren = None
    for ch, off in reversed(stack):
        if ch == "(":
            paren = off
            break
    if paren is None:
        return []
    start = _callee_start(text, paren)
    callee = text[start:paren]
    if not callee or callee[0].isdigit():
        return []
    prev = text[:start].rstrip()
    if re.search(r"\b(def|class)$", prev):
        return []
    try:
        node = ast.parse(callee, mode="eval").body
    except SyntaxError:
        return []
    if not isinstance(node, (ast.Name, ast.Attribute, ast.Call, ast.Subscript)):
        return []
    if isinstance(node, ast.Name) and node.id in ("if", "while", "for", "return", "and",
                                                  "or", "not", "in", "is", "elif", "with",
                                                  "assert", "yield", "lambda", "print_"):
        return []
    args_text = text[paren + 1:]

    cur = lines[line_no - 1]
    indent = _indent_of(cur)
    patched = list(lines)
    patched[line_no - 1] = " " * indent + "pass"
    loader = Loader(root or os.path.dirname(os.path.abspath(path)))
    analysis = Analysis("\n".join(patched), path, loader)
    inf = Inferer(loader)
    scopes = build_scopes(analysis, lines, line_no, indent)

    bound = False
    if isinstance(node, ast.Attribute):
        recv = inf.infer_values(node.value, scopes)
        bound = any(r.kind in ("instance", "pyinstance") for r in recv)
    values = inf.infer_values(node, scopes)
    sigs = []
    for v in values:
        sigs.extend(_signatures_for(inf, v, bound))
    sigs.sort(key=lambda s: s["_key"])
    out = []
    for s in sigs:
        rendered = [p.text for p in s["params"]]
        desc = "def %s(%s)" % (s["name"], ", ".join(rendered))
        if s["ret"]:
            desc += " -> " + s["ret"]
        out.append({"name": s["name"], "params": rendered,
                    "index": param_index(s["params"], args_text),
                    "description": desc, "docstring": s["docstring"]})
    return out


# =========================================================================== occurrences

class Occurrence:
    def __init__(self, kind, name, line, col, node, is_def, binding=None):
        self.kind, self.name, self.line, self.col = kind, name, line, col
        self.node, self.is_def, self.binding = node, is_def, binding


def occurrences(analysis, name=None):
    """All name occurrences in a file (optionally filtered by spelling)."""
    out = []
    for n in ast.walk(analysis.tree):
        if isinstance(n, ast.Name):
            if name is None or n.id == name:
                out.append(Occurrence("name", n.id, n.lineno,
                                      analysis.char_col(n.lineno, n.col_offset), n,
                                      isinstance(n.ctx, (ast.Store, ast.Del))))
        elif isinstance(n, ast.Attribute):
            if name is None or n.attr == name:
                line = n.end_lineno
                col = analysis.char_col(line, n.end_col_offset) - len(n.attr)
                out.append(Occurrence("attr", n.attr, line, col, n,
                                      isinstance(n.ctx, (ast.Store, ast.Del))))
        elif isinstance(n, SCOPE_NODES):
            if name is None or n.name == name:
                line, col = def_name_pos(analysis, n)
                out.append(Occurrence("def", n.name, line, col, n, True))
        elif isinstance(n, ast.arg):
            if name is None or n.arg == name:
                out.append(Occurrence("arg", n.arg, n.lineno,
                                      analysis.char_col(n.lineno, n.col_offset), n, True))
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for b in simple_bindings(n, analysis):
                if b.kind in ("import", "from_import") and b.pos and \
                        (name is None or b.name == name):
                    out.append(Occurrence("import", b.name, b.pos[0], b.pos[1], n, True, b))
    return out


def _scope_locals(analysis, scope_node):
    """Names bound locally in a scope node (function, lambda or class)."""
    if isinstance(scope_node, ast.Lambda):
        return {b.name for b in function_params(scope_node)}, set()
    names = {b.name for b in collect_bindings(scope_node.body, analysis)}
    glob = set()
    if isinstance(scope_node, FUNCS):
        names |= {b.name for b in function_params(scope_node)}
        for n in ast.walk(scope_node):
            if isinstance(n, (ast.Global, ast.Nonlocal)) and \
                    analysis.enclosing_def(n) is scope_node:
                glob.update(n.names)
        for n in ast.walk(scope_node):
            if isinstance(n, ast.NamedExpr) and isinstance(n.target, ast.Name):
                names.add(n.target.id)
    names -= glob
    return names, glob


def _scope_chain(analysis, node):
    """Enclosing scope nodes (innermost first) in which `node` is evaluated."""
    chain = []
    child = node
    p = analysis.parent(node)
    while p is not None and not isinstance(p, ast.Module):
        if isinstance(p, SCOPE_NODES + (ast.Lambda,)):
            body = p.body if isinstance(p.body, list) else [p.body]
            if any(c is child for c in body):
                chain.append(p)
        child = p
        p = analysis.parent(p)
    return chain


def _pos(node):
    return (node.lineno, node.col_offset)


class SymbolResolver:
    def __init__(self, loader):
        self.loader = loader
        self.inf = Inferer(loader)

    def module_key(self, analysis, name, seen=frozenset()):
        """Canonical key for module-level `name` of a file, following imports."""
        path = os.path.abspath(analysis.path)
        key = (path, None, name)
        if key in seen:
            return {key}
        seen = seen | {key}
        bs = [b for b in collect_bindings(analysis.tree.body, analysis) if b.name == name]
        imports = [b for b in bs if b.kind in ("import", "from_import", "binding")]
        if not bs or len(imports) != len(bs):
            return {key}
        out = set()
        for b in imports:
            out |= self.import_key(analysis, b, seen) or {key}
        return out

    def import_key(self, analysis, b, seen=frozenset()):
        if b.kind == "binding":
            local, inner = b.obj
            return self.module_key(local, inner.name, seen)
        if b.kind == "import":
            mod = self.loader.load(b.module, 0, analysis.dir)
            return {self.value_module_key(mod)} if mod is not None else None
        mod = self.loader.load(b.module, b.level, analysis.dir)
        if mod is None:
            return None
        if mod.kind == "module":
            local = mod.obj
            if any(x.name == b.attr for x in collect_bindings(local.tree.body, local)):
                return self.module_key(local, b.attr, seen)
            sub = self.loader.submodule(mod, b.attr)
            if sub is not None:
                return {self.value_module_key(sub)}
            return {(os.path.abspath(local.path), None, b.attr)}
        return {("py:" + mod.obj.__name__, None, b.attr)}

    @staticmethod
    def value_module_key(mod):
        if mod.kind == "module":
            return ("module", os.path.abspath(mod.obj.path), None)
        return ("module", "py:" + mod.obj.__name__, None)

    def name_keys(self, analysis, name, node, start_scopes):
        for sc in start_scopes:
            names, glob = _scope_locals(analysis, sc)
            if name in glob:
                break
            if name in names:
                return {(os.path.abspath(analysis.path), _pos(sc), name)}
        return self.module_key(analysis, name)

    def keys(self, analysis, occ):
        n = occ.node
        if occ.kind == "name":
            chain = _scope_chain(analysis, n)
            chain = [c for i, c in enumerate(chain)
                     if not (isinstance(c, ast.ClassDef) and i > 0)]
            return self.name_keys(analysis, occ.name, n, chain)
        if occ.kind == "def":
            chain = _scope_chain(analysis, n)
            chain = [c for i, c in enumerate(chain)
                     if not (isinstance(c, ast.ClassDef) and i > 0)]
            return self.name_keys(analysis, occ.name, n, chain)
        if occ.kind == "arg":
            func = analysis.parent(analysis.parent(n))
            if func is None:
                return set()
            return {(os.path.abspath(analysis.path), _pos(func), occ.name)}
        if occ.kind == "import":
            chain = _scope_chain(analysis, n)
            if chain:
                return {(os.path.abspath(analysis.path), _pos(chain[0]), occ.name)}
            return self.module_key(analysis, occ.name)
        if occ.kind == "attr":
            try:
                scopes = scopes_for_node(analysis, n, n.lineno)
                recv = self.inf.infer_values(n.value, scopes)
            except Exception:
                return set()
            out = set()
            for r in recv:
                if r.kind == "module":
                    out |= self.module_key(r.obj, occ.name)
                elif r.kind == "pymodule":
                    out.add(("py:" + r.obj.__name__, None, occ.name))
                elif r.kind in ("class", "instance"):
                    out.add((os.path.abspath(r.scope.path), _pos(r.node), occ.name))
            return out
        return set()


def project_files(root):
    out = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x not in (
            "__pycache__", "node_modules", "venv", "site-packages"))
        for f in sorted(files):
            if f.endswith(".py"):
                out.append(os.path.join(d, f))
    return out


def find_symbol(path, line_no, col, scope="file", root=None):
    """Resolve the name at the cursor.

    Returns None when the cursor is not on a name, else a tuple
    (loader, analysis, target, matches) where `matches` is a list of
    (analysis, occurrence) pairs referring to the same symbol."""
    lines = read_source(path, line_no, col)
    cur = lines[line_no - 1]
    s = col
    while s > 0 and is_ident_char(cur[s - 1]):
        s -= 1
    e = col
    while e < len(cur) and is_ident_char(cur[e]):
        e += 1
    word = cur[s:e]
    if not word or word[0].isdigit():
        return None
    if _in_string_or_comment("\n".join(lines), line_no, s):
        return None
    loader = Loader(root or os.path.dirname(os.path.abspath(path)))
    target_mod = loader.load_file(path)
    if target_mod is None:
        return None
    analysis = target_mod.obj
    occs = occurrences(analysis, word)
    target = next((o for o in occs if o.line == line_no and o.col == s), None)
    if target is None:
        return None
    resolver = SymbolResolver(loader)
    tkeys = resolver.keys(analysis, target)
    if not tkeys:
        return loader, analysis, target, [(analysis, target)], tkeys
    files = [os.path.abspath(path)]
    if scope == "project":
        files = sorted(set(files) | {os.path.abspath(f) for f in project_files(loader.root)})
    out = []
    for f in files:
        mod = loader.load_file(f)
        if mod is None:
            continue
        a = mod.obj
        for o in (occs if a is analysis else occurrences(a, word)):
            if o is target or resolver.keys(a, o) & tkeys:
                out.append((a, o))
    return loader, analysis, target, out, tkeys


def references(path, line_no, col, scope="file", root=None):
    found = find_symbol(path, line_no, col, scope, root)
    if found is None:
        return []
    out = [_ref(a, o) for a, o in found[3]]
    uniq = {(r["module_path"], r["line"], r["column"]): r for r in out}
    return sorted(uniq.values(), key=lambda r: (r["module_path"], r["line"], r["column"]))


def _ref(analysis, o):
    return {"module_path": analysis.rel_path(), "line": o.line, "column": o.col,
            "is_definition": o.is_def}


# =========================================================================== search / names

def _module_level_defs(analysis):
    """(node or binding) definitions: module bindings plus defs/classes not
    inside function bodies."""
    out = []
    for b in collect_bindings(analysis.tree.body, analysis):
        if b.kind == "assign":
            out.append(b)

    def walk(stmts):
        for st in stmts:
            if isinstance(st, SCOPE_NODES):
                out.append(st)
                if isinstance(st, ast.ClassDef):
                    walk(st.body)
            else:
                for field in ("body", "orelse", "finalbody"):
                    sub = getattr(st, field, None)
                    if isinstance(sub, list):
                        walk(sub)
                for h in getattr(st, "handlers", []) or []:
                    walk(h.body)

    walk(analysis.tree.body)
    return out


def search(query, root):
    loader = Loader(root)
    inf = Inferer(loader)
    q = query.lower()
    results = []
    for f in project_files(loader.root):
        mod = loader.load_file(f)
        if mod is None:
            continue
        a = mod.obj
        scopes = [Scope(a, None)]
        for item in _module_level_defs(a):
            name = item.name
            low = name.lower()
            if q not in low:
                continue
            if isinstance(item, ast.AST):
                d = node_definition(a, item)
            else:
                d = binding_definition(inf, item, a, scopes)
            if d is None:
                continue
            d.pop("docstring", None)
            rank = 0 if low == q else 1 if low.startswith(q) else 2
            results.append((rank, d))
    results.sort(key=lambda t: (t[0], t[1]["module_path"], t[1]["line"], t[1]["column"]))
    return [d for _, d in results]


def names(path, all_scopes=False, root=None):
    if not os.path.exists(path):
        raise SithError("file not found: %s" % path)
    if not os.path.isfile(path):
        raise SithError("not a regular file: %s" % path)
    loader = Loader(root or os.path.dirname(os.path.abspath(path)))
    mod = loader.load_file(path)
    if mod is None:
        raise SithError("cannot read %s" % path)
    a = mod.obj
    inf = Inferer(loader)
    module_scopes = [Scope(a, None)]
    out = []

    def add(b, scopes):
        try:
            d = binding_definition(inf, b, a, scopes)
        except Exception:
            d = None
        if d is not None:
            d["is_definition"] = True
            out.append(d)

    for b in collect_bindings(a.tree.body, a):
        add(b, module_scopes)
    if all_scopes:
        for n in ast.walk(a.tree):
            if isinstance(n, FUNCS):
                sc = scopes_for_node(a, n.body[0], n.body[0].lineno) if n.body \
                    else module_scopes
                for b in function_params(n, a, a.parent(n)):
                    add(b, sc)
                for b in collect_bindings(n.body, a):
                    add(b, sc)
            elif isinstance(n, ast.ClassDef):
                sc = [Scope(a, n)] + module_scopes
                for b in collect_bindings(n.body, a):
                    add(b, sc)
    uniq = {}
    for d in out:
        uniq.setdefault((d["line"], d["column"], d["name"]), d)
    return sorted(uniq.values(), key=lambda d: (d["line"], d["column"]))
