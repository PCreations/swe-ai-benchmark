"""Structure-aware pattern matching with metavariables, built on tree-sitter."""
import bisect
import re

_LANG_CACHE = {}
_PARSER_CACHE = {}

MV_TOKEN = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)(\?)?")
PLACEHOLDER_RE = re.compile(r"__MV(O?)_([A-Za-z0-9_]+?)__\Z")


class PatternError(Exception):
    pass


def _language(lang):
    if lang not in _LANG_CACHE:
        from tree_sitter import Language
        import importlib
        mod = importlib.import_module("tree_sitter_" + lang)
        _LANG_CACHE[lang] = Language(mod.language())
    return _LANG_CACHE[lang]


def get_parser(lang):
    if lang not in _PARSER_CACHE:
        from tree_sitter import Parser
        _PARSER_CACHE[lang] = Parser(_language(lang))
    return _PARSER_CACHE[lang]


def preprocess(pattern):
    """Replace metavariables by placeholder identifiers. Returns new text."""
    out = []
    pos = 0
    for m in MV_TOKEN.finditer(pattern):
        out.append(pattern[pos:m.start()])
        if m.group(0) == "$$":
            out.append("$")
        else:
            name = m.group(1)
            opt = "O" if m.group(2) else ""
            out.append("__MV%s_%s__" % (opt, name))
        pos = m.end()
    out.append(pattern[pos:])
    return "".join(out)


def _wrappers(lang, body):
    if lang == "python":
        indented = "\n".join("    " + l for l in body.split("\n"))
        return [("", "", body), ("def __mv_wrap__():\n", "", indented),
                ("for __mv_w__ in __mv_w__:\n", "", indented)]
    if lang == "javascript":
        return [("", "", body), ("function __mv_wrap__() {\n", "\n}", body),
                ("for (;;) {\n", "\n}", body), ("(", ")", body),
                ("class __MvWrap__ {\n", "\n}", body)]
    if lang == "go":
        pk = "package __mv__\n"
        return [(pk, "", body),
                (pk + "func __mv_wrap__() {\n", "\n}", body),
                (pk + "var __mv_v__ = ", "", body),
                (pk + "type __MvWrap__ struct {\n", "\n}", body),
                (pk + "type __MvWrap__ interface {\n", "\n}", body),
                (pk + "func __mv_wrap__() { switch {\n", "\n} }", body),
                (pk + "func __mv_wrap__() { select {\n", "\n} }", body)]
    if lang == "rust":
        return [("", "", body),
                ("fn __mv_wrap__() {\n", "\n}", body),
                ("fn __mv_wrap__() {\n", ";\n}", body),
                ("const __MV_C__: __MvT__ = ", ";", body),
                ("impl __MvWrap__ {\n", "\n}", body),
                ("struct __MvWrap__ {\n", "\n}", body),
                ("fn __mv_wrap__() { match __mv_v__ {\n", "\n} }", body)]
    if lang == "java":
        return [("", "", body), ("", ";", body),
                ("class __MvWrap__ {\n", "\n}", body),
                ("class __MvWrap__ { void __mv_wrap__() {\n", "\n} }", body),
                ("class __MvWrap__ { void __mv_wrap__() {\n", ";\n} }", body),
                ("class __MvWrap__ { Object __mv_v__ = ", ";\n}", body),
                ("class __MvWrap__ { void __mv_wrap__() { switch (__mv_v__) {\n",
                 "\n} } }", body)]
    if lang == "haskell":
        indented = "\n".join("    " + l for l in body.split("\n"))
        return [("", "", body),
                ("module Main where\n", "", body),
                ("__mv_wrap__ = ", "", body),
                ("__mv_wrap__ = do\n", "", indented),
                ("__mv_wrap__ :: ", "", body)]
    # cpp
    return [("void __mv_wrap__() {\n", "\n}", body),
            ("void __mv_wrap__() {\n", ";\n}", body),
            ("", "", body), ("", ";", body),
            ("void __mv_wrap__() { for (;;) {\n", "\n} }", body),
            ("void __mv_wrap__() { for (;;) {\n", ";\n} }", body),
            ("struct __MvWrap__ {\n", "\n};", body),
            ("struct __MvWrap__ {\n", ";\n};", body)]


def _find_root(root, start, end):
    """Deepest node whose span is exactly [start, end)."""
    best = None
    node = root
    while True:
        if node.start_byte == start and node.end_byte == end:
            best = node
        nxt = None
        for c in node.children:
            if c.start_byte <= start and c.end_byte >= end and c.end_byte > c.start_byte:
                nxt = c
                break
        if nxt is None:
            break
        node = nxt
    return best


# Per-language list nodes in which a lone metavariable spans all list items.
SEQ_LIST_TYPES = {
    "go": {"argument_list"},
    "rust": {"token_tree", "arguments"},
    "java": {"argument_list"},
}


class PNode:
    """Simplified pattern tree node."""
    __slots__ = ("type", "text", "named", "children", "mv", "optional", "group", "seq")

    def __init__(self):
        self.seq = False
        self.mv = None
        self.optional = False
        self.group = None
        self.children = []


def _build(node, src, lang=None):
    p = PNode()
    p.type = node.type
    p.named = node.is_named
    p.text = src[node.start_byte:node.end_byte]
    m = PLACEHOLDER_RE.match(p.text.decode("utf-8", "replace")) if node.is_named else None
    if m:
        p.mv = m.group(2)
        p.optional = bool(m.group(1))
        return p
    kids = [_build(c, src, lang) for c in node.children if not c.is_extra]
    if (node.type in SEQ_LIST_TYPES.get(lang, ()) and len(kids) == 3
            and not kids[0].named and not kids[2].named
            and kids[1].mv is not None and not kids[1].optional):
        p.seq = True
    # Attach commas adjacent to optional metavariables so they vanish together.
    items = []
    i = 0
    while i < len(kids):
        k = kids[i]
        if k.mv is not None and k.optional:
            if items and items[-1].group is None and items[-1].mv is None and items[-1].type == ",":
                comma = items.pop()
                g = PNode()
                g.group = [comma, k]
                g.optional = True
                items.append(g)
                i += 1
                continue
            if (i + 1 < len(kids) and kids[i + 1].type == "," and kids[i + 1].mv is None
                    and not (i + 2 < len(kids) and kids[i + 2].mv is not None
                             and kids[i + 2].optional)):
                g = PNode()
                g.group = [k, kids[i + 1]]
                g.optional = True
                items.append(g)
                i += 2
                continue
        items.append(k)
        i += 1
    p.children = items
    return p


def compile_pattern(pattern, lang):
    body = preprocess(pattern).strip()
    if not body:
        return None
    parser = get_parser(lang)
    for pre, post, b in _wrappers(lang, body):
        full = (pre + b + post).encode("utf-8")
        tree = parser.parse(full)
        if tree.root_node.has_error:
            continue
        start = len(pre.encode("utf-8"))
        if b is body:
            end = start + len(body.encode("utf-8"))
            node = _find_root(tree.root_node, start, end)
        else:
            # indented python body: span from first to last char
            end = start + len(b.encode("utf-8"))
            s2 = start + (len(b) - len(b.lstrip()))
            node = _find_root(tree.root_node, s2, end)
        if node is None and full[end:end + 1] == b";":
            node = _find_root(tree.root_node, start if b is body else s2, end + 1)
        if node is None:
            continue
        return _build(node, full, lang)
    return None


class Matcher:
    def __init__(self, src_bytes):
        self.src = src_bytes

    def text(self, n):
        return self.src[n.start_byte:n.end_byte]

    def match(self, p, s, binds):
        if p.mv is not None:
            if not s.is_named or s.is_extra:
                return None
            t = self.text(s)
            prev = binds.get(p.mv)
            if prev is not None and prev[0] != t:
                return None
            nb = dict(binds)
            if prev is None:
                nb[p.mv] = (t, [(s.start_byte, s.end_byte)])
            else:
                nb[p.mv] = (t, prev[1] + [(s.start_byte, s.end_byte)])
            return nb
        if p.type != s.type:
            return None
        skids = [c for c in s.children if not c.is_extra]
        if p.seq:
            return self.match_seq_list(p, skids, binds)
        if not p.children:
            return binds if self.text(s) == p.text else None
        return self.match_seq(p.children, 0, skids, 0, binds)

    def match_seq_list(self, p, skids, binds):
        if (len(skids) < 3 or skids[0].type != p.children[0].type
                or skids[-1].type != p.children[2].type):
            return None
        inner = skids[1:-1]
        if len(inner) == 1:
            return self.match(p.children[1], inner[0], binds)
        if not any(c.is_named for c in inner):
            return None
        a, b = inner[0].start_byte, inner[-1].end_byte
        t = self.src[a:b]
        name = p.children[1].mv
        prev = binds.get(name)
        if prev is not None and prev[0] != t:
            return None
        nb = dict(binds)
        nb[name] = (t, (prev[1] if prev else []) + [(a, b)])
        return nb

    def match_seq(self, ps, i, ss, j, binds):
        if i == len(ps):
            if j == len(ss):
                return binds
            # tolerate an omitted statement terminator in the pattern
            if j == len(ss) - 1 and ss[j].type == ";" and not ss[j].is_named:
                return binds
            return None
        p = ps[i]
        if (j == len(ss) and i == len(ps) - 1 and p.type == ";" and not p.named
                and p.mv is None and p.group is None):
            return binds
        if p.group is not None:
            if j + len(p.group) <= len(ss):
                b = binds
                for k, gp in enumerate(p.group):
                    b = self.match(gp, ss[j + k], b)
                    if b is None:
                        break
                if b is not None:
                    r = self.match_seq(ps, i + 1, ss, j + len(p.group), b)
                    if r is not None:
                        return r
            return self.match_seq(ps, i + 1, ss, j, binds)
        if j < len(ss):
            b = self.match(p, ss[j], binds)
            if b is not None:
                r = self.match_seq(ps, i + 1, ss, j + 1, b)
                if r is not None:
                    return r
        if p.mv is not None and p.optional:
            return self.match_seq(ps, i + 1, ss, j, binds)
        return None


def _iter_nodes(root):
    stack = [root]
    while stack:
        n = stack.pop()
        yield n
        stack.extend(reversed(n.children))


def find_pattern_matches(compiled, tree, src_bytes):
    """Yield (start_byte, end_byte, binds) for outermost non-nested matches."""
    m = Matcher(src_bytes)
    stack = [tree.root_node]
    while stack:
        n = stack.pop()
        res = None
        if not n.is_extra and n.end_byte > n.start_byte:
            res = m.match(compiled, n, {})
        if res is not None:
            yield n.start_byte, n.end_byte, res
            continue
        stack.extend(reversed(n.children))


class ByteToChar:
    def __init__(self, text, src_bytes):
        self.ascii = len(text) == len(src_bytes)
        if not self.ascii:
            starts = []
            off = 0
            for ch in text:
                starts.append(off)
                off += len(ch.encode("utf-8", "surrogatepass"))
            starts.append(off)
            self.starts = starts

    def __call__(self, b):
        if self.ascii:
            return b
        return bisect.bisect_left(self.starts, b)
