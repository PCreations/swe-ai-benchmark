"""Structure-aware pattern matching with metavariables, built on tree-sitter."""
import bisect
import re
import textwrap

from tree_sitter import Language, Parser

_LANG_MODULES = {
    "python": "tree_sitter_python",
    "javascript": "tree_sitter_javascript",
    "cpp": "tree_sitter_cpp",
}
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
    __slots__ = ("type", "named", "text", "children", "mv", "optional")

    def __init__(self, type_, named, text, children, mv=None, optional=False):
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


def _candidates(lang, code):
    stripped = code.strip()
    cands = []
    if lang == "python":
        code = textwrap.dedent(code).strip("\n")
        cands.append((code, False))
        body = "\n".join("    " + l for l in code.split("\n"))
        cands.append(("def __csmv_wrap__():\n" + body + "\n", True))
    else:
        semi = not stripped.endswith((";", "}"))
        cands.append((stripped, False))
        if semi:
            cands.append((stripped + ";", False))
        head = "function __csmv_wrap__() {\n" if lang == "javascript" else "void __csmv_wrap__() {\n"
        cands.append((head + stripped + "\n}\n", True))
        if semi:
            cands.append((head + stripped + ";\n}\n", True))
    return cands


def compile_pattern(pattern, lang):
    """Return a list of PNode (statement sequence) or None if unparsable."""
    code = preprocess_pattern(pattern)
    parser = get_parser(lang)
    for cand, wrapped in _candidates(lang, code):
        src = cand.encode("utf-8")
        tree = parser.parse(src)
        root = tree.root_node
        if root.has_error:
            continue
        nodes = _filtered_children(root)
        if wrapped:
            if len(nodes) != 1:
                continue
            fn = nodes[0]
            body = fn.child_by_field_name("body")
            if body is None:
                continue
            nodes = [c for c in _filtered_children(body) if c.type not in ("{", "}")]
        if not nodes:
            continue
        pnodes = [_to_pnode(n, src) for n in nodes]
        if len(pnodes) == 1:
            p = pnodes[0]
            while p.type == "expression_statement" and not p.mv:
                named = [c for c in p.children if c.named]
                others = [c for c in p.children if not c.named and c.type != ";"]
                if len(named) == 1 and not others:
                    p = named[0]
                else:
                    break
            pnodes = [p]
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
