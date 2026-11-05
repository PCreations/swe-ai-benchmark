"""Structure-aware pattern matching with metavariables, built on tree-sitter.

A pattern is code in the target language in which ``$NAME`` tokens are
metavariables (``$NAME?`` is optional) and ``$$`` stands for a literal ``$``.
Metavariables are replaced by placeholder identifiers, the pattern is parsed
with the language grammar, and the resulting syntax tree is compared node by
node against the syntax tree of each source file (comments are ignored, and
whitespace never matters because only tokens are compared).
"""
from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import tree_sitter
import tree_sitter_cpp
import tree_sitter_go
import tree_sitter_haskell
import tree_sitter_java
import tree_sitter_javascript
import tree_sitter_python
import tree_sitter_rust

_LANGUAGE_FACTORIES = {
    "python": tree_sitter_python.language,
    "javascript": tree_sitter_javascript.language,
    "cpp": tree_sitter_cpp.language,
    "rust": tree_sitter_rust.language,
    "java": tree_sitter_java.language,
    "go": tree_sitter_go.language,
    "haskell": tree_sitter_haskell.language,
}
_ROOT_TYPES = {"module", "program", "translation_unit", "source_file", "haskell"}
# Wrapper nodes that never belong to a pattern when they hold a single child
# spanning the whole pattern (a bare expression parsed as a statement, ...).
_TRANSPARENT_TYPES = {"expression_statement", "statement_list", "declarations",
                      "top_splice"}
# Per language: delimited list node types in which a lone metavariable
# captures the whole (possibly multi-element) content, e.g. ``f($ARGS)``.
_SEQUENCE_TYPES = {
    "go": {"argument_list"},
    "rust": {"arguments", "token_tree"},
    "java": {"argument_list"},
}
_METAVAR_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)(\?)?")
_PLACEHOLDER_FMT = "__csmv_{}__"

_parsers: Dict[str, tree_sitter.Parser] = {}


class PatternError(ValueError):
    """Raised when a pattern cannot be compiled for a language."""


def get_parser(lang: str) -> tree_sitter.Parser:
    parser = _parsers.get(lang)
    if parser is None:
        parser = tree_sitter.Parser(tree_sitter.Language(_LANGUAGE_FACTORIES[lang]()))
        _parsers[lang] = parser
    return parser


# --------------------------------------------------------------------------
# Pattern compilation
# --------------------------------------------------------------------------

def _expand_optionals(pattern: str) -> List[str]:
    """Return pattern variants: every combination of optional metavariables
    kept (as ``$NAME``) or removed (together with an adjacent comma)."""
    optional_spans = [
        mo.span() for mo in _METAVAR_RE.finditer(pattern) if mo.group(2)
    ]
    variants = []
    for keep in itertools.product((True, False), repeat=len(optional_spans)):
        out, pos = [], 0
        for (s, e), k in zip(optional_spans, keep):
            out.append(pattern[pos:s])
            if k:
                out.append(pattern[s:e - 1])  # drop the '?'
            else:
                prefix = "".join(out)
                stripped = prefix.rstrip()
                if stripped.endswith(","):
                    out = [stripped[:-1]]
                else:
                    m = re.match(r"\s*,\s*", pattern[e:])
                    if m and stripped.endswith(("(", "[", "{")):
                        e += m.end()
            pos = e
        out.append(pattern[pos:])
        variants.append("".join(out))
    return variants


def _substitute(pattern: str) -> Tuple[str, Dict[str, str]]:
    """Replace metavariables with placeholder identifiers."""
    placeholders: Dict[str, str] = {}

    def repl(mo):
        if mo.group(0) == "$$":
            return "$"
        name = "$" + mo.group(1)
        ph = _PLACEHOLDER_FMT.format(mo.group(1))
        placeholders[ph] = name
        return ph

    return _METAVAR_RE.sub(repl, pattern), placeholders


def _significant_children(node) -> list:
    return [c for c in node.children if not c.is_extra]


def _extract(root, start: int, end: int):
    """Find the outermost non-root node spanning exactly [start, end)."""
    node = root.descendant_for_byte_range(start, end)
    if node is None:
        return None
    # descendant_for_byte_range returns the smallest node; climb to the
    # outermost one with the same span.
    while (
        node.parent is not None
        and node.parent.type not in _ROOT_TYPES
        and node.parent.start_byte == start
        and node.parent.end_byte == end
    ):
        node = node.parent
    if node.start_byte != start or node.end_byte != end or node.type in _ROOT_TYPES:
        return None
    # A bare expression parsed as a statement: match the expression itself.
    while node.type in _TRANSPARENT_TYPES:
        kids = _significant_children(node)
        if len(kids) == 1 and kids[0].is_named and kids[0].start_byte == start \
                and kids[0].end_byte == end:
            node = kids[0]
        else:
            break
    return node


_WRAPPERS = {
    "python": [("", ""), ("def __csf__():\n    ", "\n")],
    "javascript": [("", ""), ("function __csf__() {\n", "\n}"), ("(", ")")],
    "cpp": [
        ("", ""),
        ("", ";"),
        ("void __csf__() {\n", "\n}"),
        ("void __csf__() {\n", ";\n}"),
        ("auto __csv__ = ", ";"),
    ],
    "rust": [
        ("", ""),
        ("fn __csf__() {\n", "\n}"),
        ("fn __csf__() {\n", ";\n}"),
    ],
    "java": [
        ("", ""),
        ("class __Csc__ {\n", "\n}"),
        ("class __Csc__ { void __csf__() {\n", ";\n} }"),
        ("class __Csc__ { void __csf__() {\n", "\n} }"),
        ("class __Csc__ { Object __csv__ = ", "; }"),
    ],
    "go": [
        ("package __csp__\n", ""),
        ("package __csp__\nfunc __csf__() {\n", "\n}"),
        ("package __csp__\nvar __csv__ = ", "\n"),
    ],
    "haskell": [
        ("", ""),
        ("__csv__ = ", "\n"),
        ("__csv__ = do\n  ", "\n"),
    ],
}


@dataclass
class CompiledVariant:
    node: object  # tree_sitter.Node of the pattern
    source: bytes  # pattern source bytes (kept alive for node.text)
    placeholders: Dict[str, str]
    tree: object = field(default=None, repr=False)
    sequence_types: frozenset = frozenset()


class Span:
    """A run of sibling nodes, captured as a whole by a metavariable."""

    def __init__(self, nodes, source_text: bytes):
        first, last = nodes[0], nodes[-1]
        self.start_byte, self.end_byte = first.start_byte, last.end_byte
        self.start_point, self.end_point = first.start_point, last.end_point
        self.text = source_text


def compile_pattern(pattern: str, lang: str) -> List[CompiledVariant]:
    parser = get_parser(lang)
    variants = []
    for text in _expand_optionals(pattern):
        code, placeholders = _substitute(text)
        code = code.strip()
        if not code:
            continue
        for prefix, suffix in _WRAPPERS[lang]:
            src = (prefix + code + suffix).encode("utf-8")
            tree = parser.parse(src)
            if tree.root_node.has_error:
                continue
            start = len(prefix.encode("utf-8"))
            node = _extract(tree.root_node, start, start + len(code.encode("utf-8")))
            if node is None:
                continue
            variants.append(CompiledVariant(
                node, src, placeholders, tree,
                frozenset(_SEQUENCE_TYPES.get(lang, ()))))
            break
    if not variants:
        raise PatternError(f"pattern is not valid {lang} code")
    return variants


# --------------------------------------------------------------------------
# Matching
# --------------------------------------------------------------------------

def _match(pnode, snode, placeholders, bindings, seq=frozenset(), sdata=b"") -> bool:
    if pnode.is_named:
        name = placeholders.get(pnode.text.decode("utf-8"))
        if name is not None:
            if not snode.is_named or snode.is_extra:
                return False
            bindings.setdefault(name, []).append(snode)
            return True
    if pnode.type != snode.type or pnode.is_named != snode.is_named:
        return False
    pkids = _significant_children(pnode)
    skids = _significant_children(snode)
    if not pkids or not skids:
        return not pkids and not skids and pnode.text == snode.text
    if pnode.type in seq and len(pkids) == 3 and len(skids) > 3 \
            and pkids[1].is_named and pkids[1].text.decode("utf-8") in placeholders \
            and _match(pkids[0], skids[0], placeholders, bindings, seq, sdata) \
            and _match(pkids[2], skids[-1], placeholders, bindings, seq, sdata):
        inner = skids[1:-1]
        span = Span(inner, sdata[inner[0].start_byte:inner[-1].end_byte])
        bindings.setdefault(placeholders[pkids[1].text.decode("utf-8")], []).append(span)
        return True
    if len(pkids) != len(skids):
        return False
    return all(_match(p, s, placeholders, bindings, seq, sdata)
               for p, s in zip(pkids, skids))


def _try_variant(variant: CompiledVariant, snode, sdata: bytes = b""
                 ) -> Optional[Dict[str, list]]:
    bindings: Dict[str, list] = {}
    if not _match(variant.node, snode, variant.placeholders, bindings,
                  variant.sequence_types, sdata):
        return None
    for nodes in bindings.values():
        first = nodes[0].text
        if any(n.text != first for n in nodes[1:]):
            return None
    return bindings


def find_matches(variants: List[CompiledVariant], tree, nested: bool = False) -> List[tuple]:
    """Return (node, bindings) for matches in the tree.

    By default only outermost matches are reported; with ``nested`` matches
    inside other matches are reported too."""
    results = []
    # Source bytes, padded so that byte offsets index it directly.
    sdata = b" " * tree.root_node.start_byte + (tree.root_node.text or b"")
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.is_extra:
            continue
        matched = None
        for v in variants:
            matched = _try_variant(v, node, sdata)
            if matched is not None:
                break
        if matched is not None and node.end_byte > node.start_byte:
            results.append((node, matched))
            if not nested:
                continue
        stack.extend(reversed(node.children))
    return results
