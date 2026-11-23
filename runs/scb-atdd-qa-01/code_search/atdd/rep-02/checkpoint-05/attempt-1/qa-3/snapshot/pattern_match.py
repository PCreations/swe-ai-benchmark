"""Structure-aware pattern matching with metavariables, built on tree-sitter."""
import re

try:
    from tree_sitter import Language, Parser
    import tree_sitter_cpp
    import tree_sitter_javascript
    import tree_sitter_python
    import tree_sitter_rust
    import tree_sitter_java
    import tree_sitter_go
    import tree_sitter_haskell

    _LANGUAGE_FACTORIES = {
        "python": tree_sitter_python.language,
        "javascript": tree_sitter_javascript.language,
        "cpp": tree_sitter_cpp.language,
        "rust": tree_sitter_rust.language,
        "java": tree_sitter_java.language,
        "go": tree_sitter_go.language,
        "haskell": tree_sitter_haskell.language,
    }
    _IMPORT_ERROR = None
except ImportError as exc:  # pragma: no cover - reported at rule-load time
    _LANGUAGE_FACTORIES = {}
    _IMPORT_ERROR = exc

_PARSERS = {}

META_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)(\?)?")
PLACEHOLDER_RE = re.compile(r"^__MV(O?)_([A-Za-z0-9_]+?)_MV__$")
COMMENT_TYPES = {"comment", "line_comment", "block_comment"}
CONTAINER_TYPES = {"module", "program", "translation_unit", "source_file", "haskell", "declarations"}
WRAPPER_TYPES = {"module", "program", "translation_unit", "expression_statement", "source_file",
                 "haskell", "declarations", "top_splice", "exp"}

# Languages whose patterns are first tried inside a function body:
# (prefix, suffix, append a terminating semicolon).
BODY_WRAPPERS = {
    "cpp": ("void __mv_wrapper__() {\n", "\n}\n", True),
    "java": ("class __MvWrapper__ { void __mv_wrapper__() {\n", "\n} }\n", True),
    "go": ("package p\nfunc __mv_wrapper__() {\n", "\n}\n", False),
    "rust": ("fn __mv_wrapper__() {\n", "\n}\n", False),
}

# Node types where a lone metavariable captures the whole (non-empty) list of
# items, e.g. `log.Println($ARGS)` in Go or `println!($MSG)` in Rust.
VARIADIC_TYPES = {
    "go": {"argument_list"},
    "rust": {"token_tree"},
}
_CURRENT = {"lang": None}


class PatternError(Exception):
    pass


def get_parser(lang):
    if _IMPORT_ERROR is not None:
        raise PatternError(f"tree-sitter is not available: {_IMPORT_ERROR}")
    parser = _PARSERS.get(lang)
    if parser is None:
        parser = Parser(Language(_LANGUAGE_FACTORIES[lang]()))
        _PARSERS[lang] = parser
    return parser


def _substitute(pattern):
    """Replace metavariables by identifier placeholders; `$$` becomes a literal `$`."""

    def repl(m):
        if m.group(0) == "$$":
            return "$"
        name = m.group(1)
        return f"__MV{'O' if m.group(2) else ''}_{name}_MV__"

    return META_RE.sub(repl, pattern)


def _meaningful_children(node):
    return [c for c in node.named_children if c.type not in COMMENT_TYPES]


def _strip(node):
    while node.type in WRAPPER_TYPES:
        kids = _meaningful_children(node)
        if len(kids) != 1:
            break
        node = kids[0]
    return node


def _compile_for(lang, pattern):
    src = _substitute(pattern).strip()
    parser = get_parser(lang)
    candidates = []
    if lang in BODY_WRAPPERS:
        prefix, suffix, semi = BODY_WRAPPERS[lang]
        body = src if (not semi or src.endswith((";", "}"))) else src + ";"
        candidates.append(("body", prefix + body + suffix))
    candidates.append(("top", src))
    candidates.append(("top", src + "\n"))
    for mode, text in candidates:
        data = text.encode("utf-8")
        tree = parser.parse(data)
        if tree.root_node.has_error:
            continue
        root = tree.root_node
        if mode == "body":
            block = _wrapper_body(root)
            if block is None:
                continue
            stmts = _meaningful_children(block)
            if not stmts:
                continue
            node = _strip(stmts[0]) if len(stmts) == 1 else stmts
        else:
            node = _strip(root)
            if node.type in CONTAINER_TYPES:
                kids = _meaningful_children(node)
                if len(kids) < 2:
                    continue
                node = kids
        alts = [(tree, node)]
        if (
            lang == "cpp"
            and mode == "body"
            and not isinstance(node, list)
            and node.type == "declaration"
            and not src.endswith((";", "}"))
        ):
            # C++ ambiguity: `$A && $B` / `$A * $B` read as a declaration in
            # statement position; also accept the expression reading.
            expr = _compile_cpp_expression(parser, src)
            if expr is not None:
                alts.append(expr)
        return alts
    return None


def _wrapper_body(root):
    stack = [root]
    while stack:
        node = stack.pop()
        body = node.child_by_field_name("body")
        if body is not None and b"__mv_wrapper__" in root.text[node.start_byte:body.start_byte]:
            return body
        stack.extend(node.named_children)
    return None


def _compile_cpp_expression(parser, src):
    text = "void __mv_wrapper__() {\nreturn " + src + ";\n}\n"
    tree = parser.parse(text.encode("utf-8"))
    if tree.root_node.has_error:
        return None
    func = _meaningful_children(tree.root_node)
    if len(func) != 1 or func[0].type != "function_definition":
        return None
    block = func[0].child_by_field_name("body")
    stmts = _meaningful_children(block) if block is not None else []
    if len(stmts) != 1 or stmts[0].type != "return_statement":
        return None
    exprs = _meaningful_children(stmts[0])
    if len(exprs) != 1:
        return None
    return (tree, exprs[0])


def _extend_semicolon(node, end, data):
    """Include a statement terminator that follows the matched node."""
    n = node
    while n.next_sibling is None and n.parent is not None and n.parent.end_byte == n.end_byte:
        n = n.parent
    sib = n.next_sibling
    if sib is not None and not sib.is_named and sib.type == ";" and sib.start_byte == end:
        return sib.end_byte
    return end


def _trim_start(start, end, data):
    # Some grammars (e.g. Haskell splices) include preceding whitespace in a node.
    while start < end and data[start:start + 1] in (b"\n", b"\r", b" ", b"\t"):
        start += 1
    return start


def _trim_end(start, end, data):
    while end > start and data[end - 1:end] in (b"\n", b"\r", b" ", b"\t"):
        end -= 1
    return end


class CompiledPattern:
    def __init__(self, pattern, languages):
        self.pattern = pattern
        self.semi = pattern.rstrip().endswith(";")
        self.by_lang = {}
        for lang in sorted(languages):
            compiled = _compile_for(lang, pattern)
            if compiled is not None:
                self.by_lang[lang] = compiled

    def find(self, lang, text):
        alts = self.by_lang.get(lang)
        if not alts:
            return []
        data = text.encode("utf-8", "surrogatepass")
        tree = get_parser(lang).parse(data)
        _CURRENT["lang"] = lang
        results = []
        seen = set()
        for _, pnode in alts:
            for res in self._find_one(pnode, tree, data):
                key = (res[0], res[1])
                if key not in seen:
                    seen.add(key)
                    results.append(res)
        return results

    def _find_one(self, pnode, tree, data):
        if isinstance(pnode, list):
            _CURRENT["root"] = None
            return [
                (_trim_start(a, b, data), _trim_end(a, b, data), binds)
                for a, b, binds in _find_sequences(pnode, tree.root_node, data)
            ]
        results = []
        _CURRENT["root"] = pnode.id
        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            if node.type not in COMMENT_TYPES:
                binds = _match(pnode, node, {}, data)
                if binds is not None:
                    end = _trim_end(node.start_byte, node.end_byte, data)
                    if self.semi and end == node.end_byte:
                        end = _extend_semicolon(node, end, data)
                    results.append((_trim_start(node.start_byte, end, data), end, binds))
                    continue  # report outermost match only
            stack.extend(reversed(node.children))
        return results


def _find_sequences(pstmts, root, data):
    results = []
    k = len(pstmts)
    stack = [root]
    while stack:
        node = stack.pop()
        kids = _meaningful_children(node)
        i = 0
        while i + k <= len(kids):
            binds = {}
            for off in range(k):
                binds = _match(pstmts[off], kids[i + off], binds, data)
                if binds is None:
                    break
            if binds is not None:
                results.append((kids[i].start_byte, kids[i + k - 1].end_byte, binds))
                i += k
            else:
                i += 1
        stack.extend(reversed(node.children))
    return results


def _placeholder(node):
    m = PLACEHOLDER_RE.match(node.text.decode("utf-8", "replace"))
    if m is None:
        return None
    return m.group(2), bool(m.group(1))


def _bind(name, snode, binds, data, span=None):
    if span is not None:
        rng = span
    else:
        rng = (_trim_start(snode.start_byte, snode.end_byte, data), snode.end_byte)
    text = data[rng[0]:rng[1]]
    if name in binds:
        old_text, ranges = binds[name]
        if old_text != text:
            return None
        new = dict(binds)
        new[name] = (old_text, ranges + [rng])
        return new
    new = dict(binds)
    new[name] = (text, [rng])
    return new


def _match(p, s, binds, data):
    ph = _placeholder(p)
    if ph is not None:
        if not s.is_named or s.type in COMMENT_TYPES:
            return None
        return _bind(ph[0], s, binds, data)
    if p.type != s.type:
        return _match_collapsed(p, s, binds, data)
    if p.type in VARIADIC_TYPES.get(_CURRENT["lang"], ()):
        r = _match_variadic(p, s, binds, data)
        if r is not None:
            return r
    if p.child_count == 0 or s.child_count == 0:
        if p.child_count != s.child_count:
            return None
        if p.text != data[s.start_byte:s.end_byte]:
            return _match_leaf_template(p, s, binds, data)
        return binds
    pk = [c for c in p.children if c.type not in COMMENT_TYPES]
    sk = [c for c in s.children if c.type not in COMMENT_TYPES]
    r = _match_seq(pk, 0, sk, 0, binds, data)
    if r is None:
        r = _match_collapsed(p, s, binds, data)
    return r


def _match_variadic(p, s, binds, data):
    pk = [c for c in p.children if c.type not in COMMENT_TYPES]
    if len(pk) != 3 or pk[0].is_named or pk[2].is_named:
        return None
    ph = _placeholder(pk[1])
    if ph is None or ph[1]:
        return None
    sk = [c for c in s.children if c.type not in COMMENT_TYPES]
    if len(sk) < 3 or sk[0].type != pk[0].type or sk[-1].type != pk[2].type:
        return None
    inner = sk[1:-1]
    return _bind(ph[0], None, binds, data, (inner[0].start_byte, inner[-1].end_byte))


_PH_IN_TEXT = re.compile(rb"__MV(O?)_([A-Za-z0-9_]+?)_MV__")


def _match_leaf_template(p, s, binds, data):
    """Metavariables inside a leaf token such as `<$H>` in `#include <$H>`."""
    if p.type != s.type or p.type not in ("system_lib_string",):
        return None
    ptext = p.text
    parts = []
    names = []
    last = 0
    for m in _PH_IN_TEXT.finditer(ptext):
        parts.append(re.escape(ptext[last:m.start()]))
        parts.append(rb"(.+?)")
        names.append(m.group(2).decode())
        last = m.end()
    if not names:
        return None
    parts.append(re.escape(ptext[last:]))
    stext = data[s.start_byte:s.end_byte]
    m = re.fullmatch(b"".join(parts), stext, re.S)
    if m is None:
        return None
    for idx, name in enumerate(names, 1):
        a, b = s.start_byte + m.start(idx), s.start_byte + m.end(idx)
        text = data[a:b]
        rng = (a, b)
        if name in binds:
            if binds[name][0] != text:
                return None
            binds = dict(binds)
            binds[name] = (text, binds[name][1] + [rng])
        else:
            binds = dict(binds)
            binds[name] = (text, [rng])
    return binds


def _skippable(node):
    """A pattern node that only exists to hold an optional metavariable."""
    if not node.is_named or _placeholder(node) is not None:
        return False
    kids = [c for c in node.children if c.type not in COMMENT_TYPES]
    if any(_is_optional(c) for c in kids) and not any(
        _has_required_placeholder(c) for c in kids if not _is_optional(c)
    ):
        # e.g. `k=$K?`: the whole keyword argument goes away with `$K`; but
        # `($A, $B?)` must not drop the required `$A` along with `$B`.
        return True
    named = [c for c in kids if c.is_named]
    return bool(named) and all(_is_optional(c) or _skippable(c) for c in named)


_COLLAPSE_CONNECTORS = {"=", "as"}
# Juxtaposition nodes (Haskell `f $A $B?`) whose optional argument may be absent.
_CONNECTORLESS_COLLAPSE = {"apply"}
_OPTIONAL_SEPARATORS = (",", ";", ":")


def _match_collapsed(p, s, binds, data):
    """`$A = $B?` / `$A as $B?` with the optional part absent may match just `$A`'s counterpart."""
    kids = [c for c in p.children if c.type not in COMMENT_TYPES]
    optional = [c for c in kids if _is_optional(c) or _skippable(c)]
    if not optional:
        return None
    rest = [c for c in kids if not (_is_optional(c) or _skippable(c))]
    named = [c for c in rest if c.is_named]
    unnamed = [c for c in rest if not c.is_named]
    if len(named) != 1 or any(c.type not in _COLLAPSE_CONNECTORS for c in unnamed):
        return None
    if not unnamed and p.type not in _CONNECTORLESS_COLLAPSE:
        return None
    if p.id == _CURRENT.get("root") and _placeholder(named[0]) is not None:
        # The whole pattern would degenerate into a lone metavariable that
        # matches any node (e.g. `$A = $B?` matching an entire file).
        return None
    return _match(named[0], s, binds, data)


def _has_required_placeholder(node):
    ph = _placeholder(node)
    if ph is not None:
        return not ph[1]
    return any(_has_required_placeholder(c) for c in node.children)


def _is_optional(node):
    ph = _placeholder(node)
    return ph is not None and ph[1]


def _match_seq(pk, i, sk, j, binds, data):
    if i == len(pk):
        if j == len(sk):
            return binds
        # A statement terminator omitted in the pattern (e.g. JS automatic
        # semicolon insertion) may be present in the source.
        if (
            j == len(sk) - 1
            and sk[j].type == ";"
            and not sk[j].is_named
            and not (pk and pk[-1].type == ";")
        ):
            return binds
        return None
    p = pk[i]
    if (
        not p.is_named
        and p.type == "("
        and i + 2 < len(pk)
        and _is_optional(pk[i + 1])
        and not pk[i + 2].is_named
        and pk[i + 2].type == ")"
        and (j >= len(sk) or sk[j].type != "(")
    ):
        # `catch ($E?)`: when the optional element is absent the enclosing
        # parentheses may disappear too.
        return _match_seq(pk, i + 3, sk, j, binds, data)
    if _is_optional(p):
        # Option 1: the optional element is present.
        if j < len(sk):
            b = _match(p, sk[j], binds, data)
            if b is not None:
                r = _match_seq(pk, i + 1, sk, j + 1, b, data)
                if r is not None:
                    return r
        # Option 2: absent; also drop an adjacent separator in the pattern.
        rest = pk[i + 1:]
        if rest and not rest[0].is_named and rest[0].type in (",", ";"):
            r = _match_seq(pk, i + 2, sk, j, binds, data)
            if r is not None:
                return r
        return _match_seq(pk, i + 1, sk, j, binds, data)
    if (
        not p.is_named
        and p.type in _OPTIONAL_SEPARATORS
        and i + 1 < len(pk)
        and (_is_optional(pk[i + 1]) or _skippable(pk[i + 1]))
    ):
        # Separator followed by an optional element: both may be absent.
        if j < len(sk):
            b = _match(p, sk[j], binds, data)
            if b is not None:
                r = _match_seq(pk, i + 1, sk, j + 1, b, data)
                if r is not None:
                    return r
        return _match_seq(pk, i + 2, sk, j, binds, data)
    if (
        not p.is_named
        and p.type == ";"
        and i == len(pk) - 1
        and j == len(sk)
    ):
        # Pattern terminator absent in the source (automatic semicolon insertion).
        return binds
    if _skippable(p):
        if j < len(sk):
            b = _match(p, sk[j], binds, data)
            if b is not None:
                r = _match_seq(pk, i + 1, sk, j + 1, b, data)
                if r is not None:
                    return r
        rest = pk[i + 1:]
        if rest and not rest[0].is_named and rest[0].type == ",":
            r = _match_seq(pk, i + 2, sk, j, binds, data)
            if r is not None:
                return r
        return _match_seq(pk, i + 1, sk, j, binds, data)
    if j >= len(sk):
        return None
    b = _match(p, sk[j], binds, data)
    if b is None:
        return None
    return _match_seq(pk, i + 1, sk, j + 1, b, data)
