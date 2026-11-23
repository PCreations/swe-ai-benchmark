"""Structure-aware pattern matching with metavariables (tree-sitter based)."""
import itertools
import re

_PARSERS = {}
MV_PREFIX = "zmv__"
MV_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)(\?)?")
PLACEHOLDER_RE = re.compile(r"^" + MV_PREFIX + r"(O_)?([A-Za-z0-9_]+)$")
INNER_MV_RE = re.compile(MV_PREFIX.encode() + rb"(O_)?([A-Za-z0-9_]+)")
ROOT_TYPES = {"module", "program", "translation_unit", "source_file", "haskell",
              "declarations"}
NEW_LANGS = {"rust", "java", "go", "haskell"}
# arguments-like nodes whose sole metavariable may match several elements
VARIADIC_TYPES = {"argument_list", "arguments", "token_tree"}
_GRAMMARS = {
    "python": "tree_sitter_python", "javascript": "tree_sitter_javascript",
    "cpp": "tree_sitter_cpp", "rust": "tree_sitter_rust", "java": "tree_sitter_java",
    "go": "tree_sitter_go", "haskell": "tree_sitter_haskell",
}
# statement wrappers: (prefix, suffix)
_WRAP = {
    "javascript": ("async function zmv_wrap__() {\n", "\n}"),
    "cpp": ("void zmv_wrap__() {\n", "\n}"),
    "rust": ("fn zmv_wrap__() {\n", "\n}"),
    "java": ("class zmv_wrap__ { void zmv_wrap__() {\n", "\n} }"),
    "go": ("func zmv_wrap__() {\n", "\n}"),
}
# expression-context wrappers: (prefix, suffix, parenthesized node type)
_EXPR_WRAP = {
    "python": ("zmv_wrap__ = ", "\n", "parenthesized_expression"),
    "javascript": ("zmv_wrap__ = ", ";", "parenthesized_expression"),
    "cpp": ("auto zmv_wrap__ = ", ";", "parenthesized_expression"),
    "rust": ("fn zmv_wrap__() { let zmv_wrap__ = ", "; }", "parenthesized_expression"),
    "java": ("class zmv_wrap__ { Object zmv_wrap__ = ", "; }", "parenthesized_expression"),
    "go": ("var zmv_wrap__ = ", "\n", "parenthesized_expression"),
    "haskell": ("zmv_wrap__ = ", "\n", "parens"),
}


class PatternError(Exception):
    pass


def get_parser(lang):
    if lang not in _PARSERS:
        import importlib
        from tree_sitter import Language, Parser
        mod = importlib.import_module(_GRAMMARS[lang])
        _PARSERS[lang] = Parser(Language(mod.language()))
    return _PARSERS[lang]


def parser_available(lang):
    """True if the tree-sitter grammar for lang can be loaded."""
    try:
        get_parser(lang)
        return True
    except Exception:
        return False


def _is_comment(node):
    return "comment" in node.type


def children_of(node):
    return [c for c in node.children
            if not _is_comment(c) and not c.is_missing and c.end_byte > c.start_byte
            and not (c.type == ";" and not c.is_named)]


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


_PREV_SEP_RE = re.compile(r"\s*(?:,|=|:|->|\.|[-+*/%&|^<>!]=?|&&|\|\||<<|>>)\s*$")
_NEXT_SEP_RE = re.compile(r"\s*(?:,|=|:)\s*")


def _render(parts, omit):
    """Render parts to a list of candidate texts; optional metavariables whose
    index is in omit are removed together with an adjacent separator (comma,
    '=', ':' or operator) when possible, or on their own."""
    texts = [""]
    for idx, p in enumerate(parts):
        if isinstance(p, tuple):
            if idx in omit:
                new = []
                for t in texts:
                    m = re.search(r",\s*$", t)
                    if m:
                        new.append(t[:m.start()])
                    m = _PREV_SEP_RE.search(t)
                    if m:
                        new.append(t[:m.start()])
                    new.append(t + "\x00")  # marker: strip following separator
                    new.append(t)
                texts = new
                continue
            frag = MV_PREFIX + ("O_" if p[2] else "") + p[1]
            texts = [t + frag for t in texts]
        else:
            new = []
            for t in texts:
                if t.endswith("\x00"):
                    t = t[:-1]
                    m = _NEXT_SEP_RE.match(p)
                    if m:
                        new.append(t + p[m.end():])
                    else:
                        new.append(t + p)
                else:
                    new.append(t + p)
            texts = new
    out = []
    for t in texts:
        t = t.replace("\x00", "")
        if t not in out:
            out.append(t)
    return out


def _has_error(node):
    return node.has_error


def _unwrap(node, keep_stmt):
    while True:
        kids = children_of(node)
        named = [c for c in kids if c.is_named]
        if node.type in ROOT_TYPES and len(kids) == 1:
            node = kids[0]
            continue
        if node.type in ("top_splice", "exp") and len(named) == 1 and len(kids) == 1:
            node = named[0]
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


def _parse_variant(lang, text, allow_errors=False):
    """Return a list of PatNodes (a statement sequence; usually length 1)."""
    parser = get_parser(lang)
    stripped = text.strip()
    keep_stmt = stripped.endswith(";")
    candidates = [(stripped, "raw")]
    if not keep_stmt and lang not in ("python", "haskell"):
        candidates.append((stripped + ";", "raw"))
    if lang == "python":
        body = "\n".join("    " + l for l in stripped.split("\n"))
        candidates.append(("def zmv_wrap__():\n" + body + "\n", "wrap"))
    elif lang in _WRAP:
        pre, suf = _WRAP[lang]
        wraps = [(pre + stripped + suf, "wrap")]
        if lang != "go":
            wraps.append((pre + stripped + ";" + suf, "wrap"))
        if lang == "go":
            # Go statements are only valid inside function bodies; top-level
            # parses misread calls as type conversions
            candidates = wraps + candidates
        else:
            candidates.extend(wraps)
    if lang not in ("python", "haskell", "go"):
        # metavariables used as statements inside braces without a trailing
        # ';' (e.g. `if ($C) { $B }`) -- valid JS via ASI, but not C++
        semi = re.sub(r"(" + MV_PREFIX + r"\w+)(\s*)\}", r"\1;\2}", stripped)
        if semi != stripped:
            candidates.append((semi, "raw"))
            candidates.append((semi + ";", "raw"))
            pre, suf = _WRAP[lang]
            candidates.append((pre + semi + suf, "wrap"))
            if lang != "javascript":
                candidates.append((pre + semi + ";" + suf, "wrap"))
    alternatives = []
    for src, mode in candidates:
        data = src.encode("utf-8")
        tree = parser.parse(data)
        root = tree.root_node
        if _has_error(root) and not allow_errors:
            continue
        if mode == "wrap":
            body = _find_compound_body(root)
            if body is None:
                continue
            kids = [c for c in children_of(body) if c.is_named]
        else:
            kids = children_of(root)
            while len(kids) == 1 and kids[0].type == "declarations":
                kids = children_of(kids[0])
            if len(kids) == 1:
                kids = [_unwrap(root, keep_stmt)]
        if not kids:
            continue
        if len(kids) == 1:
            kids = [_unwrap(kids[0], keep_stmt)]
        alternatives.append([PatNode.build(k, data, lang) for k in kids])
        break
    if not keep_stmt and not allow_errors:
        # expression-context interpretation (e.g. `$A * $B` in C++ would
        # otherwise be parsed as a pointer declaration)
        pre, suf, ptype = _EXPR_WRAP[lang]
        src = pre + "(" + stripped + ")" + suf
        data = src.encode("utf-8")
        root = parser.parse(data).root_node
        if not _has_error(root):
            pstart = len(pre.encode("utf-8"))
            pend = len(data) - len(suf.encode("utf-8"))
            paren = _find_span(root, ptype, pstart, pend)
            if paren is not None:
                inner = [c for c in children_of(paren) if c.is_named]
                if len(inner) == 1:
                    alternatives.append([PatNode.build(inner[0], data, lang)])
    return alternatives


def _find_type(root, typ):
    stack = [root]
    while stack:
        n = stack.pop()
        if n.type == typ:
            return n
        stack.extend(reversed(n.children))
    return None


def _find_span(root, typ, start, end):
    stack = [root]
    while stack:
        n = stack.pop()
        if n.type == typ and n.start_byte == start and n.end_byte == end:
            return n
        stack.extend(reversed(n.children))
    return None


def dump(p):
    if p.mv:
        return p.mv + ("?" if p.optional else "")
    if not p.children:
        return p.type + ":" + p.text.decode("utf-8", "replace")
    return "(" + p.type + " " + " ".join(dump(c) for c in p.children) + ")"


class PatNode(object):
    __slots__ = ("type", "named", "text", "children", "mv", "optional", "stmt_mv",
                 "leaf_re", "leaf_names", "variadic")

    @classmethod
    def build(cls, node, data, lang=None):
        self = cls()
        self.variadic = None
        self.type = node.type
        self.named = node.is_named
        self.text = data[node.start_byte:node.end_byte]
        self.mv = None
        self.optional = False
        self.stmt_mv = None
        self.leaf_re = None
        self.leaf_names = None
        m = PLACEHOLDER_RE.match(self.text.decode("utf-8"))
        if m:
            self.mv = "$" + m.group(2)
            self.optional = bool(m.group(1))
            self.children = []
        else:
            self.children = [PatNode.build(c, data, lang) for c in children_of(node)]
            if (lang in NEW_LANGS and self.type in VARIADIC_TYPES
                    and len(self.children) == 3 and self.children[1].mv is not None
                    and not self.children[0].named and not self.children[2].named):
                self.variadic = self.children[1]
            if not self.children and MV_PREFIX.encode() in self.text:
                # metavariables embedded inside a single token (e.g. <$X>)
                names = []
                rx = []
                pos = 0
                for mm in INNER_MV_RE.finditer(self.text):
                    rx.append(re.escape(self.text[pos:mm.start()]))
                    name = "$" + mm.group(2).decode("utf-8")
                    names.append(name)
                    rx.append(b"(.+?)")
                    pos = mm.end()
                rx.append(re.escape(self.text[pos:]))
                self.leaf_re = re.compile(b"".join(rx), re.S)
                self.leaf_names = names
            # a statement consisting solely of a metavariable matches any statement
            if (self.type == "expression_statement" and len(self.children) == 1
                    and self.children[0].mv is not None):
                self.stmt_mv = self.children[0]
        return self


def compile_pattern(pattern, languages):
    """Return {lang: [variants]} where each variant is a list of PatNodes;
    raises PatternError if the pattern cannot be used for any language."""
    parts = _tokenize(pattern)
    opt_idx = [i for i, p in enumerate(parts) if isinstance(p, tuple) and p[2]]
    if len(opt_idx) > 8:
        raise PatternError("too many optional metavariables")
    omit_sets = []
    for r in range(len(opt_idx) + 1):
        for combo in itertools.combinations(opt_idx, r):
            omit_sets.append(set(combo))
    languages = [l for l in languages if parser_available(l)]
    strict = _compile_langs(parts, omit_sets, languages, False)
    # error-tolerant fallback: the original languages (cpp/javascript/python)
    # keep their own fallback, independent of the (lenient) newer grammars;
    # the newer languages only fall back when nothing parsed cleanly at all
    old = [l for l in languages if l not in NEW_LANGS]
    new = [l for l in languages if l in NEW_LANGS]
    fallback = []
    if old and not any(l in strict for l in old):
        fallback.extend(old)
    if new and not strict:
        fallback.extend(new)
    if fallback:
        strict.update(_compile_langs(parts, omit_sets, fallback, True))
    if strict:
        return strict
    if not languages:
        return {}
    raise PatternError("pattern is not valid code in any target language")


def _compile_langs(parts, omit_sets, languages, allow_errors):
    if True:
        result = {}
        for lang in languages:
            variants = []
            seen = set()
            parsed_ok = {}
            for omit in omit_sets:
                found_any = False
                for text in _render(parts, omit):
                    if found_any and omit:
                        break
                    if not text.strip():
                        continue
                    if text in parsed_ok:
                        found_any = found_any or parsed_ok[text]
                        continue
                    try:
                        alts = _parse_variant(lang, text, allow_errors)
                    except (ValueError, UnicodeError, RecursionError):
                        alts = []
                    parsed_ok[text] = bool(alts)
                    if omit:
                        # dropping an optional metavariable must not degrade the
                        # pattern into a lone metavariable (matching anything)
                        alts = [a for a in alts if not (len(a) == 1 and (
                            a[0].mv is not None or a[0].stmt_mv is not None))]
                        parsed_ok[text] = bool(alts)
                    for alt in alts:
                        found_any = True
                        key = " ; ".join(dump(x) for x in alt)
                        if key not in seen:
                            seen.add(key)
                            variants.append(alt)
            if variants:
                result[lang] = variants
        return result


def _trim_end(data, start, end):
    """Exclude trailing whitespace/newlines (e.g. preprocessor nodes)."""
    while end > start and data[end - 1:end] in (b"\n", b" ", b"\t", b"\r"):
        end -= 1
    return end


def _match(p, t, data, binds):
    """Match PatNode p against tree-sitter node t. Returns new binds or None."""
    if p.mv is not None:
        if not t.is_named:
            return None
        end = _trim_end(data, t.start_byte, t.end_byte)
        text = data[t.start_byte:end]
        prev = binds.get(p.mv)
        if prev is not None:
            if prev[0] != text:
                return None
            nb = dict(binds)
            nb[p.mv] = (prev[0], prev[1] + [(t.start_byte, end)])
            return nb
        nb = dict(binds)
        nb[p.mv] = (text, [(t.start_byte, end)])
        return nb
    if p.stmt_mv is not None and t.type != p.type and t.is_named and (
            "statement" in t.type or "declaration" in t.type or "definition" in t.type):
        return _match(p.stmt_mv, t, data, binds)
    if p.type != t.type and not (
            p.type == "assignment_expression"
            and t.type in ("init_declarator", "variable_declarator")):
        return None
    tkids = children_of(t)
    if not p.children:
        if tkids:
            return None
        if p.leaf_re is not None:
            m = p.leaf_re.fullmatch(data, t.start_byte, t.end_byte)
            if m is None:
                return None
            nb = dict(binds)
            for gi, name in enumerate(p.leaf_names, 1):
                a, b = m.span(gi)
                text = data[a:b]
                prev = nb.get(name)
                if prev is not None:
                    if prev[0] != text:
                        return None
                    nb[name] = (prev[0], prev[1] + [(a, b)])
                else:
                    nb[name] = (text, [(a, b)])
            return nb
        if data[t.start_byte:t.end_byte] != p.text:
            return None
        return binds
    if p.variadic is not None and len(tkids) >= 3:
        if (tkids[0].is_named or tkids[-1].is_named
                or data[tkids[0].start_byte:tkids[0].end_byte] != p.children[0].text
                or data[tkids[-1].start_byte:tkids[-1].end_byte] != p.children[2].text):
            return None
        sb = tkids[1].start_byte
        eb = _trim_end(data, sb, tkids[-2].end_byte)
        text = data[sb:eb]
        name = p.variadic.mv
        prev = binds.get(name)
        nb = dict(binds)
        if prev is not None:
            if prev[0] != text:
                return None
            nb[name] = (prev[0], prev[1] + [(sb, eb)])
        else:
            nb[name] = (text, [(sb, eb)])
        return nb
    if len(tkids) != len(p.children):
        return None
    for pc, tc in zip(p.children, tkids):
        binds = _match(pc, tc, data, binds)
        if binds is None:
            return None
    return binds


_ATOM_TYPES = {"token_tree", "string_literal", "raw_string_literal", "char_literal",
               "arguments", "array_expression", "tuple_expression",
               "parenthesized_expression", "block"}


def _atoms(p, out):
    """Flatten a pattern into the token-level atoms seen inside Rust macro
    token trees (where code is not parsed into expressions)."""
    if p.mv is not None or not p.children or p.type in _ATOM_TYPES:
        out.append(p)
    else:
        for c in p.children:
            _atoms(c, out)
    return out


_DELIMITED = {"arguments", "array_expression", "tuple_expression",
              "parenthesized_expression", "block", "index_expression"}


def _match_atom(a, t, data, binds):
    if a.mv is not None:
        return _match(a, t, data, binds)
    if not a.children and a.leaf_re is None:
        if children_of(t) or data[t.start_byte:t.end_byte] != a.text:
            return None
        return binds
    if t.type == "token_tree" and a.type in _DELIMITED:
        tk = children_of(t)
        if a.variadic is not None and len(tk) >= 3:
            if (data[tk[0].start_byte:tk[0].end_byte] != a.children[0].text
                    or data[tk[-1].start_byte:tk[-1].end_byte] != a.children[2].text):
                return None
            sb = tk[1].start_byte
            eb = _trim_end(data, sb, tk[-2].end_byte)
            text = data[sb:eb]
            prev = binds.get(a.variadic.mv)
            nb = dict(binds)
            if prev is not None:
                if prev[0] != text:
                    return None
                nb[a.variadic.mv] = (prev[0], prev[1] + [(sb, eb)])
            else:
                nb[a.variadic.mv] = (text, [(sb, eb)])
            return nb
        ak = []
        for c in a.children:
            _atoms(c, ak)
        if len(ak) != len(tk):
            return None
        for x, y in zip(ak, tk):
            binds = _match_atom(x, y, data, binds)
            if binds is None:
                return None
        return binds
    return _match(a, t, data, binds)


def _match_token_tree(node, variants, data, order, cache):
    """Token-sequence matching inside a Rust token tree (macro arguments and
    macro_rules bodies)."""
    kids = children_of(node)
    if len(kids) < 2:
        return []
    kids = kids[1:-1]  # drop delimiters
    out = []
    for v in variants:
        if len(v) != 1:
            continue
        key = id(v[0])
        atoms = cache.get(key)
        if atoms is None:
            atoms = cache[key] = (_atoms(v[0], []), v[0])
        atoms = atoms[0]
        if len(atoms) < 2:
            continue
        for i in range(len(kids) - len(atoms) + 1):
            binds = {}
            for a, t in zip(atoms, kids[i:i + len(atoms)]):
                binds = _match_atom(a, t, data, binds)
                if binds is None:
                    break
            if binds is not None:
                last = kids[i + len(atoms) - 1]
                out.append((kids[i].start_byte,
                            _trim_end(data, kids[i].start_byte, last.end_byte),
                            order, binds))
        if out:
            break
    return out


def search_patterns(text, lang, rules, make_pos, parse_data=None):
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

    tree = get_parser(lang).parse(parse_data if parse_data is not None else data)
    root = tree.root_node
    results = []
    atom_cache = {}
    for rid, variants in rules:
        found = []  # (start_byte, end_byte, order, binds)
        order = 0
        stack = [root]
        while stack:
            node = stack.pop()
            order += 1
            if node.end_byte > node.start_byte and not node.is_missing:
                for v in variants:
                    if len(v) != 1:
                        continue
                    if v[0].mv is not None and node.type in ROOT_TYPES:
                        continue
                    binds = _match(v[0], node, data, {})
                    if binds is not None:
                        found.append((node.start_byte, _trim_end(data, node.start_byte,
                                                                 node.end_byte), order, binds))
                        break
                seqs = [v for v in variants if len(v) > 1]
                if seqs:
                    kids = children_of(node)
                    for i in range(len(kids)):
                        for v in seqs:
                            if i + len(v) > len(kids):
                                continue
                            binds = {}
                            for pc, tc in zip(v, kids[i:i + len(v)]):
                                binds = _match(pc, tc, data, binds)
                                if binds is None:
                                    break
                            if binds is not None:
                                found.append((kids[i].start_byte, _trim_end(
                                    data, kids[i].start_byte,
                                    kids[i + len(v) - 1].end_byte), order, binds))
                                break
                if lang == "rust" and node.type == "token_tree":
                    found.extend(_match_token_tree(node, variants, data, order,
                                                   atom_cache))
            stack.extend(reversed(node.children))
        # keep only outermost matches (drop matches contained in another one)
        found.sort(key=lambda f: (f[0], -f[1], f[2]))
        kept = []
        max_end = -1
        for f in found:
            if f[1] <= max_end:
                continue
            kept.append(f)
            max_end = max(max_end, f[1])
        for sb, eb, _, binds in kept:
            s, e = conv(sb), conv(eb)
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
    return results
