"""Structure-aware pattern matching (kind: "pattern"), built on tree-sitter.

A pattern such as ``console.log($TAG, $TAG)`` is parsed with the grammar of the
target language (metavariables are first replaced by placeholder identifiers),
then compared node-by-node against every node of each source file's syntax
tree. Comments and whitespace are ignored; literal tokens must match exactly;
a metavariable matches any single node at its position.
"""
import re

METAVAR_RE = re.compile(r"\$\$|\$([A-Z_][A-Z0-9_]*)(\?)?")
WRAPPER_TYPES = {"module", "program", "translation_unit", "expression_statement"}
COMMENT_TYPES = {"comment"}

_TS_PARSERS = {}


def ts_parse(lang, data):
    parser = _TS_PARSERS.get(lang)
    if parser is None:
        from tree_sitter import Language, Parser

        if lang == "python":
            import tree_sitter_python as mod
        elif lang == "javascript":
            import tree_sitter_javascript as mod
        else:
            import tree_sitter_cpp as mod
        parser = Parser(Language(mod.language()))
        _TS_PARSERS[lang] = parser
    return parser.parse(data)


def _placeholder(name):
    return "__MV_" + name + "__"


def expand_pattern(pattern):
    """Return (variant source strings, {placeholder: "$NAME"}).

    Each optional metavariable ``$X?`` doubles the variants: one where it is
    present and one where it (and one adjacent comma) is removed.
    """
    names = {}
    optional = []
    for mo in METAVAR_RE.finditer(pattern):
        if mo.group(1):
            names[_placeholder(mo.group(1))] = "$" + mo.group(1)
            if mo.group(2) and mo.group(1) not in optional:
                optional.append(mo.group(1))

    def repl(mo):
        if mo.group(0) == "$$":
            return "$"
        return _placeholder(mo.group(1))

    variants = []
    for mask in range(1 << len(optional)):
        text = pattern
        for i, name in enumerate(optional):
            if not mask & (1 << i):
                continue
            tok = re.escape("$" + name + "?")
            new = re.sub(r"\s*,\s*" + tok, "", text)
            if new == text:
                new = re.sub(tok + r"\s*,\s*", "", text)
            if new == text:
                new = re.sub(tok, "", text)
            text = new
        variants.append(METAVAR_RE.sub(repl, text))
    return variants, names


def _significant_children(node, lang):
    out = []
    for child in node.children:
        if child.type in COMMENT_TYPES:
            continue
        if lang == "javascript" and not child.is_named and child.type == ";":
            continue
        out.append(child)
    return out


def _strip_wrappers(node, lang):
    while node.type in WRAPPER_TYPES:
        kids = [c for c in _significant_children(node, lang) if c.is_named]
        if len(kids) != 1:
            break
        node = kids[0]
    return node


def _pattern_sources(lang, text):
    body = text.strip()
    if lang == "cpp":
        cands = []
        if not body.endswith((";", "}")):
            cands.append(("wrapped", "void __mv_wrapper__() {\n" + body + ";\n}\n"))
        cands.append(("wrapped", "void __mv_wrapper__() {\n" + body + "\n}\n"))
        cands.append(("raw", body))
        return cands
    return [("raw", body)]


class CompiledPattern:
    def __init__(self, lang, data, node, tree, names):
        self.lang = lang
        self.data = data
        self.node = node
        self.tree = tree  # keep the tree alive
        self.names = names

    def text(self, node):
        return self.data[node.start_byte:node.end_byte]


def compile_pattern(lang, text, names):
    """Parse one pattern variant into a CompiledPattern, or None if invalid."""
    for kind, src in _pattern_sources(lang, text):
        if not src:
            continue
        data = src.encode("utf-8")
        tree = ts_parse(lang, data)
        if tree.root_node.has_error:
            continue
        node = tree.root_node
        if kind == "wrapped":
            funcs = [c for c in node.children if c.type == "function_definition"]
            if len(funcs) != 1:
                continue
            body = funcs[0].child_by_field_name("body")
            stmts = [c for c in body.children if c.is_named and c.type not in COMMENT_TYPES]
            if len(stmts) != 1:
                continue
            node = stmts[0]
        return CompiledPattern(lang, data, _strip_wrappers(node, lang), tree, names)
    return None


def _match_node(pat, pnode, snode, src, bindings):
    ptext = pat.text(pnode)
    name = pat.names.get(ptext.decode("utf-8", "replace"))
    if name is not None:
        stext = src[snode.start_byte:snode.end_byte]
        prev = bindings.get(name)
        if prev is not None and src[prev[0].start_byte:prev[0].end_byte] != stext:
            return False
        bindings.setdefault(name, []).append(snode)
        return True
    if pnode.type != snode.type:
        return False
    pkids = _significant_children(pnode, pat.lang)
    skids = _significant_children(snode, pat.lang)
    if not pkids and not skids:
        return ptext == src[snode.start_byte:snode.end_byte]
    if len(pkids) != len(skids):
        return False
    for pc, sc in zip(pkids, skids):
        if not _match_node(pat, pc, sc, src, bindings):
            return False
    return True


class PatternMatcher:
    """Lazily compiled (per language) form of a pattern rule."""

    def __init__(self, pattern):
        self.pattern = pattern
        self._compiled = {}

    def compiled(self, lang):
        if lang not in self._compiled:
            variants, names = expand_pattern(self.pattern)
            out = []
            for v in variants:
                cp = compile_pattern(lang, v, names)
                if cp is not None:
                    out.append(cp)
            self._compiled[lang] = out
        return self._compiled[lang]

    def find(self, lang, src, root):
        """Yield (start_byte, end_byte, {"$NAME": [nodes]}) for each match."""
        pats = self.compiled(lang)
        if not pats:
            return
        seen = set()
        stack = [root]
        while stack:
            node = stack.pop()
            for pat in pats:
                bindings = {}
                if _match_node(pat, pat.node, node, src, bindings):
                    key = (node.start_byte, node.end_byte)
                    if key not in seen:
                        seen.add(key)
                        yield node.start_byte, node.end_byte, bindings
                    break
            stack.extend(reversed(node.children))


class ByteToChar:
    """Maps UTF-8 byte offsets of the parsed text to character offsets."""

    def __init__(self, text, data):
        self.identity = len(text) == len(data)
        if not self.identity:
            self.table = [0] * (len(data) + 1)
            b = 0
            for i, ch in enumerate(text):
                n = len(ch.encode("utf-8", "surrogatepass"))
                for k in range(n):
                    self.table[b + k] = i
                b += n
            self.table[b] = len(text)

    def __call__(self, offset):
        return offset if self.identity else self.table[offset]
