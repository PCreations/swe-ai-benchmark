#!/usr/bin/env python3
"""l2m: convert a LaTeX source file into KaTeX-compatible Markdown."""

import argparse
import os
import re
import sys


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _is_escaped(text, idx):
    """Return True if the character at idx is preceded by an odd number of backslashes."""
    count = 0
    j = idx - 1
    while j >= 0 and text[j] == "\\":
        count += 1
        j -= 1
    return count % 2 == 1


def _match_brace(text, open_idx):
    """Given index of '{', return index of matching '}' or -1."""
    depth = 0
    i = open_idx
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _replace_command(text, name, fmt):
    """Replace every \\name{arg} with fmt(arg), handling nested braces."""
    pattern = re.compile(r"\\" + re.escape(name) + r"(?![A-Za-z])\s*\{")
    out = []
    pos = 0
    while True:
        m = pattern.search(text, pos)
        if not m:
            break
        if _is_escaped(text, m.start()):
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        open_idx = m.end() - 1
        close_idx = _match_brace(text, open_idx)
        if close_idx < 0:
            break
        arg = _replace_command(text[open_idx + 1:close_idx], name, fmt)
        out.append(text[pos:m.start()])
        out.append(fmt(arg))
        pos = close_idx + 1
    out.append(text[pos:])
    return "".join(out)


# ---------------------------------------------------------------------------
# Pipeline stages
# ---------------------------------------------------------------------------

def remove_comments(text):
    lines = []
    for line in text.split("\n"):
        idx = 0
        while True:
            idx = line.find("%", idx)
            if idx < 0:
                break
            if not _is_escaped(line, idx):
                line = line[:idx]
                break
            idx += 1
        lines.append(line)
    return "\n".join(lines)


def split_document(text):
    """Return (preamble, body); preamble is None if no document environment."""
    begin = "\\begin{document}"
    end = "\\end{document}"
    b = text.find(begin)
    if b < 0:
        return None, text
    start = b + len(begin)
    e = text.find(end, start)
    return text[:b], (text[start:] if e < 0 else text[start:e])


def select_body(text):
    return split_document(text)[1]


# ---------------------------------------------------------------------------
# Macros
# ---------------------------------------------------------------------------

_DEF_RE = re.compile(r"\\def\s*\\([A-Za-z]+)\s*")
_NEWCMD_RE = re.compile(r"\\newcommand\s*(?:\{\s*\\([A-Za-z]+)\s*\}|\\([A-Za-z]+))\s*")
_CMD_REF_RE = re.compile(r"\\([A-Za-z]+)")


def extract_macros(preamble):
    """Collect parameter-free \\def / \\newcommand definitions from the preamble."""
    macros = {}
    found = []
    for m in _DEF_RE.finditer(preamble):
        if not _is_escaped(preamble, m.start()):
            found.append((m.start(), m.group(1), m.end()))
    for m in _NEWCMD_RE.finditer(preamble):
        if not _is_escaped(preamble, m.start()):
            found.append((m.start(), m.group(1) or m.group(2), m.end()))
    found.sort()
    for _start, name, pos in found:
        if pos >= len(preamble) or preamble[pos] != "{":
            continue  # parameterized ([n] or #1) or malformed
        close = _match_brace(preamble, pos)
        if close < 0:
            continue
        macros[name] = preamble[pos + 1:close]
    return macros


def _check_cycles(macros):
    graph = {}
    for name, repl in macros.items():
        refs = set()
        for m in _CMD_REF_RE.finditer(repl):
            if m.group(1) in macros and not _is_escaped(repl, m.start()):
                refs.add(m.group(1))
        graph[name] = refs
    state = {}  # 1 = visiting, 2 = done
    for root in graph:
        if root in state:
            continue
        stack = [(root, iter(graph[root]))]
        state[root] = 1
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                state[node] = 2
                stack.pop()
                continue
            st = state.get(nxt)
            if st == 1:
                raise ConversionError("cyclic macro definition")
            if st is None:
                state[nxt] = 1
                stack.append((nxt, iter(graph[nxt])))


def expand_macros(body, macros):
    if not macros:
        return body
    _check_cycles(macros)
    names = sorted(macros, key=len, reverse=True)
    pattern = re.compile(r"\\(" + "|".join(re.escape(n) for n in names) + r")(?![A-Za-z])")

    def repl(m):
        if _is_escaped(m.string, m.start()):
            return m.group(0)
        return macros[m.group(1)]

    while True:
        new = pattern.sub(repl, body)
        if new == body:
            return new
        body = new


def strip_lines(text):
    return "\n".join(line.strip(" \t") for line in text.split("\n"))


def _skip_ws(text, i):
    while i < len(text) and text[i] in " \t\n":
        i += 1
    return i


def _process_command(text, name, handler, error):
    """Find each \\name and call handler(text, idx_after_name) -> (replacement, end)."""
    pattern = re.compile(r"\\" + re.escape(name) + r"(?![A-Za-z])")
    out = []
    pos = 0
    search = 0
    while True:
        m = pattern.search(text, search)
        if not m:
            break
        if _is_escaped(text, m.start()):
            search = m.end()
            continue
        result = handler(text, m.end())
        if result is None:
            raise ConversionError(error)
        repl, end = result
        out.append(text[pos:m.start()])
        out.append(repl)
        pos = search = end
    out.append(text[pos:])
    return "".join(out)


def _braced_arg(text, i):
    """Parse a {..} argument at i (after whitespace); return (content, end) or None."""
    i = _skip_ws(text, i)
    if i >= len(text) or text[i] != "{":
        return None
    close = _match_brace(text, i)
    if close < 0:
        return None
    return text[i + 1:close], close + 1


def _optional_arg(text, i):
    """Skip an optional [..] argument; return new index or None if unterminated."""
    j = _skip_ws(text, i)
    if j < len(text) and text[j] == "[":
        depth = 0
        k = j
        while k < len(text):
            c = text[k]
            if c == "\\":
                k += 2
                continue
            if c == "[":
                depth += 1
            elif c == "]":
                depth -= 1
                if depth == 0:
                    return k + 1
            k += 1
        return None
    return i


def _includegraphics(text, i):
    i = _optional_arg(text, i)
    if i is None:
        return None
    arg = _braced_arg(text, i)
    if arg is None:
        return None
    path, end = arg
    return "![image](" + path.strip() + ")", end


def _parbox(text, i):
    i = _optional_arg(text, i)
    if i is None:
        return None
    width = _braced_arg(text, i)
    if width is None:
        return None
    content = _braced_arg(text, width[1])
    if content is None:
        return None
    inner = _process_command(content[0], "parbox", _parbox, "malformed parbox command")
    return inner, content[1]


_UNWRAP_BEGIN_RE = re.compile(r"\\begin\s*\{(multicols|minipage)\}")
_UNWRAP_END_RE = re.compile(r"\\end\s*\{(?:multicols|minipage)\}[ \t]*\n?")


def unwrap_environments(text):
    out = []
    pos = 0
    while True:
        m = _UNWRAP_BEGIN_RE.search(text, pos)
        if not m:
            break
        out.append(text[pos:m.start()])
        i = m.end()
        if m.group(1) == "minipage":
            j = _optional_arg(text, i)
            i = j if j is not None else i
        arg = _braced_arg(text, i)
        if arg is not None:
            i = arg[1]
        # drop trailing whitespace and one newline after the opener
        while i < len(text) and text[i] in " \t":
            i += 1
        if i < len(text) and text[i] == "\n":
            i += 1
        pos = i
    out.append(text[pos:])
    return _UNWRAP_END_RE.sub("", "".join(out))


def convert_commands(text):
    text = _process_command(text, "includegraphics", _includegraphics,
                            "malformed includegraphics command")
    text = _process_command(text, "parbox", _parbox, "malformed parbox command")
    text = _replace_command(text, "np", lambda a: a)
    text = _replace_command(text, "subsubsection", lambda a: "#### " + a)
    text = _replace_command(text, "subsection", lambda a: "### " + a)
    text = _replace_command(text, "section", lambda a: "## " + a)
    text = _replace_command(text, "emph", lambda a: "_" + a + "_")
    text = _replace_command(text, "textbf", lambda a: "**" + a + "**")
    return text


def _find_unescaped(text, token, start):
    while True:
        idx = text.find(token, start)
        if idx < 0 or not _is_escaped(text, idx):
            return idx
        start = idx + 1


def convert_display_math(text):
    out = []
    pos = 0
    while True:
        b = _find_unescaped(text, "\\[", pos)
        if b < 0:
            break
        e = _find_unescaped(text, "\\]", b + 2)
        if e < 0:
            break
        before = text[pos:b].rstrip(" \t")
        content = text[b + 2:e].strip(" \t\n")
        out.append(before)
        if before and not before.endswith("\n"):
            out.append("\n")
        out.append("$$\n" + content + "\n$$\n")
        pos = e + 2
        # Skip horizontal whitespace and one newline after the closing delimiter
        while pos < len(text) and text[pos] in " \t":
            pos += 1
        if pos < len(text) and text[pos] == "\n":
            pos += 1
    out.append(text[pos:])
    return "".join(out)


_DELETE_RE = re.compile(r"\\vspace\*?\s*\{[^{}]*\}|\\(?:medskip|smallskip|bigskip)(?![A-Za-z])")


def delete_commands(text):
    return _DELETE_RE.sub("", text)


class ConversionError(Exception):
    pass


_BEGIN_RE = re.compile(r"\\begin\s*\{(enumerate|itemize)\}")
_END_RE = re.compile(r"\\end\s*\{(enumerate|itemize)\}")
_ITEM_RE = re.compile(r"\\item(?![A-Za-z])\s*")
_START_RE = re.compile(r"\[start=([0-9]+)\]")


def _letter(idx):
    return chr(ord("a") + idx % 26)


def convert_lists(text, simple=False):
    """Convert enumerate/itemize environments (line based)."""
    out = []
    stack = []  # list frames
    last_item = None  # "enum", "bullet" or None

    for line in text.split("\n"):
        m = _BEGIN_RE.match(line)
        if m:
            kind = m.group(1)
            rest = line[m.end():]
            frame = {"kind": kind}
            if kind == "enumerate":
                start = 1
                if rest.startswith("["):
                    om = _START_RE.match(rest)
                    if not om:
                        raise ConversionError("unsupported enumerate options")
                    start = int(om.group(1))
                parent = stack[-1] if stack else None
                if parent is not None and parent["kind"] == "enumerate":
                    if parent["level"] >= 1:
                        raise ConversionError("enumerate nesting deeper than one level")
                    pnum = parent["num"] if parent["num"] is not None else parent["start"]
                    frame.update(level=1, letter=-1, parent_num=pnum, sub=0)
                else:
                    frame.update(level=0, start=start, num=None)
            stack.append(frame)
            continue
        if stack and _END_RE.match(line):
            stack.pop()
            if not stack:
                last_item = None
            continue
        im = _ITEM_RE.match(line) if stack else None
        if im:
            frame = stack[-1]
            content = line[im.end():]
            if frame["kind"] == "itemize":
                out.append("-   " + content)
                last_item = "bullet"
                continue
            if frame["level"] == 0:
                frame["num"] = frame["start"] if frame["num"] is None else frame["num"] + 1
                label = ("%d. " % frame["num"]) if simple else ("**%d.**" % frame["num"])
            elif simple:
                frame["sub"] += 1
                label = "    %d. " % frame["sub"]
            else:
                frame["letter"] += 1
                label = "**%d.%s)**" % (frame["parent_num"], _letter(frame["letter"]))
            if last_item == "enum" and out and out[-1] != "":
                out.append("")
            out.append(label + " " + content)
            last_item = "enum"
            continue
        if stack and line == "":
            continue
        out.append(line)
    return "\n".join(out)


ADMONITIONS = {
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
    "solution": ("tip", "Solution:"),
}

_ENV_BEGIN_RE = re.compile(r"\\begin\s*\{([^{}]*)\}")
_ENV_END_RE = re.compile(r"\\end\s*\{([^{}]*)\}")
_ENV_ANY_RE = re.compile(r"\\(begin|end)\s*\{([^{}]*)\}")


def _trim_blank(lines):
    while lines and not lines[0].strip():
        lines = lines[1:]
    while lines and not lines[-1].strip():
        lines = lines[:-1]
    return lines


def _render_block(name, content, mode, title=None, ex_label=None):
    content = _trim_blank(content)
    if ex_label is not None:
        typ, label = "info", ex_label
        dlabel = ex_label
    else:
        typ, label = ADMONITIONS[name]
        if title:
            label = label + ": " + title
            dlabel = label
        else:
            dlabel = label + ":"
    if mode == "docusaurus":
        return ["", ":::%s %s" % (typ, dlabel), ""] + content + ["", ":::", ""]
    if mode == "mkdocs":
        body = [("    " + l) if l.strip() else "" for l in content]
        return ["", '!!!%s "%s"' % (typ, label), ""] + body + [""]
    if ex_label is not None:
        return ["", "**%s**" % ex_label, ""] + content + [""]
    if name == "solution":
        return ["", "**Solution:**", ""] + content + [""]
    return content


def _parse_brackets(rest):
    """Parse leading [..] groups. Return (contents, remainder) or None if malformed."""
    fields = []
    while True:
        stripped = rest.lstrip()
        if not stripped.startswith("["):
            return fields, rest
        j = _optional_arg(stripped, 0)
        if j is None:
            return None
        fields.append(stripped[1:j - 1])
        rest = stripped[j:]


def _exercice_label(num, fields):
    label = "Exercice %d:" % num
    title = fields[0].strip() if len(fields) > 0 else ""
    points = fields[1].strip() if len(fields) > 1 else ""
    if title:
        label += " " + title
    if points:
        label += " /" + points + " points"
    return label


def _parse_envs(lines, i, end_name, mode, state=None):
    """Render recognized environments from lines[i:].

    When end_name is given, stop after its matching end line and return
    (content, next_index); next_index is None if the end line is missing.
    """
    out = []
    n = len(lines)
    while i < n:
        line = lines[i]
        if end_name is not None:
            em = _ENV_END_RE.match(line)
            if em and em.group(1) == end_name:
                tail = line[em.end():].strip()
                if tail:
                    out.append(tail)
                return out, i + 1
        bm = _ENV_BEGIN_RE.match(line)
        if bm:
            name = bm.group(1)
            if name in ADMONITIONS or name == "exercice":
                rest = line[bm.end():]
                title = None
                ex_label = None
                parsed = _parse_brackets(rest)
                if parsed is None:
                    raise ConversionError("malformed environment title")
                fields, rest = parsed
                if name == "exercice":
                    if len(fields) > 2:
                        raise ConversionError("too many exercice metadata fields")
                    state["ex"] += 1
                    ex_label = _exercice_label(state["ex"], fields)
                else:
                    if fields:
                        title = fields[0].strip() or None
                    for extra in reversed(fields[1:]):
                        rest = "[" + extra + "]" + rest
                rest = rest.strip()
                if rest:
                    lines = lines[:i] + [rest] + lines[i + 1:]
                    start = i
                else:
                    start = i + 1
                content, nxt = _parse_envs(lines, start, name, mode, state)
                if nxt is None:
                    raise ConversionError("unterminated environment '%s'" % name)
                out.extend(_render_block(name, content, mode, title, ex_label))
                i = nxt
                continue
            # Unknown environment: copy the whole block unchanged.
            depth = 0
            j = i
            while j < n:
                for m in _ENV_ANY_RE.finditer(lines[j]):
                    if m.group(2) == name:
                        depth += 1 if m.group(1) == "begin" else -1
                if depth <= 0:
                    break
                j += 1
            j = min(j, n - 1)
            out.extend(lines[i:j + 1])
            i = j + 1
            continue
        out.append(line)
        i += 1
    if end_name is not None:
        return out, None
    return out, i


def convert_admonitions(text, mode):
    state = {"ex": 0}
    return "\n".join(_parse_envs(text.split("\n"), 0, None, mode, state)[0])


_RAW_MARK = "\x00RAW%d\x00"
_RAW_RE = re.compile(r"^([ \t]*)\x00RAW(\d+)\x00$")


def protect_raw(text):
    """Validate environment begin lines; hide malformed exercice blocks.

    Returns (text, raw_blocks).
    """
    lines = text.split("\n")
    out = []
    raws = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        bm = _ENV_BEGIN_RE.match(line)
        if bm and (bm.group(1) in ADMONITIONS or bm.group(1) == "exercice"):
            name = bm.group(1)
            parsed = _parse_brackets(line[bm.end():])
            if name != "exercice":
                if parsed is None:
                    raise ConversionError("malformed environment title")
            elif parsed is not None:
                if len(parsed[0]) > 2:
                    raise ConversionError("too many exercice metadata fields")
            else:
                depth = 0
                j = i
                while j < n:
                    for m in _ENV_ANY_RE.finditer(lines[j]):
                        if m.group(2) == "exercice":
                            depth += 1 if m.group(1) == "begin" else -1
                    if depth <= 0:
                        break
                    j += 1
                j = min(j, n - 1)
                out.append(_RAW_MARK % len(raws))
                raws.append(lines[i:j + 1])
                i = j + 1
                continue
        out.append(line)
        i += 1
    return "\n".join(out), raws


def restore_raw(text, raws):
    if not raws:
        return text
    out = []
    for line in text.split("\n"):
        m = _RAW_RE.match(line)
        if m:
            indent = m.group(1)
            out.extend((indent + l) if l.strip() else l for l in raws[int(m.group(2))])
        else:
            out.append(line)
    return "\n".join(out)


def normalize_blank_lines(text):
    return re.sub(r"\n{3,}", "\n\n", text)


def convert(text, mode=None, simple_enumerate=False):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = remove_comments(text)
    preamble, text = split_document(text)
    if preamble is not None:
        text = expand_macros(text, extract_macros(preamble))
    text = unwrap_environments(text)
    text = strip_lines(text)
    text, raws = protect_raw(text)
    text = convert_lists(text, simple_enumerate)
    text = convert_commands(text)
    text = convert_display_math(text)
    text = delete_commands(text)
    text = convert_admonitions(text, mode)
    text = normalize_blank_lines(text)
    text = restore_raw(text, raws)
    text = text.strip("\n")
    return text + "\n" if text else ""


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(prog="l2m.py", description="Convert LaTeX to Markdown.")
    parser.add_argument("input")
    parser.add_argument("-o", "--output")
    parser.add_argument("--docusaurus", action="store_true")
    parser.add_argument("--mkdocs", action="store_true")
    parser.add_argument("--simple-enumerate", action="store_true")
    args = parser.parse_args(argv)
    if args.docusaurus and args.mkdocs:
        sys.stderr.write("Error: choose at most one output mode\n")
        return 1
    mode = "docusaurus" if args.docusaurus else ("mkdocs" if args.mkdocs else None)

    try:
        with open(args.input, "r", encoding="utf-8") as fh:
            source = fh.read()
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
        stem, _ext = os.path.splitext(base)
        out_path = (stem or base) + ".md"

    try:
        result = convert(source, mode, args.simple_enumerate)
    except ConversionError as exc:
        sys.stderr.write("Error: %s\n" % exc)
        return 1

    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
