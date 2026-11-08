"""Structure-aware pattern matching with metavariables, built on tree-sitter.

A pattern such as ``print($X)`` is parsed with the target language's grammar
(metavariables are replaced by placeholder identifiers first) and the resulting
syntax tree is matched structurally against every node of a source file's tree.
"""

import re

import tree_sitter
import tree_sitter_cpp
import tree_sitter_go
import tree_sitter_haskell
import tree_sitter_java
import tree_sitter_javascript
import tree_sitter_python
import tree_sitter_rust

_LANGUAGE_MODULES = {
    "python": tree_sitter_python,
    "javascript": tree_sitter_javascript,
    "cpp": tree_sitter_cpp,
    "rust": tree_sitter_rust,
    "java": tree_sitter_java,
    "go": tree_sitter_go,
    "haskell": tree_sitter_haskell,
}
_PARSERS = {}

# `$$` (literal dollar) or `$NAME` with an optional trailing `?`.
_METAVAR_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)(\?)?")
_PLACEHOLDER_PREFIX = "zzmv"
_COMMENT_TYPES = {"comment", "line_comment", "block_comment", "haddock"}
# Nodes that merely wrap the real pattern root and are stripped from the pattern.
_WRAPPER_TYPES = {"module", "program", "translation_unit", "expression_statement",
                  "source_file", "statement_list", "haskell", "declarations", "top_splice"}

# Extra (prefix, suffix) contexts tried, in order, when a pattern does not parse
# cleanly on its own; the candidate with the fewest syntax errors wins.
_CONTEXTS = {
    "cpp": [("void zzmv_fn() {\n", ";\n}"), ("void zzmv_fn() {\n", "\n}")],
    "rust": [("fn zzmv_fn() {\n", ";\n}"), ("fn zzmv_fn() {\n", "\n}")],
    "java": [
        ("class Zzmv { void zzmv_fn() {\n", ";\n} }"),
        ("class Zzmv { void zzmv_fn() {\n", "\n} }"),
        ("class Zzmv { Object zzmv_fn() { return ", ";\n} }"),
        ("class Zzmv {\n", "\n}"),
    ],
    "go": [
        ("package zzmv\nfunc zzmv_fn() {\n", "\n}\n"),
        ("package zzmv\n", "\n"),
    ],
    "haskell": [("zzmv_v = ", "\n"), ("zzmv_v = do\n  ", "\n")],
}


def get_parser(lang):
    parser = _PARSERS.get(lang)
    if parser is None:
        language = tree_sitter.Language(_LANGUAGE_MODULES[lang].language())
        parser = tree_sitter.Parser(language)
        _PARSERS[lang] = parser
    return parser


def _is_comment(node):
    return node.type in _COMMENT_TYPES


class _VNode:
    """Synthetic node presenting an equivalent shape for an ambiguous parse."""

    __slots__ = ("type", "children", "start_byte", "end_byte", "text", "is_named")

    def __init__(self, type_, children, start_byte, end_byte, text, is_named=True):
        self.type = type_
        self.children = children
        self.start_byte = start_byte
        self.end_byte = end_byte
        self.text = text
        self.is_named = is_named

    @property
    def child_count(self):
        return len(self.children)


def _leaf(type_, node):
    return _VNode(type_, [], node.start_byte, node.end_byte, node.text)


def _norm(node):
    """Normalize grammar ambiguities so equivalent code has an identical shape.

    Go parses `pkg.F(x)` / `F(x)` as a type conversion when the argument is a
    plain identifier; it is presented here as the equivalent call expression.
    """
    if node.type != "type_conversion_expression":
        return node
    kids = list(node.children)
    try:
        lp = next(i for i, c in enumerate(kids) if c.type == "(")
    except StopIteration:
        return node
    if lp != 1:
        return node
    fn = kids[0]
    if fn.type == "qualified_type" and fn.child_count == 3:
        pkg, dot, name = fn.children
        fn = _VNode("selector_expression",
                    [_leaf("identifier", pkg), dot, _leaf("field_identifier", name)],
                    fn.start_byte, fn.end_byte, fn.text)
    elif fn.type == "type_identifier":
        fn = _leaf("identifier", fn)
    args = kids[1:]
    arglist = _VNode("argument_list", args, args[0].start_byte, args[-1].end_byte, None)
    return _VNode("call_expression", [fn, arglist], node.start_byte, node.end_byte, node.text)


def _children(node):
    """Children relevant for structural comparison.

    Comments and statement-terminating semicolons are ignored, so that e.g.
    `const $N = require($P)` matches `const fs = require("fs");`.
    """
    return [
        c for c in node.children
        if not _is_comment(c) and not (c.type == ";" and c.child_count == 0)
    ]


def _tokens(node):
    """Leaf texts of a subtree (comments excluded): whitespace-insensitive identity."""
    out = []
    stack = [node]
    while stack:
        n = stack.pop()
        if _is_comment(n):
            continue
        if n.child_count == 0:
            out.append(n.text)
        else:
            stack.extend(reversed(n.children))
    return tuple(out)


def _count_errors(node):
    count = 0
    stack = [node]
    while stack:
        n = stack.pop()
        if n.type == "ERROR" or n.is_missing:
            count += 1
        stack.extend(n.children)
    return count


class PatternNode:
    """Language-independent, pre-processed copy of a pattern syntax tree."""

    __slots__ = ("type", "text", "children", "metavar", "optional")

    def __init__(self, type_, text, children, metavar=None, optional=False):
        self.type = type_
        self.text = text
        self.children = children
        self.metavar = metavar
        self.optional = optional


class CompiledPattern:
    def __init__(self, root):
        self.root = root


def _preprocess(pattern):
    """Replace metavariables by placeholder identifiers."""
    placeholders = {}

    def repl(mo):
        if mo.group(0) == "$$":
            return "$"
        name = mo.group(1)
        optional = bool(mo.group(2))
        ph = f"{_PLACEHOLDER_PREFIX}{'o' if optional else 'r'}_{name}"
        placeholders[ph.encode("utf-8")] = ("$" + name, optional)
        return ph

    return _METAVAR_RE.sub(repl, pattern), placeholders


def _convert(node, placeholders):
    text = node.text
    if text in placeholders:
        name, optional = placeholders[text]
        return PatternNode(node.type, text, [], name, optional)
    node = _norm(node)
    kids = [_convert(c, placeholders) for c in _children(node)]
    return PatternNode(node.type, text if not kids else None, kids)


def _find_span_node(root, start, end):
    """Outermost node whose byte range is exactly [start, end)."""
    stack = [root]
    while stack:
        n = stack.pop()
        if n.start_byte == start and n.end_byte == end:
            return n
        for c in reversed(n.children):
            if c.start_byte <= start and c.end_byte >= end:
                stack.append(c)
    return None


def compile_pattern(pattern, lang):
    code, placeholders = _preprocess(pattern.strip())
    candidates = [("", "")]
    if lang in ("javascript", "cpp") and not code.rstrip().endswith((";", "}")):
        candidates.append(("", ";"))
    candidates.extend(_CONTEXTS.get(lang, ()))
    best = None
    parser = get_parser(lang)
    for prefix, suffix in candidates:
        full = (prefix + code + suffix).encode("utf-8")
        tree = parser.parse(full)
        errors = _count_errors(tree.root_node)
        if best is None or errors < best[0]:
            start = len(prefix.encode("utf-8"))
            best = (errors, tree, start, start + len(code.encode("utf-8")))
        if errors == 0:
            break
    _, tree, start, end = best
    node = _find_span_node(tree.root_node, start, end) or tree.root_node
    while node.type in _WRAPPER_TYPES:
        kids = [c for c in node.named_children if not _is_comment(c)]
        if len(kids) != 1:
            break
        node = kids[0]
    return CompiledPattern(_convert(node, placeholders))


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

def _bind(pnode, snode, bindings):
    name = pnode.metavar
    toks = _tokens(snode)
    existing = bindings.get(name)
    if existing is not None:
        if existing[0] != toks:
            return None
        new = dict(bindings)
        new[name] = (toks, existing[1] + ((snode.start_byte, snode.end_byte),))
        return new
    new = dict(bindings)
    new[name] = (toks, ((snode.start_byte, snode.end_byte),))
    return new


def _match(p, s, bindings):
    """Yield every bindings dict under which pattern node p matches source node s."""
    if p.metavar is not None:
        if _is_comment(s):
            return
        b = _bind(p, s, bindings)
        if b is not None:
            yield b
        return
    s = _norm(s)
    if p.type != s.type:
        return
    if not p.children:
        if s.child_count == 0 or not _children(s):
            if p.text == s.text:
                yield bindings
        return
    yield from _match_seq(p.children, 0, _children(s), 0, bindings)


def _match_seq(ps, i, ss, j, bindings):
    if i == len(ps):
        if j == len(ss):
            yield bindings
        return
    p = ps[i]
    # An optional metavariable may be absent, together with an adjacent separator.
    if p.metavar is not None and p.optional:
        if j < len(ss):
            for b in _match(p, ss[j], bindings):
                yield from _match_seq(ps, i + 1, ss, j + 1, b)
        yield from _match_seq(ps, i + 1, ss, j, bindings)
        if i + 1 < len(ps) and ps[i + 1].type == "," and not ps[i + 1].children:
            yield from _match_seq(ps, i + 2, ss, j, bindings)
        return
    if j < len(ss):
        for b in _match(p, ss[j], bindings):
            yield from _match_seq(ps, i + 1, ss, j + 1, b)
    if (
        p.type == ","
        and not p.children
        and i + 1 < len(ps)
        and ps[i + 1].metavar is not None
        and ps[i + 1].optional
    ):
        yield from _match_seq(ps, i + 2, ss, j, bindings)


def find_matches(compiled, tree):
    """Yield (start_byte, end_byte, captures) for each matching source node.

    captures maps metavariable name -> list of (start_byte, end_byte) ranges.
    """
    root_p = compiled.root
    seen = set()
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if _is_comment(node):
            continue
        if node.is_named and (root_p.metavar is not None or _norm(node).type == root_p.type):
            key = (node.start_byte, node.end_byte)
            if key not in seen and node.end_byte > node.start_byte:
                for b in _match(root_p, node, {}):
                    seen.add(key)
                    yield (
                        node.start_byte,
                        node.end_byte,
                        {name: list(v[1]) for name, v in b.items()},
                    )
                    break
        stack.extend(reversed(node.children))
