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
import tree_sitter_go
import tree_sitter_haskell
import tree_sitter_java
import tree_sitter_javascript
import tree_sitter_python
import tree_sitter_rust

_LANGUAGES = {
    "python": Language(tree_sitter_python.language()),
    "javascript": Language(tree_sitter_javascript.language()),
    "cpp": Language(tree_sitter_cpp.language()),
    "rust": Language(tree_sitter_rust.language()),
    "java": Language(tree_sitter_java.language()),
    "go": Language(tree_sitter_go.language()),
    "haskell": Language(tree_sitter_haskell.language()),
}

# Argument-list-like node types in which a metavariable that is the sole
# element captures the whole (non-empty) list of elements, e.g. Go
# ``log.Println($ARGS)`` matches ``log.Println("hi", 42)``.
_VARIADIC_LISTS = {
    "rust": {"token_tree", "arguments"},
    "go": {"argument_list"},
    "java": {"argument_list"},
}

_PLACEHOLDER_PREFIX = "__csmv_"
_OPTIONAL_PREFIX = "__csmvopt_"
_PLACEHOLDER_RE = re.compile(r"^__csmv(opt)?_([A-Za-z0-9_]+?)__$")
_METAVAR_RE = re.compile(r"\$\$|\$([A-Z_][A-Z0-9_]*)(\?)?")

# Node types that wrap a single expression without adding meaning of their own.
_WRAPPER_TYPES = {"expression_statement", "top_splice", "exp"}
_FN_NAME = "__csmv_fn__"


def _parser(language: str) -> Parser:
    return Parser(_LANGUAGES[language])


_COMMENT_TYPES = {"comment", "line_comment", "block_comment"}


def _significant_children(node: Node) -> List[Node]:
    return [c for c in node.children if not c.is_extra and c.type not in _COMMENT_TYPES]


def substitute_metavariables(pattern: str) -> str:
    """Replace ``$NAME``/``$NAME?`` by placeholder identifiers and ``$$`` by ``$``."""

    def repl(mo: "re.Match") -> str:
        if mo.group(0) == "$$":
            return "$"
        prefix = _OPTIONAL_PREFIX if mo.group(2) else _PLACEHOLDER_PREFIX
        return f"{prefix}{mo.group(1)}__"

    return _METAVAR_RE.sub(repl, pattern)


def _candidate_sources(code: str, language: str) -> List[Tuple[str, bool]]:
    """Return (source, wrapped_in_function_body) candidates to try parsing.

    Wrapped candidates place the pattern inside the body of a function named
    ``__csmv_fn__``; the pattern nodes are then that body's statements.
    """
    candidates = [(code, False)]
    terminated = code.rstrip().endswith((";", "}"))
    if language in ("javascript", "cpp") and not terminated:
        candidates.append((code + ";", False))
    if language == "cpp":
        candidates.append((f"void {_FN_NAME}() {{\n" + code + "\n}", True))
        candidates.append((f"void {_FN_NAME}() {{\n" + code + ";\n}", True))
    elif language == "rust":
        candidates.append((f"fn {_FN_NAME}() {{\n" + code + "\n}", True))
        candidates.append((f"fn {_FN_NAME}() {{\n" + code + ";\n}", True))
    elif language == "go":
        candidates.append((f"package {_FN_NAME}\nfunc {_FN_NAME}() {{\n" + code + "\n}", True))
    elif language == "java":
        head = f"class {_FN_NAME}C {{ void {_FN_NAME}() {{\n"
        candidates.append((head + code + "\n} }", True))
        if not terminated:
            candidates.append((head + code + ";\n} }", True))
    if language in ("rust", "go", "java"):
        # These grammars accept some statements at top level with odd
        # results; prefer the function-body reading, then top level.
        candidates = candidates[1:] + candidates[:1]
    return candidates


def _wrapped_body(root: Node, data: bytes) -> Optional[List[Node]]:
    """Statements of the ``__csmv_fn__`` wrapper function, or None."""
    for node in _walk(root):
        if node.type not in ("function_definition", "function_item", "function_declaration",
                             "method_declaration"):
            continue
        name = node.child_by_field_name("name")
        if name is None:
            decl = node.child_by_field_name("declarator")
            name = decl.child_by_field_name("declarator") if decl is not None else None
        if name is None or data[name.start_byte:name.end_byte] != _FN_NAME.encode():
            continue
        body = node.child_by_field_name("body")
        if body is None:
            return None
        return [c for c in _significant_children(body)
                if c.is_named and c.end_byte > c.start_byte]
    return None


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
        if wrapped:
            top = _wrapped_body(root, data)
        else:
            top = [c for c in _significant_children(root)
                   if c.is_named and c.end_byte > c.start_byte]
            if language == "haskell" and len(top) == 1 and top[0].type == "declarations":
                top = _significant_children(top[0])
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

Span = Tuple[int, int]
Binding = Tuple[str, List[Span]]          # (text, byte spans)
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

    def __post_init__(self) -> None:
        self._variadic = _VARIADIC_LISTS.get(self.pattern.language, set())

    def span_text(self, start: int, end: int) -> str:
        key = (start, end)
        cached = self._texts.get(key)
        if cached is None:
            cached = self.source[start:end].decode("utf-8")
            self._texts[key] = cached
        return cached

    def text(self, node: Node) -> str:
        return self.span_text(node.start_byte, node.end_byte)

    def pattern_text(self, node: Node) -> str:
        return self.pattern.source[node.start_byte:node.end_byte].decode("utf-8")

    def _bind(self, name: str, start: int, end: int, b: Bindings) -> Optional[Bindings]:
        text = self.span_text(start, end)
        nb = dict(b)
        if name in b:
            if b[name][0] != text:
                return None
            nb[name] = (text, b[name][1] + [(start, end)])
        else:
            nb[name] = (text, [(start, end)])
        return nb

    def _match_variadic(self, pat_children: List[Node], src_children: List[Node],
                        b: Bindings) -> Optional[Iterator[Bindings]]:
        """Sole metavariable in an argument list captures all of its elements."""
        if len(pat_children) != 3 or len(src_children) < 4:
            return None
        ph = _placeholder(pat_children[1], self.pattern.source)
        if ph is None or ph[1]:
            return None
        if (pat_children[0].type != src_children[0].type
                or pat_children[2].type != src_children[-1].type):
            return None
        inner = src_children[1:-1]
        nb = self._bind(ph[0], inner[0].start_byte, inner[-1].end_byte, b)
        return iter([nb] if nb is not None else [])

    def match_node(self, pat: Node, src: Node, b: Bindings) -> Iterator[Bindings]:
        ph = _placeholder(pat, self.pattern.source)
        if ph is not None:
            if not src.is_named:
                return
            nb = self._bind(ph[0], src.start_byte, src.end_byte, b)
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
        if pat.type in self._variadic:
            res = self._match_variadic(pat_children, src_children, b)
            if res is not None:
                yield from res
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
                {name: list(spans) for name, (_, spans) in b.items()},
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
