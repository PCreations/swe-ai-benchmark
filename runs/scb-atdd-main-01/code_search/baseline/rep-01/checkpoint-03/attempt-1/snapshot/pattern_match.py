"""Structure-aware pattern matching with metavariables, built on tree-sitter."""
import re

import tree_sitter as ts

_LANG_CACHE = {}


def get_parser(lang):
    if lang not in _LANG_CACHE:
        if lang == "python":
            import tree_sitter_python as mod
        elif lang == "javascript":
            import tree_sitter_javascript as mod
        else:
            import tree_sitter_cpp as mod
        language = ts.Language(mod.language())
        try:
            parser = ts.Parser(language)
        except TypeError:  # older API
            parser = ts.Parser()
            parser.set_language(language)
        _LANG_CACHE[lang] = parser
    return _LANG_CACHE[lang]


MV_TOKEN = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)(\?)?")
PH_PREFIX = "__MV_"
PH_SUFFIX = "__"
PH_RE = re.compile(r"^__MV_([A-Za-z_][A-Za-z0-9_]*?)__$")
OPT_RE = re.compile("\x02([A-Za-z_][A-Za-z0-9_]*)\x03")
DOLLAR = "\x01"
COMMENT_TYPES = {"comment", "line_comment", "block_comment"}


def _placeholder(name):
    return PH_PREFIX + name + PH_SUFFIX


def _prepare(pattern):
    def repl(m):
        if m.group(0) == "$$":
            return DOLLAR
        if m.group(2):
            return "\x02" + m.group(1) + "\x03"
        return _placeholder(m.group(1))
    return MV_TOKEN.sub(repl, pattern)


def _variants(s, limit=64):
    """Expand optional metavariables into present/absent textual variants."""
    m = OPT_RE.search(s)
    if not m:
        return [s]
    pre, post = s[:m.start()], s[m.end():]
    opts = [pre + _placeholder(m.group(1)) + post]
    mp = re.search(r",\s*$", pre)
    if mp:
        opts.append(pre[:mp.start()] + post)
    mf = re.match(r"\s*,\s*", post)
    if mf:
        opts.append(pre + post[mf.end():])
    opts.append(pre + post)
    out = []
    for o in opts:
        for v in _variants(o, limit):
            if v not in out:
                out.append(v)
            if len(out) >= limit:
                return out
    return out


def _wrappings(lang, code):
    """Yield (wrapped_source, start_offset_of_code) candidates."""
    if lang == "python":
        yield code, 0
        pre = "def __mv_wrap__():\n    "
        body = code.replace("\n", "\n    ")
        yield pre + body + "\n", len(pre)
    elif lang == "javascript":
        yield code, 0
        yield code + ";", 0
        pre = "("
        yield pre + code + ")", len(pre)
        pre = "function __mv_wrap__() { "
        yield pre + code + " }", len(pre)
        yield pre + code + "; }", len(pre)
        pre = "class __mv_wrap__ { "
        yield pre + code + " }", len(pre)
    else:
        yield code, 0
        yield code + ";", 0
        pre = "void __mv_wrap__() { "
        yield pre + code + " }", len(pre)
        yield pre + code + "; }", len(pre)
        pre = "struct __mv_wrap__ { "
        yield pre + code + " };", len(pre)
        pre = "auto __mv_wrap__ = "
        yield pre + code + ";", len(pre)


class PNode(object):
    """Lightweight copy of a pattern tree node."""
    __slots__ = ("type", "text", "children", "named", "mvar")

    def __init__(self, node, src):
        self.type = node.type
        self.text = src[node.start_byte:node.end_byte].decode("utf-8", "replace").replace(DOLLAR, "$")
        self.named = node.is_named
        m = PH_RE.match(src[node.start_byte:node.end_byte].decode("utf-8", "replace"))
        self.mvar = ("$" + m.group(1)) if m else None
        self.children = []
        if self.mvar is None:
            self.children = [PNode(c, src) for c in node.children if c.type not in COMMENT_TYPES]


def _find_seq(root, s, e):
    """Find the deepest node(s) whose span is exactly [s, e) (as a sequence of siblings)."""
    node = root
    while True:
        kids = [c for c in node.children if c.type not in COMMENT_TYPES]
        nxt = None
        for c in kids:
            if c.start_byte <= s and c.end_byte >= e and (c.end_byte - c.start_byte) > 0:
                nxt = c
                break
        if nxt is None:
            break
        node = nxt
    if node.start_byte == s and node.end_byte == e and node != root:
        return [node]
    kids = [c for c in node.children if c.type not in COMMENT_TYPES]
    seq = [c for c in kids if c.start_byte >= s and c.end_byte <= e]
    if seq and seq[0].start_byte == s and seq[-1].end_byte == e:
        return seq
    return None


def _count_errors(node):
    n = 0
    stack = [node]
    while stack:
        x = stack.pop()
        if x.type == "ERROR" or x.is_missing:
            n += 1
        if x.has_error:
            stack.extend(x.children)
    return n


def compile_pattern(pattern, lang):
    """Return a list of candidate pattern sequences (list of PNode lists)."""
    parser = get_parser(lang)
    prepared = _prepare(pattern)
    results = []
    fallback = None
    for var in _variants(prepared):
        stripped = var.strip()
        if not stripped:
            continue
        found_clean = False
        for wrapped, off in _wrappings(lang, stripped):
            wrapped_src = wrapped.replace(DOLLAR, "$")
            src = wrapped_src.encode("utf-8")
            s = len(wrapped_src[:off].encode("utf-8"))
            e = s + len(stripped.encode("utf-8"))
            tree = parser.parse(src)
            root = tree.root_node
            seq = _find_seq(root, s, e)
            if seq is None:
                continue
            pseq = [PNode(n, src) for n in seq]
            if not root.has_error:
                key = _sig(pseq)
                if key not in [k for k, _ in results]:
                    results.append((key, pseq))
                found_clean = True
                break
            errs = _count_errors(root)
            if fallback is None or errs < fallback[0]:
                fallback = (errs, pseq)
    if not results and fallback is not None:
        results.append((None, fallback[1]))
    return [p for _, p in results]


def _sig(pseq):
    def one(n):
        if n.mvar:
            return ("MV", n.mvar)
        if not n.children:
            return (n.text,)
        return (n.type,) + tuple(one(c) for c in n.children)
    return tuple(one(n) for n in pseq)


class Source(object):
    def __init__(self, text, lang):
        self.text = text
        self.src = text.encode("utf-8")
        if len(self.src) == len(text):
            self.b2c = None
        else:
            b2c = [0] * (len(self.src) + 1)
            bi = 0
            for ci, ch in enumerate(text):
                n = len(ch.encode("utf-8"))
                for k in range(n):
                    b2c[bi + k] = ci
                bi += n
            b2c[bi] = len(text)
            self.b2c = b2c
        self.tree = get_parser(lang).parse(self.src)

    def char(self, b):
        return b if self.b2c is None else self.b2c[b]

    def node_text(self, node):
        return self.src[node.start_byte:node.end_byte].decode("utf-8", "replace")


def _kids(node):
    return [c for c in node.children if c.type not in COMMENT_TYPES]


def _match_node(p, s, source, b):
    if p.mvar is not None:
        if not s.is_named:
            return None
        txt = source.node_text(s)
        prev = b.get(p.mvar)
        if prev is not None and prev[0] != txt:
            return None
        nb = dict(b)
        nb[p.mvar] = (txt, (prev[1] if prev else []) + [(s.start_byte, s.end_byte)])
        return nb
    skids = _kids(s)
    if not p.children:
        if skids:
            # pattern leaf vs source composite: compare text when types agree
            if p.type == s.type and p.text == source.node_text(s):
                return b
            return None
        return b if p.text == source.node_text(s) else None
    if p.type != s.type:
        return None
    return _match_seq(p.children, skids, source, b)


def _match_seq(pseq, sseq, source, b):
    if len(pseq) != len(sseq):
        return None
    for pc, sc in zip(pseq, sseq):
        b = _match_node(pc, sc, source, b)
        if b is None:
            return None
    return b


def find_matches(source, compiled):
    """Yield (start_byte, end_byte, bindings) for non-nested matches."""
    out = []
    stack = [source.tree.root_node]
    while stack:
        node = stack.pop()
        kids = _kids(node)
        i = 0
        pending = []
        while i < len(kids):
            hit = None
            for pseq in compiled:
                k = len(pseq)
                if i + k > len(kids):
                    continue
                b = _match_seq(pseq, kids[i:i + k], source, {})
                if b is not None:
                    hit = (k, b)
                    break
            if hit is not None:
                k, b = hit
                out.append((kids[i].start_byte, kids[i + k - 1].end_byte, b))
                i += k
            else:
                pending.append(kids[i])
                i += 1
        stack.extend(reversed(pending))
    return out
