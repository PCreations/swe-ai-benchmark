"""Refactoring commands for sith: rename, inline, extract-variable,
extract-function, plus syntax error reporting (`errors`)."""

import ast
import copy
import difflib
import io
import keyword
import os
import tokenize
import warnings

from sith_engine import SithError, collect_bindings, scopes_for_node
from sith_features import (find_symbol, project_files, occurrences, SymbolResolver,
                           _scope_locals, SCOPE_NODES, FUNCS)
from sith_nav import read_source


# =========================================================================== helpers

def valid_identifier(name):
    return isinstance(name, str) and name.isidentifier() and not keyword.iskeyword(name)


def read_text(path):
    if not os.path.exists(path):
        raise SithError("file not found: %s" % path)
    if not os.path.isfile(path):
        raise SithError("not a regular file: %s" % path)
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8")
    except UnicodeDecodeError:
        raise SithError("file is not valid UTF-8: %s" % path)
    except OSError as exc:
        raise SithError("cannot read %s: %s" % (path, exc))


class Text:
    """Source text with (line, column) <-> offset conversions."""

    def __init__(self, source):
        self.source = source
        self.lines = source.splitlines(True)
        self.starts = []
        off = 0
        for ln in self.lines:
            self.starts.append(off)
            off += len(ln)
        self.starts.append(off)

    def line(self, lineno):
        if 1 <= lineno <= len(self.lines):
            return self.lines[lineno - 1]
        return ""

    def offset(self, lineno, col):
        """Offset of a (1-based line, character column) position."""
        if lineno < 1:
            return 0
        if lineno > len(self.lines):
            return len(self.source)
        return self.starts[lineno - 1] + min(col, len(self.lines[lineno - 1]))

    def byte_offset(self, lineno, byte_col):
        line = self.line(lineno)
        col = len(line.encode("utf-8")[:byte_col].decode("utf-8", "ignore"))
        return self.offset(lineno, col)

    def node_range(self, node):
        return (self.byte_offset(node.lineno, node.col_offset),
                self.byte_offset(node.end_lineno, node.end_col_offset))

    def position(self, offset):
        """(1-based line, character column) of an offset."""
        lo, hi = 0, len(self.lines) - 1
        if hi < 0:
            return 1, 0
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.starts[mid] <= offset:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1, offset - self.starts[lo]


def apply_edits(source, edits):
    """Apply non-overlapping (start, end, replacement) edits."""
    out = source
    for start, end, rep in sorted(set(edits), key=lambda e: (e[0], e[1]), reverse=True):
        out = out[:start] + rep + out[end:]
    return out


def parse(source, path="<unknown>"):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return ast.parse(source, path)
    except (SyntaxError, ValueError) as exc:
        raise SithError("cannot parse %s: %s" % (path, exc))


def rel_to(root, path):
    rel = os.path.relpath(os.path.abspath(path), root)
    if rel.startswith(".."):
        rel = os.path.basename(path)
    return rel.replace(os.sep, "/")


def project_root(path, root):
    return os.path.abspath(root or os.path.dirname(os.path.abspath(path)))


class EditResult:
    def __init__(self):
        self.originals = {}   # rel path -> original content
        self.changed = {}     # rel path (new location) -> new content
        self.renames = {}     # old rel path -> new rel path
        self.diff_names = {}  # new rel path -> old rel path

    def set_file(self, rel, old, new, new_rel=None):
        new_rel = new_rel or rel
        if old != new:
            self.changed[new_rel] = new
            self.originals[new_rel] = old
            self.diff_names[new_rel] = rel

    def render(self, as_diff):
        if not as_diff:
            return {"changed_files": dict(sorted(self.changed.items())),
                    "renames": dict(sorted(self.renames.items()))}
        chunks = []
        for old, new in sorted(self.renames.items()):
            chunks.append("rename from %s\nrename to %s\n" % (old, new))
        for rel in sorted(self.changed):
            old_rel = self.diff_names.get(rel, rel)
            a = self.originals[rel].splitlines(True)
            b = self.changed[rel].splitlines(True)
            for line in difflib.unified_diff(a, b, "a/" + old_rel, "b/" + rel):
                if not line.endswith("\n"):
                    line += "\n\\ No newline at end of file\n"
                chunks.append(line)
        return "".join(chunks)


def _walk_scope(node, include_root_args=True):
    """Yield nodes belonging to the scope of `node` without descending into
    nested function/class/lambda/comprehension scopes (their names, defaults
    and decorators are yielded)."""
    stack = []
    if isinstance(node, (ast.Module,)):
        stack = list(reversed(node.body))
    elif isinstance(node, FUNCS):
        stack = list(reversed(node.body))
        if include_root_args:
            stack.extend(reversed(_all_args(node.args)))
    else:
        stack = [node]
    while stack:
        n = stack.pop()
        yield n
        if isinstance(n, FUNCS):
            kids = list(n.decorator_list) + list(n.args.defaults) + \
                [d for d in n.args.kw_defaults if d is not None]
        elif isinstance(n, ast.ClassDef):
            kids = list(n.decorator_list) + list(n.bases) + [k.value for k in n.keywords]
        elif isinstance(n, ast.Lambda):
            kids = list(n.args.defaults) + [d for d in n.args.kw_defaults if d is not None]
        else:
            kids = list(ast.iter_child_nodes(n))
        stack.extend(reversed(kids))


def _all_args(args):
    out = list(args.posonlyargs) + list(args.args)
    if args.vararg:
        out.append(args.vararg)
    out.extend(args.kwonlyargs)
    if args.kwarg:
        out.append(args.kwarg)
    return out


def _bound_names(n):
    """Names bound by node `n` itself (within its scope)."""
    if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
        return [n.id]
    if isinstance(n, ast.arg):
        return [n.arg]
    if isinstance(n, SCOPE_NODES):
        return [n.name]
    if isinstance(n, (ast.Import, ast.ImportFrom)):
        return [(a.asname or a.name.split(".")[0]) for a in n.names if a.name != "*"]
    if isinstance(n, ast.ExceptHandler) and n.name:
        return [n.name]
    return []


# =========================================================================== rename

def _import_tokens(text, node):
    """NAME tokens (string, line, col) of an import statement."""
    seg_start = text.offset(node.lineno, 0)
    seg_end = text.byte_offset(node.end_lineno, node.end_col_offset)
    segment = text.source[seg_start:seg_end]
    out = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(segment).readline):
            if tok.type == tokenize.NAME or (tok.type == tokenize.OP and tok.string in ".,()"):
                out.append((tok.type, tok.string, tok.start[0] + node.lineno - 1,
                            tok.start[1]))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    return out


def _dotted_groups(tokens):
    """Split import tokens into dotted-name groups: lists of (name, line, col).
    Returns (from_module_group, [imported groups]) for both import forms."""
    groups, cur = [], []
    module_group = None
    i = 0
    seen_import = False
    while i < len(tokens):
        typ, s, line, col = tokens[i]
        if typ == tokenize.NAME and s in ("from",):
            i += 1
            continue
        if typ == tokenize.NAME and s == "import":
            if cur:
                module_group = cur
            elif module_group is None:
                module_group = []
            cur = []
            seen_import = True
            i += 1
            continue
        if typ == tokenize.NAME and s == "as":
            if cur:
                groups.append(cur)
            cur = []
            i += 2  # skip alias
            continue
        if typ == tokenize.OP and s in ",()":
            if cur:
                groups.append(cur)
            cur = []
            i += 1
            continue
        if typ == tokenize.OP and s == ".":
            i += 1
            continue
        cur.append((s, line, col))
        i += 1
    if cur:
        groups.append(cur)
    del seen_import
    return module_group, groups


def _module_rename_edits(loader, target_path, old):
    """{abs file: [(line, col)]} positions of module-name components in import
    statements that refer to `target_path`."""
    out = {}
    target_path = os.path.abspath(target_path)
    resolver = SymbolResolver(loader)

    def is_target(module, level, base):
        try:
            mod = loader.load(module, level, base)
        except Exception:
            return False
        return mod is not None and mod.kind == "module" and \
            os.path.abspath(mod.obj.path) == target_path

    for f in project_files(loader.root):
        mod = loader.load_file(f)
        if mod is None:
            continue
        a = mod.obj
        text = None
        for node in ast.walk(a.tree):
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            if text is None:
                text = Text(read_text(f))
            module_group, groups = _dotted_groups(_import_tokens(text, node))
            if isinstance(node, ast.Import):
                for g in groups:
                    for i, (s, line, col) in enumerate(g):
                        if s == old and is_target(".".join(x[0] for x in g[:i + 1]),
                                                  0, a.dir):
                            out.setdefault(os.path.abspath(f), set()).add((line, col))
            else:
                parts = [x[0] for x in (module_group or [])]
                for i, (s, line, col) in enumerate(module_group or []):
                    if s == old and is_target(".".join(parts[:i + 1]), node.level, a.dir):
                        out.setdefault(os.path.abspath(f), set()).add((line, col))
                for g in groups:
                    if len(g) == 1 and g[0][0] == old:
                        full = ".".join(parts + [old])
                        if is_target(full, node.level, a.dir):
                            out.setdefault(os.path.abspath(f), set()).add(g[0][1:])
        # attribute access through a parent package: `pkg.mod.X`
        for o in occurrences(a, old):
            if o.kind != "attr":
                continue
            try:
                recv = resolver.inf.infer_values(
                    o.node.value, scopes_for_node(a, o.node, o.node.lineno))
            except Exception:
                continue
            for r in recv:
                if r.kind != "module":
                    continue
                try:
                    sub = loader.submodule(r, old)
                except Exception:
                    sub = None
                if sub is not None and sub.kind == "module" and \
                        os.path.abspath(sub.obj.path) == target_path:
                    out.setdefault(os.path.abspath(f), set()).add((o.line, o.col))
                    break
    return out


def _collision(found, new_name, keys):
    loader, analysis, target, matches = found[:4]
    for key in keys:
        if not key or key[0] == "module" or not isinstance(key[0], str) or \
                key[0].startswith("py:"):
            continue
        path, scope_pos, _ = key
        mod = loader.load_file(path)
        if mod is None:
            continue
        a = mod.obj
        if scope_pos is None:
            names = {b.name for b in collect_bindings(a.tree.body, a)}
            if new_name in names:
                return "'%s' is already defined at module level in %s" % (
                    new_name, a.rel_path())
            continue
        for n in ast.walk(a.tree):
            if isinstance(n, SCOPE_NODES + (ast.Lambda,)) and \
                    (n.lineno, n.col_offset) == scope_pos:
                names = _scope_locals(a, n)[0]
                if new_name in names:
                    return "'%s' is already defined in the scope of '%s'" % (
                        new_name, getattr(n, "name", "<lambda>"))
    # names in the scopes of each reference site
    for a, o in matches:
        if o.kind in ("name",):
            names = {b.name for b in collect_bindings(a.tree.body, a)}
            chain_names = set()
            p = a.parent(o.node)
            while p is not None and not isinstance(p, ast.Module):
                if isinstance(p, FUNCS):
                    chain_names |= _scope_locals(a, p)[0]
                p = a.parent(p)
            if new_name in chain_names:
                return "'%s' is already defined in an enclosing scope (%s:%d)" % (
                    new_name, a.rel_path(), o.line)
            del names
    return None


class _ModuleOcc:
    def __init__(self, name, line, col):
        self.kind, self.name, self.line, self.col = "module", name, line, col


def _import_module_symbol(path, line_no, col, root):
    """Resolve a cursor placed on a dotted module component of an import
    statement (e.g. `mod` in `from pkg.mod import X`)."""
    from sith_engine import Loader
    loader = Loader(root)
    mod = loader.load_file(path)
    if mod is None:
        return None
    a = mod.obj
    text = Text(read_text(path))
    for node in ast.walk(a.tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)) or \
                not node.lineno <= line_no <= node.end_lineno:
            continue
        module_group, groups = _dotted_groups(_import_tokens(text, node))
        if isinstance(node, ast.Import):
            candidates = [(g, 0) for g in groups]
        else:
            candidates = [(module_group or [], node.level)]
        for g, level in candidates:
            for i, (s, ln, c) in enumerate(g):
                if ln == line_no and c <= col <= c + len(s):
                    try:
                        m = loader.load(".".join(x[0] for x in g[:i + 1]), level, a.dir)
                    except Exception:
                        m = None
                    if m is None or m.kind != "module":
                        return None
                    key = ("module", os.path.abspath(m.obj.path), None)
                    return loader, a, _ModuleOcc(s, ln, c), [], {key}
    return None


def rename(path, line_no, col, new_name, root=None):
    if not valid_identifier(new_name):
        raise SithError("invalid identifier: %r" % new_name)
    read_source(path, line_no, col)
    root = project_root(path, root)
    found = find_symbol(path, line_no, col, "project", root)
    if found is None:
        found = _import_module_symbol(path, line_no, col, root)
    if found is None:
        raise SithError("cursor is not on a name")
    loader, analysis, target, matches, keys = found
    old = target.name
    if new_name == old:
        raise SithError("new name is the same as the old name")
    result = EditResult()

    module_paths = [k[1] for k in keys if k and k[0] == "module" and
                    isinstance(k[1], str) and not k[1].startswith("py:")]
    module_target = None
    for mp in module_paths:
        mp = os.path.abspath(mp)
        if os.path.basename(mp) == "__init__.py":
            node_path = os.path.dirname(mp)
        else:
            node_path = mp
        stem = os.path.basename(node_path)
        if stem.endswith(".py"):
            stem = stem[:-3]
        rel = os.path.relpath(node_path, root)
        if stem == old and not rel.startswith(".."):
            module_target = (mp, node_path)
            break

    positions = {}
    for a, o in matches:
        positions.setdefault(os.path.abspath(a.path), set()).add((o.line, o.col))

    renamed_from = renamed_to = None
    if module_target is not None:
        mp, node_path = module_target
        is_pkg = node_path != mp or os.path.isdir(node_path)
        new_node = os.path.join(os.path.dirname(node_path),
                                new_name if is_pkg else new_name + ".py")
        if os.path.exists(new_node):
            raise SithError("cannot rename module: '%s' already exists" %
                            rel_to(root, new_node))
        for f, pos in _module_rename_edits(loader, mp, old).items():
            positions.setdefault(f, set()).update(pos)
        renamed_from, renamed_to = node_path, new_node
        result.renames[rel_to(root, node_path)] = rel_to(root, new_node)
    else:
        msg = _collision(found, new_name, keys)
        if msg:
            raise SithError("name collision: %s" % msg)

    for f, pos in sorted(positions.items()):
        source = read_text(f)
        text = Text(source)
        edits = []
        for line, c in pos:
            start = text.offset(line, c)
            if source[start:start + len(old)] == old:
                edits.append((start, start + len(old), new_name))
        new_source = apply_edits(source, edits)
        new_f = f
        if renamed_from is not None:
            if f == renamed_from:
                new_f = renamed_to
            elif f.startswith(renamed_from + os.sep):
                new_f = renamed_to + f[len(renamed_from):]
        result.set_file(rel_to(root, f), source, new_source, rel_to(root, new_f))
    return result


# =========================================================================== inline

class _Replace(ast.NodeTransformer):
    def __init__(self, target_pos, replacement):
        self.target_pos = target_pos
        self.replacement = replacement

    def visit_Name(self, node):
        if (node.lineno, node.col_offset) == self.target_pos:
            return copy.deepcopy(self.replacement)
        return node


def inline(path, line_no, col, root=None):
    read_source(path, line_no, col)
    root = project_root(path, root)
    found = find_symbol(path, line_no, col, "file", root)
    if found is None:
        raise SithError("cursor is not on a name")
    loader, analysis, target, matches, keys = found
    if target.kind == "def" or any(o.kind == "def" for _, o in matches):
        raise SithError("cannot inline a function/class definition")
    matches = [(a, o) for a, o in matches
               if os.path.abspath(a.path) == os.path.abspath(path)]
    defs = [o for _, o in matches if o.is_def]
    refs = [o for _, o in matches if not o.is_def]
    if any(o.kind in ("arg", "import") for o in defs):
        raise SithError("cannot inline: name is not defined by a simple assignment")
    if len(defs) != 1:
        if not defs:
            raise SithError("cannot inline: no assignment found for the name")
        raise SithError("cannot inline: name is assigned more than once")
    d = defs[0]
    stmt = analysis.parent(d.node)
    if not (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and
            stmt.targets[0] is d.node):
        raise SithError("cannot inline: name is not defined by a simple assignment")
    if any(o.kind != "name" for o in refs):
        raise SithError("cannot inline: unsupported reference kind")
    if not refs:
        raise SithError("name has no references to inline")

    source = read_text(path)
    text = Text(source)
    tree = parse(source, path)
    vstart, vend = text.node_range(stmt.value)
    value_text = source[vstart:vend]
    value_node = None
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign) and (n.lineno, n.col_offset) == \
                (stmt.lineno, stmt.col_offset):
            value_node = n.value
    if value_node is None:
        raise SithError("cannot locate assignment")

    edits = []
    for o in refs:
        start, end = text.node_range(o.node)
        expected = ast.dump(_Replace((o.node.lineno, o.node.col_offset), value_node)
                            .visit(copy.deepcopy(tree)))
        rep = value_text
        try:
            got = ast.dump(ast.parse(source[:start] + rep + source[end:]))
        except SyntaxError:
            got = None
        if got != expected:
            rep = "(" + value_text + ")"
        edits.append((start, end, rep))

    edits.append(_delete_stmt(text, stmt, analysis))
    result = EditResult()
    result.set_file(rel_to(root, path), source, apply_edits(source, edits))
    return result


def _delete_stmt(text, stmt, analysis):
    source = text.source
    start, end = text.node_range(stmt)
    line_start = text.offset(stmt.lineno, 0)
    before = source[line_start:start]
    end_line_text = text.line(stmt.end_lineno)
    end_line_end = text.offset(stmt.end_lineno, len(end_line_text))
    after = source[end:end_line_end]
    parent = analysis.parent(stmt)
    siblings = None
    for field in ("body", "orelse", "finalbody"):
        lst = getattr(parent, field, None)
        if isinstance(lst, list) and any(s is stmt for s in lst):
            siblings = lst
    alone = siblings is not None and len(siblings) == 1 and \
        not isinstance(parent, ast.Module)
    if before.strip() == "" and (after.strip() == "" or after.strip().startswith("#")):
        if alone:
            return (start, end, "pass")
        return (line_start, end_line_end, "")
    # statement shares its line with others (semicolons)
    stripped = after.lstrip()
    if stripped.startswith(";"):
        end = end + (len(after) - len(stripped)) + 1
        while end < len(source) and source[end] in " \t":
            end += 1
        return (start, end, "pass" if alone else "")
    b = before.rstrip()
    if b.endswith(";"):
        return (line_start + len(b) - 1, end, "")
    return (start, end, "pass")


# =========================================================================== extract variable

def _selection(text, line_no, col, until):
    try:
        uline, ucol = (int(x) for x in until.split(":"))
    except ValueError:
        raise SithError("--until must be <line>:<col>")
    for ln, c in ((line_no, col), (uline, ucol)):
        if ln < 1 or ln > max(len(text.lines), 1):
            raise SithError("line %d out of range" % ln)
        if c < 0 or c > len(text.line(ln).rstrip("\r\n")):
            raise SithError("column %d out of range" % c)
    start = text.offset(line_no, col)
    end = text.offset(uline, ucol)
    if end < start:
        raise SithError("selection end is before its start")
    seg = text.source[start:end]
    start += len(seg) - len(seg.lstrip())
    end -= len(seg) - len(seg.rstrip())
    if end <= start:
        raise SithError("empty selection")
    return start, end


def _parents(tree):
    out = {}
    for n in ast.walk(tree):
        for c in ast.iter_child_nodes(n):
            out[id(c)] = n
    return out


def extract_variable(path, line_no, col, until, name, root=None):
    if not valid_identifier(name):
        raise SithError("invalid identifier: %r" % name)
    root = project_root(path, root)
    source = read_text(path)
    text = Text(source)
    start, end = _selection(text, line_no, col, until)
    tree = parse(source, path)
    parents = _parents(tree)
    node = None
    for n in ast.walk(tree):
        if isinstance(n, ast.expr) and text.node_range(n) == (start, end):
            ctx = getattr(n, "ctx", None)
            if isinstance(ctx, (ast.Store, ast.Del)):
                continue
            node = n
            break
    if node is None:
        raise SithError("selection is not a complete expression")
    stmt = node
    while stmt is not None and not isinstance(stmt, ast.stmt):
        stmt = parents.get(id(stmt))
    if stmt is None:
        raise SithError("selection is not a complete expression")
    p = parents.get(id(node))
    while p is not None and p is not stmt:
        if isinstance(p, (ast.Lambda, ast.comprehension, ast.ListComp, ast.SetComp,
                          ast.DictComp, ast.GeneratorExp)):
            raise SithError("cannot extract an expression from a nested scope")
        p = parents.get(id(p))
    line_text = text.line(stmt.lineno)
    indent = line_text[:len(line_text) - len(line_text.lstrip())]
    expr_text = source[start:end]
    if "\n" in expr_text and not (expr_text.startswith("(") and expr_text.endswith(")")):
        expr_text = "(" + expr_text + ")"
    insert_at = text.offset(stmt.lineno, 0)
    edits = [(start, end, name),
             (insert_at, insert_at, "%s%s = %s\n" % (indent, name, expr_text))]
    result = EditResult()
    result.set_file(rel_to(root, path), source, apply_edits(source, edits))
    return result


# =========================================================================== extract function

def _stmt_lists(tree):
    for n in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            lst = getattr(n, field, None)
            if isinstance(lst, list) and lst and isinstance(lst[0], ast.stmt):
                yield n, lst
        for h in getattr(n, "handlers", None) or []:
            yield h, h.body
        for c in getattr(n, "cases", None) or []:
            yield c, c.body


def extract_function(path, line_no, col, until, name, root=None):
    if not valid_identifier(name):
        raise SithError("invalid identifier: %r" % name)
    root = project_root(path, root)
    source = read_text(path)
    text = Text(source)
    start, end = _selection(text, line_no, col, until)
    tree = parse(source, path)
    parents = _parents(tree)

    selected = None
    for owner, lst in _stmt_lists(tree):
        ranges = [text.node_range(s) for s in lst]
        firsts = [i for i, r in enumerate(ranges) if r[0] == start]
        if not firsts:
            continue
        i = firsts[0]
        for j in range(i, len(lst)):
            r_end = ranges[j][1]
            tail = source[r_end:end]
            if r_end == end or (r_end < end and tail.strip().startswith("#")
                                and "\n" not in tail):
                selected = lst[i:j + 1]
                break
        if selected:
            break
    if not selected:
        raise SithError("selection does not span complete statements")
    first, last = selected[0], selected[-1]
    if text.line(first.lineno)[:text.node_range(first)[0] - text.offset(first.lineno, 0)] \
            .strip():
        raise SithError("selection does not span complete statements")
    after_last = source[text.node_range(last)[1]:text.offset(last.end_lineno,
                                                             len(text.line(last.end_lineno)))]
    if after_last.strip() and not after_last.strip().startswith("#"):
        raise SithError("selection does not span complete statements")

    # enclosing function (if any)
    func = None
    p = parents.get(id(first))
    while p is not None:
        if isinstance(p, FUNCS):
            func = p
            break
        if isinstance(p, ast.ClassDef):
            break
        p = parents.get(id(p))
    scope_node = func if func is not None else tree
    sel_first_line, sel_last_line = first.lineno, last.end_lineno
    sel_start = (first.lineno, first.col_offset)
    sel_end = (last.end_lineno, last.end_col_offset)

    def inside(n):
        return sel_start <= (n.lineno, n.col_offset) < sel_end

    # names bound outside the selection in the enclosing scope
    outside = set()
    for n in _walk_scope(scope_node):
        if not hasattr(n, "lineno") or inside(n):
            continue
        if func is None and isinstance(n, (SCOPE_NODES + (ast.Import, ast.ImportFrom))):
            continue
        outside.update(_bound_names(n))
    if func is not None:
        outside.update(a.arg for a in _all_args(func.args))
    if func is None:
        # module-level names referenced via `global` elsewhere are still globals
        pass

    params, assigned, assigned_order = [], set(), []
    for st in selected:
        nodes = [n for n in _walk_scope(st) if hasattr(n, "lineno")]
        reads = [n for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)]
        for n in nodes:
            if isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name):
                reads.append(n.target)
        reads.sort(key=lambda n: (n.lineno, n.col_offset))
        for r in reads:
            if r.id not in assigned and r.id in outside and r.id not in params:
                params.append(r.id)
        stores = []
        for n in nodes:
            for b in _bound_names(n):
                stores.append(((n.lineno, n.col_offset), b))
        for _, b in sorted(stores):
            if b not in assigned:
                assigned.add(b)
                assigned_order.append(b)

    # `return` statements: only a single trailing one is supported
    own_returns = [n for st in selected for n in _walk_scope(st)
                   if isinstance(n, ast.Return)]
    tail_return = isinstance(last, ast.Return) and own_returns == [last]
    if own_returns and not tail_return:
        raise SithError("cannot extract statements containing 'return'")
    for st in selected:
        for n in _walk_scope(st):
            if isinstance(n, (ast.Yield, ast.YieldFrom, ast.Await)):
                raise SithError("cannot extract statements containing "
                                "yield/await")
            if isinstance(n, (ast.Break, ast.Continue)):
                loop = parents.get(id(n))
                while loop is not None and \
                        not isinstance(loop, (ast.For, ast.AsyncFor, ast.While)):
                    loop = parents.get(id(loop))
                if loop is None or not inside(loop):
                    raise SithError("cannot extract 'break'/'continue' outside "
                                    "its loop")

    used_after = set()
    for n in ast.walk(scope_node):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and \
                (n.lineno, n.col_offset) >= sel_end:
            used_after.add(n.id)
    returns = [v for v in assigned_order if v in used_after]

    # build the new function
    first_line_text = text.line(sel_first_line)
    base_indent = first_line_text[:len(first_line_text) - len(first_line_text.lstrip())]
    if func is not None:
        # a method's helper goes before the (outermost) enclosing class so
        # that the call site can reach it as a plain function
        holder = func
        p = parents.get(id(holder))
        while isinstance(p, ast.ClassDef):
            holder = p
            p = parents.get(id(holder))
        anchor = holder.decorator_list[0].lineno if holder.decorator_list \
            else holder.lineno
        anchor_text = text.line(holder.lineno)
        fn_indent = anchor_text[:len(anchor_text) - len(anchor_text.lstrip())]
    else:
        anchor = sel_first_line
        fn_indent = base_indent
    body_indent = fn_indent + "    "
    body = []
    for ln in range(sel_first_line, sel_last_line + 1):
        lt = text.line(ln)
        content = lt.rstrip("\r\n")
        if not content.strip():
            body.append("\n")
        elif content.startswith(base_indent):
            body.append(body_indent + content[len(base_indent):] + "\n")
        else:
            body.append(body_indent + content.lstrip() + "\n")
    if tail_return:
        returns = []
    if returns:
        body.append(body_indent + "return " + ", ".join(returns) + "\n")
    fn_text = "%sdef %s(%s):\n%s\n" % (fn_indent, name, ", ".join(params), "".join(body))

    call = "%s(%s)" % (name, ", ".join(params))
    if tail_return:
        call = "return " + call
    elif returns:
        call = ", ".join(returns) + " = " + call
    last_line_text = text.line(sel_last_line)
    newline = "\n" if last_line_text.endswith("\n") else ""
    call_line = base_indent + call + newline

    edits = [(text.offset(sel_first_line, 0),
              text.offset(sel_last_line, len(last_line_text)), call_line)]
    ins = text.offset(anchor, 0)
    if ins == edits[0][0]:
        edits = [(edits[0][0], edits[0][1], fn_text + call_line)]
    else:
        edits.append((ins, ins, fn_text))
    result = EditResult()
    result.set_file(rel_to(root, path), source, apply_edits(source, edits))
    return result


# =========================================================================== errors

def errors(path):
    source = read_text(path)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            compile(source, path, "exec", dont_inherit=True)
    except SyntaxError as exc:
        line = exc.lineno or 1
        column = max((exc.offset or 1) - 1, 0)
        until_line = exc.end_lineno if exc.end_lineno else line
        end_off = exc.end_offset if exc.end_offset and exc.end_offset > 0 else None
        until_column = end_off - 1 if end_off is not None else column
        if (until_line, until_column) < (line, column):
            until_line, until_column = line, column
        return [{"line": line, "column": column, "until_line": until_line,
                 "until_column": until_column, "message": exc.msg or "invalid syntax"}]
    except ValueError as exc:
        return [{"line": 1, "column": 0, "until_line": 1, "until_column": 0,
                 "message": str(exc)}]
    return []
