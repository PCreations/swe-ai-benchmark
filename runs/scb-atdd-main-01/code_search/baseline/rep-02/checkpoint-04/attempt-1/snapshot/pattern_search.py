"""Structure-aware pattern matching with metavariables, built on tree-sitter."""
import re

_LANGS = {}
_PARSERS = {}

MV_RE = re.compile(r"\$(\$|[A-Za-z_][A-Za-z0-9_]*\??)")
PH_RE = re.compile(r"^__MV(O?)_([A-Za-z0-9_]+?)__$")
WRAP_FN = "__mv_wrap_fn__"
CONTAINERS = {"module", "program", "translation_unit"}


class PatternError(Exception):
    pass


def get_parser(lang):
    p = _PARSERS.get(lang)
    if p is not None:
        return p
    from tree_sitter import Language, Parser
    if lang == "python":
        import tree_sitter_python as mod
    elif lang == "javascript":
        import tree_sitter_javascript as mod
    else:
        import tree_sitter_cpp as mod
    language = Language(mod.language())
    try:
        p = Parser(language)
    except TypeError:  # older API
        p = Parser()
        p.set_language(language)
    _PARSERS[lang] = p
    return p


class PNode(object):
    __slots__ = ("type", "text", "children", "mv", "named")

    def __init__(self, type_, text, children, mv, named):
        self.type = type_
        self.text = text
        self.children = children
        self.mv = mv
        self.named = named


def substitute(pattern):
    """Replace metavariables with identifier placeholders, `$$` with `$`."""
    def rep(m):
        tok = m.group(1)
        if tok == "$":
            return "$"
        if tok.endswith("?"):
            return "__MVO_%s__" % tok[:-1]
        return "__MV_%s__" % tok
    return MV_RE.sub(rep, pattern)


def _convert(node):
    text = node.text
    m = PH_RE.match(text.decode("utf-8", "replace").strip()) if text is not None else None
    if m and node.type not in ("string", "string_literal", "template_string"):
        return PNode(node.type, text, [], (m.group(2), bool(m.group(1))), True)
    children = [_convert(c) for c in node.children if not c.is_extra]
    return PNode(node.type, text, children, None, node.is_named)


def _candidates(lang, sub):
    stripped = sub.strip()
    if lang == "cpp":
        out = [
            "void %s() {\n%s\n}" % (WRAP_FN, stripped),
            "void %s() {\n%s;\n}" % (WRAP_FN, stripped),
            stripped,
            stripped + ";",
        ]
    elif lang == "javascript":
        out = [stripped, "function %s() {\n%s\n}" % (WRAP_FN, stripped)]
    else:
        out = [stripped]
        import textwrap
        ded = textwrap.dedent(sub).strip()
        if ded != stripped:
            out.insert(0, ded)
    return out


def _count_errors(node):
    n = 0
    stack = [node]
    while stack:
        x = stack.pop()
        if x.type == "ERROR" or x.is_missing:
            n += 1
        if x.has_error:
            stack.extend(x.children)
    return n


def _extract_items(root):
    """Return list of top-level ts nodes for the pattern."""
    items = [c for c in root.children if not c.is_extra]
    if len(items) == 1 and items[0].type == "function_definition":
        fn = items[0]
        name = None
        decl = fn.child_by_field_name("declarator")
        if decl is not None:
            inner = decl.child_by_field_name("declarator")
            name = (inner or decl).text
        if name is None:
            nm = fn.child_by_field_name("name")
            name = nm.text if nm is not None else None
        if name is not None and name.decode("utf-8", "replace") == WRAP_FN:
            body = fn.child_by_field_name("body")
            if body is not None:
                items = [c for c in body.children
                         if not c.is_extra and c.is_named]
    elif len(items) == 1 and items[0].type == "function_declaration":
        fn = items[0]
        nm = fn.child_by_field_name("name")
        if nm is not None and nm.text.decode("utf-8", "replace") == WRAP_FN:
            body = fn.child_by_field_name("body")
            if body is not None:
                items = [c for c in body.children
                         if not c.is_extra and c.is_named]
    return items


def compile_pattern(pattern, lang):
    """Compile pattern for a language. Returns list of PNode or None if invalid."""
    sub = substitute(pattern)
    ends_semi = pattern.rstrip().endswith(";")
    parser = get_parser(lang)
    best = None
    for cand in _candidates(lang, sub):
        tree = parser.parse(cand.encode("utf-8"))
        root = tree.root_node
        errs = _count_errors(root) if root.has_error else 0
        if errs == 0:
            best = root
            break
    if best is None:
        return None
    items = _extract_items(best)
    if not items:
        return None
    nodes = [_convert(n) for n in items]
    nodes = [_unwrap(n, lang, ends_semi) for n in nodes] if len(nodes) == 1 else nodes
    return nodes


def _unwrap(n, lang, ends_semi):
    while True:
        if n.mv:
            return n
        if n.type == "expression_statement" and (lang == "python" or not ends_semi):
            named = [c for c in n.children if c.named]
            others = [c for c in n.children if not c.named and c.text not in (b";", b"")]
            if len(named) == 1 and not others:
                n = named[0]
                continue
        return n


# --------------------------------------------------------------------------
# Matching

def _bind(p, s, b):
    name = p.mv[0]
    text = s.text
    rng = (s.start_byte, s.end_byte)
    cur = b.get(name)
    if cur is not None:
        if cur[0] != text:
            return None
        nb = dict(b)
        nb[name] = (text, cur[1] + (rng,))
        return nb
    nb = dict(b)
    nb[name] = (text, (rng,))
    return nb


def match_node(p, s, b):
    if p.mv is not None:
        if not s.is_named or s.is_extra:
            return
        nb = _bind(p, s, b)
        if nb is not None:
            yield nb
        return
    if p.type != s.type:
        return
    sc = [c for c in s.children if not c.is_extra]
    if not p.children:
        if p.text == s.text:
            yield b
        return
    for nb in match_seq(p.children, 0, sc, 0, b):
        yield nb


def _is_comma(p):
    return p.mv is None and not p.children and p.text == b","


def match_seq(pc, i, sc, j, b):
    if i == len(pc):
        if j == len(sc):
            yield b
        return
    p = pc[i]
    if j < len(sc):
        for nb in match_node(p, sc[j], b):
            for r in match_seq(pc, i + 1, sc, j + 1, nb):
                yield r
    if p.mv is not None and p.mv[1]:
        # skip optional metavariable, possibly with a following comma
        for r in match_seq(pc, i + 1, sc, j, b):
            yield r
        if i + 1 < len(pc) and _is_comma(pc[i + 1]):
            for r in match_seq(pc, i + 2, sc, j, b):
                yield r
    elif _is_comma(p) and i + 1 < len(pc) and pc[i + 1].mv is not None and pc[i + 1].mv[1]:
        for r in match_seq(pc, i + 2, sc, j, b):
            yield r


def _first(gen):
    for x in gen:
        return x
    return None


def search(compiled, root):
    """Yield (start_byte, end_byte, bindings) for each match."""
    if len(compiled) == 1:
        pat = compiled[0]
        stack = [root]
        while stack:
            node = stack.pop()
            if not node.is_extra:
                res = _first(match_node(pat, node, {}))
                if res is not None:
                    yield node.start_byte, node.end_byte, res
                    continue
            stack.extend(reversed(node.children))
    else:
        n = len(compiled)
        stack = [root]
        while stack:
            node = stack.pop()
            kids = [c for c in node.children if not c.is_extra]
            k = 0
            while k + n <= len(kids):
                res = _first(match_seq(compiled, 0, kids[k:k + n], 0, {}))
                if res is not None:
                    yield kids[k].start_byte, kids[k + n - 1].end_byte, res
                    k += n
                else:
                    k += 1
            stack.extend(reversed(node.children))


def parse_source(lang, data):
    return get_parser(lang).parse(data).root_node
