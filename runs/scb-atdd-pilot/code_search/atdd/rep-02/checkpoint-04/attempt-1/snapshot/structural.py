"""Structure-aware pattern matching (``kind: "pattern"``) built on tree-sitter.

A pattern is a snippet of code in the target language in which tokens of the
form ``$NAME`` are metavariables.  The pattern is parsed into a syntax tree
(metavariables are replaced by placeholder identifiers first) and that tree is
compared node-by-node against every subtree of the source file.  Comments and
whitespace are therefore insignificant, and text inside comments or strings is
never matched as code.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

from tree_sitter import Language, Node, Parser

import tree_sitter_cpp
import tree_sitter_javascript
import tree_sitter_python

_LANGUAGES = {
    "python": Language(tree_sitter_python.language()),
    "javascript": Language(tree_sitter_javascript.language()),
    "cpp": Language(tree_sitter_cpp.language()),
}

_PLACEHOLDER_PREFIX = "__csmv_"
_OPTIONAL_PREFIX = "__csmvopt_"
_PLACEHOLDER_RE = re.compile(r"^__csmv(opt)?_([A-Za-z0-9_]+?)__$")
_METAVAR_RE = re.compile(r"\$\$|\$([A-Z_][A-Z0-9_]*)(\?)?")

# Node types that wrap a single expression without adding meaning of their own.
_WRAPPER_TYPES = {"expression_statement"}


def _parser(language: str) -> Parser:
    return Parser(_LANGUAGES[language])


def _significant_children(node: Node) -> List[Node]:
    return [c for c in node.children if not c.is_extra and c.type != "comment"]


def substitute_metavariables(pattern: str) -> str:
    """Replace ``$NAME``/``$NAME?`` by placeholder identifiers and ``$$`` by ``$``."""

    def repl(mo: "re.Match") -> str:
        if mo.group(0) == "$$":
            return "$"
        prefix = _OPTIONAL_PREFIX if mo.group(2) else _PLACEHOLDER_PREFIX
        return f"{prefix}{mo.group(1)}__"

    return _METAVAR_RE.sub(repl, pattern)


def _candidate_sources(code: str, language: str) -> List[Tuple[str, bool]]:
    """Return (source, wrapped_in_function_body) candidates to try parsing."""
    candidates = [(code, False)]
    if language in ("javascript", "cpp") and not code.rstrip().endswith((";", "}")):
        candidates.append((code + ";", False))
    if language == "cpp":
        candidates.append(("void __csmv_fn__() {\n" + code + "\n}", True))
        candidates.append(("void __csmv_fn__() {\n" + code + ";\n}", True))
    return candidates


@dataclass
class CompiledPattern:
    language: str
    nodes: List[Node]           # pattern statements/expressions to match in sequence
    source: bytes               # bytes the pattern tree was parsed from


def compile_pattern(pattern: str, language: str) -> Optional[CompiledPattern]:
    """Parse a pattern for ``language``; return None if it is not valid code there."""
    code = substitute_metavariables(pattern)
    parser = _parser(language)
    for src, wrapped in _candidate_sources(code, language):
        data = src.encode("utf-8")
        tree = parser.parse(data)
        root = tree.root_node
        if root.has_error:
            continue
        top = _significant_children(root)
        if wrapped:
            if len(top) != 1 or top[0].type != "function_definition":
                continue
            body = top[0].child_by_field_name("body")
            if body is None:
                continue
            top = [c for c in _significant_children(body) if c.is_named]
        if not top:
            continue
        nodes = [_unwrap(n) for n in top] if len(top) == 1 else top
        return CompiledPattern(language, nodes, data)
    return None


def _unwrap(node: Node) -> Node:
    while node.type in _WRAPPER_TYPES:
        named = [c for c in _significant_children(node) if c.is_named]
        if len(named) != 1:
            break
        node = named[0]
    return node


# --------------------------------------------------------------------------
# Matching
# --------------------------------------------------------------------------

Binding = Tuple[str, List[Node]]          # (text, nodes)
Bindings = Dict[str, Binding]


def _placeholder(node: Node, src: bytes) -> Optional[Tuple[str, bool]]:
    if node.child_count:
        return None
    text = src[node.start_byte:node.end_byte].decode("utf-8")
    mo = _PLACEHOLDER_RE.match(text)
    if not mo:
        return None
    return "$" + mo.group(2), bool(mo.group(1))


@dataclass
class Matcher:
    pattern: CompiledPattern
    source: bytes
    _texts: Dict[Tuple[int, int], str] = field(default_factory=dict)

    def text(self, node: Node) -> str:
        key = (node.start_byte, node.end_byte)
        cached = self._texts.get(key)
        if cached is None:
            cached = self.source[node.start_byte:node.end_byte].decode("utf-8")
            self._texts[key] = cached
        return cached

    def pattern_text(self, node: Node) -> str:
        return self.pattern.source[node.start_byte:node.end_byte].decode("utf-8")

    def _bind(self, name: str, src: Node, b: Bindings) -> Optional[Bindings]:
        text = self.text(src)
        if name in b:
            if b[name][0] != text:
                return None
            nb = dict(b)
            nb[name] = (text, b[name][1] + [src])
            return nb
        nb = dict(b)
        nb[name] = (text, [src])
        return nb

    def match_node(self, pat: Node, src: Node, b: Bindings) -> Iterator[Bindings]:
        ph = _placeholder(pat, self.pattern.source)
        if ph is not None:
            if not src.is_named:
                return
            nb = self._bind(ph[0], src, b)
            if nb is not None:
                yield nb
            return
        if pat.type != src.type:
            return
        pat_children = _significant_children(pat)
        src_children = _significant_children(src)
        if not pat_children:
            if src_children or self.pattern_text(pat) != self.text(src):
                return
            yield b
            return
        yield from self.match_seq(pat_children, 0, src_children, 0, b)

    def match_seq(self, pats: Sequence[Node], i: int, srcs: Sequence[Node], j: int,
                  b: Bindings) -> Iterator[Bindings]:
        if i == len(pats):
            if j == len(srcs):
                yield b
            return
        pat = pats[i]
        # Optional metavariable may be absent, together with one separator
        # around it: "f($A?, $B)" -> "f($B)", "f($A, $B?)" -> "f($A)".
        if self._is_optional(pat):
            skip = i + 1
            if skip < len(pats) and pats[skip].type == ",":
                skip += 1
            yield from self.match_seq(pats, skip, srcs, j, b)
        elif (pat.type == "," and i + 1 < len(pats) and self._is_optional(pats[i + 1])
              and (i + 2 == len(pats) or pats[i + 2].type != ",")):
            yield from self.match_seq(pats, i + 2, srcs, j, b)
        if j >= len(srcs):
            return
        for nb in self.match_node(pat, srcs[j], b):
            yield from self.match_seq(pats, i + 1, srcs, j + 1, nb)

    def _is_optional(self, node: Node) -> bool:
        ph = _placeholder(node, self.pattern.source)
        return ph is not None and ph[1]

    def match_at(self, src_nodes: Sequence[Node]) -> Optional[Bindings]:
        for b in self.match_seq(self.pattern.nodes, 0, src_nodes, 0, {}):
            return b
        return None


def _walk(root: Node) -> Iterator[Node]:
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.children))


@dataclass
class StructuralMatch:
    start_byte: int
    end_byte: int
    captures: Dict[str, List[Tuple[int, int]]]  # name -> [(start_byte, end_byte)]
    texts: Dict[str, str]


def find_matches(pattern: CompiledPattern, tree_root: Node, source: bytes) -> List[StructuralMatch]:
    matcher = Matcher(pattern, source)
    first = pattern.nodes[0]
    first_ph = _placeholder(first, pattern.source)
    count = len(pattern.nodes)
    raw: List[StructuralMatch] = []
    for node in _walk(tree_root):
        if count == 1:
            if first_ph is None and node.type != first.type:
                continue
            if first_ph is not None and not node.is_named:
                continue
            candidates = [[node]]
        else:
            children = [c for c in _significant_children(node) if c.is_named]
            candidates = [children[k:k + count] for k in range(len(children) - count + 1)]
        for nodes in candidates:
            b = matcher.match_at(nodes)
            if b is None:
                continue
            raw.append(StructuralMatch(
                nodes[0].start_byte, nodes[-1].end_byte,
                {name: [(n.start_byte, n.end_byte) for n in ns] for name, (_, ns) in b.items()},
                {name: text for name, (text, _) in b.items()},
            ))
    return _outermost(raw)


def _outermost(matches: List[StructuralMatch]) -> List[StructuralMatch]:
    """Drop duplicate spans and matches nested inside another match."""
    matches.sort(key=lambda m: (m.start_byte, -m.end_byte))
    kept: List[StructuralMatch] = []
    max_end = -1
    for m in matches:
        if kept and m.end_byte <= max_end:
            continue
        kept.append(m)
        max_end = max(max_end, m.end_byte)
    return kept


class SourceTree:
    """Lazily parsed source file shared between pattern rules."""

    def __init__(self, text: str, language: str):
        self.text = text
        self.language = language
        self.data = text.encode("utf-8")
        self._root: Optional[Node] = None
        self._tree = None
        self._byte_to_char: Optional[List[int]] = None

    @property
    def root(self) -> Node:
        if self._root is None:
            self._tree = _parser(self.language).parse(self.data)
            self._root = self._tree.root_node
        return self._root

    def char_offset(self, byte_offset: int) -> int:
        if len(self.data) == len(self.text):
            return byte_offset
        if self._byte_to_char is None:
            mapping = [0] * (len(self.data) + 1)
            b = 0
            for ci, ch in enumerate(self.text):
                n = len(ch.encode("utf-8"))
                for k in range(n):
                    mapping[b + k] = ci
                b += n
            mapping[b] = len(self.text)
            self._byte_to_char = mapping
        return self._byte_to_char[byte_offset]
