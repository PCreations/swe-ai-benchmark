"""Structure-aware pattern matching with metavariables, built on tree-sitter."""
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
_PARSERS = {}

MV_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)(\?)?")
PH_RE = re.compile(r"__MV(O?)_([A-Za-z0-9_]+?)__")


CONTAINERS = {"module", "program", "translation_unit", "compound_statement",
              "statement_block", "block", "field_declaration_list"}


class PatternError(Exception):
    pass


def get_parser(lang):
    p = _PARSERS.get(lang)
    if p is None:
        import importlib
        mod = importlib.import_module(_LANG_MODULES[lang])
        p = Parser(Language(mod.language()))
        _PARSERS[lang] = p
    return p


def _is_extra(node):
    return node.is_extra or node.type == "comment"


def _children(node):
    return [c for c in node.children
            if not _is_extra(c) and not (c.type == ";" and not c.is_named)]


class PNode:
    """Pre-processed pattern node."""
    __slots__ = ("type", "named", "text", "children", "mv", "optional", "multi", "variadic")

    def __init__(self, type_, named, text, children, mv=None, optional=False):
        self.type = type_
        self.named = named
        self.text = text
        self.children = children
        self.mv = mv
        self.optional = optional
        # multi: may match one or more consecutive sibling nodes (no top-level commas)
        # variadic: may match one or more siblings including separators
        self.multi = False
        self.variadic = False


class SpanNode:
    """A pseudo-node covering several consecutive sibling nodes."""
    __slots__ = ("children", "start_byte", "end_byte", "type", "is_named", "is_extra")

    def __init__(self, nodes):
        self.children = list(nodes)
        self.start_byte = nodes[0].start_byte
        self.end_byte = nodes[-1].end_byte
        self.type = "__span__"
        self.is_named = True
        self.is_extra = False


# Languages where a lone metavariable inside an argument list matches all arguments.
_VARIADIC_LANGS = {"rust", "java", "go", "haskell"}
_ARG_LIST_TYPES = {"argument_list", "arguments", "token_tree"}


def _convert(node, src, restore, lang=None):
    text = src[node.start_byte:node.end_byte].decode("utf-8", "replace")
    if node.is_named:
        m = PH_RE.fullmatch(text)
        if m:
            return PNode(node.type, True, text, [], mv="$" + m.group(2),
                         optional=bool(m.group(1)))
    kids = _children(node)
    if not kids:
        return PNode(node.type, node.is_named, restore(text), [])
    conv = [_convert(c, src, restore, lang) for c in kids]
    if lang in _VARIADIC_LANGS and node.type in _ARG_LIST_TYPES:
        named = [c for c in conv if c.named]
        if len(named) == 1 and named[0].mv is not None and not named[0].optional:
            named[0].variadic = True
        elif node.type == "token_tree":
            for c in conv:
                if c.mv is not None and not c.optional:
                    c.multi = True
    return PNode(node.type, node.is_named, None, conv)


def _wrappers(lang, raw):
    if lang == "python":
        return [("", raw, "")]
    if lang == "go":
        pk = "package __p__\n"
        return [(pk, raw, ""), (pk + "func __f__() {\n", raw, "\n}"),
                (pk + "var __v__ = ", raw, ""),
                (pk + "type __T__ struct {\n", raw, "\n}"),
                (pk + "type __I__ interface {\n", raw, "\n}")]
    if lang == "java":
        return [("", raw, ""), ("class __C__ {\n", raw, "\n}"),
                ("class __C__ { void __f__() {\n", raw, "\n} }"),
                ("class __C__ { void __f__() {\n", raw, ";\n} }"),
                ("class __C__ { Object __v__ = ", raw, "; }")]
    if lang == "rust":
        return [("", raw, ""), ("fn __f__() {\n", raw, "\n}"),
                ("fn __f__() {\n", raw, ";\n}"),
                ("const __V__: () = ", raw, ";"),
                ("impl __S__ {\n", raw, "\n}"),
                ("struct __S__ {\n", raw, "\n}")]
    if lang == "haskell":
        out = [("", raw, ""), ("__x__ = ", raw, "")]
        if "\n" in raw:
            ind = "\n    ".join(raw.split("\n"))
            out.append(("__x__ = do\n    ", ind, ""))
        return out
    if lang == "javascript":
        return [("", raw, ""), ("", raw, ";"), ("function __f__(){\n", raw, "\n}"),
                ("(", raw, ")")]
    return [("", raw, ""), ("", raw, ";"), ("void __f__(){\n", raw, "\n}"),
            ("void __f__(){\n", raw, ";\n}"), ("auto __v__ = (", raw, ");"),
            ("struct __S__ {\n", raw, "\n};")]


def _find_target(root, start, end):
    """Return list of named nodes forming the pattern within [start, end)."""
    best = None
    stack = [root]
    while stack:
        n = stack.pop()
        if n.end_byte <= start or n.start_byte >= end:
            continue
        if n.is_named and not _is_extra(n) and n.start_byte == start and n.end_byte == end:
            best = n  # deeper nodes overwrite shallower ones
        if n.start_byte <= start and n.end_byte >= end:
            stack.extend(n.children)
    if best is not None and best.type not in CONTAINERS:
        return [best]
    # sequence: find the deepest node containing the range whose named children cover it
    container = root
    while True:
        nxt = None
        for c in container.children:
            if c.start_byte <= start and c.end_byte >= end and (c.end_byte - c.start_byte) > 0:
                nxt = c
                break
        if nxt is None:
            break
        container = nxt
    seq = [c for c in container.named_children
           if not _is_extra(c) and c.start_byte >= start and c.end_byte <= end]
    if len(seq) == 1:
        return _find_target(seq[0], seq[0].start_byte, seq[0].end_byte) or seq
    return seq


def compile_pattern(pattern, lang):
    """Return list of candidate pattern sequences (each a list of PNode)."""
    placeholders = {}

    def repl(m):
        if m.group(0) == "$$":
            placeholders["__DOLLAR__"] = "$"
            return "__DOLLAR__"
        name, opt = m.group(1), m.group(2)
        ph = ("__MVO_%s__" if opt else "__MV_%s__") % name
        placeholders[ph] = m.group(0)
        return ph

    raw = textwrap.dedent(pattern).strip()
    conv = MV_RE.sub(repl, raw)

    def restore(t):
        for ph, orig in placeholders.items():
            if ph in t:
                t = t.replace(ph, "$" if ph == "__DOLLAR__" else orig)
        return t

    parser = get_parser(lang)
    candidates = []
    seen = set()
    for pre, body, post in _wrappers(lang, conv):
        src = (pre + body + post).encode("utf-8")
        tree = parser.parse(src)
        if tree.root_node.has_error:
            continue
        start = len(pre.encode("utf-8"))
        end = start + len(body.encode("utf-8"))
        nodes = _find_target(tree.root_node, start, end)
        if not nodes or nodes[0].start_byte != start or nodes[-1].end_byte != end:
            continue
        key = tuple(str(n) for n in nodes)
        if key in seen:
            continue
        seen.add(key)
        candidates.append([_convert(n, src, restore, lang) for n in nodes])
    return candidates


def _unlit(text):
    """Blank out non-code parts of literate Haskell, keeping byte offsets."""
    lines = text.split("\n")
    out = []

    def blank(s):
        return "".join(" " * len(ch.encode("utf-8")) for ch in s)

    bird = any(l.startswith(">") for l in lines)
    in_code = False
    for l in lines:
        if bird:
            if l.startswith(">"):
                out.append(" " + l[1:])
            else:
                out.append(blank(l))
        else:
            st = l.strip()
            if st.startswith("\\begin{code}"):
                in_code = True
                out.append(blank(l))
            elif st.startswith("\\end{code}"):
                in_code = False
                out.append(blank(l))
            else:
                out.append(l if in_code else blank(l))
    return "\n".join(out)


class Source:
    def __init__(self, text, lang, literate=False):
        self.text = text
        self.src = text.encode("utf-8")
        parse_src = _unlit(text).encode("utf-8") if literate else self.src
        self.tree = get_parser(lang).parse(parse_src)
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
        self._tok_cache = {}

    def c(self, b):
        return b if self.b2c is None else self.b2c[b]

    def node_text(self, n):
        return self.src[n.start_byte:n.end_byte].decode("utf-8", "replace")

    def norm(self, n):
        key = (n.start_byte, n.end_byte, n.type)
        v = self._tok_cache.get(key)
        if v is None:
            toks = []
            stack = [n]
            while stack:
                x = stack.pop()
                kids = _children(x)
                if not kids:
                    toks.append(self.node_text(x))
                else:
                    stack.extend(reversed(kids))
            v = " ".join(toks)
            self._tok_cache[key] = v
        return v


def _bind(p, s, src, b):
    cur = b.get(p.mv)
    if cur is None:
        nb = dict(b)
        nb[p.mv] = [s]
        return nb
    if src.norm(cur[0]) != src.norm(s):
        return None
    nb = dict(b)
    nb[p.mv] = cur + [s]
    return nb


def _match(p, s, src, b):
    if p.mv is not None:
        if not s.is_named:
            return None
        return _bind(p, s, src, b)
    if p.type != s.type:
        return None
    skids = _children(s)
    if not p.children:
        if skids:
            # pattern leaf vs composite source: compare text
            return b if src.norm(s) == p.text else None
        return b if src.node_text(s) == p.text else None
    if not skids:
        return None
    return _match_seq(p.children, 0, skids, 0, src, b)


def _match_seq(ps, i, ss, j, src, b):
    if i == len(ps):
        return b if j == len(ss) else None
    p = ps[i]
    if p.mv is not None and (p.variadic or p.multi):
        for k in range(len(ss), j, -1):
            part = ss[j:k]
            if not part[0].is_named or not part[-1].is_named:
                continue
            if p.multi and len(part) > 1 and any(
                    x.type == "," and not x.is_named for x in part):
                continue
            node = part[0] if len(part) == 1 else SpanNode(part)
            r = _bind(p, node, src, b)
            if r is None:
                continue
            r = _match_seq(ps, i + 1, ss, k, src, r)
            if r is not None:
                return r
        return None
    if p.mv is not None and p.optional:
        if j < len(ss):
            r = _match(p, ss[j], src, b)
            if r is not None:
                r = _match_seq(ps, i + 1, ss, j + 1, src, r)
                if r is not None:
                    return r
        r = _match_seq(ps, i + 1, ss, j, src, b)
        if r is not None:
            return r
        if i + 1 < len(ps) and ps[i + 1].type == "," and not ps[i + 1].named:
            return _match_seq(ps, i + 2, ss, j, src, b)
        return None
    if (p.type == "," and not p.named and p.mv is None and i + 1 < len(ps)
            and ps[i + 1].mv is not None and ps[i + 1].optional):
        r = _match_seq(ps, i + 2, ss, j, src, b)
        if r is not None:
            return r
    if j >= len(ss):
        return None
    r = _match(p, ss[j], src, b)
    if r is None:
        return None
    return _match_seq(ps, i + 1, ss, j + 1, src, r)


def find_matches(candidates, src):
    """Yield (start_byte, end_byte, bindings) for non-overlapping matches."""
    results = []
    stack = [src.tree.root_node]
    while stack:
        node = stack.pop()
        hit = None
        if node.is_named and not _is_extra(node):
            for cand in candidates:
                if len(cand) == 1:
                    r = _match(cand[0], node, src, {})
                    if r is not None:
                        hit = (node.start_byte, node.end_byte, r)
                        break
        if hit is not None:
            results.append(hit)
            continue
        kids = _children(node)
        # sequence candidates against runs of named children
        seq_cands = [c for c in candidates if len(c) > 1]
        named = [k for k in kids if k.is_named] if seq_cands else []
        consumed = set()
        if seq_cands:
            idx = 0
            while idx < len(named):
                found = None
                for cand in seq_cands:
                    if idx + len(cand) > len(named):
                        continue
                    r = _match_seq(cand, 0, named[idx:idx + len(cand)], 0, src, {})
                    if r is not None:
                        found = (len(cand), r)
                        break
                if found:
                    n, r = found
                    results.append((named[idx].start_byte, named[idx + n - 1].end_byte, r))
                    for k in named[idx:idx + n]:
                        consumed.add(id(k))
                    idx += n
                else:
                    idx += 1
        for k in reversed(kids):
            if id(k) not in consumed:
                stack.append(k)
    return results
