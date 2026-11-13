#!/usr/bin/env python3
"""Basic LaTeX-to-Markdown converter (KaTeX-compatible output)."""
import argparse
import os
import re
import sys


def remove_comments(text):
    out_lines = []
    for line in text.split("\n"):
        backslashes = 0
        cut = None
        for i, ch in enumerate(line):
            if ch == "\\":
                backslashes += 1
                continue
            if ch == "%" and backslashes % 2 == 0:
                cut = i
                break
            backslashes = 0
        out_lines.append(line if cut is None else line[:cut])
    return "\n".join(out_lines)


def select_body(text):
    begin = "\\begin{document}"
    end = "\\end{document}"
    start = text.find(begin)
    if start == -1:
        return text
    body = text[start + len(begin):]
    stop = body.find(end)
    if stop != -1:
        body = body[:stop]
    return body


def strip_lines(text):
    return "\n".join(line.strip(" \t\r") for line in text.split("\n"))


def convert_display_math(text):
    result = []
    pos = 0
    while True:
        start = text.find("\\[", pos)
        if start == -1:
            break
        end = text.find("\\]", start + 2)
        if end == -1:
            break
        before = text[pos:start]
        math = text[start + 2:end].strip()
        result.append(before.rstrip(" \t"))
        result.append("\n$$\n" + math + "\n$$\n")
        pos = end + 2
        # strip spaces after the closing delimiter
        while pos < len(text) and text[pos] in " \t":
            pos += 1
    result.append(text[pos:])
    out = "".join(result)
    # Collapse doubled newlines introduced next to existing line breaks only
    # where they would split surrounding text unnecessarily: keep a single
    # newline between surrounding text and the $$ delimiters.
    out = re.sub(r"\n\n\$\$\n", "\n$$\n", out)
    out = re.sub(r"\n\$\$\n\n", "\n$$\n", out)
    if out.startswith("\n$$\n"):
        out = out[1:]
    return out


def find_group(text, open_idx):
    """Given index of '{', return index of matching '}' or -1."""
    depth = 0
    i = open_idx
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


ARG_COMMANDS = {
    "section": ("## ", ""),
    "subsection": ("### ", ""),
    "subsubsection": ("#### ", ""),
    "emph": ("_", "_"),
    "textbf": ("**", "**"),
    "vspace": None,
}
NOARG_DELETE = {"medskip", "smallskip", "bigskip"}

CMD_RE = re.compile(r"\\([A-Za-z]+)")


def convert_commands(text):
    out = []
    pos = 0
    while True:
        m = CMD_RE.search(text, pos)
        if not m:
            break
        # skip escaped backslash sequences like "\\section"
        start = m.start()
        bs = 0
        j = start - 1
        while j >= 0 and text[j] == "\\":
            bs += 1
            j -= 1
        name = m.group(1)
        if bs % 2 == 1:
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        if name in NOARG_DELETE:
            out.append(text[pos:start])
            pos = m.end()
            continue
        if name in ARG_COMMANDS:
            k = m.end()
            if name == "vspace" and k < len(text) and text[k] == "*":
                k += 1
            if k < len(text) and text[k] == "{":
                close = find_group(text, k)
                if close != -1:
                    out.append(text[pos:start])
                    spec = ARG_COMMANDS[name]
                    if spec is not None:
                        inner = convert_commands(text[k + 1:close])
                        if name in ("section", "subsection", "subsubsection"):
                            inner = inner.strip()
                        out.append(spec[0] + inner + spec[1])
                    pos = close + 1
                    continue
        out.append(text[pos:m.end()])
        pos = m.end()
    out.append(text[pos:])
    return "".join(out)


class ConversionError(Exception):
    pass


LIST_TOKEN_RE = re.compile(
    r"\\begin\{(enumerate|itemize)\}|\\end\{(enumerate|itemize)\}|\\item(?![A-Za-z])"
)
START_OPT_RE = re.compile(r"\[start=([0-9]+)\]")


def _is_escaped(text, idx):
    bs = 0
    j = idx - 1
    while j >= 0 and text[j] == "\\":
        bs += 1
        j -= 1
    return bs % 2 == 1


def _next_token(text, pos):
    while True:
        m = LIST_TOKEN_RE.search(text, pos)
        if not m or not _is_escaped(text, m.start()):
            return m
        pos = m.start() + 1


def _parse_enum_options(text, pos):
    """pos is just after \\begin{enumerate}. Return (start, new_pos)."""
    j = pos
    while j < len(text) and text[j] in " \t":
        j += 1
    if j < len(text) and text[j] == "[":
        m = START_OPT_RE.match(text, j)
        if not m:
            raise ConversionError("Error: unsupported enumerate options")
        return int(m.group(1)), m.end()
    return 1, pos


class _ListParser:
    def __init__(self, text, simple=False):
        self.text = text
        self.simple = simple

    def parse_list(self, pos, kind, start, enum_depth, parent_num):
        """Parse a list body starting at pos. Returns (entries, end_pos).

        entries: list of (is_enum, line_text).
        """
        entries = []
        state = {"open": False, "cstart": None, "label": None}
        counter = start
        current_num = start - 1

        def flush(end):
            if state["open"]:
                content = self.text[state["cstart"]:end].strip()
                if kind == "itemize":
                    entries.append((False, "-   " + content))
                else:
                    entries.append((True, state["label"] + " " + content))
            state["open"] = False

        while True:
            m = _next_token(self.text, pos)
            if m is None:
                flush(len(self.text))
                return entries, len(self.text)
            if m.group(0) == "\\item":
                flush(m.start())
                state["open"] = True
                state["cstart"] = m.end()
                if kind == "enumerate":
                    current_num = counter
                    if self.simple:
                        indent = "    " * (enum_depth - 1)
                        state["label"] = "%s%d. " % (indent, counter)
                    elif enum_depth == 1:
                        state["label"] = "**%d.**" % counter
                    else:
                        letter = chr(ord("a") + (counter - 1) % 26)
                        state["label"] = "**%d.%s)**" % (parent_num, letter)
                    counter += 1
                pos = m.end()
            elif m.group(1):
                flush(m.start())
                sub_kind = m.group(1)
                p = m.end()
                if sub_kind == "enumerate":
                    sub_start, p = _parse_enum_options(self.text, p)
                    sub_depth = enum_depth + 1 if kind == "enumerate" else 1
                    if sub_depth > 2:
                        raise ConversionError(
                            "Error: enumerate nesting deeper than one level")
                    sub_entries, pos = self.parse_list(
                        p, sub_kind, sub_start, sub_depth, current_num)
                else:
                    sub_entries, pos = self.parse_list(p, sub_kind, 1, 0, None)
                entries.extend(sub_entries)
            else:
                flush(m.start())
                return entries, m.end()


def _render_entries(entries):
    out = []
    prev_enum = None
    for is_enum, line in entries:
        if out:
            out.append("\n\n" if (is_enum and prev_enum) else "\n")
        out.append(line)
        prev_enum = is_enum
    return "".join(out)


def convert_lists(text, simple=False):
    parser = _ListParser(text, simple)
    out = []
    pos = 0
    while True:
        m = _next_token(text, pos)
        while m is not None and not m.group(1):
            m = _next_token(text, m.end())
        if m is None:
            break
        out.append(text[pos:m.start()])
        kind = m.group(1)
        p = m.end()
        if kind == "enumerate":
            start, p = _parse_enum_options(text, p)
            entries, pos = parser.parse_list(p, kind, start, 1, None)
        else:
            entries, pos = parser.parse_list(p, kind, 1, 0, None)
        out.append("\n\n" + _render_entries(entries) + "\n\n")
    out.append(text[pos:])
    return "".join(out)


def _skip_ws(text, i):
    while i < len(text) and text[i] in " \t\n":
        i += 1
    return i


NAME_RE = re.compile(r"\\([A-Za-z]+)")


def extract_macros(text):
    """Collect parameter-free macro definitions from the preamble."""
    start = text.find("\\begin{document}")
    if start == -1:
        return {}
    pre = text[:start]
    macros = {}
    def_re = re.compile(r"\\(def|newcommand\*?)(?![A-Za-z])")
    pos = 0
    while True:
        m = def_re.search(pre, pos)
        if not m:
            break
        pos = m.end()
        if _is_escaped(pre, m.start()):
            continue
        i = _skip_ws(pre, m.end())
        name = None
        if m.group(1) == "def":
            nm = NAME_RE.match(pre, i)
            if not nm:
                continue
            name = nm.group(1)
            i = nm.end()
        else:
            if i < len(pre) and pre[i] == "{":
                close = find_group(pre, i)
                if close == -1:
                    continue
                nm = re.fullmatch(r"\s*\\([A-Za-z]+)\s*", pre[i + 1:close])
                if not nm:
                    continue
                name = nm.group(1)
                i = close + 1
            else:
                nm = NAME_RE.match(pre, i)
                if not nm:
                    continue
                name = nm.group(1)
                i = nm.end()
            i = _skip_ws(pre, i)
            om = re.match(r"\[\s*(\d+)\s*\]", pre[i:])
            if om:
                if int(om.group(1)) != 0:
                    continue
                i = _skip_ws(pre, i + om.end())
        if i >= len(pre) or pre[i] != "{":
            continue  # parameterized \def (e.g. #1) or malformed
        close = find_group(pre, i)
        if close == -1:
            continue
        macros[name] = pre[i + 1:close]
        pos = close + 1
    return macros


def _macro_refs(text, names):
    refs = set()
    for m in NAME_RE.finditer(text):
        if m.group(1) in names and not _is_escaped(text, m.start()):
            refs.add(m.group(1))
    return refs


def expand_macros(text, macros):
    if not macros:
        return text
    names = set(macros)
    graph = {n: _macro_refs(r, names) for n, r in macros.items()}
    state = {}

    def visit(n):
        state[n] = 1
        for d in graph[n]:
            st = state.get(d)
            if st == 1:
                raise ConversionError("Error: cyclic macro definition")
            if st is None:
                visit(d)
        state[n] = 2

    for n in graph:
        if n not in state:
            visit(n)

    def repl(m):
        if m.group(1) in macros and not _is_escaped(m.string, m.start()):
            return macros[m.group(1)]
        return m.group(0)

    while True:
        new = NAME_RE.sub(repl, text)
        if new == text:
            return text
        text = new


def _remove_marker(text, start, end):
    """Remove text[start:end]; drop the whole line if it becomes blank."""
    ls = text.rfind("\n", 0, start) + 1
    le = text.find("\n", end)
    if le == -1:
        le = len(text)
    if text[ls:start].strip() == "" and text[end:le].strip() == "":
        if le < len(text):
            return text[:ls] + text[le + 1:], ls
        if ls > 0:
            return text[:ls - 1], ls - 1
        return "", 0
    return text[:start] + text[end:], start


def unwrap_environments(text):
    tok = re.compile(r"\\(begin|end)\{(multicols|minipage)\}")
    pos = 0
    while True:
        m = tok.search(text, pos)
        if not m:
            return text
        if _is_escaped(text, m.start()):
            pos = m.end()
            continue
        end = m.end()
        if m.group(1) == "begin":
            j = end
            if m.group(2) == "minipage":
                while True:
                    k = _skip_ws(text, j)
                    if k < len(text) and text[k] == "[":
                        c = text.find("]", k)
                        if c == -1:
                            break
                        j = c + 1
                    else:
                        break
            k = _skip_ws(text, j)
            if k < len(text) and text[k] == "{":
                c = find_group(text, k)
                if c != -1:
                    j = c + 1
            end = j
        text, pos = _remove_marker(text, m.start(), end)


SPECIAL_RE = re.compile(r"\\(includegraphics|parbox|np)(?![A-Za-z])")


def _parse_opts(text, i):
    """Skip optional [..] arguments; return index after them or -1."""
    while True:
        k = _skip_ws(text, i)
        if k < len(text) and text[k] == "[":
            c = text.find("]", k)
            if c == -1:
                return -1
            i = c + 1
        else:
            return i


def _required_group(text, i):
    k = _skip_ws(text, i)
    if k < len(text) and text[k] == "{":
        c = find_group(text, k)
        if c != -1:
            return k, c
    return None


def convert_special_commands(text):
    pos = 0
    while True:
        m = SPECIAL_RE.search(text, pos)
        if not m:
            return text
        if _is_escaped(text, m.start()):
            pos = m.end()
            continue
        name = m.group(1)
        if name == "includegraphics":
            i = m.end()
            if i < len(text) and text[i] == "*":
                i += 1
            i = _parse_opts(text, i)
            g = _required_group(text, i) if i != -1 else None
            if g is None or not text[g[0] + 1:g[1]].strip():
                raise ConversionError(
                    "Error: malformed includegraphics command")
            rep = "![image](%s)" % text[g[0] + 1:g[1]].strip()
            text = text[:m.start()] + rep + text[g[1] + 1:]
            pos = m.start() + len(rep)
        elif name == "parbox":
            i = _parse_opts(text, m.end())
            g1 = _required_group(text, i) if i != -1 else None
            g2 = _required_group(text, g1[1] + 1) if g1 else None
            if g2 is None:
                raise ConversionError("Error: malformed parbox command")
            text = text[:m.start()] + text[g2[0] + 1:g2[1]] + text[g2[1] + 1:]
            pos = m.start()
        else:  # np
            g = _required_group(text, m.end())
            if g is None:
                pos = m.end()
                continue
            text = text[:m.start()] + text[g[0] + 1:g[1]] + text[g[1] + 1:]
            pos = m.start()


THEOREM_ENVS = {
    "definition": ("tip", "Definition"),
    "definitions": ("tip", "Definitions"),
    "propriete": ("tip", "Propriete"),
    "proprietes": ("tip", "Proprietes"),
    "theoreme": ("tip", "Theoreme"),
    "theorem": ("tip", "Theorem"),
    "exemple": ("note", "Exemple"),
    "exemples": ("note", "Exemples"),
    "remarque": ("note", "Remarque"),
    "remarques": ("note", "Remarques"),
    "preuve": ("note", "Preuve"),
    "methode": ("warning", "Methode"),
}
ENV_TOKEN_RE = re.compile(r"\\(begin|end)\{([^{}\n]*)\}")


def _next_env_token(text, pos):
    while True:
        m = ENV_TOKEN_RE.search(text, pos)
        if not m or not _is_escaped(text, m.start()):
            return m
        pos = m.start() + 1


def _scan_brackets(text, pos):
    """Scan consecutive [..] groups on the current line starting at pos.

    Returns (groups, end_pos, malformed)."""
    groups = []
    i = pos
    while True:
        j = i
        while j < len(text) and text[j] in " \t":
            j += 1
        if j >= len(text) or text[j] != "[":
            return groups, i, False
        depth = 0
        k = j
        close = -1
        while k < len(text) and text[k] != "\n":
            ch = text[k]
            if ch == "\\":
                k += 2
                continue
            if ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    close = k
                    break
            k += 1
        if close == -1:
            return groups, j, True
        groups.append(text[j + 1:close])
        i = close + 1


def _exercice_meta(text, pos):
    groups, end, malformed = _scan_brackets(text, pos)
    if len(groups) > 2:
        raise ConversionError("Error: too many exercice metadata fields")
    return groups, end, malformed


def _exercice_label(num, groups):
    label = "Exercice %d:" % num
    if len(groups) >= 1 and groups[0].strip():
        label += " " + groups[0].strip()
    if len(groups) >= 2 and groups[1].strip():
        label += " /%s points" % groups[1].strip()
    return label


def _render_admonition(name, content, mode, title=None):
    if mode is None and name != "solution" and name != "exercice":
        # remove only the wrapper lines, keep inner spacing intact
        if content.startswith("\n"):
            content = content[1:]
        if content.endswith("\n"):
            content = content[:-1]
        return content
    content = content.strip("\n")
    if name == "solution":
        typ, header_label, quoted = "tip", "Solution:", "Solution:"
    elif name == "exercice":
        typ, header_label, quoted = "info", title, title
    else:
        typ, label = THEOREM_ENVS[name]
        if title:
            header_label = quoted = label + ": " + title
        else:
            header_label, quoted = label + ":", label
    if mode == "docusaurus":
        return "\n\n:::%s %s\n\n%s\n\n:::\n\n" % (typ, header_label, content)
    if mode == "mkdocs":
        body = "\n".join(("    " + l) if l.strip() else ""
                         for l in content.split("\n"))
        return '\n\n!!!%s "%s"\n\n%s\n\n' % (typ, quoted, body)
    if name == "solution":
        return "\n\n**Solution:**\n\n%s\n\n" % content
    return "\n\n**%s**\n\n%s\n\n" % (header_label, content)


def _parse_envs(text, pos, stop, mode, state):
    out = []
    while True:
        m = _next_env_token(text, pos)
        if m is None:
            if stop is not None:
                raise ConversionError(
                    "Error: unterminated environment '%s'" % stop)
            out.append(text[pos:])
            return "".join(out), len(text)
        kind, name = m.group(1), m.group(2)
        if kind == "end":
            if name == stop:
                out.append(text[pos:m.start()])
                return "".join(out), m.end()
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        out.append(text[pos:m.start()])
        if name in THEOREM_ENVS or name == "solution":
            title = None
            body_start = m.end()
            if name in THEOREM_ENVS:
                groups, end, malformed = _scan_brackets(text, m.end())
                if malformed and not groups:
                    raise ConversionError("Error: malformed environment title")
                if groups:
                    t = groups[0].strip()
                    title = t or None
                    body_start = _scan_brackets_first_end(text, m.end())
            inner, pos = _parse_envs(text, body_start, name, mode, state)
            out.append(_render_admonition(name, inner, mode, title))
            continue
        if name == "exercice":
            groups, end, malformed = _exercice_meta(text, m.end())
            state["exercice"] += 1
            label = _exercice_label(state["exercice"], groups)
            inner, pos = _parse_envs(text, end, name, mode, state)
            out.append(_render_admonition(name, inner, mode, label))
            continue
        # unknown environment: copy verbatim up to its matching end
        depth = 1
        q = m.end()
        while True:
            t = _next_env_token(text, q)
            if t is None:
                q = len(text)
                break
            q = t.end()
            if t.group(2) == name:
                depth += 1 if t.group(1) == "begin" else -1
                if depth == 0:
                    break
        out.append(text[m.start():q])
        pos = q


def _scan_brackets_first_end(text, pos):
    """Index just after the first [..] group starting at pos."""
    j = pos
    while text[j] in " \t":
        j += 1
    depth = 0
    k = j
    while True:
        ch = text[k]
        if ch == "\\":
            k += 2
            continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return k + 1
        k += 1


def convert_admonitions(text, mode):
    """Render recognized theorem-like and solution environments."""
    result, _ = _parse_envs(text, 0, None, mode, {"exercice": 0})
    # drop wrapper-line remnants (blank lines with trailing spaces)
    return "\n".join(l if l.strip() else "" for l in result.split("\n"))


EXERCICE_BEGIN_RE = re.compile(r"\\(begin|end)\{exercice\}")


def protect_malformed_exercices(text):
    """Replace malformed exercice environments by placeholders.

    Returns (text, raw_segments)."""
    cleaned = remove_comments(text)
    # cleaned and text share line structure; columns are identical up to
    # the point where a comment was cut.
    line_starts_c = [0]
    for i, ch in enumerate(cleaned):
        if ch == "\n":
            line_starts_c.append(i + 1)
    line_starts_o = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            line_starts_o.append(i + 1)

    import bisect

    def to_orig(idx):
        ln = bisect.bisect_right(line_starts_c, idx) - 1
        return line_starts_o[ln] + (idx - line_starts_c[ln])

    pos = 0
    doc = cleaned.find("\\begin{document}")
    if doc != -1:
        pos = doc
    ranges = []
    while True:
        m = EXERCICE_BEGIN_RE.search(cleaned, pos)
        if not m:
            break
        pos = m.end()
        if _is_escaped(cleaned, m.start()) or m.group(1) != "begin":
            continue
        _groups, _end, malformed = _exercice_meta(cleaned, m.end())
        if not malformed:
            continue
        depth = 1
        q = m.end()
        end = len(cleaned)
        while True:
            t = EXERCICE_BEGIN_RE.search(cleaned, q)
            if t is None:
                break
            q = t.end()
            if _is_escaped(cleaned, t.start()):
                continue
            depth += 1 if t.group(1) == "begin" else -1
            if depth == 0:
                end = t.end()
                break
        ranges.append((m.start(), end))
        pos = end
    raws = []
    pieces = []
    last = 0
    for a, b in ranges:
        oa = to_orig(a)
        ob = to_orig(b) if b < len(cleaned) else len(text)
        pieces.append(text[last:oa])
        pieces.append("\x00RAWEX%d\x00" % len(raws))
        raws.append(text[oa:ob])
        last = ob
    pieces.append(text[last:])
    return "".join(pieces), raws


def convert(source, mode=None, simple=False):
    text = source.replace("\r\n", "\n").replace("\r", "\n")
    text, raws = protect_malformed_exercices(text)
    text = remove_comments(text)
    macros = extract_macros(text)
    text = select_body(text)
    text = expand_macros(text, macros)
    text = unwrap_environments(text)
    text = convert_special_commands(text)
    text = strip_lines(text)
    text = convert_display_math(text)
    text = convert_commands(text)
    text = convert_lists(text, simple)
    text = convert_admonitions(text, mode)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = text.strip("\n")
    for i, raw in enumerate(raws):
        text = text.replace("\x00RAWEX%d\x00" % i, raw)
    return text + "\n" if text else ""


def main(argv=None):
    parser = argparse.ArgumentParser(prog="l2m.py")
    parser.add_argument("input")
    parser.add_argument("-o", "--output")
    parser.add_argument("--docusaurus", action="store_true")
    parser.add_argument("--mkdocs", action="store_true")
    parser.add_argument("--simple-enumerate", action="store_true")
    args = parser.parse_args(argv)
    if args.docusaurus and args.mkdocs:
        sys.stderr.write("Error: choose at most one output mode\n")
        return 1
    mode = "docusaurus" if args.docusaurus else (
        "mkdocs" if args.mkdocs else None)

    try:
        with open(args.input, "r", encoding="utf-8") as f:
            source = f.read()
    except (OSError, UnicodeDecodeError):
        sys.stderr.write("Error: cannot read '%s'\n" % args.input)
        return 1

    if args.output:
        out_path = args.output
        parent = os.path.dirname(out_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
    else:
        base = os.path.basename(args.input)
        root, _ext = os.path.splitext(base)
        if not root:
            root = base
        out_path = root + ".md"

    try:
        result = convert(source, mode, args.simple_enumerate)
    except ConversionError as exc:
        sys.stderr.write(str(exc) + "\n")
        return 1

    with open(out_path, "w", encoding="utf-8") as f:
        f.write(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
