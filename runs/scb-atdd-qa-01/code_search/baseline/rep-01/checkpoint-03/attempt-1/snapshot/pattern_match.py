"""Structure-aware pattern matching with metavariables, built on tree-sitter."""
import itertools
import re

_PARSERS = {}

MV_TOKEN_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)(\??)")
PLACEHOLDER_PREFIX = "__CSMV_"
PLACEHOLDER_RE = re.compile(r"^" + PLACEHOLDER_PREFIX + r"([A-Za-z0-9_]+?)__$")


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


def _substitute(pattern):
    """Replace metavariables with identifier placeholders and `$$` with `$`."""
    optional = set()

    def repl(m):
        if m.group(0) == "$$":
            return "$"
        name = m.group(1)
        if m.group(2):
            optional.add(name)
        return PLACEHOLDER_PREFIX + name + "__"

    return MV_TOKEN_RE.sub(repl, pattern), optional


def _variants(pattern):
    """Yield pattern texts with optional metavariables present or removed."""
    opt_spans = [m for m in MV_TOKEN_RE.finditer(pattern) if m.group(0) != "$$" and m.group(2)]
    if not opt_spans:
        return [pattern]
    results = []
    seen = set()
    # each optional occurrence: keep, remove with preceding comma, with following comma, bare
    choices = []
    for m in opt_spans:
        s, e = m.start(), m.end()
        opts = [None]
        pm = re.search(r",\s*$", pattern[:s])
        if pm:
            opts.append((pm.start(), e))
        fm = re.match(r"\s*,\s*", pattern[e:])
        if fm:
            opts.append((s, e + fm.end()))
        opts.append((s, e))
        choices.append(opts)
    combos = sorted(itertools.product(*choices), key=lambda c: sum(1 for x in c if x is not None))
    for combo in combos:
        cuts = sorted([c for c in combo if c is not None])
        ok = True
        for a, b in zip(cuts, cuts[1:]):
            if a[1] > b[0]:
                ok = False
        if not ok:
            continue
        out = []
        last = 0
        for s, e in cuts:
            out.append(pattern[last:s])
            last = e
        out.append(pattern[last:])
        text = "".join(out)
        if text not in seen:
            seen.add(text)
            results.append(text)
    return results


def _significant_children(node):
    return [c for c in node.children if not c.is_extra]


def _wrappers(lang):
    if lang == "cpp":
        return [("", ""), ("", ";"), ("void __csw__() {\n", "\n}"), ("void __csw__() {\n", ";\n}"),
                ("class __csw__ {\n", "\n};"), ("class __csw__ {\n", ";\n};")]
    if lang == "javascript":
        return [("", ""), ("function __csw__() {\n", "\n}"), ("class __csw__ {\n", "\n}")]
    return [("", ""), ("def __csw__():\n    ", "\n"), ("class __csw__:\n    ", "\n")]


def _find_root(tree, start, end):
    """Find the outermost node spanning exactly [start, end), then descend."""
    found = None
    stack = [tree.root_node]
    while stack:
        n = stack.pop()
        if n.start_byte <= start and n.end_byte >= end:
            if n.start_byte == start and n.end_byte == end and n.type not in (
                "module", "program", "translation_unit"):
                found = n
                break
            stack.extend(reversed(n.children))
    if found is None:
        return None
    while True:
        kids = [c for c in found.children if c.is_named and not c.is_extra]
        if len(kids) == 1 and kids[0].start_byte == found.start_byte and kids[0].end_byte == found.end_byte:
            found = kids[0]
        else:
            break
    return found


def compile_pattern(pattern, lang):
    """Return list of compiled pattern roots (one per variant) or None if invalid."""
    parser = get_parser(lang)
    roots = []
    for variant in _variants(pattern):
        sub, _ = _substitute(variant)
        body = sub.strip()
        if not body:
            continue
        for pre, post in _wrappers(lang):
            if lang == "python" and pre and "\n" in body:
                inner = body.replace("\n", "\n    ")
            else:
                inner = body
            src = (pre + inner + post).encode("utf-8")
            tree = parser.parse(src)
            if tree.root_node.has_error:
                continue
            s = len(pre.encode("utf-8"))
            e = s + len(inner.encode("utf-8"))
            root = _find_root(tree, s, e)
            if root is None:
                continue
            roots.append((root, src))
            break
    return roots or None


def _placeholder_name(node, src):
    if node.end_byte - node.start_byte > 200:
        return None
    m = PLACEHOLDER_RE.match(src[node.start_byte:node.end_byte].decode("utf-8"))
    return m.group(1) if m else None


def _match(p, psrc, s, ssrc, binds):
    name = _placeholder_name(p, psrc)
    if name is not None:
        if not s.is_named:
            return False
        text = ssrc[s.start_byte:s.end_byte]
        prev = binds.get(name)
        if prev is not None and prev[0] != text:
            return False
        if prev is None:
            binds[name] = (text, [s])
        else:
            prev[1].append(s)
        return True
    if p.type != s.type or p.is_named != s.is_named:
        return False
    pk = _significant_children(p)
    sk = _significant_children(s)
    if not pk:
        if sk:
            return False
        return psrc[p.start_byte:p.end_byte] == ssrc[s.start_byte:s.end_byte]
    if len(pk) != len(sk):
        return False
    for a, b in zip(pk, sk):
        if not _match(a, psrc, b, ssrc, binds):
            return False
    return True


def find_matches(roots, tree, ssrc):
    """Yield (node, binds) for non-overlapping matches in pre-order."""
    stack = [tree.root_node]
    while stack:
        n = stack.pop()
        matched = None
        for proot, psrc in roots:
            binds = {}
            if _match(proot, psrc, n, ssrc, binds):
                matched = binds
                break
        if matched is not None:
            yield n, matched
            continue
        stack.extend(reversed(n.children))
