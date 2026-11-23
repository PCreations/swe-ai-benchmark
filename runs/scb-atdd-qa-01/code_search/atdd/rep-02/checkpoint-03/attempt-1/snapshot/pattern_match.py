"""Structure-aware pattern matching with metavariables, built on tree-sitter."""
import re

try:
    from tree_sitter import Language, Parser
    import tree_sitter_cpp
    import tree_sitter_javascript
    import tree_sitter_python

    _LANGUAGE_FACTORIES = {
        "python": tree_sitter_python.language,
        "javascript": tree_sitter_javascript.language,
        "cpp": tree_sitter_cpp.language,
    }
    _IMPORT_ERROR = None
except ImportError as exc:  # pragma: no cover - reported at rule-load time
    _LANGUAGE_FACTORIES = {}
    _IMPORT_ERROR = exc

_PARSERS = {}

META_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)(\?)?")
PLACEHOLDER_RE = re.compile(r"^__MV(O?)_([A-Za-z0-9_]+?)_MV__$")
COMMENT_TYPES = {"comment", "line_comment", "block_comment"}
WRAPPER_TYPES = {"module", "program", "translation_unit", "expression_statement"}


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
    if lang == "cpp":
        body = src if src.endswith((";", "}")) else src + ";"
        candidates.append(("body", "void __mv_wrapper__() {\n" + body + "\n}\n"))
    candidates.append(("top", src))
    for mode, text in candidates:
        data = text.encode("utf-8")
        tree = parser.parse(data)
        if tree.root_node.has_error:
            continue
        root = tree.root_node
        if mode == "body":
            func = _meaningful_children(root)
            if len(func) != 1 or func[0].type != "function_definition":
                continue
            block = func[0].child_by_field_name("body")
            if block is None:
                continue
            stmts = _meaningful_children(block)
            if len(stmts) != 1:
                continue
            node = _strip(stmts[0])
        else:
            node = _strip(root)
        return (tree, node)
    return None


class CompiledPattern:
    def __init__(self, pattern, languages):
        self.pattern = pattern
        self.by_lang = {}
        for lang in sorted(languages):
            compiled = _compile_for(lang, pattern)
            if compiled is not None:
                self.by_lang[lang] = compiled
        if languages and not self.by_lang:
            raise PatternError("pattern is not valid code in any of its languages")

    def find(self, lang, text):
        compiled = self.by_lang.get(lang)
        if compiled is None:
            return []
        _, pnode = compiled
        data = text.encode("utf-8", "surrogatepass")
        tree = get_parser(lang).parse(data)
        results = []
        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            if node.type not in COMMENT_TYPES:
                binds = _match(pnode, node, {}, data)
                if binds is not None:
                    results.append((node.start_byte, node.end_byte, binds))
                    continue  # report outermost match only
            stack.extend(reversed(node.children))
        return results


def _placeholder(node):
    m = PLACEHOLDER_RE.match(node.text.decode("utf-8", "replace"))
    if m is None:
        return None
    return m.group(2), bool(m.group(1))


def _bind(name, snode, binds, data):
    text = data[snode.start_byte:snode.end_byte]
    rng = (snode.start_byte, snode.end_byte)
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
        return None
    if p.child_count == 0 or s.child_count == 0:
        if p.child_count != s.child_count:
            return None
        if p.text != data[s.start_byte:s.end_byte]:
            return None
        return binds
    pk = [c for c in p.children if c.type not in COMMENT_TYPES]
    sk = [c for c in s.children if c.type not in COMMENT_TYPES]
    return _match_seq(pk, 0, sk, 0, binds, data)


def _is_optional(node):
    ph = _placeholder(node)
    return ph is not None and ph[1]


def _match_seq(pk, i, sk, j, binds, data):
    if i == len(pk):
        return binds if j == len(sk) else None
    p = pk[i]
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
        and p.type in (",", ";")
        and i + 1 < len(pk)
        and _is_optional(pk[i + 1])
    ):
        # Separator followed by an optional element: both may be absent.
        if j < len(sk):
            b = _match(p, sk[j], binds, data)
            if b is not None:
                r = _match_seq(pk, i + 1, sk, j + 1, b, data)
                if r is not None:
                    return r
        return _match_seq(pk, i + 2, sk, j, binds, data)
    if j >= len(sk):
        return None
    b = _match(p, sk[j], binds, data)
    if b is None:
        return None
    return _match_seq(pk, i + 1, sk, j + 1, b, data)
