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
        om = re.search(r"\s*(?:[=:+\-*/%<>&|^!~]+|\.|->|::)\s*$", pattern[:s])
        if om and not pm:
            opts.append((om.start(), e))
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
    kids = [c for c in node.children if not c.is_extra]
    # A trailing statement terminator is optional on both sides.
    if kids and not kids[-1].is_named and kids[-1].type == ";":
        kids = kids[:-1]
    return kids


_CPP_STMT_KW = re.compile(
    r"^\s*(?:return|break|continue|goto|if|else|for|while|do|switch|case|default|try|catch|"
    r"using|namespace|typedef|template|static_assert|co_return|co_yield)\b")


def _wrappers(lang, body="", strict=False):
    expr = []
    if lang == "cpp" and _CPP_STMT_KW.match(body):
        # Statements: never read them as expressions or class members.
        return [("", ""), ("", ";"), ("", "\n"), ("void __csw__() {\n", "\n}"),
                ("void __csw__() {\n", ";\n}")]
    if strict and lang == "cpp" and not body.rstrip().endswith((";", "}")) \
            and not body.lstrip().startswith("#") \
            and not re.search(r"[\w:]\s*<[^<>;]*>\s*[*&]*\s*[A-Za-z_]", body):
        # Prefer an expression reading: at statement level C++ parses e.g.
        # `a && b` or `a * b` as declarations.
        expr = [("void __csw__() {\n__csw_v__ = (", "\n);\n}")]
    if strict and lang == "javascript" and body.lstrip().startswith("{"):
        # Object literal rather than a block statement.
        expr = [("(", "\n)")]
    if lang == "go":
        # Go needs a line terminator after top-level declarations.
        return [("", ""), ("", "\n"), ("func __csw__() {\n", "\n}\n"),
                ("type __csw__ struct {\n", "\n}\n"),
                ("type __csw__ interface {\n", "\n}\n")]
    if lang == "rust":
        return [("", ""), ("fn __csw__() {\n", "\n}"),
                ("fn __csw__() {\n", ";\n}"),
                ("impl __csw__ {\n", "\n}"),
                ("struct __csw__ {\n", "\n}")]
    if lang == "java":
        return [("", ""),
                ("class __csw__ {\nvoid __csw__() {\n", "\n}\n}"),
                ("class __csw__ {\nvoid __csw__() {\n", ";\n}\n}"),
                ("class __csw__ {\n", "\n}"),
                ("class __csw__ {\nObject __csw__ = ", ";\n}"),
                ("class __csw__ {\n", "\nvoid __csw2__() {}\n}")]
    if lang == "haskell":
        return [("", ""), ("__csw__ = ", ""), ("__csw__ = do\n  ", "\n"),
                ("class __csw__ where\n  ", "\n")]
    if lang == "cpp":
        return expr + [("", ""), ("", ";"), ("", "\n"), ("void __csw__() {\n", "\n}"), ("void __csw__() {\n", ";\n}"),
                ("class __csw__ {\n", "\n};"), ("class __csw__ {\n", ";\n};")]
    if lang == "javascript":
        return expr + [("", ""), ("function __csw__() {\n", "\n}"), ("class __csw__ {\n", "\n}")]
    return [("", ""), ("def __csw__():\n    ", "\n"), ("class __csw__:\n    ", "\n")]


def _is_semi(node):
    return not node.is_named and node.type == ";"


def _find_sequence(tree, start, end):
    """Find a run of >= 2 sibling nodes spanning exactly [start, end)."""
    stack = [tree.root_node]
    while stack:
        n = stack.pop()
        if n.start_byte <= start and n.end_byte >= end:
            kids = [c for c in n.children if not c.is_extra]
            first = last = None
            for i, c in enumerate(kids):
                if c.start_byte == start and first is None:
                    first = i
                if c.end_byte == end:
                    last = i
            if first is not None and last is not None and last > first:
                run = [c for c in kids[first:last + 1] if not _is_semi(c)]
                if not run or not all(c.is_named for c in run):
                    return None
                if len(run) == 1:
                    return _find_root(tree, run[0].start_byte, run[0].end_byte)
                return run
            stack.extend(reversed(n.children))
    return None


def _find_root(tree, start, end):
    """Find the outermost node spanning exactly [start, end), then descend."""
    found = None
    stack = [tree.root_node]
    while stack:
        n = stack.pop()
        if n.start_byte <= start and n.end_byte >= end:
            if n.start_byte == start and n.end_byte == end and n.type not in (
                "module", "program", "translation_unit", "source_file",
                "haskell", "declarations"):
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


def compile_pattern(pattern, lang, allow_loose=False):
    """Return list of compiled pattern roots (one per variant) or None if invalid.

    Each entry is (root, src) for a single-node pattern or (list_of_nodes, src)
    for a sequence of sibling statements.
    """
    roots = _compile(pattern, lang, strict=True)
    if not roots and allow_loose:
        roots = _compile(pattern, lang, strict=False)
    return roots or None


def _body_candidates(body, lang):
    if lang in ("cpp", "java"):
        # `{ $S }` - supply the statement terminator C++ requires.  Prefer the
        # block reading; fall back to the literal text (e.g. `{ a, b }`
        # initializer lists) when that does not parse.
        fixed = re.sub(r"([\w)\]\"'])(\s*)\}", r"\1;\2}", body)
        if fixed != body:
            yield fixed
    yield body


def _compile(pattern, lang, strict):
    roots = []
    for variant in _variants(pattern):
        sub, _ = _substitute(variant)
        body = sub.strip()
        if not body:
            continue
        for cand in _body_candidates(body, lang):
            hit = _compile_body(cand, lang, strict)
            if hit is not None:
                roots.append(hit)
                break
    return roots


def _compile_body(body, lang, strict):
    parser = get_parser(lang)
    if True:
        for pre, post in _wrappers(lang, body, strict):
            if (lang == "python" or (lang == "haskell" and pre.endswith("\n  "))) \
                    and pre and "\n" in body:
                inner = body.replace("\n", "\n" + ("    " if lang == "python" else "  "))
            else:
                inner = body
            src = (pre + inner + post).encode("utf-8")
            tree = parser.parse(src)
            if strict and tree.root_node.has_error:
                continue
            s = len(pre.encode("utf-8"))
            e = s + len(inner.encode("utf-8"))
            root = _find_root(tree, s, e)
            if (root is None or not root.is_named) and post[:1] in (";", "\n"):
                # the wrapper supplied the statement terminator / line end
                alt = _find_root(tree, s, e + 1)
                if alt is not None:
                    root = alt
            if root is None:
                seq = _find_sequence(tree, s, e)
                if seq is None:
                    continue
                root = seq
            return (root, src)
    return None


def _placeholder_name(node, src):
    if node.end_byte - node.start_byte > 200:
        return None
    m = PLACEHOLDER_RE.match(src[node.start_byte:node.end_byte].decode("utf-8"))
    return m.group(1) if m else None


def _stmt_placeholder_name(node, src):
    """Name of a metavariable used on its own as a statement (`$S` / `$S;`)."""
    if node.type != "expression_statement":
        return None
    kids = [c for c in _significant_children(node)]
    if len(kids) != 1:
        return None
    return _placeholder_name(kids[0], src)


def _match(p, psrc, s, ssrc, binds):
    name = _stmt_placeholder_name(p, psrc)
    if name is not None and s.is_named and s.type != p.type:
        # A statement metavariable matches any single statement.
        text = ssrc[s.start_byte:s.end_byte]
        prev = binds.get(name)
        if prev is not None and prev[0] != text:
            return False
        if prev is None:
            binds[name] = (text, [s])
        else:
            prev[1].append(s)
        return True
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
    if p.type == "function_declarator" and s.type in ("init_declarator", "identifier"):
        vex = _match_vexing(p, psrc, s, ssrc, binds)
        if vex is not None:
            return vex
    if p.type != s.type or p.is_named != s.is_named:
        return False
    pk = _significant_children(p)
    sk = _significant_children(s)
    if not pk:
        if sk:
            return False
        return psrc[p.start_byte:p.end_byte] == ssrc[s.start_byte:s.end_byte]
    if len(pk) == len(sk):
        trial = _copy_binds(binds)
        if all(_match(a, psrc, b, ssrc, trial) for a, b in zip(pk, sk)):
            binds.clear()
            binds.update(trial)
            return True
    if not VARIADIC or len(sk) <= len(pk):
        return False
    if not any(_placeholder_name(c, psrc) is not None for c in pk):
        return False
    trial = _copy_binds(binds)
    if _match_list(pk, 0, psrc, sk, 0, ssrc, trial):
        binds.clear()
        binds.update(trial)
        return True
    return False


VARIADIC = False
_SEPARATORS = (",", ";")


def _copy_binds(binds):
    return dict((k, (v[0], list(v[1]))) for k, v in binds.items())


def _match_list(pk, i, psrc, sk, j, ssrc, binds):
    """Match pattern children pk[i:] against code children sk[j:], letting a
    metavariable absorb a run of one or more consecutive siblings."""
    if i == len(pk):
        return j == len(sk)
    if j == len(sk):
        return False
    p = pk[i]
    name = _placeholder_name(p, psrc)
    if name is None:
        trial = _copy_binds(binds)
        if _match(p, psrc, sk[j], ssrc, trial) and \
                _match_list(pk, i + 1, psrc, sk, j + 1, ssrc, trial):
            binds.clear()
            binds.update(trial)
            return True
        return False
    max_k = len(sk) - j - (len(pk) - i - 1)
    for k in range(1, max_k + 1):
        run = sk[j:j + k]
        if not run[0].is_named and run[0].type in _SEPARATORS:
            break
        if not run[-1].is_named and run[-1].type in _SEPARATORS:
            continue
        if k == 1:
            trial = _copy_binds(binds)
            if not _match(p, psrc, run[0], ssrc, trial):
                continue
        else:
            if any(not c.is_named and c.type in ("(", ")", "[", "]", "{", "}")
                   for c in (run[0], run[-1])):
                continue
            text = ssrc[run[0].start_byte:run[-1].end_byte]
            trial = _copy_binds(binds)
            prev = trial.get(name)
            if prev is not None and prev[0] != text:
                continue
            node = Span(run)
            if prev is None:
                trial[name] = (text, [node])
            else:
                prev[1].append(node)
        if _match_list(pk, i + 1, psrc, sk, j + k, ssrc, trial):
            binds.clear()
            binds.update(trial)
            return True
    return False


def _match_vexing(p, psrc, s, ssrc, binds):
    """C++ "most vexing parse": a pattern `T $V($A)` parses as a function
    declarator, while code `T v(10);` is a variable with constructor args."""
    pk = [c for c in p.children if not c.is_extra]
    if len(pk) != 2 or pk[1].type != "parameter_list":
        return None
    params = [c for c in pk[1].children if c.is_named and not c.is_extra]
    names = []
    for prm in params:
        nm = _placeholder_name(prm, psrc)
        if nm is None:
            return None
        names.append(prm)
    if s.type == "identifier":
        if params:
            return None
        return _match(pk[0], psrc, s, ssrc, binds)
    sk = [c for c in s.children if not c.is_extra]
    if len(sk) != 2 or sk[1].type != "argument_list":
        return None
    args = [c for c in sk[1].children if c.is_named and not c.is_extra]
    if len(args) != len(params):
        return False
    trial = dict((k, (v[0], list(v[1]))) for k, v in binds.items())
    if not _match(pk[0], psrc, sk[0], ssrc, trial):
        return False
    for a, b in zip(params, args):
        if not _match(a, psrc, b, ssrc, trial):
            return False
    binds.clear()
    binds.update(trial)
    return True


class Span(object):
    """Byte span covering a run of sibling nodes."""

    def __init__(self, nodes):
        self.start_byte = nodes[0].start_byte
        self.end_byte = nodes[-1].end_byte


def _match_seq(pnodes, psrc, snodes, ssrc, binds):
    if len(pnodes) != len(snodes):
        return False
    for a, b in zip(pnodes, snodes):
        if not _match(a, psrc, b, ssrc, binds):
            return False
    return True


VARIADIC_LANGS = {"rust", "java", "go", "haskell"}


def find_matches(roots, tree, ssrc, lang=None):
    """Yield (node_or_span, binds) for non-overlapping matches in pre-order."""
    global VARIADIC
    VARIADIC = lang in VARIADIC_LANGS
    singles = [(r, s) for r, s in roots if not isinstance(r, list)]
    seqs = [(r, s) for r, s in roots if isinstance(r, list)]
    stack = [tree.root_node]
    while stack:
        n = stack.pop()
        matched = None
        for proot, psrc in (singles if n.parent is not None else ()):
            binds = {}
            if _match(proot, psrc, n, ssrc, binds):
                matched = binds
                break
        if matched is not None:
            yield n, matched
            continue
        children = list(n.children)
        if seqs and children:
            kids = [c for c in children if not c.is_extra and not _is_semi(c)]
            consumed = set()
            i = 0
            while i < len(kids):
                hit = None
                for pnodes, psrc in seqs:
                    k = len(pnodes)
                    if i + k > len(kids):
                        continue
                    binds = {}
                    if _match_seq(pnodes, psrc, kids[i:i + k], ssrc, binds):
                        hit = (k, binds)
                        break
                if hit is not None:
                    k, binds = hit
                    yield Span(kids[i:i + k]), binds
                    for c in kids[i:i + k]:
                        consumed.add(c.id)
                    i += k
                else:
                    i += 1
            children = [c for c in children if c.id not in consumed]
        stack.extend(reversed(children))
