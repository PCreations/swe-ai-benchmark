"""Structure-aware pattern matching with metavariables, built on tree-sitter."""
import re

import tree_sitter
import tree_sitter_cpp
import tree_sitter_javascript
import tree_sitter_python

_LANG_MODULES = {
    "python": tree_sitter_python,
    "javascript": tree_sitter_javascript,
    "cpp": tree_sitter_cpp,
}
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
}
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


def _extract(root, mode):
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
    def __init__(self, node, placeholders, data):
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
            node = _extract(tree.root_node, mode)
            if node is None:
                continue
            errors = _count_errors(tree.root_node)
            if best is None or errors < best[0]:
                best = (errors, CompiledPattern(node, placeholders, data), tree)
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
