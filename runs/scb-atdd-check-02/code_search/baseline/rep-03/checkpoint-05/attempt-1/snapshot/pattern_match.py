"""Structure-aware pattern matching with metavariables, built on tree-sitter."""
import bisect
import re
import textwrap

from tree_sitter import Language, Parser

_LANG_MODULES = {
    "python": "tree_sitter_python",
    "javascript": "tree_sitter_javascript",
    "cpp": "tree_sitter_cpp",
    "rust": "tree_sitter_rust",
    "java": "tree_sitter_java",
    "go": "tree_sitter_go",
    "haskell": "tree_sitter_haskell",
}
# Languages where a metavariable that is the sole content of a bracketed list
# (e.g. call arguments, macro token trees) may capture several sibling nodes.
SPAN_LANGS = {"rust", "java", "go", "haskell"}
_OPENERS = {"(": ")", "[": "]", "{": "}"}
_PARSERS = {}

COMMENT_TYPES = {"comment", "line_comment", "block_comment"}
MV_RE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)(\?)?")
PH_PREFIX = "__CSMV_"
PH_OPT_PREFIX = "__CSMVOPT_"
PH_RE = re.compile(r"^__CSMV(OPT)?_([A-Za-z_][A-Za-z0-9_]*)$")


def get_parser(lang):
    p = _PARSERS.get(lang)
    if p is None:
        mod = __import__(_LANG_MODULES[lang])
        p = Parser(Language(mod.language()))
        _PARSERS[lang] = p
    return p


class PNode(object):
    __slots__ = ("type", "named", "text", "children", "mv", "optional", "span")

    def __init__(self, type_, named, text, children, mv=None, optional=False):
        self.span = False
        self.type = type_
        self.named = named
        self.text = text
        self.children = children
        self.mv = mv
        self.optional = optional


class SNode(object):
    __slots__ = ("type", "named", "start", "end", "children")

    def __init__(self, type_, named, start, end, children):
        self.type = type_
        self.named = named
        self.start = start
        self.end = end
        self.children = children


def preprocess_pattern(pattern):
    """Replace metavariables by placeholder identifiers and `$$` by `$`."""
    out = []
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "$":
            if pattern.startswith("$$", i):
                out.append("$")
                i += 2
                continue
            m = MV_RE.match(pattern, i)
            if m:
                prefix = PH_OPT_PREFIX if m.group(2) else PH_PREFIX
                out.append(prefix + m.group(1))
                i = m.end()
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _filtered_children(node):
    return [c for c in node.children if c.type not in COMMENT_TYPES]


def _to_pnode(node, src):
    kids = _filtered_children(node)
    text = src[node.start_byte:node.end_byte]
    if not kids:
        m = PH_RE.match(text.decode("utf-8", "replace"))
        if m and node.is_named:
            return PNode(node.type, True, text, [], mv="$" + m.group(2),
                         optional=bool(m.group(1)))
        return PNode(node.type, node.is_named, text, [])
    return PNode(node.type, node.is_named, text, [_to_pnode(c, src) for c in kids])


def _top(root):
    return _filtered_children(root)


def _body_of(node):
    if node is None:
        return None
    body = node.child_by_field_name("body")
    if body is None:
        return None
    return [c for c in _filtered_children(body) if c.type not in ("{", "}")]


def _single_fn_body(root):
    nodes = _filtered_children(root)
    if len(nodes) != 1:
        return None
    return _body_of(nodes[0])


def _go_fn_body(root):
    nodes = [n for n in _filtered_children(root) if n.type != "package_clause"]
    if len(nodes) != 1:
        return None
    return _body_of(nodes[0])


def _go_top(root):
    return [n for n in _filtered_children(root) if n.type != "package_clause"]


def _java_class_body(root):
    nodes = _filtered_children(root)
    if len(nodes) != 1:
        return None
    return _body_of(nodes[0])


def _java_method_body(root):
    members = _java_class_body(root)
    if not members or len(members) != 1:
        return None
    return _body_of(members[0])


def _hs_decls(root):
    out = []
    for n in _filtered_children(root):
        if n.type == "declarations":
            out.extend(_filtered_children(n))
        else:
            out.append(n)
    return out


def _hs_expr(root):
    decls = _hs_decls(root)
    if len(decls) != 1 or decls[0].type != "bind":
        return None
    m = decls[0].child_by_field_name("match")
    if m is None:
        return None
    e = m.child_by_field_name("expression")
    return [e] if e is not None else None


def _with_semi(stripped):
    return not stripped.endswith((";", "}"))


def _candidates(lang, code):
    """Return list of (source, extractor) pairs, tried in order."""
    stripped = code.strip()
    cands = []
    semi = _with_semi(stripped)
    if lang == "python":
        code = textwrap.dedent(code).strip("\n")
        cands.append((code, _top))
        body = "\n".join("    " + l for l in code.split("\n"))
        cands.append(("def __csmv_wrap__():\n" + body + "\n", _single_fn_body))
    elif lang in ("javascript", "cpp"):
        cands.append((stripped, _top))
        if semi:
            cands.append((stripped + ";", _top))
        head = "function __csmv_wrap__() {\n" if lang == "javascript" else "void __csmv_wrap__() {\n"
        cands.append((head + stripped + "\n}\n", _single_fn_body))
        if semi:
            cands.append((head + stripped + ";\n}\n", _single_fn_body))
    elif lang == "rust":
        cands.append((stripped, _top))
        if semi:
            cands.append((stripped + ";", _top))
        head = "fn __csmv_wrap__() {\n"
        cands.append((head + stripped + "\n}\n", _single_fn_body))
        if semi:
            cands.append((head + stripped + ";\n}\n", _single_fn_body))
    elif lang == "go":
        if stripped.startswith("package "):
            cands.append((stripped, _top))
        cands.append(("package __csmv\nfunc __csmv_wrap__() {\n" + stripped + "\n}\n",
                      _go_fn_body))
        cands.append(("package __csmv\n" + stripped + "\n", _go_top))
    elif lang == "java":
        cands.append((stripped, _top))
        if semi:
            cands.append((stripped + ";", _top))
        cands.append(("class __CsmvWrap {\n" + stripped + "\n}\n", _java_class_body))
        head = "class __CsmvWrap {\nvoid __csmv_wrap__() {\n"
        cands.append((head + stripped + "\n}\n}\n", _java_method_body))
        if semi:
            cands.append((head + stripped + ";\n}\n}\n", _java_method_body))
    elif lang == "haskell":
        code = textwrap.dedent(code).strip("\n")
        cands.append((code + "\n", _hs_decls))
        body = "\n".join(("  " + l) if i else l for i, l in enumerate(code.split("\n")))
        cands.append(("__csmv_wrap__ =\n  " + body + "\n", _hs_expr))
    return cands


_UNWRAP_TYPES = ("expression_statement", "top_splice")


def _mark_spans(p):
    stack = [p]
    while stack:
        n = stack.pop()
        k = n.children
        if (len(k) == 3 and not k[0].named and _OPENERS.get(k[0].type) == k[2].type
                and not k[2].named and k[1].mv is not None and not k[1].optional):
            k[1].span = True
        stack.extend(k)


def compile_pattern(pattern, lang):
    """Return a list of PNode (statement sequence) or None if unparsable."""
    code = preprocess_pattern(pattern)
    parser = get_parser(lang)
    for cand, extract in _candidates(lang, code):
        src = cand.encode("utf-8")
        tree = parser.parse(src)
        root = tree.root_node
        if root.has_error:
            continue
        nodes = extract(root)
        if not nodes:
            continue
        pnodes = [_to_pnode(n, src) for n in nodes]
        if len(pnodes) == 1:
            p = pnodes[0]
            while p.type in _UNWRAP_TYPES and not p.mv:
                named = [c for c in p.children if c.named]
                others = [c for c in p.children if not c.named and c.type != ";"]
                if len(named) == 1 and not others:
                    p = named[0]
                else:
                    break
            pnodes = [p]
        if lang in SPAN_LANGS:
            for p in pnodes:
                _mark_spans(p)
        return pnodes
    return None


def build_source_tree(lang, src_bytes):
    tree = get_parser(lang).parse(src_bytes)

    # Iterative conversion to avoid deep recursion on large files.
    root = tree.root_node
    sroot = SNode(root.type, root.is_named, root.start_byte, root.end_byte, [])
    stack = [(root, sroot)]
    while stack:
        node, snode = stack.pop()
        for c in _filtered_children(node):
            sc = SNode(c.type, c.is_named, c.start_byte, c.end_byte, [])
            snode.children.append(sc)
            stack.append((c, sc))
    return sroot


class Matcher(object):
    def __init__(self, src):
        self.src = src

    def text(self, s):
        return self.src[s.start:s.end]

    def match_node(self, p, s, b):
        if p.mv is not None:
            if not s.named:
                return
            t = self.text(s)
            cur = b.get(p.mv)
            if cur is not None:
                if cur[0] != t:
                    return
                nb = dict(b)
                nb[p.mv] = (t, cur[1] + ((s.start, s.end),))
            else:
                nb = dict(b)
                nb[p.mv] = (t, ((s.start, s.end),))
            yield nb
            return
        if p.type != s.type:
            return
        if not p.children:
            if self.text(s) == p.text:
                yield b
            return
        if not s.children:
            return
        for nb in self.match_seq(p.children, 0, s.children, 0, len(s.children), b):
            yield nb

    def match_seq(self, ps, i, ss, j, jend, b):
        if i == len(ps):
            if j == jend:
                yield b
            elif j == jend - 1 and ss[j].type == ";" and not ss[j].named:
                # Trailing semicolon omitted in the pattern (e.g. JS ASI).
                yield b
            return
        p = ps[i]
        if i == len(ps) - 1 and j == jend and p.type == ";" and not p.named:
            yield b
            return
        if p.optional:
            for nb in self.match_seq(ps, i + 1, ss, j, jend, b):
                yield nb
            if i + 1 < len(ps) and ps[i + 1].type == "," and not ps[i + 1].named:
                for nb in self.match_seq(ps, i + 2, ss, j, jend, b):
                    yield nb
        if (p.type == "," and not p.named and i + 1 < len(ps) and ps[i + 1].optional):
            for nb in self.match_seq(ps, i + 2, ss, j, jend, b):
                yield nb
        if p.span and j < jend:
            # Bracket-delimited metavariable: may capture several siblings,
            # leaving the remaining pattern items (the closing token) to match.
            rest = len(ps) - i - 1
            for k in range(j + 2, jend - rest + 1):
                t = self.src[ss[j].start:ss[k - 1].end]
                cur = b.get(p.mv)
                if cur is not None and cur[0] != t:
                    continue
                nb = dict(b)
                rng = ((ss[j].start, ss[k - 1].end),)
                nb[p.mv] = (t, (cur[1] if cur else ()) + rng)
                for nb2 in self.match_seq(ps, i + 1, ss, k, jend, nb):
                    yield nb2
        if j < jend:
            for b2 in self.match_node(p, ss[j], b):
                for nb in self.match_seq(ps, i + 1, ss, j + 1, jend, b2):
                    yield nb


def find_pattern_matches(pnodes, sroot, src):
    """Return list of (start_byte, end_byte, bindings) with nested matches removed."""
    m = Matcher(src)
    found = []
    stack = [sroot]
    single = len(pnodes) == 1
    nopt = sum(1 for p in pnodes if p.optional)
    while stack:
        node = stack.pop()
        if single:
            if node is not sroot:
                for b in m.match_node(pnodes[0], node, {}):
                    found.append((node.start, node.end, b))
                    break
        else:
            kids = node.children
            n = len(kids)
            for j in range(n):
                done = False
                for L in range(len(pnodes) - nopt, len(pnodes) + 1):
                    if L <= 0 or j + L > n:
                        continue
                    for b in m.match_seq(pnodes, 0, kids, j, j + L, {}):
                        found.append((kids[j].start, kids[j + L - 1].end, b))
                        done = True
                        break
                    if done:
                        break
        stack.extend(reversed(node.children))
    # Dedupe identical ranges (keep first, i.e. outermost) and drop nested matches.
    seen = set()
    uniq = []
    for f in found:
        key = (f[0], f[1])
        if key in seen:
            continue
        seen.add(key)
        uniq.append(f)
    uniq.sort(key=lambda f: (f[0], -f[1]))
    result = []
    max_end = -1
    for f in uniq:
        if f[1] <= max_end:
            continue
        max_end = f[1]
        result.append(f)
    return result


def make_byte_to_char(text):
    """Map UTF-8 byte offsets of `text` to character offsets."""
    if text.isascii():
        return lambda off: off
    cum = [0]
    total = 0
    for ch in text:
        total += len(ch.encode("utf-8"))
        cum.append(total)

    def conv(off):
        return bisect.bisect_left(cum, off)

    return conv
