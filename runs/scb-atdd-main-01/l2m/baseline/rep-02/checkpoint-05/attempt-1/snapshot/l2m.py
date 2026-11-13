#!/usr/bin/env python3
"""Basic LaTeX-to-Markdown converter (KaTeX-compatible output)."""

import argparse
import os
import re
import sys


# ---------------------------------------------------------------------------
# Comment removal
# ---------------------------------------------------------------------------

def strip_comment(line):
    """Remove everything from the first unescaped '%' to end of line."""
    i = 0
    n = len(line)
    while i < n:
        c = line[i]
        if c == "\\":
            i += 2  # skip escaped character (handles \% and \\)
            continue
        if c == "%":
            return line[:i]
        i += 1
    return line


def remove_comments(text):
    lines = text.split("\n")
    return "\n".join(strip_comment(l) for l in lines)


# ---------------------------------------------------------------------------
# Body selection
# ---------------------------------------------------------------------------

BEGIN_DOC = "\\begin{document}"
END_DOC = "\\end{document}"


def select_body(text):
    start = text.find(BEGIN_DOC)
    if start == -1:
        return text
    start += len(BEGIN_DOC)
    end = text.find(END_DOC, start)
    if end == -1:
        return text[start:]
    return text[start:end]


# ---------------------------------------------------------------------------
# Line stripping
# ---------------------------------------------------------------------------

def strip_lines(text):
    return "\n".join(l.strip(" \t\r\f\v") for l in text.split("\n"))


# ---------------------------------------------------------------------------
# Brace-argument command conversion
# ---------------------------------------------------------------------------

def find_group(text, pos):
    """Given text[pos] == '{', return index of the matching '}' or -1."""
    depth = 0
    i = pos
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


SECTION_PREFIX = {
    "section": "## ",
    "subsection": "### ",
    "subsubsection": "#### ",
}

ARG_CMD_RE = re.compile(
    r"\\(subsubsection|subsection|section|emph|textbf|vspace)(?![A-Za-z])(\*?)[ \t]*(?=\{)"
)


def convert_commands(text):
    out = []
    i = 0
    while True:
        m = ARG_CMD_RE.search(text, i)
        if not m:
            out.append(text[i:])
            break
        brace = m.end()
        close = find_group(text, brace)
        if close == -1:
            # Unbalanced: leave the command name as-is and keep scanning.
            out.append(text[i:m.end()])
            i = m.end()
            continue
        # Make sure the backslash isn't itself escaped (e.g. "\\section").
        bs = 0
        j = m.start() - 1
        while j >= 0 and text[j] == "\\":
            bs += 1
            j -= 1
        if bs % 2 == 1:
            out.append(text[i:m.start() + 1])
            i = m.start() + 1
            continue
        out.append(text[i:m.start()])
        name = m.group(1)
        inner = text[brace + 1:close]
        if name == "vspace":
            pass  # deleted
        else:
            inner = convert_commands(inner)
            if name in SECTION_PREFIX:
                out.append(SECTION_PREFIX[name] + inner.strip())
            elif name == "emph":
                out.append("_" + inner + "_")
            elif name == "textbf":
                out.append("**" + inner + "**")
        i = close + 1
    return "".join(out)


SKIP_RE = re.compile(r"(?<!\\)\\(?:medskip|smallskip|bigskip)(?![A-Za-z])")


def delete_skips(text):
    return SKIP_RE.sub("", text)


# ---------------------------------------------------------------------------
# Display math
# ---------------------------------------------------------------------------

DISPLAY_RE = re.compile(r"(?<!\\)\\\[(.*?)(?<!\\)\\\]", re.S)


def convert_display_math(text):
    out = ""
    pos = 0
    for m in DISPLAY_RE.finditer(text):
        before = text[pos:m.start()]
        if pos > 0:
            # Text following a previous block: drop leading spaces and one
            # newline (the block already ends with one).
            before = before.lstrip(" \t")
            if before.startswith("\n"):
                before = before[1:]
        out += before
        # Ensure the block starts on its own line.
        stripped = out.rstrip(" \t")
        if stripped and not stripped.endswith("\n"):
            out = stripped + "\n"
        else:
            out = stripped
        content = m.group(1).strip()
        out += "$$\n" + content + "\n$$\n"
        pos = m.end()
    rest = text[pos:]
    if pos > 0:
        rest = rest.lstrip(" \t")
        if rest.startswith("\n"):
            rest = rest[1:]
    out += rest
    return out


# ---------------------------------------------------------------------------
# Lists (enumerate / itemize)
# ---------------------------------------------------------------------------

class ConversionError(Exception):
    pass


LIST_TOKEN_RE = re.compile(
    r"(?<!\\)\\(?:begin\{(enumerate|itemize)\}|end\{(enumerate|itemize)\}|item(?![A-Za-z]))"
)
ENUM_OPT_RE = re.compile(r"[ \t]*\[([^\]\n]*)\]")


_ENV_TAG_LINE_RE = re.compile(r"^\\(?:begin|end)[ \t]*\{([^{}]*)\}")


def _is_env_tag_line(line):
    m = _ENV_TAG_LINE_RE.match(line.strip())
    return bool(m) and m.group(1).strip() in _ENV_TAG_NAMES


def _clean_content(s):
    s = s.strip()
    if "$$" in s:
        return "\n".join(l.strip() for l in s.split("\n") if l.strip())
    lines = s.split("\n")
    if any(_is_env_tag_line(l) for l in lines):
        out, buf = [], []
        for l in lines:
            if _is_env_tag_line(l):
                if buf:
                    out.append(re.sub(r"\s+", " ", " ".join(buf)).strip())
                    buf = []
                out.append(l.strip())
            elif l.strip():
                buf.append(l)
        if buf:
            out.append(re.sub(r"\s+", " ", " ".join(buf)).strip())
        return "\n".join(x for x in out if x)
    return re.sub(r"\s+", " ", s)


INDENT_MARK = "\x01"
_ENV_TAG_NAMES = set()


def _render_list(text, pos, simple=False):
    """Parse a list block starting at a begin token at `pos`.

    Returns (entries, end_pos). Entries are (kind, line) tuples.
    """
    entries = []
    stack = []
    cur = None
    buf = []

    def flush():
        nonlocal cur
        content = _clean_content("".join(buf))
        buf.clear()
        if cur is not None:
            frame, prefix = cur
            kind = "enum" if frame["env"] == "enumerate" else "bullet"
            sep = "  " if (simple and kind == "enum") else " "
            entries.append((kind, prefix + (sep + content if content else "")))
        elif content:
            entries.append(("text", content))
        cur = None

    i = pos
    while True:
        m = LIST_TOKEN_RE.search(text, i)
        if not m:
            buf.append(text[i:])
            flush()
            return entries, len(text)
        buf.append(text[i:m.start()])
        i = m.end()
        if m.group(1):
            flush()
            env = m.group(1)
            parent = stack[-1] if stack else None
            if env == "enumerate":
                level = parent["level"] + 1 if parent and parent["env"] == "enumerate" else 0
                if level >= 2:
                    raise ConversionError("Error: enumerate nesting deeper than one level")
                start = 1
                om = ENUM_OPT_RE.match(text, i)
                if om:
                    mm = re.fullmatch(r"start=([0-9]+)", om.group(1))
                    if not mm:
                        raise ConversionError("Error: unsupported enumerate options")
                    start = int(mm.group(1))
                    i = om.end()
                elif re.match(r"[ \t]*\[", text[i:]):
                    raise ConversionError("Error: unsupported enumerate options")
                if level == 1:
                    start = 1
                frame = {"env": env, "level": level, "counter": start - 1,
                         "parent_num": parent["counter"] if parent else 0}
            else:
                frame = {"env": env, "level": 0, "counter": 0, "parent_num": 0}
            stack.append(frame)
        elif m.group(2):
            flush()
            if stack:
                stack.pop()
            if not stack:
                return entries, i
        else:
            flush()
            frame = stack[-1]
            if frame["env"] == "itemize":
                prefix = "-  "
            else:
                frame["counter"] += 1
                if simple:
                    prefix = INDENT_MARK * frame["level"] + "%d." % frame["counter"]
                elif frame["level"] == 0:
                    prefix = "**%d.**" % frame["counter"]
                else:
                    letter = chr(ord("a") + (frame["counter"] - 1) % 26)
                    prefix = "**%d.%s)**" % (frame["parent_num"], letter)
            cur = (frame, prefix)


def convert_lists(text, simple=False):
    out = []
    i = 0
    found = False
    while True:
        m = LIST_TOKEN_RE.search(text, i)
        while m and not m.group(1):
            m = LIST_TOKEN_RE.search(text, m.end())
        if not m:
            out.append(text[i:])
            break
        found = True
        out.append(text[i:m.start()])
        entries, i = _render_list(text, m.start(), simple)
        rendered = ""
        prev = None
        for kind, line in entries:
            if prev is not None:
                rendered += "\n\n" if (prev == "enum" and kind == "enum") else "\n"
            rendered += line
            prev = kind
        out.append("\n" + rendered + "\n")
    res = "".join(out)
    if found:
        res = re.sub(r"[ \t]+\n", "\n", res)
        res = re.sub(r"\n[ \t]+", "\n", res)
    return res.replace(INDENT_MARK, "    ")


# ---------------------------------------------------------------------------
# Preamble macro expansion
# ---------------------------------------------------------------------------

def _escaped(text, pos):
    """True if the backslash at text[pos] is preceded by an odd number of '\\'."""
    bs = 0
    j = pos - 1
    while j >= 0 and text[j] == "\\":
        bs += 1
        j -= 1
    return bs % 2 == 1


DEF_RE = re.compile(r"\\def[ \t]*\\([A-Za-z]+)[ \t]*(?=\{)")
NEWCMD_RE = re.compile(
    r"\\newcommand\*?[ \t]*(?:\{[ \t]*\\([A-Za-z]+)[ \t]*\}|\\([A-Za-z]+))[ \t\n]*"
)


def extract_macros(preamble):
    events = []
    for m in DEF_RE.finditer(preamble):
        if not _escaped(preamble, m.start()):
            events.append((m.start(), m.group(1), m.end()))
    for m in NEWCMD_RE.finditer(preamble):
        if _escaped(preamble, m.start()):
            continue
        # A '[' here means parameters: not eligible.
        if m.end() < len(preamble) and preamble[m.end()] == "{":
            events.append((m.start(), m.group(1) or m.group(2), m.end()))
    macros = {}
    for _, name, brace in sorted(events):
        close = find_group(preamble, brace)
        if close != -1:
            macros[name] = preamble[brace + 1:close]
    return macros


def _macro_re(names):
    alt = "|".join(sorted((re.escape(n) for n in names), key=len, reverse=True))
    return re.compile(r"\\(" + alt + r")(?![A-Za-z])")


def _refs(rx, text):
    return [m for m in rx.finditer(text) if not _escaped(text, m.start())]


def _check_cycles(macros):
    rx = _macro_re(macros)
    graph = {n: {m.group(1) for m in _refs(rx, r)} for n, r in macros.items()}
    color = {n: 0 for n in graph}
    for root in graph:
        if color[root]:
            continue
        stack = [(root, iter(graph[root]))]
        color[root] = 1
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                color[node] = 2
                stack.pop()
            elif color[nxt] == 1:
                raise ConversionError("Error: cyclic macro definition")
            elif color[nxt] == 0:
                color[nxt] = 1
                stack.append((nxt, iter(graph[nxt])))


def expand_macros(body, macros):
    if not macros:
        return body
    _check_cycles(macros)
    rx = _macro_re(macros)
    while True:
        out = []
        last = 0
        for m in _refs(rx, body):
            out.append(body[last:m.start()])
            out.append(macros[m.group(1)])
            last = m.end()
        out.append(body[last:])
        new = "".join(out)
        if new == body:
            return body
        body = new


# ---------------------------------------------------------------------------
# includegraphics, layout unwrapping, parbox, np
# ---------------------------------------------------------------------------

def _skip_ws(text, i):
    while i < len(text) and text[i] in " \t\n":
        i += 1
    return i


def _skip_opt(text, i):
    """Skip one optional [..] argument at i. Returns new index, i if none, None if unclosed."""
    j = _skip_ws(text, i)
    if j < len(text) and text[j] == "[":
        k = text.find("]", j)
        if k == -1:
            return None
        return k + 1
    return i


def _skip_opts(text, i, limit=3):
    for _ in range(limit):
        k = _skip_opt(text, i)
        if k is None:
            return None
        if k == i:
            break
        i = k
    return i


def _braced(text, i):
    """Parse a {..} group at i (after whitespace). Returns (inner, end) or None."""
    if i is None:
        return None
    j = _skip_ws(text, i)
    if j >= len(text) or text[j] != "{":
        return None
    close = find_group(text, j)
    if close == -1:
        return None
    return text[j + 1:close], close + 1


def _replace_cmd(text, name, handler):
    rx = re.compile(r"\\" + name + r"(?![A-Za-z])")
    out = []
    pos = 0
    while True:
        m = rx.search(text, pos)
        if not m:
            out.append(text[pos:])
            return "".join(out)
        if _escaped(text, m.start()):
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        out.append(text[pos:m.start()])
        repl, end = handler(text, m.end())
        out.append(repl)
        pos = end


def convert_includegraphics(text):
    def handler(t, i):
        g = _braced(t, _skip_opts(t, i, 1))
        if g is None or not g[0].strip():
            raise ConversionError("Error: malformed includegraphics command")
        return "![image](%s)" % g[0].strip(), g[1]
    return _replace_cmd(text, "includegraphics", handler)


def convert_parbox(text):
    def handler(t, i):
        w = _braced(t, _skip_opts(t, i))
        c = _braced(t, w[1]) if w else None
        if c is None:
            raise ConversionError("Error: malformed parbox command")
        return convert_parbox(c[0]), c[1]
    return _replace_cmd(text, "parbox", handler)


def convert_np(text):
    def handler(t, i):
        g = _braced(t, i)
        if g is None:
            return "\\np", i
        return convert_np(g[0]), g[1]
    return _replace_cmd(text, "np", handler)


def _remove_tag(text, start, end):
    """Remove text[start:end]; drop the whole line if it becomes empty."""
    ls = text.rfind("\n", 0, start) + 1
    le = text.find("\n", end)
    if le == -1:
        le = len(text)
    if not text[ls:start].strip() and not text[end:le].strip():
        return text[:ls] + text[le + 1:], ls
    return text[:start] + text[end:], start


def unwrap_environments(text):
    for env in ("multicols", "minipage"):
        rx = re.compile(r"\\(begin|end)[ \t]*\{" + env + r"\*?\}")
        pos = 0
        while True:
            m = rx.search(text, pos)
            if not m:
                break
            if _escaped(text, m.start()):
                pos = m.end()
                continue
            end = m.end()
            if m.group(1) == "begin":
                j = _skip_opts(text, end)
                g = _braced(text, j)
                if g is not None:
                    end = g[1]
                    if env == "multicols":
                        k = _skip_opts(text, end, 1)
                        if k is not None:
                            end = k
            text, pos = _remove_tag(text, m.start(), end)
    return text


# ---------------------------------------------------------------------------
# Admonition environments
# ---------------------------------------------------------------------------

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

_ENV_TAG_NAMES.update(ADMONITIONS)
_ENV_TAG_NAMES.add("exercice")
_ADM_ALT = "|".join(sorted(ADMONITIONS, key=len, reverse=True))
ADM_TAG_RE = re.compile(
    r"[ \t]*(?<!\\)(\\(?:begin|end)[ \t]*\{(?:" + _ADM_ALT + r")\})[ \t]*"
)
BEGIN_LINE_RE = re.compile(r"^\\begin[ \t]*\{([^{}]*)\}")
END_LINE_RE = re.compile(r"^\\end[ \t]*\{([^{}]*)\}")


def parse_brackets(text, i, limit=None):
    """Parse consecutive [..] groups starting at i, all on the same line.

    Returns (contents, end, malformed). Spaces/tabs between groups are allowed.
    `malformed` is True when a '[' has no matching ']' on the same line.
    """
    contents = []
    n = len(text)
    end = i
    while limit is None or len(contents) < limit:
        j = end
        while j < n and text[j] in " \t":
            j += 1
        if j >= n or text[j] != "[":
            break
        depth = 0
        k = j
        close = -1
        while k < n and text[k] != "\n":
            c = text[k]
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
            return contents, end, True
        contents.append(text[j + 1:close])
        end = close + 1
    return contents, end, False


EXO_BEGIN_RE = re.compile(r"(?<!\\)\\begin[ \t]*\{exercice\}")
EXO_TAG_RE = re.compile(r"(?<!\\)\\(begin|end)[ \t]*\{exercice\}")
RAW_MARK = "\x00RAW%d\x00"


def protect_exercices(text, raws):
    """Validate exercice metadata; replace malformed environments by placeholders."""
    pos = 0
    while True:
        m = EXO_BEGIN_RE.search(text, pos)
        if not m:
            return text
        contents, _, malformed = parse_brackets(text, m.end())
        if not malformed and len(contents) > 2:
            raise ConversionError("Error: too many exercice metadata fields")
        if not malformed:
            pos = m.end()
            continue
        depth = 0
        end = None
        for t in EXO_TAG_RE.finditer(text, m.start()):
            depth += 1 if t.group(1) == "begin" else -1
            if depth == 0:
                end = t.end()
                break
        if end is None:
            le = text.find("\n", m.start())
            end = len(text) if le == -1 else le
        raws.append(text[m.start():end])
        mark = RAW_MARK % (len(raws) - 1)
        text = text[:m.start()] + mark + text[end:]
        pos = m.start() + len(mark)


def restore_raw(text, raws):
    for idx, raw in enumerate(raws):
        text = text.replace(RAW_MARK % idx, raw)
    return text


ISO_TAG_RE = re.compile(
    r"[ \t]*(?<!\\)\\(begin|end)[ \t]*\{(" + _ADM_ALT + r"|exercice)\}"
)


def isolate_admonition_tags(text):
    """Put each recognized begin/end tag (with its metadata) on its own line."""
    out = []
    pos = 0
    while True:
        m = ISO_TAG_RE.search(text, pos)
        if not m:
            out.append(text[pos:])
            return "".join(out)
        s = m.start()
        e = m.end()
        tag_start = s + (len(m.group(0)) - len(m.group(0).lstrip(" \t")))
        if m.group(1) == "begin":
            env = m.group(2)
            limit = None if env == "exercice" else 1
            contents, be, malformed = parse_brackets(text, e, limit)
            if malformed:
                raise ConversionError("Error: malformed environment title")
            e = be
        tag = text[tag_start:e]
        while e < len(text) and text[e] in " \t":
            e += 1
        out.append(text[pos:s])
        prev = "".join(out)
        pre = "" if not prev or prev.endswith("\n") else "\n"
        post = "" if e == len(text) or text[e] == "\n" else "\n"
        out.append(pre + tag + post)
        pos = e


def _trim_blank(lines):
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def _admonition_label(env, title):
    typ, label = ADMONITIONS[env]
    title = (title or "").strip()
    if title:
        if label.endswith(":"):
            label = label[:-1] + ": " + title + ":"
        else:
            label = label + ": " + title
    return typ, label


def _exercice_label(num, contents):
    label = "Exercice %d:" % num
    if len(contents) >= 1 and contents[0].strip():
        label += " " + contents[0].strip()
    if len(contents) >= 2 and contents[1].strip():
        label += " /%s points" % contents[1].strip()
    return "info", label


def _render_admonition(typ, label, content, mode, plain_heading):
    content = _trim_blank(list(content))
    if mode == "docusaurus":
        body = [":::%s %s:" % (typ, label), ""] + content + ["", ":::"]
    elif mode == "mkdocs":
        body = ['!!!%s "%s"' % (typ, label), ""]
        body += [("    " + l) if l.strip() else "" for l in content]
    elif plain_heading:
        body = ["**%s**" % label, ""] + content
    else:
        body = content
    return [""] + body + [""]


def _parse_envs(lines, i, mode, stop, state):
    """Process lines from i; if stop is set, consume through its matching end."""
    out = []
    n = len(lines)
    while i < n:
        line = lines[i]
        if stop is not None:
            em = END_LINE_RE.match(line)
            if em and em.group(1).strip() == stop:
                return out, i + 1
        bm = BEGIN_LINE_RE.match(line)
        if bm:
            raw = bm.group(1)
            name = raw.strip()
            if name in ADMONITIONS or name == "exercice":
                rest = line[bm.end():]
                limit = None if name == "exercice" else 1
                contents, end, _ = parse_brackets(rest, 0, limit)
                rest = rest[end:].strip()
                if name == "exercice":
                    state["exo"] += 1
                    typ, label = _exercice_label(state["exo"], contents)
                    plain_heading = True
                else:
                    typ, label = _admonition_label(
                        name, contents[0] if contents else None)
                    plain_heading = name == "solution"
                sub = lines[:i + 1] + ([rest] if rest else []) + lines[i + 1:]
                content, j = _parse_envs(sub, i + 1, mode, name, state)
                if content is None:
                    raise ConversionError(
                        "Error: unterminated environment '%s'" % raw)
                i = j - (1 if rest else 0)
                out.extend(_render_admonition(typ, label, content, mode,
                                              plain_heading))
                continue
            # Unknown environment: pass the whole block through unchanged.
            depth = 0
            j = i
            end = None
            while j < n:
                b = BEGIN_LINE_RE.match(lines[j])
                e = END_LINE_RE.match(lines[j])
                if b and b.group(1).strip() == name:
                    depth += 1
                if e and e.group(1).strip() == name:
                    depth -= 1
                    if depth == 0:
                        end = j
                        break
                j += 1
            if end is None:
                out.append(line)
                i += 1
            else:
                out.extend(lines[i:end + 1])
                i = end + 1
            continue
        out.append(line)
        i += 1
    if stop is not None:
        return None, i
    return out, i


def convert_admonitions(text, mode):
    out, _ = _parse_envs(text.split("\n"), 0, mode, None, {"exo": 0})
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------

def convert(text, mode=None, simple=False):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = remove_comments(text)
    macros = {}
    if BEGIN_DOC in text:
        macros = extract_macros(text[:text.find(BEGIN_DOC)])
    text = select_body(text)
    raws = []
    text = protect_exercices(text, raws)
    text = expand_macros(text, macros)
    text = unwrap_environments(text)
    text = isolate_admonition_tags(text)
    text = convert_includegraphics(text)
    text = convert_parbox(text)
    text = convert_np(text)
    text = strip_lines(text)
    text = convert_display_math(text)
    text = convert_commands(text)
    text = delete_skips(text)
    text = convert_lists(text, simple)
    text = convert_admonitions(text, mode)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = text.strip("\n")
    text = restore_raw(text, raws)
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
    except ConversionError as e:
        sys.stderr.write(str(e) + "\n")
        return 1

    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
