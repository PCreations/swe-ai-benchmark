"""Structure-aware pattern matching using tree-sitter."""
import itertools
import re

from tree_sitter import Language, Parser
import tree_sitter_cpp
import tree_sitter_javascript
import tree_sitter_python
import tree_sitter_rust
import tree_sitter_java
import tree_sitter_go
import tree_sitter_haskell

_LANG_MODULES = {
    "python": tree_sitter_python,
    "javascript": tree_sitter_javascript,
    "cpp": tree_sitter_cpp,
    "rust": tree_sitter_rust,
    "java": tree_sitter_java,
    "go": tree_sitter_go,
    "haskell": tree_sitter_haskell,
}
# Languages in which a lone metavariable inside an argument list / token tree
# may match a sequence of several elements.
_VARIADIC_LANGS = {"rust", "java", "go", "haskell"}
_VARIADIC_CONTAINERS = {"argument_list", "arguments", "token_tree"}
_PARSERS = {}

MV_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)(\?)?")
PH_RE = re.compile(r"^__MV(O?)_([A-Za-z0-9_]+)_VM__$")
ROOT_TYPES = {"module", "program", "translation_unit", "source_file", "haskell"}

# (prefix, suffix) wrappers tried in order for each language.
_WRAPPERS = {
    "python": [("", ""), ("def __mvw__():\n    ", "")],
    "javascript": [("", ""), ("", ";"), ("function __mvw__(){", "}"),
                   ("function __mvw__(){", ";}"), ("(", ")")],
    "cpp": [("", ""), ("", ";"), ("void __mvw__(){", "}"),
            ("void __mvw__(){", ";}"), ("class __mvw__{", "};")],
    "rust": [("", ""), ("", ";"), ("fn __mvw__(){", "}"),
             ("fn __mvw__(){", ";}"), ("impl __mvw__{", "}"),
             ("fn __mvw__(){let __mvw__ = ", ";}")],
    "java": [("", ""), ("", ";"),
             ("class __mvw__{void __mvw__(){", "}}"),
             ("class __mvw__{void __mvw__(){", ";}}"),
             ("class __mvw__{", "}"),
             ("class __mvw__{Object __mvw__ = ", ";}")],
    "go": [("", ""), ("package __mvw__\n", ""),
           ("package __mvw__\nfunc __mvw__(){\n", "\n}"),
           ("package __mvw__\nvar __mvw__ = ", "\n")],
    "haskell": [("", ""), ("__mvw__ = ", ""),
                ("__mvw__ = do\n  ", "\n")],
}


class _Span(object):
    """Pseudo-node covering a run of sibling nodes."""
    __slots__ = ("start_byte", "end_byte")

    def __init__(self, start, end):
        self.start_byte = start
        self.end_byte = end


class PatternError(Exception):
    pass


def get_parser(lang):
    p = _PARSERS.get(lang)
    if p is None:
        p = Parser(Language(_LANG_MODULES[lang].language()))
        _PARSERS[lang] = p
    return p


def _children(node):
    return [c for c in node.children if not c.is_extra and c.type != "comment"]


def _placeholder_info(node, src):
    if node.child_count > 1 and node.named_child_count != 1:
        return None
    m = PH_RE.match(src[node.start_byte:node.end_byte].decode("utf-8", "replace"))
    if not m:
        return None
    return "$" + m.group(2), bool(m.group(1))


def _substitute(pattern, drop_optional):
    """Replace metavariables by placeholder identifiers.

    drop_optional: dict name -> mode (None: keep, 'drop', 'drop_prev', 'drop_next')
    """
    out = []
    pos = 0
    for m in MV_RE.finditer(pattern):
        out.append(pattern[pos:m.start()])
        pos = m.end()
        if m.group(0) == "$$":
            out.append("$")
            continue
        name = m.group(1)
        if m.group(2):
            mode = drop_optional.get(name)
            if mode is None:
                out.append("__MVO_%s_VM__" % name)
            elif mode == "drop":
                pass
            elif mode == "drop_prev":
                prev = "".join(out)
                stripped = re.sub(r",\s*$", "", prev)
                if stripped == prev:
                    return None
                out = [stripped]
            elif mode == "drop_next":
                rest = pattern[pos:]
                mm = re.match(r"\s*,\s*", rest)
                if not mm:
                    return None
                pos += mm.end()
        else:
            out.append("__MV_%s_VM__" % name)
    out.append(pattern[pos:])
    return "".join(out)


def _has_error(node):
    return node.has_error


def _find_exact(node, start, end):
    """Deepest node whose byte range equals [start, end)."""
    best = None
    stack = [node]
    while stack:
        n = stack.pop()
        if n.start_byte == start and n.end_byte == end:
            best = n
        for c in n.children:
            if c.start_byte <= start and c.end_byte >= end:
                stack.append(c)
                break
    return best


class CompiledPattern(object):
    def __init__(self, root, src):
        self.root = root
        self.src = src


def compile_pattern(pattern, lang):
    """Return list of CompiledPattern variants for lang, or [] if unparsable."""
    optional = []
    for m in MV_RE.finditer(pattern):
        if m.group(0) != "$$" and m.group(2) and m.group(1) not in optional:
            optional.append(m.group(1))
    variants = []
    seen = set()
    modes = [None, "drop", "drop_prev", "drop_next"]
    for combo in itertools.product(modes, repeat=len(optional)):
        text = _substitute(pattern, dict(zip(optional, combo)))
        if text is None or text in seen:
            continue
        seen.add(text)
        cp = _parse_variant(text, lang)
        if cp is not None:
            variants.append(cp)
    return variants


def _parse_variant(text, lang):
    stripped = text.strip()
    if not stripped:
        return None
    parser = get_parser(lang)
    for pre, suf in _WRAPPERS[lang]:
        src = (pre + stripped + suf).encode("utf-8")
        tree = parser.parse(src)
        if _has_error(tree.root_node):
            continue
        start = len(pre.encode("utf-8"))
        end = start + len(stripped.encode("utf-8"))
        node = _find_exact(tree.root_node, start, end)
        if node is None:
            continue
        return CompiledPattern(node, src)
    return None


class Matcher(object):
    def __init__(self, pat, src, lang=None):
        self.variadic = lang in _VARIADIC_LANGS
        self.pat = pat
        self.psrc = pat.src
        self.src = src
        self._ph = {}

    def _placeholder(self, p):
        key = (p.start_byte, p.end_byte, p.type, p.child_count)
        r = self._ph.get(key, 0)
        if r == 0:
            r = _placeholder_info(p, self.psrc)
            self._ph[key] = r
        return r

    def match(self, snode):
        bindings = {}
        if self._match(self.pat.root, snode, bindings):
            return bindings
        return None

    def _text(self, n):
        return self.src[n.start_byte:n.end_byte]

    def _match(self, p, s, b):
        ph = self._placeholder(p)
        if ph is not None:
            name = ph[0]
            if not s.is_named:
                return False
            t = self._text(s)
            if name in b:
                if b[name][0] != t:
                    return False
                b[name][1].append(s)
            else:
                b[name] = (t, [s])
            return True
        if p.type != s.type:
            return False
        pch = _children(p)
        if not pch:
            if _children(s):
                return False
            return (self.psrc[p.start_byte:p.end_byte] == self._text(s))
        sch = _children(s)
        var = self.variadic and s.type in _VARIADIC_CONTAINERS
        return self._match_list(pch, 0, sch, 0, b, var)

    def _match_list(self, pch, i, sch, j, b, var=False):
        if i == len(pch):
            return j == len(sch)
        if j == len(sch):
            # allow an omitted trailing ';' (automatic semicolon insertion)
            return (i == len(pch) - 1 and not pch[i].is_named
                    and pch[i].type == ";")
        snap = _snapshot(b)
        if self._match(pch[i], sch[j], b) and \
                self._match_list(pch, i + 1, sch, j + 1, b, var):
            return True
        _restore(b, snap)
        if var and sch[j].type not in (",", ";"):
            ph = self._placeholder(pch[i])
            if ph is not None:
                name = ph[0]
                for k in range(j + 1, len(sch)):
                    last = sch[k]
                    if last.type in (",", ";") or (
                            not last.is_named and last.type in (")", "]", "}")
                            and k == len(sch) - 1):
                        continue
                    sp = _Span(sch[j].start_byte, last.end_byte)
                    t = self.src[sp.start_byte:sp.end_byte]
                    if name in b:
                        if b[name][0] != t:
                            continue
                        b[name][1].append(sp)
                    else:
                        b[name] = (t, [sp])
                    if self._match_list(pch, i + 1, sch, k + 1, b, var):
                        return True
                    _restore(b, snap)
        return False


def _snapshot(b):
    return {k: (v[0], len(v[1])) for k, v in b.items()}


def _restore(b, snap):
    for k in list(b.keys()):
        if k not in snap:
            del b[k]
        else:
            t, n = snap[k]
            del b[k][1][n:]


def find_matches(variants, tree, src, lang=None):
    """Yield (node, bindings) for outermost matches."""
    matchers = [Matcher(v, src, lang) for v in variants]
    root = tree.root_node
    stack = [root]
    while stack:
        n = stack.pop()
        found = None
        if n is not root or all(m.pat.root.type == root.type for m in matchers):
            for m in matchers:
                bnd = m.match(n)
                if bnd is not None:
                    found = bnd
                    break
        if found is not None:
            yield n, found
            continue
        stack.extend(reversed(n.children))
