"""Structure-aware pattern matching with metavariables, built on tree-sitter."""
import re

import tree_sitter
import tree_sitter_cpp
import tree_sitter_javascript
import tree_sitter_go
import tree_sitter_haskell
import tree_sitter_java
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
# Languages where a lone metavariable inside a delimited list (e.g. call
# arguments or a macro token tree) may capture the whole, multi-item content.
_MULTI_LANGS = {"rust", "java", "go", "haskell"}
_PARSERS = {}

# Wrappers used to turn a pattern into parseable code: (prefix, suffix, extractor)
_WRAPPERS = {
    "python": [("", "", "top")],
    "javascript": [("", "", "top"), ("function __cs_w__() {\n", "\n}", "body")],
    "cpp": [
        ("void __cs_w__() {\n", ";\n}", "body"),
        ("void __cs_w__() {\n", "\n}", "body"),
        ("", "", "top"),
        ("", ";", "top"),
    ],
    "rust": [
        ("fn __cs_w__() {\n", ";\n}", "span"),
        ("fn __cs_w__() {\n", "\n}", "span"),
        ("", "", "span"),
        ("impl __cs_W__ {\n", "\n}", "span"),
    ],
    "java": [
        ("class __cs_W__ { void __cs_w__() {\n", ";\n} }", "span"),
        ("class __cs_W__ { void __cs_w__() {\n", "\n} }", "span"),
        ("class __cs_W__ {\n", "\n}", "span"),
        ("", "", "span"),
    ],
    "go": [
        ("package main\nfunc __cs_w__() {\n", "\n}", "span"),
        ("package main\n", "", "span"),
        ("", "", "span"),
    ],
    "haskell": [
        ("__cs_w__ = ", "", "span"),
        ("__cs_w__ = do\n  ", "", "span"),
        ("", "", "span"),
    ],
}
_SPAN_UNWRAP = {"expression_statement", "top_splice", "exp", "declarations"}
_UNWRAP_TYPES = {"module", "program", "translation_unit", "expression_statement"}
_METAVAR_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)(\?)?")


def get_parser(lang):
    parser = _PARSERS.get(lang)
    if parser is None:
        language = tree_sitter.Language(_LANG_MODULES[lang].language())
        try:
            parser = tree_sitter.Parser(language)
        except TypeError:  # older API
            parser = tree_sitter.Parser()
            parser.set_language(language)
        _PARSERS[lang] = parser
    return parser


def parse(lang, data):
    return get_parser(lang).parse(data)


def _substitute(pattern, optional_enabled):
    """Replace metavariables by placeholder identifiers.

    Returns (code, placeholders) where placeholders maps placeholder text to
    (metavariable name, optional flag)."""
    placeholders = {}
    out = []
    last = 0
    for mo in _METAVAR_RE.finditer(pattern):
        out.append(pattern[last:mo.start()])
        last = mo.end()
        if mo.group(0) == "$$":
            out.append("$")
            continue
        name = mo.group(1)
        optional = bool(mo.group(2)) and optional_enabled
        if mo.group(2) and not optional_enabled:
            last -= 1  # keep the '?' in the code
        ph = "__cs_mv_%s%s__" % (name, "_opt" if optional else "")
        placeholders[ph] = ("$" + name, optional)
        out.append(ph)
    out.append(pattern[last:])
    return "".join(out), placeholders


def _count_errors(node):
    count = 0
    stack = [node]
    while stack:
        n = stack.pop()
        if n.type == "ERROR" or n.is_missing:
            count += 1
        if n.has_error:
            stack.extend(n.children)
    return count


def _significant_children(node):
    return [c for c in node.children if not c.is_extra]


def _extract_span(root, start, end):
    """Highest node covering exactly [start, end)."""
    node = root
    while not (node.start_byte == start and node.end_byte == end):
        nxt = None
        for c in node.children:
            if c.start_byte <= start and c.end_byte >= end and c.end_byte > c.start_byte:
                nxt = c
                break
        if nxt is None:
            return None
        node = nxt
    while node.type in _SPAN_UNWRAP or node.type in _UNWRAP_TYPES:
        named = [c for c in node.named_children if not c.is_extra]
        if len(named) != 1 or named[0].start_byte != start or named[0].end_byte != end:
            break
        node = named[0]
    if node.type in ("ERROR",):
        return None
    return node


def _extract(root, mode, span=None):
    if mode == "span":
        return _extract_span(root, *span)
    node = root
    if mode == "body":
        stack = [root]
        body = None
        while stack:
            n = stack.pop()
            if n.type in ("compound_statement", "statement_block"):
                body = n
                break
            stack.extend(reversed(n.children))
        if body is None:
            return None
        named = [c for c in body.named_children if not c.is_extra]
        if len(named) != 1:
            return None
        node = named[0]
    while node.type in _UNWRAP_TYPES:
        named = [c for c in node.named_children if not c.is_extra]
        if len(named) != 1:
            break
        node = named[0]
    return node


class CompiledPattern:
    def __init__(self, node, placeholders, data, lang=None):
        self.lang = lang
        self.node = node
        self.placeholders = placeholders
        self.data = data


def compile_pattern(pattern, lang):
    """Parse the pattern for a language; returns a CompiledPattern or None."""
    best = None
    for optional_enabled in (True, False):
        code, placeholders = _substitute(pattern, optional_enabled)
        for prefix, suffix, mode in _WRAPPERS[lang]:
            data = (prefix + code + suffix).encode("utf-8")
            tree = parse(lang, data)
            pre = len(prefix.encode("utf-8"))
            body = code.encode("utf-8")
            span = (pre + len(body) - len(body.lstrip()), pre + len(body.rstrip()))
            node = _extract(tree.root_node, mode, span)
            if node is None:
                continue
            errors = _count_errors(tree.root_node)
            if best is None or errors < best[0]:
                best = (errors, CompiledPattern(node, placeholders, data, lang), tree)
            if errors == 0:
                break
        if best is not None and best[0] == 0:
            break
    if best is None:
        return None
    best[1].tree = best[2]  # keep the tree alive
    return best[1]


class _Matcher:
    def __init__(self, cp, src):
        self.cp = cp
        self.src = src
        self.multi = cp.lang in _MULTI_LANGS

    def ptext(self, node):
        return self.cp.data[node.start_byte:node.end_byte]

    def stext(self, node):
        return self.src[node.start_byte:node.end_byte]

    def placeholder(self, pnode):
        if pnode.end_byte - pnode.start_byte > 200:
            return None
        return self.cp.placeholders.get(self.ptext(pnode).decode("utf-8", "replace"))

    def match(self, pnode, snode, binds):
        """Returns a new binds list (list of (name, text, start, end)) or None."""
        info = self.placeholder(pnode)
        if info is not None:
            name = info[0]
            text = self.stext(snode)
            for bname, btext, _, _ in binds:
                if bname == name and btext != text:
                    return None
            return binds + [(name, text, snode.start_byte, snode.end_byte)]
        if pnode.type != snode.type:
            return None
        pch = _significant_children(pnode)
        sch = _significant_children(snode)
        if not pch:
            if sch or self.ptext(pnode) != self.stext(snode):
                return None
            return binds
        if "string" in pnode.type and not self._has_placeholder(pnode):
            if self.ptext(pnode) != self.stext(snode):
                return None
            return binds
        return self.match_seq(pch, 0, sch, 0, binds)

    def _has_placeholder(self, node):
        text = self.ptext(node)
        return b"__cs_mv_" in text

    def match_seq(self, pch, i, sch, j, binds):
        if i == len(pch):
            return binds if j == len(sch) else None
        p = pch[i]
        info = self.placeholder(p)
        if info is not None and info[1]:
            # optional: try to match one element, else skip it (and an adjacent comma)
            if j < len(sch):
                r = self.match(p, sch[j], binds)
                if r is not None:
                    r2 = self.match_seq(pch, i + 1, sch, j + 1, r)
                    if r2 is not None:
                        return r2
            r = self.match_seq(pch, i + 1, sch, j, binds)
            if r is not None:
                return r
            if i + 1 < len(pch) and pch[i + 1].type == ",":
                r = self.match_seq(pch, i + 2, sch, j, binds)
                if r is not None:
                    return r
            return None
        if j < len(sch):
            r = self.match(p, sch[j], binds)
            if r is not None:
                r = self.match_seq(pch, i + 1, sch, j + 1, r)
                if r is not None:
                    return r
        if (self.multi and info is not None and i == 1 and j == 1 and len(pch) == 3
                and len(sch) > 3 and not pch[0].is_named and not pch[2].is_named):
            # lone metavariable spanning all items of a delimited list
            sb, eb = sch[1].start_byte, sch[-2].end_byte
            text = self.src[sb:eb]
            name = info[0]
            if all(bn != name or bt == text for bn, bt, _, _ in binds):
                r = self.match_seq(pch, 2, sch, len(sch) - 1, binds + [(name, text, sb, eb)])
                if r is not None:
                    return r
        if p.type == "," and i + 1 < len(pch):
            nxt = self.placeholder(pch[i + 1])
            if nxt is not None and nxt[1]:
                # ", $X?" may be omitted entirely
                return self.match_seq(pch, i + 2, sch, j, binds)
        return None


def find_matches(cp, src, root):
    """Yield (start_byte, end_byte, binds) for every outermost match."""
    matcher = _Matcher(cp, src)
    ptype = cp.node.type
    any_type = matcher.placeholder(cp.node) is not None
    found = []
    stack = [root]
    while stack:
        node = stack.pop()
        if (any_type or node.type == ptype) and not node.is_extra and node.end_byte > node.start_byte:
            binds = matcher.match(cp.node, node, [])
            if binds is not None:
                found.append((node.start_byte, node.end_byte, binds))
        stack.extend(reversed(node.children))
    found.sort(key=lambda m: (m[0], -m[1]))
    result = []
    cover_end = -1
    for m in found:
        if m[1] <= cover_end and result:
            continue  # nested inside a previous match of the same rule
        result.append(m)
        cover_end = max(cover_end, m[1])
    return result
