"""Structure-aware pattern matching with metavariables (tree-sitter based)."""
import itertools
import re

_PARSERS = {}
MV_PREFIX = "zmv__"
MV_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)(\?)?")
PLACEHOLDER_RE = re.compile(r"^" + MV_PREFIX + r"(O_)?([A-Za-z0-9_]+)$")
ROOT_TYPES = {"module", "program", "translation_unit"}


class PatternError(Exception):
    pass


def get_parser(lang):
    if lang not in _PARSERS:
        from tree_sitter import Language, Parser
        if lang == "python":
            import tree_sitter_python as mod
        elif lang == "javascript":
            import tree_sitter_javascript as mod
        else:
            import tree_sitter_cpp as mod
        _PARSERS[lang] = Parser(Language(mod.language()))
    return _PARSERS[lang]


def _is_comment(node):
    return "comment" in node.type


def children_of(node):
    return [c for c in node.children
            if not _is_comment(c) and not c.is_missing and c.end_byte > c.start_byte]


def _tokenize(pattern):
    """Split pattern into list of str pieces and ('mv', name, optional) tuples."""
    parts = []
    pos = 0
    for m in MV_RE.finditer(pattern):
        parts.append(pattern[pos:m.start()])
        if m.group(0) == "$$":
            parts.append("$")
        else:
            parts.append(("mv", m.group(1), bool(m.group(2))))
        pos = m.end()
    parts.append(pattern[pos:])
    return parts


def _render(parts, omit):
    """Render parts to text; optional metavariables whose index is in omit are
    removed together with an adjacent comma."""
    out = []
    pending_comma_skip = False
    for idx, p in enumerate(parts):
        if isinstance(p, tuple):
            if idx in omit:
                # remove a preceding comma if any, else the following comma
                prev = "".join(out)
                m = re.search(r",\s*$", prev)
                if m:
                    out = [prev[:m.start()]]
                else:
                    pending_comma_skip = True
                continue
            out.append(MV_PREFIX + ("O_" if p[2] else "") + p[1])
        else:
            if pending_comma_skip:
                m = re.match(r"\s*,", p)
                if m:
                    p = p[m.end():]
                pending_comma_skip = False
            out.append(p)
    return "".join(out)


def _has_error(node):
    return node.has_error


def _unwrap(node, keep_stmt):
    while True:
        kids = children_of(node)
        named = [c for c in kids if c.is_named]
        if node.type in ROOT_TYPES and len(kids) == 1:
            node = kids[0]
            continue
        if node.type == "expression_statement" and not keep_stmt and len(named) == 1 \
                and all(c.is_named or c.type == ";" for c in kids):
            node = named[0]
            continue
        return node


def _find_compound_body(root):
    stack = [root]
    while stack:
        n = stack.pop()
        if n.type in ("compound_statement", "statement_block", "block"):
            return n
        stack.extend(reversed(n.children))
    return None


def _parse_variant(lang, text):
    parser = get_parser(lang)
    stripped = text.strip()
    keep_stmt = stripped.endswith(";")
    candidates = [(stripped, "raw")]
    if not keep_stmt and lang != "python":
        candidates.append((stripped + ";", "raw"))
    if lang == "python":
        body = "\n".join("    " + l for l in stripped.split("\n"))
        candidates.append(("def zmv_wrap__():\n" + body + "\n", "wrap"))
    elif lang == "javascript":
        candidates.append(("function zmv_wrap__() {\n" + stripped + "\n}", "wrap"))
        candidates.append(("function zmv_wrap__() {\n" + stripped + ";\n}", "wrap"))
    else:
        candidates.append(("void zmv_wrap__() {\n" + stripped + "\n}", "wrap"))
        candidates.append(("void zmv_wrap__() {\n" + stripped + ";\n}", "wrap"))
    for src, mode in candidates:
        data = src.encode("utf-8")
        tree = parser.parse(data)
        root = tree.root_node
        if _has_error(root):
            continue
        if mode == "wrap":
            body = _find_compound_body(root)
            if body is None:
                continue
            kids = [c for c in children_of(body) if c.is_named]
            if len(kids) != 1:
                continue
            node = _unwrap(kids[0], keep_stmt)
        else:
            if len(children_of(root)) != 1:
                continue
            node = _unwrap(root, keep_stmt)
        return PatNode.build(node, data)
    return None


class PatNode(object):
    __slots__ = ("type", "named", "text", "children", "mv", "optional")

    @classmethod
    def build(cls, node, data):
        self = cls()
        self.type = node.type
        self.named = node.is_named
        self.text = data[node.start_byte:node.end_byte]
        self.mv = None
        self.optional = False
        m = PLACEHOLDER_RE.match(self.text.decode("utf-8"))
        if m:
            self.mv = "$" + m.group(2)
            self.optional = bool(m.group(1))
            self.children = []
        else:
            self.children = [PatNode.build(c, data) for c in children_of(node)]
        return self


def compile_pattern(pattern, languages):
    """Return {lang: [PatNode variants]}; raises PatternError if invalid everywhere."""
    parts = _tokenize(pattern)
    opt_idx = [i for i, p in enumerate(parts) if isinstance(p, tuple) and p[2]]
    if len(opt_idx) > 8:
        raise PatternError("too many optional metavariables")
    omit_sets = []
    for r in range(len(opt_idx) + 1):
        for combo in itertools.combinations(opt_idx, r):
            omit_sets.append(set(combo))
    result = {}
    for lang in languages:
        variants = []
        seen = set()
        for omit in omit_sets:
            text = _render(parts, omit)
            if text in seen or not text.strip():
                continue
            seen.add(text)
            pn = _parse_variant(lang, text)
            if pn is not None:
                variants.append(pn)
        if variants:
            result[lang] = variants
    if not result:
        raise PatternError("pattern is not valid code in any target language")
    return result


def _match(p, t, data, binds):
    """Match PatNode p against tree-sitter node t. Returns new binds or None."""
    if p.mv is not None:
        if not t.is_named:
            return None
        text = data[t.start_byte:t.end_byte]
        prev = binds.get(p.mv)
        if prev is not None:
            if prev[0] != text:
                return None
            nb = dict(binds)
            nb[p.mv] = (prev[0], prev[1] + [(t.start_byte, t.end_byte)])
            return nb
        nb = dict(binds)
        nb[p.mv] = (text, [(t.start_byte, t.end_byte)])
        return nb
    if p.type != t.type:
        return None
    tkids = children_of(t)
    if not p.children:
        if tkids:
            return None
        if data[t.start_byte:t.end_byte] != p.text:
            return None
        return binds
    if len(tkids) != len(p.children):
        return None
    for pc, tc in zip(p.children, tkids):
        binds = _match(pc, tc, data, binds)
        if binds is None:
            return None
    return binds


def search_patterns(text, lang, rules, make_pos):
    """rules: list of (rule_id, variants). Returns list of result dicts."""
    data = text.encode("utf-8", "surrogatepass")
    if len(data) == len(text):
        b2c = None
    else:
        b2c = [0] * (len(data) + 1)
        bi = 0
        for ci, ch in enumerate(text):
            n = len(ch.encode("utf-8", "surrogatepass"))
            for k in range(n):
                b2c[bi + k] = ci
            bi += n
        b2c[bi] = len(text)

    def conv(b):
        return b if b2c is None else b2c[b]

    tree = get_parser(lang).parse(data)
    root = tree.root_node
    results = []
    for rid, variants in rules:
        stack = [root]
        while stack:
            node = stack.pop()
            binds = None
            if node.end_byte > node.start_byte and not node.is_missing:
                for v in variants:
                    if v.mv is not None and node.type in ROOT_TYPES:
                        continue
                    binds = _match(v, node, data, {})
                    if binds is not None:
                        break
            if binds is not None:
                s, e = conv(node.start_byte), conv(node.end_byte)
                caps = {}
                for name in sorted(binds):
                    _, ranges = binds[name]
                    cs = conv(ranges[0][0])
                    ce = conv(ranges[0][1])
                    caps[name] = {
                        "text": text[cs:ce],
                        "ranges": [{"start": make_pos(conv(a)), "end": make_pos(conv(b))}
                                   for a, b in ranges],
                    }
                results.append({
                    "rule_id": rid,
                    "start": make_pos(s),
                    "end": make_pos(e),
                    "match": text[s:e],
                    "captures": caps,
                })
                continue
            stack.extend(reversed(node.children))
    return results
