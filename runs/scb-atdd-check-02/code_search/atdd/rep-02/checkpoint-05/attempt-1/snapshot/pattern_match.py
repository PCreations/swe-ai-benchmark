"""Structure-aware pattern matching with metavariables, built on tree-sitter."""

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
# Languages where a lone metavariable between delimiters (e.g. `f($ARGS)`) may capture
# the whole delimited sequence (several arguments / tokens) as one span.
_SEQUENCE_CAPTURE_LANGS = {"rust", "java", "go", "haskell"}
_OPENERS = {"(", "[", "{"}
_CLOSERS = {")", "]", "}"}
_WRAPPER_NAME = b"__mv_wrapper__"
_PARSERS = {}

# `$$` (literal dollar) or `$NAME` / `$NAME?` (metavariable, optional when suffixed with `?`).
_METAVAR_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)(\?)?")

# Nodes that merely wrap the meaningful part of a parsed pattern.
_WRAPPERS = {"module", "program", "translation_unit", "source_file", "haskell",
             "declarations", "top_splice"}
_BLOCKS = {"compound_statement", "statement_block", "block", "statement_list"}


class PatternError(Exception):
    pass


def get_parser(lang):
    parser = _PARSERS.get(lang)
    if parser is None:
        parser = tree_sitter.Parser(tree_sitter.Language(_LANGUAGE_MODULES[lang].language()))
        _PARSERS[lang] = parser
    return parser


def parse_source(lang, text):
    return get_parser(lang).parse(text.encode("utf-8"))


def deliterate(text):
    """Turn literate Haskell into plain Haskell of identical length (offsets preserved).

    Supports both bird-track (`> code`) and LaTeX (`\\begin{code}`...`\\end{code}`) styles;
    prose lines are blanked out with spaces.
    """
    lines = text.split("\n")
    latex = any(line.strip() == "\\begin{code}" for line in lines)
    out = []
    in_code = False
    for line in lines:
        if latex:
            stripped = line.strip()
            if stripped == "\\begin{code}":
                in_code = True
                out.append(" " * len(line))
            elif stripped == "\\end{code}":
                in_code = False
                out.append(" " * len(line))
            else:
                out.append(line if in_code else _blank(line))
        elif line.startswith(">"):
            out.append(" " + line[1:])
        else:
            out.append(_blank(line))
    return "\n".join(out)


def _blank(line):
    # Keep the UTF-8 byte length identical so tree-sitter offsets map onto the original text.
    return "".join(ch if ch in "\r\t" else " " * len(ch.encode("utf-8")) for ch in line)


def _is_extra(node):
    return "comment" in node.type


def _children(node):
    return [ch for ch in node.children if not _is_extra(ch)]


def _named_children(node):
    return [ch for ch in node.named_children if not _is_extra(ch)]


class CompiledPattern:
    """A pattern compiled for one language: a tree-sitter node plus metavariable table."""

    def __init__(self, root, metavars, lang):
        self.root = root
        # JavaScript has automatic semicolon insertion: treat `;` as optional.
        self.ignore_semicolons = lang == "javascript"
        self.sequence_capture = lang in _SEQUENCE_CAPTURE_LANGS
        self.metavars = metavars  # placeholder text -> (name, optional)

    def metavar(self, node):
        if node.child_count == 0:
            return self.metavars.get(node.text.decode("utf-8"))
        return None


def _substitute(pattern):
    metavars = {}

    def repl(mo):
        if mo.group(0) == "$$":
            return "$"
        name = "$" + mo.group(1)
        optional = mo.group(2) == "?"
        placeholder = ("__MVO_" if optional else "__MV_") + mo.group(1) + "__"
        metavars[placeholder] = (name, optional)
        return placeholder

    return _METAVAR_RE.sub(repl, pattern), metavars


def _unwrap(node, strip_statement):
    while True:
        kids = _named_children(node)
        if len(kids) != 1:
            return node
        if node.type in _WRAPPERS or node.type in _BLOCKS:
            node = kids[0]
        elif node.type == "expression_statement" and strip_statement:
            node = kids[0]
        else:
            return node


def _find_wrapper_body(root):
    """Return the body of our synthetic `__mv_wrapper__` function/binding, if present."""
    stack = [root]
    while stack:
        node = stack.pop()
        name = node.child_by_field_name("declarator") or node.child_by_field_name("name")
        if name is not None and _WRAPPER_NAME in name.text:
            body = node.child_by_field_name("body") or node.child_by_field_name("match")
            if body is not None:
                if body.type == "match":  # haskell: `name = expr`
                    body = body.child_by_field_name("expression") or body
                return body
        stack.extend(reversed(node.named_children))
    return None


def compile_pattern(pattern, lang):
    code, metavars = _substitute(pattern)
    stripped = code.strip()
    ends_stmt = stripped.endswith(";") or stripped.endswith("}")
    strip_statement = lang == "python" or not stripped.endswith(";")

    candidates = []
    if lang == "cpp":
        if not ends_stmt:
            candidates.append("void __mv_wrapper__() { " + stripped + "; }")
        candidates.append("void __mv_wrapper__() { " + stripped + " }")
        candidates.append(stripped)
        candidates.append(stripped + ";")
    elif lang == "javascript":
        candidates.append(stripped)
        candidates.append("function __mv_wrapper__() { " + stripped + " }")
        candidates.append("(" + stripped + ")")
    elif lang == "go":
        candidates.append("package __mvp__\nfunc __mv_wrapper__() {\n" + stripped + "\n}\n")
        candidates.append(stripped)
        candidates.append("package __mvp__\n" + stripped + "\n")
    elif lang == "java":
        if not ends_stmt:
            candidates.append("class __MvW__ { void __mv_wrapper__() { " + stripped + "; } }")
        candidates.append("class __MvW__ { void __mv_wrapper__() { " + stripped + " } }")
        candidates.append(stripped)
        candidates.append("class __MvW__ { " + stripped + " }")
    elif lang == "rust":
        candidates.append(stripped)
        candidates.append("fn __mv_wrapper__() { " + stripped + " }")
        if not ends_stmt:
            candidates.append("fn __mv_wrapper__() { " + stripped + "; }")
    elif lang == "haskell":
        candidates.append(stripped)
        candidates.append("__mv_wrapper__ = " + stripped)
    else:
        candidates.append(stripped)
        candidates.append("def __mv_wrapper__():\n    " + stripped)

    parser = get_parser(lang)
    for cand in candidates:
        tree = parser.parse(cand.encode("utf-8"))
        if tree.root_node.has_error:
            continue
        wrapper_body = _find_wrapper_body(tree.root_node)
        if wrapper_body is not None:
            node = _unwrap(wrapper_body, strip_statement)
        else:
            node = _unwrap(tree.root_node, strip_statement)
        return CompiledPattern(node, metavars, lang)
    raise PatternError(f"pattern is not valid {lang} code")


class _Span:
    """A contiguous run of sibling nodes, bound to a single metavariable."""

    type = "__span__"

    def __init__(self, first, last):
        self.start_byte = first.start_byte
        self.end_byte = last.end_byte
        parent_text = first.parent.text if first.parent is not None else None
        if parent_text is not None:
            base = first.parent.start_byte
            self.text = parent_text[self.start_byte - base:self.end_byte - base]
        else:
            self.text = first.text + b"..." + last.text


class _Matcher:
    def __init__(self, pattern):
        self.pattern = pattern

    def match(self, p, s, bindings):
        mv = self.pattern.metavar(p)
        if mv is not None:
            name, _ = mv
            if _is_extra(s):
                return None
            prev = bindings.get(name)
            if prev and prev[0].text != s.text:
                return None
            new = dict(bindings)
            new[name] = (prev or []) + [s]
            return new
        if p.type != s.type:
            return None
        pk = _children(p)
        sk = _children(s)
        if self.pattern.ignore_semicolons:
            pk = [c for c in pk if c.type != ";"]
            sk = [c for c in sk if c.type != ";"]
        if not pk and not sk:
            return bindings if p.text == s.text else None
        return self.match_seq(pk, 0, sk, 0, bindings)

    def match_seq(self, pk, i, sk, j, bindings):
        if i == len(pk):
            return bindings if j == len(sk) else None
        p = pk[i]
        mv = self.pattern.metavar(p)
        if mv is not None and mv[1]:
            # Optional metavariable: try binding one element, then try skipping it
            # (together with an adjacent separator comma, if any).
            if j < len(sk):
                b = self.match(p, sk[j], bindings)
                if b is not None:
                    r = self.match_seq(pk, i + 1, sk, j + 1, b)
                    if r is not None:
                        return r
            r = self.match_seq(pk, i + 1, sk, j, bindings)
            if r is not None:
                return r
            if i + 1 < len(pk) and pk[i + 1].type == ",":
                r = self.match_seq(pk, i + 2, sk, j, bindings)
                if r is not None:
                    return r
            return None
        if p.type == "," and i + 1 < len(pk):
            nxt = self.pattern.metavar(pk[i + 1])
            if nxt is not None and nxt[1]:
                # `, $X?` may be absent altogether.
                if j < len(sk):
                    b = self.match(p, sk[j], bindings)
                    if b is not None:
                        r = self.match_seq(pk, i + 1, sk, j + 1, b)
                        if r is not None:
                            return r
                return self.match_seq(pk, i + 2, sk, j, bindings)
        if j >= len(sk):
            return None
        if (
            mv is not None
            and self.pattern.sequence_capture
            and i > 0 and pk[i - 1].type in _OPENERS
            and i + 2 == len(pk) and pk[i + 1].type in _CLOSERS
            and len(sk) - 1 - j >= 2
            and sk[-1].type == pk[i + 1].type
        ):
            # Lone metavariable between delimiters: capture the whole inner sequence.
            span = _Span(sk[j], sk[-2])
            name = mv[0]
            prev = bindings.get(name)
            if prev and prev[0].text != span.text:
                return None
            new = dict(bindings)
            new[name] = (prev or []) + [span]
            return self.match_seq(pk, i + 1, sk, len(sk) - 1, new)
        b = self.match(p, sk[j], bindings)
        if b is None:
            return None
        return self.match_seq(pk, i + 1, sk, j + 1, b)


def find_matches(compiled, tree):
    """Yield (node, bindings) for every source node matching the compiled pattern."""
    matcher = _Matcher(compiled)
    root = compiled.root
    stack = [tree.root_node]
    results = []
    while stack:
        node = stack.pop()
        if _is_extra(node):
            continue
        if node.type == root.type or compiled.metavar(root) is not None:
            b = matcher.match(root, node, {})
            if b is not None:
                results.append((node, b))
        stack.extend(reversed(node.children))
    return results
