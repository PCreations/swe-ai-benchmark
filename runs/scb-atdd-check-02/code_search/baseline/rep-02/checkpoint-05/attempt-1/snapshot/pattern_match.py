"""Structure-aware pattern matching with metavariables (tree-sitter based)."""
import re

from tree_sitter import Language, Parser

import tree_sitter_cpp
import tree_sitter_go
import tree_sitter_haskell
import tree_sitter_java
import tree_sitter_javascript
import tree_sitter_python
import tree_sitter_rust

_LANG_MODULES = {
    "python": tree_sitter_python,
    "javascript": tree_sitter_javascript,
    "cpp": tree_sitter_cpp,
    "rust": tree_sitter_rust,
    "java": tree_sitter_java,
    "go": tree_sitter_go,
    "haskell": tree_sitter_haskell,
}
# Languages where a metavariable that is the sole content of a delimited list
# (call arguments, macro token trees, ...) matches the whole list content.
_SEQ_MV_LANGS = {"rust", "java", "go", "haskell"}
_SEQ_LIST_TYPES = {"argument_list", "arguments", "token_tree"}
_PARSERS = {}

MV_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)(\?)?")
PH_RE = re.compile(r"^__MV(O?)_([A-Za-z0-9_]+?)_\d+__$")

# Wrappers used to coax a pattern into valid code: (prefix, suffix).
_WRAPPERS = {
    "python": [("", "")],
    "javascript": [("", ""), ("(", ")"), ("", ";"), ("function __f__() {\n", "\n}"),
                   ("class __C__ {\n", "\n}")],
    "cpp": [("", ""), ("", ";"), ("void __f__() {\n", "\n}"),
            ("void __f__() {\n", ";\n}"), ("struct __S__ {\n", "\n};")],
    "rust": [("", ""), ("", ";"), ("fn __f__() {\n", "\n}"), ("fn __f__() {\n", ";\n}"),
             ("struct __S__ {\n", "\n}"), ("impl __S__ {\n", "\n}")],
    "java": [("", ""), ("", ";"), ("class __C__ { void __f__() {\n", "\n} }"),
             ("class __C__ { void __f__() {\n", ";\n} }"), ("class __C__ {\n", "\n}"),
             ("class __C__ { Object __x__ = ", "; }")],
    "go": [("", ""), ("package __p__\n", ""), ("package __p__\nfunc __f__() {\n", "\n}"),
           ("package __p__\ntype __T__ struct {\n", "\n}"),
           ("package __p__\nvar __x__ = ", "")],
    "haskell": [("__x__ = ", ""), ("", ""), ("__x__ = do\n  ", "")],
}


class PatternError(Exception):
    pass


def get_parser(lang):
    p = _PARSERS.get(lang)
    if p is None:
        p = Parser(Language(_LANG_MODULES[lang].language()))
        _PARSERS[lang] = p
    return p


def _is_comment(node):
    return "comment" in node.type


def _children(node):
    return [c for c in node.children if not _is_comment(c) and not c.is_missing
            and (c.is_named or c.end_byte > c.start_byte)]


class MetaVar:
    __slots__ = ("name", "optional")

    def __init__(self, name, optional):
        self.name = name
        self.optional = optional


class PNode:
    """Simplified pattern node."""
    __slots__ = ("type", "text", "children", "named", "mv", "seq_mv")

    def __init__(self, type_, text, children, named, mv=None):
        self.type = type_
        self.text = text
        self.children = children
        self.named = named
        self.mv = mv
        self.seq_mv = None


def _mark_seq(p):
    if p.type in _SEQ_LIST_TYPES and len(p.children) == 3:
        o, m, c = p.children
        if not o.named and not c.named and m.mv is not None and not m.mv.optional:
            p.seq_mv = m.mv
    for c in p.children:
        _mark_seq(c)


def _substitute(pattern):
    counter = [0]

    def repl(m):
        if m.group(0) == "$$":
            return "$"
        counter[0] += 1
        return "__MV%s_%s_%d__" % ("O" if m.group(2) else "", m.group(1), counter[0])

    return MV_RE.sub(repl, pattern)


def _convert(node, src):
    text = src[node.start_byte:node.end_byte]
    m = PH_RE.match(text.decode("utf-8", "replace"))
    if m and node.is_named:
        return PNode(node.type, text, [], True, MetaVar(m.group(2), bool(m.group(1))))
    kids = [_convert(c, src) for c in _children(node)]
    return PNode(node.type, text, kids, node.is_named)


def _contains_error(node):
    return node.has_error


def compile_pattern(pattern, lang):
    """Return a list of PNode (a sequence; usually length 1) or raise PatternError."""
    sub = _substitute(pattern)
    stripped = sub.strip()
    if not stripped:
        raise PatternError("empty pattern")
    parser = get_parser(lang)
    for pre, suf in _WRAPPERS[lang]:
        code = (pre + stripped + suf).encode("utf-8")
        tree = parser.parse(code)
        if tree.root_node.has_error:
            continue
        s = len(pre.encode("utf-8"))
        e = s + len(stripped.encode("utf-8"))
        nodes = _locate(tree.root_node, s, e)
        if nodes:
            res = [_convert(n, code) for n in nodes]
            if lang in _SEQ_MV_LANGS:
                for r in res:
                    _mark_seq(r)
            return res
    raise PatternError("pattern is not valid %s code" % lang)


def _locate(root, s, e):
    node = root
    while True:
        kids = _children(node)
        if node.start_byte == s and node.end_byte == e:
            if len(kids) == 1 and kids[0].is_named and kids[0].start_byte == s \
                    and kids[0].end_byte == e:
                node = kids[0]
                continue
            if node.parent is None:
                return kids or None
            return [node]
        cont = [c for c in kids if c.start_byte <= s and c.end_byte >= e]
        if cont:
            node = cont[0]
            continue
        inner = [c for c in kids if c.start_byte >= s and c.end_byte <= e]
        if inner and inner[0].start_byte == s and inner[-1].end_byte == e:
            return inner
        return None


# ---------------------------------------------------------------- matching

def _bind(b, name, snode, src):
    text = src[snode.start_byte:snode.end_byte]
    rng = (snode.start_byte, snode.end_byte)
    cur = b.get(name)
    if cur is None:
        nb = dict(b)
        nb[name] = (text, (rng,))
        return nb
    if cur[0] != text:
        return None
    nb = dict(b)
    nb[name] = (text, cur[1] + (rng,))
    return nb


def _match_node(p, s, src, b):
    if p.mv is not None:
        if not s.is_named or _is_comment(s):
            return None
        return _bind(b, p.mv.name, s, src)
    if p.type != s.type:
        return None
    if p.seq_mv is not None:
        skids = _children(s)
        if len(skids) >= 3 and skids[0].type == p.children[0].type \
                and skids[-1].type == p.children[2].type:
            a, z = skids[1].start_byte, skids[-2].end_byte
            text = src[a:z]
            cur = b.get(p.seq_mv.name)
            if cur is None:
                nb = dict(b)
                nb[p.seq_mv.name] = (text, ((a, z),))
                return nb
            if cur[0] != text:
                return None
            nb = dict(b)
            nb[p.seq_mv.name] = (text, cur[1] + ((a, z),))
            return nb
        return None
    if not p.children:
        skids = _children(s)
        if skids:
            # pattern leaf vs source composite: compare text
            return b if src[s.start_byte:s.end_byte] == p.text else None
        return b if src[s.start_byte:s.end_byte] == p.text else None
    return _match_seq(_group(p.children), 0, _children(s), 0, src, b, True)


def _group(pkids):
    """Group optional metavariables together with an adjacent comma."""
    items = []
    used = set()
    n = len(pkids)
    for i, c in enumerate(pkids):
        if i in used:
            continue
        if c.mv is not None and c.mv.optional:
            if i + 1 < n and pkids[i + 1].type == "," and not pkids[i + 1].named:
                items.append(("opt", [c, pkids[i + 1]]))
                used.add(i + 1)
                continue
            if items and items[-1][0] == "req" and items[-1][1][0].type == "," \
                    and not items[-1][1][0].named:
                prev = items.pop()
                items.append(("opt", [prev[1][0], c]))
                continue
            items.append(("opt", [c]))
        else:
            items.append(("req", [c]))
    return items


def _match_seq(items, pi, skids, si, src, b, allow_trailing_semi):
    if pi == len(items):
        if si == len(skids):
            return b
        if allow_trailing_semi and all(k.type == ";" for k in skids[si:]):
            return b
        return None
    kind, nodes = items[pi]
    nb = b
    j = si
    for pn in nodes:
        if j >= len(skids):
            nb = None
            break
        nb = _match_node(pn, skids[j], src, nb)
        if nb is None:
            break
        j += 1
    if nb is not None:
        r = _match_seq(items, pi + 1, skids, j, src, nb, allow_trailing_semi)
        if r is not None:
            return r
    if kind == "opt":
        return _match_seq(items, pi + 1, skids, si, src, b, allow_trailing_semi)
    return None


def find_matches(pseq, root, src):
    """Yield (start_byte, end_byte, bindings) for each match, outermost only."""
    results = []
    single = len(pseq) == 1
    items = _group(pseq) if not single else None

    stack = [root]
    while stack:
        node = stack.pop()
        if _is_comment(node):
            continue
        matched = False
        if single:
            if node.is_named:
                b = _match_node(pseq[0], node, src, {})
                if b is not None:
                    results.append((node.start_byte, node.end_byte, b))
                    matched = True
        else:
            kids = [c for c in _children(node)]
            covered_until = -1
            for i in range(len(kids)):
                if i < covered_until:
                    continue
                r = _match_prefix(items, kids, i, src)
                if r is not None:
                    end_i, b = r
                    results.append((kids[i].start_byte, kids[end_i - 1].end_byte, b))
                    covered_until = end_i
            if covered_until >= 0:
                pass
        if not matched:
            for c in reversed(node.children):
                stack.append(c)
    return results


def _match_prefix(items, kids, i, src):
    """Match the item sequence against kids starting at i; return (end_index, bindings)."""
    def rec(pi, si, b):
        if pi == len(items):
            return (si, b) if si > i else None
        kind, nodes = items[pi]
        nb = b
        j = si
        for pn in nodes:
            if j >= len(kids):
                nb = None
                break
            nb = _match_node(pn, kids[j], src, nb)
            if nb is None:
                break
            j += 1
        if nb is not None:
            r = rec(pi + 1, j, nb)
            if r is not None:
                return r
        if kind == "opt":
            return rec(pi + 1, si, b)
        return None
    return rec(0, i, {})
