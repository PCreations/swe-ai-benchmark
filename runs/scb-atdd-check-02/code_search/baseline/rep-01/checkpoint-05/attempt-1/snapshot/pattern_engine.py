"""Structure-aware pattern matching with metavariables, based on tree-sitter."""
import re

_PARSERS = {}
_MV_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)(\??)")
_PH_RE = re.compile(r"^__MV(O?)_([A-Za-z0-9_]+?)_MV__$")
COMMENT_TYPES = {"comment", "line_comment", "block_comment", "haddock"}
CONTAINER_TYPES = {"module", "program", "translation_unit", "source_file", "haskell",
                   "declarations"}
MULTI_LANGS = {"rust", "java", "go", "haskell"}
_OPEN = {"(", "[", "{"}
_CLOSE = {")", "]", "}"}


class PatternError(Exception):
    pass


def get_parser(lang):
    if lang in _PARSERS:
        return _PARSERS[lang]
    from tree_sitter import Language, Parser
    if lang == "python":
        import tree_sitter_python as mod
    elif lang == "javascript":
        import tree_sitter_javascript as mod
    elif lang == "rust":
        import tree_sitter_rust as mod
    elif lang == "java":
        import tree_sitter_java as mod
    elif lang == "go":
        import tree_sitter_go as mod
    elif lang == "haskell":
        import tree_sitter_haskell as mod
    else:
        import tree_sitter_cpp as mod
    language = Language(mod.language())
    try:
        parser = Parser(language)
    except TypeError:
        parser = Parser()
        parser.set_language(language)
    _PARSERS[lang] = parser
    return parser


def transform_pattern(pattern):
    def repl(m):
        if m.group(0) == "$$":
            return "$"
        return "__MV%s_%s_MV__" % ("O" if m.group(2) else "", m.group(1))
    return _MV_RE.sub(repl, pattern)


def placeholder_info(node):
    """Return (name, optional) if node is a metavariable placeholder."""
    if node.end_byte - node.start_byte > 200:
        return None
    txt = node.text.decode("utf-8", "replace")
    m = _PH_RE.match(txt)
    if not m:
        return None
    return "$" + m.group(2), bool(m.group(1))


def sig_children(node):
    return [c for c in node.children if c.type not in COMMENT_TYPES]


def _wrappers(lang):
    if lang == "cpp":
        return [("void __mv_wrap__() {\n", "\n}"), ("void __mv_wrap__() {\n", ";\n}"),
                ("", ""), ("", ";")]
    if lang == "javascript":
        return [("", ""), ("", ";"), ("function __mv_wrap__() {\n", "\n}"),
                ("class __mv_wrap__ {\n", "\n}")]
    if lang == "rust":
        return [("", ""), ("fn __mv_wrap__() {\n", "\n}"), ("fn __mv_wrap__() {\n", ";\n}"),
                ("impl __mv_wrap__ {\n", "\n}"), ("", ";")]
    if lang == "java":
        return [("class __mv_wrap__ {\nvoid __mv_wrap__() {\n", "\n}\n}"),
                ("class __mv_wrap__ {\nvoid __mv_wrap__() {\n", ";\n}\n}"),
                ("class __mv_wrap__ {\n", "\n}"), ("", ""),
                ("class __mv_wrap__ {\nObject __mv_wrap__ = ", ";\n}")]
    if lang == "go":
        return [("package __mv_wrap__\nfunc __mv_wrap__() {\n", "\n}"),
                ("package __mv_wrap__\n", ""), ("", ""),
                ("package __mv_wrap__\nvar __mv_wrap__ = ", "\n")]
    if lang == "haskell":
        return [("", ""), ("__mv_wrap__ = ", ""), ("__mv_wrap__ = do\n  ", "")]
    return [("", ""), ("def __mv_wrap__():\n    ", ""), ("class __mv_wrap__:\n    ", "")]


class CompiledPattern:
    def __init__(self, nodes, single):
        self.nodes = nodes      # list of pattern nodes
        self.single = single    # True if a single node pattern
        self.multi = False      # allow a lone bracketed metavariable to span siblings


class Span:
    """Pseudo-node covering a run of sibling nodes."""
    type = "__span__"
    is_named = True

    def __init__(self, nodes):
        self.start_byte = nodes[0].start_byte
        self.end_byte = nodes[-1].end_byte


def compile_pattern(pattern, lang):
    parser = get_parser(lang)
    body = transform_pattern(pattern).strip()
    if not body:
        raise PatternError("empty pattern")
    fallback = None
    for prefix, suffix in _wrappers(lang):
        if "\n" in body and prefix.startswith(("def", "class")):
            continue
        src = (prefix + body + suffix).encode("utf-8")
        tree = parser.parse(src)
        start = len(prefix.encode("utf-8"))
        end = start + len(body.encode("utf-8"))
        res = _extract(tree.root_node, start, end)
        if res is None:
            continue
        res.multi = lang in MULTI_LANGS
        if not tree.root_node.has_error:
            return res
        if fallback is None:
            fallback = res
    if fallback is not None:
        return fallback
    raise PatternError("cannot parse pattern")


def _extract(root, start, end):
    # Deepest node with exact span
    best = None
    node = root
    while True:
        if node.start_byte == start and node.end_byte == end:
            best = node
        nxt = None
        for c in node.children:
            if c.start_byte <= start and c.end_byte >= end and (c.end_byte > c.start_byte):
                nxt = c
                break
        if nxt is None:
            break
        node = nxt
    if best is not None:
        if best.has_error or best.type == "ERROR":
            return None
        if best.type in CONTAINER_TYPES:
            items = sig_children(best)
            if len(items) == 1:
                return CompiledPattern(items, True)
            return CompiledPattern(items, False)
        return CompiledPattern([best], True)
    # node: smallest covering node; collect children within span
    items = [c for c in sig_children(node)
             if c.start_byte >= start and c.end_byte <= end]
    if not items or items[0].start_byte != start or items[-1].end_byte != end:
        return None
    if any(c.type == "ERROR" or c.has_error for c in items):
        return None
    return CompiledPattern(items, False)


class Matcher:
    def __init__(self, src_bytes, multi=False):
        self.src = src_bytes
        self.multi = multi

    def text(self, node):
        return self.src[node.start_byte:node.end_byte]

    def match_node(self, p, s, binds):
        """Generator of binding dicts."""
        info = placeholder_info(p)
        if info is not None:
            name, _opt = info
            if s.type in COMMENT_TYPES:
                return
            t = self.text(s)
            if name in binds:
                if self.text(binds[name][0]) == t:
                    nb = dict(binds)
                    nb[name] = binds[name] + [s]
                    yield nb
                return
            nb = dict(binds)
            nb[name] = [s]
            yield nb
            return
        if p.type != s.type:
            return
        pc = sig_children(p)
        sc = sig_children(s)
        if not pc:
            if sc or p.text != self.text(s):
                return
            yield binds
            return
        yield from self.match_seq(pc, 0, sc, 0, binds)

    def match_seq(self, pc, i, sc, j, binds):
        if i == len(pc):
            if j == len(sc):
                yield binds
            return
        p = pc[i]
        info = placeholder_info(p)
        if info is not None and info[1]:
            # optional metavariable
            if j < len(sc):
                for b in self.match_node(p, sc[j], binds):
                    yield from self.match_seq(pc, i + 1, sc, j + 1, b)
            yield from self.match_seq(pc, i + 1, sc, j, binds)
            if i + 1 < len(pc) and pc[i + 1].type == ",":
                yield from self.match_seq(pc, i + 2, sc, j, binds)
            return
        if (p.type == "," and i + 1 < len(pc)
                and (lambda inf: inf is not None and inf[1])(placeholder_info(pc[i + 1]))):
            # comma followed by optional metavariable: both may be absent
            if j < len(sc) and sc[j].type == ",":
                yield from self.match_seq(pc, i + 1, sc, j + 1, binds)
            yield from self.match_seq(pc, i + 2, sc, j, binds)
            return
        if j >= len(sc):
            return
        if (self.multi and info is not None and 0 < i < len(pc) - 1
                and pc[i - 1].type in _OPEN and pc[i + 1].type in _CLOSE):
            # lone metavariable inside brackets: may span several siblings
            for k in range(len(sc) - 1, j + 1, -1):
                run = sc[j:k]
                if any(n.type in _CLOSE or n.type in COMMENT_TYPES for n in (run[0], run[-1])):
                    continue
                for b in self.match_node(p, Span(run), binds):
                    yield from self.match_seq(pc, i + 1, sc, k, b)
        for b in self.match_node(p, sc[j], binds):
            yield from self.match_seq(pc, i + 1, sc, j + 1, b)


def find_pattern_matches(compiled, src_bytes, tree):
    """Yield (start_byte, end_byte, binds) where binds: name -> list of nodes."""
    m = Matcher(src_bytes, compiled.multi)
    seen = set()
    stack = [tree.root_node]
    first_type = compiled.nodes[0].type
    first_ph = placeholder_info(compiled.nodes[0]) is not None
    while stack:
        node = stack.pop()
        children = node.children
        if compiled.single:
            if (first_ph or node.type == first_type) and node.type not in COMMENT_TYPES \
                    and node.end_byte > node.start_byte:
                if first_ph and not node.is_named:
                    pass
                else:
                    for b in m.match_node(compiled.nodes[0], node, {}):
                        key = (node.start_byte, node.end_byte)
                        if key not in seen:
                            seen.add(key)
                            yield node.start_byte, node.end_byte, b
                        break
        else:
            sc = sig_children(node)
            n = len(compiled.nodes)
            for k in range(0, len(sc) - n + 1):
                for b in m.match_seq(compiled.nodes, 0, sc[k:k + n], 0, {}):
                    key = (sc[k].start_byte, sc[k + n - 1].end_byte)
                    if key not in seen:
                        seen.add(key)
                        yield key[0], key[1], b
                    break
        stack.extend(reversed(children))
