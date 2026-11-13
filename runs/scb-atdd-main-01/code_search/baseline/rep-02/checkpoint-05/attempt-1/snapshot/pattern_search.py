"""Structure-aware pattern matching with metavariables, built on tree-sitter."""
import re

_LANGS = {}
_PARSERS = {}

MV_RE = re.compile(r"\$(\$|[A-Za-z_][A-Za-z0-9_]*\??)")
PH_RE = re.compile(r"^__MV(O?)_([A-Za-z0-9_]+?)__$")
WRAP_FN = "__mv_wrap_fn__"
WRAP_CLS = "__mv_wrap_cls__"
CONTAINERS = {"module", "program", "translation_unit", "source_file", "haskell"}
STRING_TYPES = {"string", "string_literal", "template_string", "interpreted_string_literal",
                "raw_string_literal", "char_literal", "rune_literal"}
# Node types (per language) in which a lone metavariable between the delimiters
# matches the whole (non-empty) delimited sequence, e.g. `f($ARGS)` ~ `f(a, b)`.
VARIADIC = {
    "rust": {"arguments", "token_tree"},
    "java": {"argument_list"},
    "go": {"argument_list"},
}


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
    elif lang == "rust":
        import tree_sitter_rust as mod
    elif lang == "java":
        import tree_sitter_java as mod
    elif lang == "go":
        import tree_sitter_go as mod
    elif lang == "haskell":
        import tree_sitter_haskell as mod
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
    __slots__ = ("type", "text", "children", "mv", "named", "variadic")

    def __init__(self, type_, text, children, mv, named):
        self.type = type_
        self.text = text
        self.children = children
        self.mv = mv
        self.named = named
        self.variadic = False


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


def _convert(node, variadic=()):
    text = node.text
    m = PH_RE.match(text.decode("utf-8", "replace").strip()) if text is not None else None
    if m and node.type not in STRING_TYPES:
        return PNode(node.type, text, [], (m.group(2), bool(m.group(1))), True)
    children = [_convert(c, variadic) for c in node.children if not c.is_extra]
    pn = PNode(node.type, text, children, None, node.is_named)
    if node.type in variadic and len(children) == 3 and children[1].mv is not None \
            and not children[0].named and not children[2].named:
        pn.variadic = True
    return pn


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
    elif lang == "rust":
        out = ["fn %s() {\n%s\n}" % (WRAP_FN, stripped), stripped,
               "fn %s() {\n%s;\n}" % (WRAP_FN, stripped)]
    elif lang == "java":
        out = [stripped, stripped + ";",
               "class %s {\n%s\n}" % (WRAP_CLS, stripped),
               "class %s { void %s() {\n%s\n} }" % (WRAP_CLS, WRAP_FN, stripped),
               "class %s { void %s() {\n%s;\n} }" % (WRAP_CLS, WRAP_FN, stripped)]
    elif lang == "go":
        out = ["package main\nfunc %s() {\n%s\n}" % (WRAP_FN, stripped),
               "package main\n%s" % stripped]
    elif lang == "haskell":
        out = ["%s = %s" % (WRAP_FN, stripped), stripped]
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


def _name_is(node, field, name):
    nm = node.child_by_field_name(field) if node is not None else None
    return nm is not None and nm.text.decode("utf-8", "replace") == name


def _body_items(node):
    body = node.child_by_field_name("body")
    if body is None:
        return None
    return [c for c in body.children if not c.is_extra and c.is_named]


def _extract_items(root, lang=None):
    """Return list of top-level ts nodes for the pattern."""
    items = [c for c in root.children if not c.is_extra]
    if lang == "go":
        items = [c for c in items if c.type != "package_clause"]
        if len(items) == 1 and items[0].type == "function_declaration" \
                and _name_is(items[0], "name", WRAP_FN):
            got = _body_items(items[0])
            if got is not None:
                items = got
        return items
    if lang == "rust":
        if len(items) == 1 and items[0].type == "function_item" \
                and _name_is(items[0], "name", WRAP_FN):
            got = _body_items(items[0])
            if got is not None:
                items = got
        return items
    if lang == "java":
        if len(items) == 1 and items[0].type == "class_declaration" \
                and _name_is(items[0], "name", WRAP_CLS):
            got = _body_items(items[0])
            if got is not None:
                items = got
                if len(items) == 1 and items[0].type == "method_declaration" \
                        and _name_is(items[0], "name", WRAP_FN):
                    got = _body_items(items[0])
                    if got is not None:
                        items = got
        return items
    if lang == "haskell":
        items = [c for c in items if c.type != "header"]
        if len(items) == 1 and items[0].type == "declarations":
            items = [c for c in items[0].children if not c.is_extra and c.is_named]
        if len(items) == 1 and items[0].type == "bind" and _name_is(items[0], "name", WRAP_FN):
            m = [c for c in items[0].children if c.type == "match"]
            if len(m) == 1:
                ex = [c for c in m[0].children if not c.is_extra and c.is_named]
                if len(ex) == 1:
                    items = ex
        if len(items) == 1 and items[0].type == "top_splice":
            ex = [c for c in items[0].children if not c.is_extra and c.is_named]
            if len(ex) == 1:
                items = ex
        return items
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


class Alternatives(list):
    """Several compiled forms of one pattern (e.g. statement vs class member)."""


def _compile_root(root, lang, ends_semi):
    items = _extract_items(root, lang)
    if not items:
        return None
    nodes = [_convert(n, VARIADIC.get(lang, ())) for n in items]
    nodes = [_unwrap(n, lang, ends_semi) for n in nodes] if len(nodes) == 1 else nodes
    return nodes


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
    nodes = _compile_root(best, lang, ends_semi)
    if nodes is None or lang != "java":
        return nodes
    # Java: a declaration may also be meant as a class member.
    cand = "class %s {\n%s\n}" % (WRAP_CLS, sub.strip())
    root = parser.parse(cand.encode("utf-8")).root_node
    if not root.has_error:
        alt = _compile_root(root, lang, ends_semi)
        if alt is not None and [n.type for n in alt] != [n.type for n in nodes]:
            return Alternatives([nodes, alt])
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


def _bind_span(p, start, end, parent, b):
    pt = parent.text
    off = parent.start_byte
    return _bind_raw(p.mv[0], pt[start - off:end - off], (start, end), b)


def _bind_raw(name, text, rng, b):
    cur = b.get(name)
    nb = dict(b)
    if cur is not None:
        if cur[0] != text:
            return None
        nb[name] = (text, cur[1] + (rng,))
    else:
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
    if p.variadic and len(sc) >= 2 and sc[0].type == p.children[0].type \
            and sc[-1].type == p.children[2].type:
        inner = sc[1:-1]
        if len(inner) == 1:
            for nb in match_node(p.children[1], inner[0], b):
                yield nb
        elif not inner:
            if p.children[1].mv[1]:
                yield b
        else:
            nb = _bind_span(p.children[1], inner[0].start_byte, inner[-1].end_byte, s, b)
            if nb is not None:
                yield nb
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
    if isinstance(compiled, Alternatives):
        seen = set()
        found = []
        for alt in compiled:
            for st, en, b in _search_one(alt, root):
                if (st, en) not in seen:
                    seen.add((st, en))
                    found.append((st, en, b))
        found.sort(key=lambda x: (x[0], -x[1]))
        for x in found:
            yield x
        return
    for x in _search_one(compiled, root):
        yield x


def _search_one(compiled, root):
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
