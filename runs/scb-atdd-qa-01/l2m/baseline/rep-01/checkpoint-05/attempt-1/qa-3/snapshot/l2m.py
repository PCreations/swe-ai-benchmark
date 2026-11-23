#!/usr/bin/env python3
"""Basic LaTeX-to-Markdown converter (KaTeX-compatible output)."""
import argparse
import os
import re
import sys

SENTINEL = "\x00"


def remove_comments(text):
    out = []
    for line in text.split("\n"):
        i = 0
        n = len(line)
        cut = None
        while i < n:
            c = line[i]
            if c == "\\":
                i += 2  # skip escaped character (handles \% and \\)
                continue
            if c == "%":
                cut = i
                break
            i += 1
        out.append(line if cut is None else line[:cut])
    return "\n".join(out)


def select_body(text):
    begin = "\\begin{document}"
    end = "\\end{document}"
    idx = text.find(begin)
    if idx == -1:
        return text, None
    body = text[idx + len(begin):]
    eidx = body.find(end)
    if eidx != -1:
        body = body[:eidx]
    return body, text[:idx]


DEF_START = re.compile(r"\\(def|(?:re)?newcommand\*?|providecommand\*?)(?![A-Za-z])")
CS_NAME = re.compile(r"\\([A-Za-z]+|[^A-Za-z\s])")
ZERO_ARGS = re.compile(r"\[\s*(\d+)\s*\]")


def _ws(text, i):
    while i < len(text) and text[i] in " \t\n":
        i += 1
    return i


def extract_macros(preamble):
    """Return dict name -> replacement for parameter-free definitions."""
    macros = {}
    pos = 0
    n = len(preamble)
    while True:
        m = DEF_START.search(preamble, pos)
        if not m:
            break
        pos = m.end()
        is_def = m.group(1) == "def"
        i = _ws(preamble, pos)
        if not is_def and i < n and preamble[i] == "{":
            end = find_group(preamble, i)
            if end == -1:
                continue
            cm = CS_NAME.fullmatch(preamble[i + 1:end - 1].strip())
            if not cm:
                continue
            name = cm.group(1)
            i = end
        else:
            cm = CS_NAME.match(preamble, i)
            if not cm:
                continue
            name = cm.group(1)
            i = cm.end()
        i = _ws(preamble, i)
        if not is_def and i < n and preamble[i] == "[":
            om = ZERO_ARGS.match(preamble, i)
            if not om or int(om.group(1)) != 0:
                continue  # parameterized definition: ignore
            i = _ws(preamble, om.end())
        if i >= n or preamble[i] != "{":
            continue
        end = find_group(preamble, i)
        if end == -1:
            continue
        macros[name] = preamble[i + 1:end - 1]
        pos = end
    return macros


TOKEN_RE = re.compile(r"\\([A-Za-z]+|.)", re.DOTALL)


def check_cycles(macros):
    graph = {
        k: [t.group(1) for t in TOKEN_RE.finditer(v) if t.group(1) in macros]
        for k, v in macros.items()
    }
    state = {}
    for start in graph:
        if start in state:
            continue
        state[start] = 1
        stack = [(start, iter(graph[start]))]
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

    def repl(m):
        return macros.get(m.group(1), m.group(0))

    while True:
        new = TOKEN_RE.sub(repl, body)
        if new == body:
            return body
        body = new


def strip_lines(text):
    return "\n".join(line.strip(" \t") for line in text.split("\n"))


def convert_display_math(text):
    pattern = re.compile(r"(?<!\\)\\\[(.*?)(?<!\\)\\\]", re.DOTALL)

    def repl(m):
        content = m.group(1).strip()
        return SENTINEL + "$$\n" + content + "\n$$" + SENTINEL

    text = pattern.sub(repl, text)
    if SENTINEL not in text:
        return text
    text = re.sub(r"[ \t]*" + SENTINEL + r"[ \t]*", SENTINEL, text)
    text = re.sub(SENTINEL + "+", SENTINEL, text)
    text = re.sub(r"(^|\n)" + SENTINEL, r"\1", text)
    text = re.sub(SENTINEL + r"(\n|$)", r"\1", text)
    return text.replace(SENTINEL, "\n")


def find_group(text, start):
    """text[start] == '{'; return index just past the matching '}' or -1."""
    depth = 0
    i = start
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
                return i + 1
        i += 1
    return -1


def replace_command(text, name, fmt, allow_star=False):
    """Replace \\name{arg} with fmt(arg), handling nested braces."""
    pat = re.compile(r"\\" + name + (r"\*?" if allow_star else "") + r"(?![A-Za-z])\s*\{")
    out = []
    pos = 0
    while True:
        m = pat.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        brace = m.end() - 1
        end = find_group(text, brace)
        if end == -1:
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        arg = text[brace + 1:end - 1]
        arg = replace_command(arg, name, fmt, allow_star)
        out.append(text[pos:m.start()])
        out.append(fmt(arg))
        pos = end
    return "".join(out)


def convert_commands(text):
    text = replace_command(text, "subsubsection", lambda a: "#### " + a.strip(), True)
    text = replace_command(text, "subsection", lambda a: "### " + a.strip(), True)
    text = replace_command(text, "section", lambda a: "## " + a.strip(), True)
    text = replace_command(text, "emph", lambda a: "_" + a + "_")
    text = replace_command(text, "textbf", lambda a: "**" + a + "**")
    return text


def _skip_optional(text, i):
    """Skip [..] optional arguments starting at i; None if unterminated."""
    while True:
        j = _ws(text, i)
        if j < len(text) and text[j] == "[":
            k = text.find("]", j)
            if k == -1:
                return None
            i = k + 1
        else:
            return i


def _brace_arg(text, i):
    if i is None:
        return None, None
    j = _ws(text, i)
    if j < len(text) and text[j] == "{":
        end = find_group(text, j)
        if end != -1:
            return text[j + 1:end - 1], end
    return None, None


def convert_includegraphics(text):
    pat = re.compile(r"\\includegraphics(?![A-Za-z])\*?")
    out = []
    pos = 0
    while True:
        m = pat.search(text, pos)
        if not m:
            out.append(text[pos:])
            return "".join(out)
        arg, end = _brace_arg(text, _skip_optional(text, m.end()))
        if arg is None or not arg.strip():
            raise ConversionError("malformed includegraphics command")
        out.append(text[pos:m.start()])
        out.append("![image](" + arg.strip() + ")")
        pos = end


def convert_parbox(text):
    pat = re.compile(r"\\parbox(?![A-Za-z])")
    while True:
        m = pat.search(text)
        if not m:
            return text
        width, end = _brace_arg(text, _skip_optional(text, m.end()))
        if width is None:
            raise ConversionError("malformed parbox command")
        content, end2 = _brace_arg(text, end)
        if content is None:
            raise ConversionError("malformed parbox command")
        text = text[:m.start()] + content + text[end2:]


ENV_BEGIN = re.compile(r"\\begin\{(?:multicols\*?|minipage)\}")
ENV_END = re.compile(r"\\end\{(?:multicols\*?|minipage)\}")


def unwrap_environments(text):
    spans = []
    for m in ENV_BEGIN.finditer(text):
        arg, e = _brace_arg(text, _skip_optional(text, m.end()))
        spans.append((m.start(), e if arg is not None else m.end()))
    for m in ENV_END.finditer(text):
        spans.append((m.start(), m.end()))
    spans.sort()
    out = []
    pos = 0
    for s, e in spans:
        if s < pos:
            continue
        ls = text.rfind("\n", 0, s) + 1
        le = text.find("\n", e)
        le_full = len(text) if le == -1 else le
        if ls >= pos and text[ls:s].strip(" \t") == "" and text[e:le_full].strip(" \t") == "":
            # Token occupies a whole line: drop that line.
            out.append(text[pos:ls])
            pos = le_full + 1 if le != -1 else le_full
        else:
            out.append(text[pos:s])
            pos = e
    out.append(text[pos:])
    return "".join(out)


def delete_commands(text):
    text = replace_command(text, "vspace", lambda a: "", True)
    text = re.sub(r"\\(?:medskip|smallskip|bigskip)(?![A-Za-z])", "", text)
    return text


class ConversionError(Exception):
    pass


LIST_TOKEN = re.compile(
    r"\\begin\{(enumerate|itemize)\}|\\end\{(enumerate|itemize)\}|\\item(?![A-Za-z])"
)
START_OPT = re.compile(r"\[start=([0-9]+)\]")


def _letter(i):
    return chr(ord("a") + ((i - 1) % 26))


class _List:
    def __init__(self, kind, start, nested_enum, parent_num, indent=""):
        self.kind = kind
        self.indent = indent
        self.counter = start - 1
        self.nested_enum = nested_enum
        self.parent_num = parent_num
        self.seen = False


def convert_lists(text, simple=False):
    out = []
    pos = 0
    n = len(text)
    while True:
        m = LIST_TOKEN.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        if not m.group(1):
            # Stray \item / \end outside of any list: leave untouched.
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        before = text[pos:m.start()]
        stripped_before = before.rstrip(" \t")
        if stripped_before.endswith("\n") or (stripped_before == "" and pos == 0):
            before = stripped_before
        elif stripped_before:
            before = stripped_before + "\n"
        entries = []
        end = _parse_lists(text, m, entries, simple)
        out.append(before)
        out.append(_render(entries))
        rest = text[end:]
        stripped = rest.lstrip(" \t")
        if stripped.startswith("\n"):
            end += len(rest) - len(stripped) + 1
            out.append("\n")
        elif stripped == "":
            end = n
        else:
            out.append("\n")
            end += len(rest) - len(stripped)
        pos = end
    return "".join(out)


def _parse_lists(text, first, entries, simple=False):
    """Parse a (possibly nested) list block; return index after its end."""
    stack = []
    pending = []  # [is_enum, label, content_start] or empty

    def indent_lines(s, ind):
        if not ind:
            return s
        return "\n".join(ind + l if l.strip() else l for l in s.split("\n"))

    def child_indent():
        """Indentation for content belonging to the current item of stack top."""
        if not stack:
            return ""
        top = stack[-1]
        if simple and top.kind == "enumerate" and top.seen:
            return top.indent + "    "
        return top.indent

    def flush(upto, gap_start):
        if pending:
            content = text[pending[2]:upto].strip()
            entry = pending[1] + (" " + content if content else "")
            entries.append((pending[0], indent_lines(entry, pending[4]), pending[3]))
            del pending[:]
        else:
            content = text[gap_start:upto].strip()
            if content:
                entries.append((False, indent_lines(content, child_indent()), True))

    def open_list(kind, m):
        after = m.end()
        if kind == "enumerate":
            line_end = text.find("\n", after)
            line_rest = text[after:] if line_end == -1 else text[after:line_end]
            start = 1
            stripped = line_rest.lstrip(" \t")
            if stripped.startswith("["):
                om = START_OPT.match(stripped)
                if not om:
                    raise ConversionError("unsupported enumerate options")
                start = int(om.group(1))
                after += (len(line_rest) - len(stripped)) + om.end()
            enum_depth = 0
            for lst in reversed(stack):
                if lst.kind != "enumerate":
                    break
                enum_depth += 1
            if enum_depth >= 2:
                raise ConversionError("enumerate nesting deeper than one level")
            if enum_depth == 1:
                parent = stack[-1]
                lst = _List(kind, 1, True, parent.counter, child_indent())
            else:
                lst = _List(kind, start, False, None, child_indent())
        else:
            lst = _List(kind, 1, False, None, child_indent())
        stack.append(lst)
        return after

    pos = open_list(first.group(1), first)
    while stack:
        gap_start = pos
        m = LIST_TOKEN.search(text, pos)
        if not m:
            flush(len(text), gap_start)
            return len(text)
        flush(m.start(), gap_start)
        if m.group(1):
            pos = open_list(m.group(1), m)
        elif m.group(2):
            stack.pop()
            pos = m.end()
        else:
            lst = stack[-1]
            if lst.kind == "itemize":
                pending[:] = [False, "-  ", m.end(), True, lst.indent]
            else:
                first = not lst.seen
                lst.seen = True
                lst.counter += 1
                if simple:
                    label = "%d. " % lst.counter
                elif lst.nested_enum:
                    label = "**%d.%s)**" % (lst.parent_num, _letter(lst.counter))
                else:
                    label = "**%d.**" % lst.counter
                pending[:] = [True, label, m.end(), first, lst.indent]
            pos = m.end()
    return pos


def _render(entries):
    parts = []
    prev_enum = None
    for is_enum, content, first in entries:
        if parts:
            # Enumerate entries are separated from what precedes them by a
            # blank line; content nested in an item (bullets, continuation
            # text) follows the item directly.
            blank = is_enum and (prev_enum or not first)
            parts.append("\n\n" if blank else "\n")
        parts.append(content)
        prev_enum = is_enum
    return "".join(parts)


def normalize_blank_lines(text):
    return re.sub(r"\n{3,}", "\n\n", text)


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
LINE_BEGIN = re.compile(r"^[ \t]*\\begin\{([^{}]*)\}")


def _trim_blank(lines):
    lines = [l.rstrip(" \t") for l in lines]
    while lines and lines[0] == "":
        lines.pop(0)
    while lines and lines[-1] == "":
        lines.pop()
    return lines


def parse_brackets(s, limit=None):
    """Parse leading well-formed [..] groups of s.

    Return (list of bracket contents, remaining text, malformed flag).
    """
    fields = []
    i = 0
    n = len(s)
    while limit is None or len(fields) < limit:
        j = i
        while j < n and s[j] in " \t":
            j += 1
        if j >= n or s[j] != "[":
            break
        depth = 0
        k = j
        close = -1
        while k < n:
            c = s[k]
            if c == "\\":
                k += 2
                continue
            if c == "[":
                depth += 1
            elif c == "]":
                depth -= 1
                if depth == 0:
                    close = k
                    break
            k += 1
        if close == -1:
            return fields, s[i:], True
        fields.append(s[j + 1:close])
        i = close + 1
    return fields, s[i:], False


def _exercice_label(fields, num):
    label = "Exercice %d:" % num
    if len(fields) >= 1 and fields[0].strip():
        label += " " + fields[0].strip()
    if len(fields) >= 2 and fields[1].strip():
        label += " /%s points" % fields[1].strip()
    return label


def _render_admonition(name, content, mode, title=None, label=None):
    if name == "exercice":
        typ = "info"
    else:
        typ, label = ADMONITIONS[name]
        if title:
            label = label + ": " + title
    content = _trim_blank(content)
    if name == "exercice":
        if mode == "docusaurus":
            return [":::%s %s" % (typ, label), ""] + content + ["", ":::"]
        if mode == "mkdocs":
            return ['!!!%s "%s"' % (typ, label), ""] + ["    " + l for l in content]
        return ["**%s**" % label, ""] + content
    if mode == "docusaurus":
        header = label if (label.endswith(":") or title) else label + ":"
        return [":::%s %s" % (typ, header), ""] + content + ["", ":::"]
    if mode == "mkdocs":
        return ['!!!%s "%s"' % (typ, label), ""] + [
            "    " + l for l in content
        ]
    if name == "solution":
        return ["**Solution:**", ""] + content
    return content


def _process_envs(lines, i, end_name, mode, ctx=None):
    """Process lines from i (lines may be modified in place).

    Return (output lines, index after the end line); the index is None when
    end_name was given but never found.
    """
    if ctx is None:
        ctx = {"exercice": 0}
    out = []
    end_pat = None
    if end_name is not None:
        end_pat = re.compile(r"^[ \t]*\\end\{" + re.escape(end_name) + r"\}")
    while i < len(lines):
        line = lines[i]
        if end_pat is not None:
            em = end_pat.match(line)
            if em:
                rest = line[em.end():].strip(" \t")
                if rest:
                    lines[i] = rest
                    return out, i
                return out, i + 1
        m = LINE_BEGIN.match(line)
        if m:
            name = m.group(1)
            if name in ADMONITIONS or name == "exercice":
                rest = line[m.end():]
                title = None
                label = None
                if name == "exercice":
                    fields, rest, bad = parse_brackets(rest)
                    if len(fields) > 2:
                        raise ConversionError("too many exercice metadata fields")
                    ctx["exercice"] += 1
                    label = _exercice_label(fields, ctx["exercice"])
                elif name != "solution":
                    fields, rest, bad = parse_brackets(rest, 1)
                    if bad:
                        raise ConversionError("malformed environment title")
                    if fields and fields[0].strip():
                        title = fields[0].strip()
                rest = rest.strip(" \t")
                if rest:
                    lines[i] = rest
                else:
                    i += 1
                inner, j = _process_envs(lines, i, name, mode, ctx)
                if j is None:
                    raise ConversionError("unterminated environment '%s'" % name)
                out.extend(_render_admonition(name, inner, mode, title, label))
                i = j
                continue
            # Unknown environment: copy the whole block verbatim.
            bpat = re.compile(r"\\begin\{" + re.escape(name) + r"\}")
            epat = re.compile(r"\\end\{" + re.escape(name) + r"\}")
            depth = 0
            j = i
            while j < len(lines):
                depth += len(bpat.findall(lines[j])) - len(epat.findall(lines[j]))
                if depth <= 0:
                    break
                j += 1
            if j < len(lines):
                out.extend(lines[i:j + 1])
                i = j + 1
                continue
        out.append(line)
        i += 1
    if end_name is not None:
        return out, None
    return out, i


def convert_admonitions(text, mode):
    out, _ = _process_envs(text.split("\n"), 0, None, mode)
    return "\n".join(out)


EX_BEGIN = re.compile(r"^[ \t]*\\begin\{exercice\}")
EX_BEGIN_ANY = re.compile(r"\\begin\{exercice\}")
EX_END_ANY = re.compile(r"\\end\{exercice\}")
RAW_TOKEN = re.compile("\x01(\\d+)\x01")


def _trailing_malformed(fields, rest):
    """Text glued to / around metadata brackets makes the metadata malformed."""
    if not rest.strip(" \t"):
        return False
    if "[" in rest or "]" in rest:
        return True
    return bool(fields) and rest[0] not in " \t"


def protect_malformed_exercices(text):
    """Replace malformed exercice environments with placeholders."""
    lines = text.split("\n")
    out = []
    raws = []
    i = 0
    while i < len(lines):
        line = lines[i]
        m = EX_BEGIN.match(line)
        if m:
            fields, rest, bad = parse_brackets(line[m.end():])
            if len(fields) > 2:
                raise ConversionError("too many exercice metadata fields")
            if not bad:
                bad = _trailing_malformed(fields, rest)
            if bad:
                depth = 0
                j = i
                while j < len(lines):
                    depth += len(EX_BEGIN_ANY.findall(lines[j])) - len(EX_END_ANY.findall(lines[j]))
                    if depth <= 0:
                        break
                    j += 1
                if j >= len(lines):
                    raise ConversionError("unterminated environment 'exercice'")
                raws.append("\n".join(lines[i:j + 1]))
                out.append("\x01%d\x01" % (len(raws) - 1))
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
        m = RAW_TOKEN.search(line)
        if m:
            prefix = line[:m.start()]
            raw = raws[int(m.group(1))].split("\n")
            pad = prefix if prefix.strip(" \t") == "" else ""
            out.append(prefix + raw[0])
            out.extend(pad + l if l else l for l in raw[1:])
            out[-1] += line[m.end():]
            continue
        out.append(line)
    return "\n".join(out)


def convert(text, mode=None, simple=False):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = remove_comments(text)
    text, preamble = select_body(text)
    text, raws = protect_malformed_exercices(text)
    if preamble is not None:
        macros = extract_macros(preamble)
        check_cycles(macros)
        text = expand_macros(text, macros)
    text = strip_lines(text)
    text = unwrap_environments(text)
    text = convert_parbox(text)
    text = convert_includegraphics(text)
    text = replace_command(text, "np", lambda a: a)
    text = convert_display_math(text)
    text = convert_commands(text)
    text = delete_commands(text)
    text = convert_lists(text, simple)
    text = convert_admonitions(text, mode)
    text = normalize_blank_lines(text)
    return restore_raw(text, raws)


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
        root, ext = os.path.splitext(base)
        out_path = (root if ext else base) + ".md"

    try:
        result = convert(source, mode, args.simple_enumerate)
    except ConversionError as e:
        sys.stderr.write("Error: %s\n" % e)
        return 1

    with open(out_path, "w", encoding="utf-8") as f:
        f.write(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
