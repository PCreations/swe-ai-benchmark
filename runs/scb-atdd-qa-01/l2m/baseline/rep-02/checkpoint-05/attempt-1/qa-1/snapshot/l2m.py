#!/usr/bin/env python3
"""Convert a LaTeX source file into KaTeX-compatible Markdown."""
import argparse
import os
import re
import sys


def remove_comments(text):
    out = []
    for line in text.split("\n"):
        i = 0
        cut = None
        while i < len(line):
            c = line[i]
            if c == "\\":
                i += 2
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
        return text
    body = text[idx + len(begin):]
    eidx = body.find(end)
    if eidx != -1:
        body = body[:eidx]
    return body


def strip_lines(text):
    return "\n".join(line.strip(" \t") for line in text.split("\n"))


def find_group(text, start):
    """text[start] == '{'; return index just past matching '}' or -1."""
    depth = 0
    i = start
    while i < len(text):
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
    pattern = re.compile(r"\\" + name + (r"\*?" if allow_star else "") + r"\s*\{")
    pos = 0
    out = []
    while True:
        m = pattern.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        brace = m.end() - 1
        close = find_group(text, brace)
        if close == -1:
            out.append(text[pos:])
            break
        inner = text[brace + 1:close - 1]
        inner = replace_command(inner, name, fmt, allow_star)
        out.append(text[pos:m.start()])
        out.append(fmt(inner))
        pos = close
    return "".join(out)


DISPLAY_RE = re.compile(r"(?<!\\)\\\[(.*?)(?<!\\)\\\]", re.DOTALL)


def convert_display_math(text):
    out = []
    pos = 0
    for m in DISPLAY_RE.finditer(text):
        before = text[pos:m.start()]
        out.append(before)
        cur = "".join(out)
        stripped = cur.rstrip(" \t")
        out = [stripped]
        if stripped and not stripped.endswith("\n"):
            out.append("\n")
        content = strip_lines(m.group(1).strip())
        out.append("$$\n" + content + "\n$$" if content else "$$\n$$")
        pos = m.end()
        rest = text[pos:]
        lead = len(rest) - len(rest.lstrip(" \t"))
        pos += lead
        if pos < len(text) and text[pos] != "\n":
            out.append("\n")
    out.append(text[pos:])
    return "".join(out)


class ConvertError(Exception):
    pass


LIST_TOKEN_RE = re.compile(
    r"\\begin\{(enumerate|itemize)\}|\\end\{(enumerate|itemize)\}|\\item(?![A-Za-z])"
)
START_OPT_RE = re.compile(r"\[start=([0-9]+)\]")
NEST_ERR = "Error: enumerate nesting deeper than one level"


def _clean_lines(text):
    lines = [l.strip(" \t") for l in text.split("\n")]
    return "\n".join(l for l in lines if l)


def _new_node(kind, start=1):
    return {"kind": kind, "start": start, "items": [], "pre": []}


def _target(node):
    return node["items"][-1] if node["items"] else node["pre"]


def _parse_lists(text):
    """Split text into plain-text strings and top-level list nodes."""
    segments = []
    stack = []
    pos = 0
    plain_start = 0
    for m in LIST_TOKEN_RE.finditer(text):
        if m.start() < pos:
            continue
        if stack:
            between = text[pos:m.start()]
            if between.strip():
                _target(stack[-1]).append(between)
        end = m.end()
        if m.group(1):
            kind = m.group(1)
            node = _new_node(kind)
            if kind == "enumerate" and text.startswith("[", end):
                line_end = text.find("\n", end)
                if line_end == -1:
                    line_end = len(text)
                om = START_OPT_RE.match(text, end, line_end)
                if not om:
                    raise ConvertError("Error: unsupported enumerate options")
                node["start"] = int(om.group(1))
                end = om.end()
            if not stack:
                segments.append(text[plain_start:m.start()])
            else:
                _target(stack[-1]).append(node)
            stack.append(node)
        elif m.group(2):
            if stack and stack[-1]["kind"] == m.group(2):
                node = stack.pop()
                if not stack:
                    segments.append(node)
                    plain_start = end
        else:
            if stack:
                stack[-1]["items"].append([])
        pos = end
    if stack:
        tail = text[pos:]
        if tail.strip():
            _target(stack[-1]).append(tail)
        segments.append(stack[0])
    else:
        segments.append(text[plain_start:])
    return segments


def _check_depth(node, enum_depth):
    for seq in [node["pre"]] + node["items"]:
        for part in seq:
            if not isinstance(part, dict):
                continue
            if part["kind"] == "enumerate":
                d = enum_depth + 1 if node["kind"] == "enumerate" else 1
                if d > 2:
                    raise ConvertError(NEST_ERR)
                _check_depth(part, d)
            else:
                _check_depth(part, 0)


def _render_parts(parts, entries, parent, cur_num):
    for part in parts:
        if isinstance(part, str):
            c = _clean_lines(part)
            if c:
                entries.append(("text", c))
        elif part["kind"] == "enumerate" and parent["kind"] == "enumerate":
            pnum = cur_num if cur_num is not None else parent["start"] - 1
            _render_list(part, entries, pnum)
        else:
            _render_list(part, entries, None)


SIMPLE_ENUM = [False]


def _render_list(node, entries, parent_num=None):
    kind = node["kind"]
    simple = SIMPLE_ENUM[0]
    _render_parts(node["pre"], entries, node, None)
    for idx, item in enumerate(node["items"]):
        cur_num = None
        if kind == "itemize":
            label, etype = "-   ", "bullet"
        elif parent_num is not None:
            if simple:
                label = "    %d.  " % (idx + 1)
            else:
                label = "**%d.%s)** " % (parent_num, chr(ord("a") + idx % 26))
            etype = "enum"
        else:
            cur_num = node["start"] + idx
            fmt = "%d.  " if simple else "**%d.** "
            label, etype = fmt % cur_num, "enum"
        rest = list(item)
        first = []
        while rest and isinstance(rest[0], str):
            first.append(rest.pop(0))
        content = _clean_lines("\n".join(first))
        entries.append((etype, (label + content).rstrip(" ")))
        _render_parts(rest, entries, node, cur_num)


LIST_GAP = "\x00LISTGAP\x00"


def convert_lists(text):
    segments = _parse_lists(text)
    out = ""
    after_list = False
    for seg in segments:
        if isinstance(seg, str):
            if after_list:
                lead = seg[:len(seg) - len(seg.lstrip(" \t\n"))]
                seg = seg.lstrip(" \t\n")
                if not seg:
                    out += "\n"
                elif lead.count("\n") == 1:
                    out += LIST_GAP + seg
                else:
                    out += "\n\n" + seg
            else:
                out += seg
            after_list = False
            continue
        _check_depth(seg, 1 if seg["kind"] == "enumerate" else 0)
        entries = []
        _render_list(seg, entries)
        rendered = ""
        prev = None
        for etype, txt in entries:
            if prev is not None:
                gap = prev == "enum" and etype in ("enum", "bullet")
                rendered += "\n\n" if gap else "\n"
            rendered += txt
            prev = etype
        if after_list:
            out += "\n\n"
        else:
            stripped = out.rstrip(" \t\n")
            if stripped:
                gap = out[len(stripped):]
                # Mark a list that directly follows a text line in the source.
                sep = LIST_GAP if gap.count("\n") == 1 else "\n\n"
                out = stripped + sep
            else:
                # Keep leading body newlines, as for non-list content.
                out = out.replace(" ", "").replace("\t", "")
        out += rendered
        after_list = True
    if after_list:
        out += "\n"
    return out


CYCLE_ERR = "Error: cyclic macro definition"
IG_ERR = "Error: malformed includegraphics command"
PARBOX_ERR = "Error: malformed parbox command"
NEWCMD_RE = re.compile(
    r"\\newcommand\*?\s*(?:\{\s*\\([A-Za-z]+)\s*\}|\\([A-Za-z]+))\s*"
)
DEF_RE = re.compile(r"\\def\s*\\([A-Za-z]+)\s*")


def extract_macros(preamble):
    found = []
    for regex in (NEWCMD_RE, DEF_RE):
        for m in regex.finditer(preamble):
            name = m.group(1) or (m.group(2) if regex is NEWCMD_RE else None)
            pos = m.end()
            if pos >= len(preamble) or preamble[pos] != "{":
                continue  # parameterized or malformed
            close = find_group(preamble, pos)
            if close == -1:
                continue
            found.append((m.start(), name, preamble[pos + 1:close - 1]))
    found.sort()
    return {name: repl for _, name, repl in found}


def _macro_re(names):
    alt = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    return re.compile(r"\\(" + alt + r")(?![A-Za-z])")


def expand_macros(preamble, body):
    macros = extract_macros(preamble)
    if not macros:
        return body
    mre = _macro_re(macros)
    graph = {k: set(mre.findall(v)) for k, v in macros.items()}
    state = {}

    def visit(n):
        state[n] = 1
        for d in graph[n]:
            st = state.get(d)
            if st == 1:
                raise ConvertError(CYCLE_ERR)
            if st is None:
                visit(d)
        state[n] = 2

    for n in graph:
        if n not in state:
            visit(n)
    while True:
        new = mre.sub(lambda m: macros[m.group(1)], body)
        if new == body:
            return body
        body = new


ENV_PATTERNS = [
    r"\\begin\{multicols\*?\}\s*\{[^{}]*\}",
    r"\\end\{multicols\*?\}",
    r"\\begin\{minipage\}\s*(?:\[[^\]]*\]\s*)*\{[^{}]*\}",
    r"\\end\{minipage\}",
]


def unwrap_envs(text):
    for p in ENV_PATTERNS:
        text = re.sub(r"(?m)^[ \t]*" + p + r"[ \t]*\n", "", text)
        text = re.sub(p, "", text)
    return text


def _skip_ws(text, i, chars=" \t"):
    while i < len(text) and text[i] in chars:
        i += 1
    return i


def _skip_opts(text, i, err):
    while True:
        i = _skip_ws(text, i)
        if i < len(text) and text[i] == "[":
            j = text.find("]", i)
            if j == -1:
                raise ConvertError(err)
            i = j + 1
        else:
            return i


def _req_group(text, i, err):
    if i >= len(text) or text[i] != "{":
        raise ConvertError(err)
    close = find_group(text, i)
    if close == -1:
        raise ConvertError(err)
    return close


def convert_includegraphics(text):
    pattern = re.compile(r"\\includegraphics(?![A-Za-z])\*?")
    out = []
    pos = 0
    while True:
        m = pattern.search(text, pos)
        if not m:
            out.append(text[pos:])
            return "".join(out)
        i = _skip_opts(text, m.end(), IG_ERR)
        close = _req_group(text, i, IG_ERR)
        path = text[i + 1:close - 1].strip()
        if not path:
            raise ConvertError(IG_ERR)
        out.append(text[pos:m.start()])
        out.append("![image](%s)" % path)
        pos = close


def convert_parbox(text):
    pattern = re.compile(r"\\parbox(?![A-Za-z])")
    while True:
        m = pattern.search(text)
        if not m:
            return text
        i = _skip_opts(text, m.end(), PARBOX_ERR)
        c1 = _req_group(text, i, PARBOX_ERR)
        i = _skip_ws(text, c1, " \t\n")
        c2 = _req_group(text, i, PARBOX_ERR)
        text = text[:m.start()] + text[i + 1:c2 - 1] + text[c2:]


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


def _find_env_end(text, name, start):
    """Return the match of the \\end{name} closing an env opened before start."""
    depth = 1
    for m in ENV_TOKEN_RE.finditer(text, start):
        if m.group(2) != name:
            continue
        depth += 1 if m.group(1) == "begin" else -1
        if depth == 0:
            return m
    return None


def _strip_blank_edges(content):
    lines = [l.rstrip(" \t") for l in content.split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def _render_env(name, content, mode, title=None):
    if name == "exercice":
        atype, label = "info", title
        if mode is None:
            head = "**%s**" % label
            return head + "\n\n" + content if content else head
    elif name == "solution":
        atype, label = "tip", "Solution"
    else:
        atype, label = THEOREM_ENVS[name]
    if mode == "docusaurus":
        body = content + "\n\n" if content else ""
        if name == "exercice":
            head = label
        elif title:
            head = "%s: %s" % (label, title)
        else:
            head = label + ":"
        return ":::%s %s\n\n%s:::" % (atype, head, body)
    if mode == "mkdocs":
        if name == "solution":
            label += ":"
        elif title and name != "exercice":
            label += ": " + title
        lines = ["    " + l for l in content.split("\n")]
        body = "\n\n" + "\n".join(lines) if content else ""
        return '!!!%s "%s"%s' % (atype, label, body)
    if name == "solution":
        return "**Solution:**\n\n" + content if content else "**Solution:**"
    return content


TITLE_ERR = "Error: malformed environment title"
META_ERR = "Error: too many exercice metadata fields"
EX_COUNTER = [0]


def parse_exercice_meta(text, i):
    """Parse [..][..] metadata after \\begin{exercice}.

    Returns (fields, end_index, malformed)."""
    fields = []
    malformed = False
    while True:
        j = _skip_ws(text, i)
        if j < len(text) and text[j] == "[":
            line_end = text.find("\n", j)
            if line_end == -1:
                line_end = len(text)
            k = text.find("]", j, line_end)
            if k == -1:
                malformed = True
                break
            fields.append(text[j + 1:k])
            i = k + 1
        else:
            break
    if len(fields) > 2:
        raise ConvertError(META_ERR)
    if fields and not malformed:
        line_end = text.find("\n", i)
        if line_end == -1:
            line_end = len(text)
        if text[i:line_end].strip(" \t"):
            malformed = True
    return fields, i, malformed


RAW_FMT = "\x00RAW%d\x00"


def protect_malformed_exercices(text, raws):
    out = []
    pos = 0
    pat = re.compile(r"\\begin\{exercice\}")
    while True:
        m = pat.search(text, pos)
        if not m:
            out.append(text[pos:])
            return "".join(out)
        _, _, malformed = parse_exercice_meta(text, m.end())
        if not malformed:
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        end = _find_env_end(text, "exercice", m.end())
        stop = end.end() if end else len(text)
        out.append(text[pos:m.start()])
        out.append(RAW_FMT % len(raws))
        raws.append(text[m.start():stop])
        pos = stop


def convert_admonitions(text, mode):
    out = []
    pos = 0
    while True:
        m = ENV_TOKEN_RE.search(text, pos)
        while m and m.group(1) != "begin":
            m = ENV_TOKEN_RE.search(text, m.end())
        if not m:
            out.append(text[pos:])
            return "".join(out)
        name = m.group(2)
        end = _find_env_end(text, name, m.end())
        if not (name in THEOREM_ENVS or name in ("solution", "exercice")):
            stop = end.end() if end else m.end()
            out.append(text[pos:stop])
            pos = stop
            continue
        if end is None:
            raise ConvertError("Error: unterminated environment '%s'" % name)
        before = text[pos:m.start()]
        cstart = m.end()
        title = None
        if name == "exercice":
            fields, cstart, _ = parse_exercice_meta(text, cstart)
            EX_COUNTER[0] += 1
            title = "Exercice %d:" % EX_COUNTER[0]
            if len(fields) > 0 and fields[0].strip():
                title += " " + fields[0].strip()
            if len(fields) > 1 and fields[1].strip():
                title += " /%s points" % fields[1].strip()
        else:
            i = _skip_ws(text, cstart)
            if i < len(text) and text[i] == "[":
                line_end = text.find("\n", i)
                if line_end == -1:
                    line_end = len(text)
                j = text.find("]", i, line_end)
                if j == -1:
                    raise ConvertError(TITLE_ERR)
                title = text[i + 1:j].strip() or None
                cstart = j + 1
        content = text[cstart:end.start()]
        content = content.replace(LIST_GAP, "\n")
        content = _strip_blank_edges(convert_admonitions(content, mode))
        stripped = before.rstrip(" \t")
        if stripped and not stripped.endswith("\n"):
            stripped += "\n"
        out.append(stripped)
        block = _render_env(name, content, mode, title)
        pos = _skip_ws(text, end.end())
        if text.startswith(LIST_GAP, pos):
            pos += len(LIST_GAP) - 1
            text = text[:pos] + "\n" + text[pos + 1:]
        if pos < len(text):
            if text[pos] == "\n":
                pos += 1
            if block:
                block += "\n"
        out.append(block)


def convert(src, mode=None, simple=False):
    SIMPLE_ENUM[0] = simple
    text = src.replace("\r\n", "\n").replace("\r", "\n")
    text = remove_comments(text)
    idx = text.find("\\begin{document}")
    body = select_body(text)
    raws = []
    body = protect_malformed_exercices(body, raws)
    EX_COUNTER[0] = 0
    if idx != -1:
        body = expand_macros(text[:idx], body)
    text = strip_lines(body)
    text = unwrap_envs(text)
    text = convert_includegraphics(text)
    text = convert_parbox(text)
    text = replace_command(text, "np", lambda s: s)
    text = convert_display_math(text)
    text = convert_lists(text)
    text = replace_command(text, "subsubsection", lambda s: "#### " + s, True)
    text = replace_command(text, "subsection", lambda s: "### " + s, True)
    text = replace_command(text, "section", lambda s: "## " + s, True)
    text = replace_command(text, "emph", lambda s: "_" + s + "_")
    text = replace_command(text, "textbf", lambda s: "**" + s + "**")
    text = replace_command(text, "vspace", lambda s: "", True)
    text = re.sub(r"\\(?:medskip|smallskip|bigskip)(?![A-Za-z])", "", text)
    text = convert_admonitions(text, mode)
    text = text.replace(LIST_GAP, "\n\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    for n, raw in enumerate(raws):
        text = text.replace(RAW_FMT % n, raw)
    return text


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
    mode = "docusaurus" if args.docusaurus else ("mkdocs" if args.mkdocs else None)

    try:
        with open(args.input, "r", encoding="utf-8") as f:
            src = f.read()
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
        out_path = os.path.splitext(base)[0] + ".md"

    try:
        result = convert(src, mode, args.simple_enumerate)
    except ConvertError as e:
        sys.stderr.write(str(e) + "\n")
        return 1

    with open(out_path, "w", encoding="utf-8") as f:
        f.write(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
