#!/usr/bin/env python3
"""Basic LaTeX-to-Markdown (KaTeX-compatible) converter."""

import argparse
import os
import re
import sys

BEGIN_DOC = "\\begin{document}"
END_DOC = "\\end{document}"


def strip_comment(line):
    """Remove from the first unescaped '%' to end of line."""
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\":
            i += 2  # skip escaped character (e.g. \% or \\)
            continue
        if ch == "%":
            return line[:i]
        i += 1
    return line


def remove_comments(text):
    return "\n".join(strip_comment(line) for line in text.split("\n"))


class ConversionError(Exception):
    pass


def _read_group(text, i):
    """Read a balanced {...} group starting at text[i] == '{'.

    Returns (content, index_after) or None if malformed/unclosed."""
    if i >= len(text) or text[i] != "{":
        return None
    depth = 0
    j = i
    n = len(text)
    while j < n:
        ch = text[j]
        if ch == "\\":
            j += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[i + 1:j], j + 1
        j += 1
    return None


def _read_optional(text, i):
    """Read a [...] group at text[i] == '['. Returns index after or None."""
    depth = 0
    j = i + 1
    n = len(text)
    while j < n:
        ch = text[j]
        if ch == "\\":
            j += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif ch == "]" and depth <= 0:
            return j + 1
        elif ch == "\n":
            return None
        j += 1
    return None


def _skip_spaces(text, i):
    while i < len(text) and text[i] in " \t":
        i += 1
    return i


_CMD_NAME_RE = re.compile(r"\\([A-Za-z]+|.)")
_DEF_START_RE = re.compile(r"\\(def|newcommand\*?)(?![A-Za-z])")


def extract_macros(preamble):
    """Collect parameter-free \\def / \\newcommand definitions."""
    macros = {}
    pos = 0
    while True:
        m = _DEF_START_RE.search(preamble, pos)
        if not m:
            break
        pos = m.end()
        i = _skip_spaces(preamble, m.end())
        if m.group(1) == "def":
            nm = _CMD_NAME_RE.match(preamble, i)
            if not nm:
                continue
            name = nm.group(1)
            i = nm.end()
        else:
            grp = _read_group(preamble, i)
            if grp is not None:
                inner, i = grp
                nm = _CMD_NAME_RE.fullmatch(inner.strip())
                if not nm:
                    continue
                name = nm.group(1)
            else:
                nm = _CMD_NAME_RE.match(preamble, i)
                if not nm:
                    continue
                name = nm.group(1)
                i = nm.end()
        i = _skip_spaces(preamble, i)
        grp = _read_group(preamble, i)
        if grp is None:
            continue  # parameterized or malformed: ignore
        repl, end = grp
        macros[name] = repl
        pos = end
    return macros


def _macro_pattern(names):
    alts = sorted((re.escape(n) for n in names), key=len, reverse=True)
    return re.compile(r"\\(" + "|".join(alts) + r")(?![A-Za-z])")


def _check_cycles(macros):
    pattern = _macro_pattern(macros)
    graph = {name: set(pattern.findall(body)) for name, body in macros.items()}
    state = {}

    def visit(node):
        state[node] = 1
        for nxt in graph[node]:
            st = state.get(nxt)
            if st == 1:
                return True
            if st is None and visit(nxt):
                return True
        state[node] = 2
        return False

    for name in graph:
        if name not in state and visit(name):
            raise ConversionError("cyclic macro definition")


def expand_macros(body, macros):
    if not macros:
        return body
    _check_cycles(macros)
    pattern = _macro_pattern(macros)
    prev = None
    while prev != body:
        prev = body
        body = pattern.sub(lambda m: macros[m.group(1)], body)
    return body


def _process_command(text, name, handler):
    pattern = re.compile(r"\\" + name + r"(?![A-Za-z])")
    out = []
    pos = 0
    while True:
        m = pattern.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        out.append(text[pos:m.start()])
        repl, pos = handler(text, m.end())
        out.append(repl)
    return "".join(out)


def _includegraphics_handler(text, i):
    i = _skip_spaces(text, i)
    if i < len(text) and text[i] == "[":
        i = _read_optional(text, i)
        if i is None:
            raise ConversionError("malformed includegraphics command")
        i = _skip_spaces(text, i)
    grp = _read_group(text, i)
    if grp is None:
        raise ConversionError("malformed includegraphics command")
    path, end = grp
    return "![image](%s)" % path.strip(), end


def _parbox_handler(text, i):
    i = _skip_spaces(text, i)
    if i < len(text) and text[i] == "[":
        i = _read_optional(text, i)
        if i is None:
            raise ConversionError("malformed parbox command")
        i = _skip_spaces(text, i)
    grp = _read_group(text, i)
    if grp is None:
        raise ConversionError("malformed parbox command")
    i = _skip_spaces(text, grp[1])
    grp = _read_group(text, i)
    if grp is None:
        raise ConversionError("malformed parbox command")
    return _process_command(grp[0], "parbox", _parbox_handler), grp[1]


def _np_handler(text, i):
    grp = _read_group(text, i)
    if grp is None:
        return "\\np", i
    return grp[0], grp[1]


_UNWRAP_BEGIN_RE = re.compile(
    r"\\begin\{(?:multicols|minipage)\}(?:\[[^\]\n]*\])*"
    r"(?:\{[^{}\n]*(?:\{[^{}\n]*\}[^{}\n]*)*\})?")
_UNWRAP_END_RE = re.compile(r"\\end\{(?:multicols|minipage)\}")


def unwrap_environments(text):
    text = _UNWRAP_BEGIN_RE.sub("", text)
    text = _UNWRAP_END_RE.sub("", text)
    return text


def convert_special_commands(text):
    text = _process_command(text, "includegraphics", _includegraphics_handler)
    text = _process_command(text, "parbox", _parbox_handler)
    text = _process_command(text, "np", _np_handler)
    return text


def select_body(text):
    start = text.find(BEGIN_DOC)
    if start == -1:
        return text
    body = text[start + len(BEGIN_DOC):]
    end = body.find(END_DOC)
    if end != -1:
        body = body[:end]
    return body


def strip_lines(text):
    return "\n".join(line.strip(" \t") for line in text.split("\n"))


_DISPLAY_RE = re.compile(r"[ \t]*\\\[(.*?)\\\][ \t]*", re.DOTALL)


def _display_repl(match):
    content = match.group(1).strip(" \t\n")
    return "\n$$\n" + content + "\n$$\n"


def convert_display_math(text):
    return _DISPLAY_RE.sub(_display_repl, text)


_BRACE_ARG = r"\{([^{}]*)\}"
_SUBSTITUTIONS = [
    (re.compile(r"\\subsubsection\*?" + _BRACE_ARG), r"#### \1"),
    (re.compile(r"\\subsection\*?" + _BRACE_ARG), r"### \1"),
    (re.compile(r"\\section\*?" + _BRACE_ARG), r"## \1"),
    (re.compile(r"\\emph" + _BRACE_ARG), r"_\1_"),
    (re.compile(r"\\textbf" + _BRACE_ARG), r"**\1**"),
]

_DELETIONS = [
    re.compile(r"\\vspace\*?\{[^{}]*\}"),
    re.compile(r"\\(?:medskip|smallskip|bigskip)(?![A-Za-z])"),
]


def convert_commands(text):
    for pattern, repl in _SUBSTITUTIONS:
        # Repeat to handle nested formatting such as \textbf{\emph{x}}.
        prev = None
        while prev != text:
            prev = text
            text = pattern.sub(lambda m, r=repl: m.expand(r), text)
    for pattern in _DELETIONS:
        text = pattern.sub("", text)
    return text


_BEGIN_LIST_RE = re.compile(r"^\\begin\{(enumerate|itemize)\}(.*)$")
_END_LIST_RE = re.compile(r"^\\end\{(enumerate|itemize)\}(.*)$")
_ITEM_RE = re.compile(r"^\\item(?![A-Za-z])[ \t]*(.*)$")
_START_OPT_RE = re.compile(r"^\[start=([0-9]+)\]")


class _ListFrame:
    def __init__(self, kind, level=0, start=1, parent_number=None):
        self.kind = kind
        self.level = level
        self.next_number = start
        self.next_letter = 0
        self.parent_number = parent_number
        self.current_number = None


def _parse_enum_options(rest):
    rest = rest.strip(" \t")
    if not rest.startswith("["):
        return 1, rest
    m = _START_OPT_RE.match(rest)
    if not m:
        raise ConversionError("unsupported enumerate options")
    return int(m.group(1)), rest[m.end():].strip(" \t")


def convert_lists(text, simple=False):
    out = []
    stack = []
    # Kind of the last emitted list line: "enum", "bullet" or None.
    last = {"kind": None}

    def emit_item(frame, content):
        if frame.kind == "itemize":
            out.append("-   " + content)
            last["kind"] = "bullet"
            return
        if simple:
            number = frame.next_number
            frame.current_number = number
            frame.next_number += 1
            label = "    " * frame.level + "%d. " % number
        elif frame.level == 0:
            number = frame.next_number
            frame.current_number = number
            frame.next_number += 1
            label = "**%d.**" % number
        else:
            letter = chr(ord("a") + frame.next_letter % 26)
            frame.next_letter += 1
            label = "**%d.%s)**" % (frame.parent_number, letter)
        if last["kind"] == "enum":
            out.append("")
        out.append((label + " " + content).rstrip(" "))
        last["kind"] = "enum"

    for line in text.split("\n"):
        m = _BEGIN_LIST_RE.match(line)
        if m:
            kind, rest = m.group(1), m.group(2)
            parent = stack[-1] if stack else None
            if kind == "enumerate":
                start, rest = _parse_enum_options(rest)
                if parent is not None and parent.kind == "enumerate":
                    level = parent.level + 1
                    if level > 1:
                        raise ConversionError(
                            "enumerate nesting deeper than one level")
                    pnum = parent.current_number
                    if pnum is None:
                        pnum = parent.next_number
                    frame = _ListFrame(kind, level, start, pnum)
                else:
                    frame = _ListFrame(kind, 0, start)
            else:
                frame = _ListFrame(kind)
            if not stack:
                out.append("")
                last["kind"] = None
            stack.append(frame)
            continue
        if stack:
            m = _END_LIST_RE.match(line)
            if m:
                stack.pop()
                if not stack:
                    out.append("")
                    last["kind"] = None
                    rest = m.group(2).strip(" \t")
                    if rest:
                        out.append(rest)
                continue
            m = _ITEM_RE.match(line)
            if m:
                emit_item(stack[-1], m.group(1))
                continue
            if not line.strip():
                continue
            # Continuation text of the current item.
            if out and out[-1] and last["kind"] is not None:
                out[-1] = out[-1] + " " + line
            else:
                out.append(line)
            continue
        out.append(line)
    return "\n".join(out)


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
SOLUTION_ENV = "solution"

_ENV_BEGIN_RE = re.compile(r"^\\begin\{([^{}]*)\}(.*)$")
_ENV_END_RE = re.compile(r"^\\end\{([^{}]*)\}(.*)$")


EXERCICE_ENV = "exercice"


def _is_recognized(name):
    return name in THEOREM_ENVS or name in (SOLUTION_ENV, EXERCICE_ENV)


def _parse_metadata(rest):
    """Parse leading [..] groups. Returns (fields, remaining) or None if
    a bracket is malformed."""
    fields = []
    i = _skip_spaces(rest, 0)
    while i < len(rest) and rest[i] == "[":
        end = _read_optional(rest, i)
        if end is None:
            return None
        fields.append(rest[i + 1:end - 1].strip(" \t"))
        i = _skip_spaces(rest, end)
    return fields, rest[i:]


def _parse_exercice_meta(rest):
    parsed = _parse_metadata(rest)
    if parsed is None:
        return None
    fields, remaining = parsed
    if len(fields) > 2:
        raise ConversionError("too many exercice metadata fields")
    return fields, remaining


def _parse_title(rest):
    """Parse an optional [Title] for theorem-like environments."""
    i = _skip_spaces(rest, 0)
    if i >= len(rest) or rest[i] != "[":
        return "", rest
    end = _read_optional(rest, i)
    if end is None:
        raise ConversionError("malformed environment title")
    return rest[i + 1:end - 1].strip(" \t"), rest[end:].strip(" \t")


_RAW_BEGIN_RE = re.compile(r"^[ \t]*\\begin\{exercice\}(.*)$")
_RAW_END_RE = re.compile(r"^[ \t]*\\end\{exercice\}")
_PLACEHOLDER = "\x00RAWBLOCK%d\x00"
_PLACEHOLDER_RE = re.compile(r"^([ \t]*)\x00RAWBLOCK(\d+)\x00[ \t]*$", re.M)


def protect_malformed_exercices(text):
    """Replace exercice environments with malformed metadata by
    placeholders so that they are preserved verbatim."""
    lines = text.split("\n")
    out = []
    raw = []
    i = 0
    n = len(lines)
    while i < n:
        m = _RAW_BEGIN_RE.match(lines[i])
        if m and _parse_exercice_meta(m.group(1)) is None:
            depth = 0
            end = None
            for j in range(i, n):
                if _RAW_BEGIN_RE.match(lines[j]):
                    depth += 1
                elif _RAW_END_RE.match(lines[j]):
                    depth -= 1
                    if depth == 0:
                        end = j
                        break
            if end is not None:
                out.append(_PLACEHOLDER % len(raw))
                raw.append(lines[i:end + 1])
                i = end + 1
                continue
        out.append(lines[i])
        i += 1
    return "\n".join(out), raw


def restore_raw(text, raw):
    if not raw:
        return text

    def repl(m):
        prefix = m.group(1)
        return "\n".join((prefix + l) if l.strip() else l
                         for l in raw[int(m.group(2))])
    return _PLACEHOLDER_RE.sub(repl, text)


def _find_unknown_end(lines, i, name):
    """Index of the line closing unknown env `name` opened at i, or None."""
    depth = 0
    for j in range(i, len(lines)):
        m = _ENV_BEGIN_RE.match(lines[j])
        if m and m.group(1) == name:
            depth += 1
            continue
        m = _ENV_END_RE.match(lines[j])
        if m and m.group(1) == name:
            depth -= 1
            if depth == 0:
                return j
    return None


def _trim_blank(lines):
    start, end = 0, len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return lines[start:end]


def _render_block(name, content, mode, label=None):
    content = _trim_blank(content)
    if name == SOLUTION_ENV:
        typ, label = "tip", "Solution:"
        plain_head = ["**Solution:**", ""]
    elif name == EXERCICE_ENV:
        typ = "info"
        plain_head = ["**%s**" % label, ""]
    else:
        typ, base = THEOREM_ENVS[name]
        label = base + ": " + label if label else base
        plain_head = []
    dlabel = label
    if name in THEOREM_ENVS and label == THEOREM_ENVS[name][1]:
        dlabel = label + ":"
    if mode == "docusaurus":
        # Theorem labels get a trailing colon; "Solution:" already has one.
        head = ":::%s %s" % (typ, dlabel)
        return ["", head, ""] + content + ["", ":::", ""]
    if mode == "mkdocs":
        body = [("    " + l) if l.strip() else "" for l in content]
        return ["", '!!!%s "%s"' % (typ, label), ""] + body + [""]
    return [""] + plain_head + content + [""]


def _parse_envs(lines, i, closing, mode, state):
    """Parse lines from i until \\end{closing} (or EOF when closing is None).

    Returns (output_lines, index_after, trailing_text_after_end)."""
    out = []
    n = len(lines)
    while i < n:
        line = lines[i]
        if closing is not None:
            m = _ENV_END_RE.match(line)
            if m and m.group(1) == closing:
                return out, i + 1, m.group(2).strip(" \t")
        m = _ENV_BEGIN_RE.match(line)
        if m:
            name, rest = m.group(1), m.group(2).strip(" \t")
            if _is_recognized(name):
                label = None
                if name == EXERCICE_ENV:
                    fields, rest = _parse_exercice_meta(rest)
                    rest = rest.strip(" \t")
                    state["exercice"] += 1
                    label = "Exercice %d:" % state["exercice"]
                    if fields and fields[0]:
                        label += " " + fields[0]
                    if len(fields) > 1 and fields[1]:
                        label += " /%s points" % fields[1]
                elif name in THEOREM_ENVS:
                    label, rest = _parse_title(rest)
                inner, i, after = _parse_envs(lines, i + 1, name, mode, state)
                if rest:
                    inner = [rest] + inner
                out.extend(_render_block(name, inner, mode, label))
                if after:
                    out.append(after)
                continue
            end = _find_unknown_end(lines, i, name)
            if end is not None:
                out.extend(lines[i:end + 1])
                i = end + 1
                continue
        out.append(line)
        i += 1
    if closing is not None:
        raise ConversionError("unterminated environment '%s'" % closing)
    return out, i, ""


def convert_admonitions(text, mode=None):
    out, _, _ = _parse_envs(text.split("\n"), 0, None, mode,
                            {"exercice": 0})
    return "\n".join(out)


def normalize_blank_lines(text):
    return re.sub(r"\n{3,}", "\n\n", text)


def convert(text, mode=None, simple_enumerate=False):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = remove_comments(text)
    start = text.find(BEGIN_DOC)
    macros = extract_macros(text[:start]) if start != -1 else {}
    text = select_body(text)
    text, raw = protect_malformed_exercices(text)
    text = expand_macros(text, macros)
    text = unwrap_environments(text)
    text = convert_special_commands(text)
    text = strip_lines(text)
    text = convert_lists(text, simple_enumerate)
    text = convert_display_math(text)
    text = convert_commands(text)
    text = convert_admonitions(text, mode)
    text = normalize_blank_lines(text)
    text = restore_raw(text, raw)
    return text.strip("\n") + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Convert LaTeX to Markdown.")
    parser.add_argument("input")
    parser.add_argument("-o", "--output")
    parser.add_argument("--docusaurus", action="store_true")
    parser.add_argument("--mkdocs", action="store_true")
    parser.add_argument("--simple-enumerate", action="store_true")
    args = parser.parse_args(argv)

    if args.docusaurus and args.mkdocs:
        sys.stderr.write("Error: choose at most one output mode\n")
        return 1
    mode = ("docusaurus" if args.docusaurus
            else "mkdocs" if args.mkdocs else None)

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
        base = os.path.splitext(os.path.basename(args.input))[0]
        out_path = base + ".md"

    try:
        result = convert(source, mode, args.simple_enumerate)
    except ConversionError as exc:
        sys.stderr.write("Error: %s\n" % exc)
        return 1

    with open(out_path, "w", encoding="utf-8") as f:
        f.write(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
