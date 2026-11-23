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


def _render_list(node, entries, parent_num=None):
    kind = node["kind"]
    _render_parts(node["pre"], entries, node, None)
    for idx, item in enumerate(node["items"]):
        cur_num = None
        if kind == "itemize":
            label, etype = "-   ", "bullet"
        elif parent_num is not None:
            label = "**%d.%s)** " % (parent_num, chr(ord("a") + idx % 26))
            etype = "enum"
        else:
            cur_num = node["start"] + idx
            label, etype = "**%d.** " % cur_num, "enum"
        rest = list(item)
        first = []
        while rest and isinstance(rest[0], str):
            first.append(rest.pop(0))
        content = _clean_lines("\n".join(first))
        entries.append((etype, (label + content).rstrip(" ")))
        _render_parts(rest, entries, node, cur_num)


def convert_lists(text):
    segments = _parse_lists(text)
    out = ""
    after_list = False
    for seg in segments:
        if isinstance(seg, str):
            if after_list:
                seg = seg.lstrip(" \t\n")
                out += "\n\n" + seg if seg else "\n"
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
                both_enum = prev == "enum" and etype == "enum"
                rendered += "\n\n" if both_enum else "\n"
            rendered += txt
            prev = etype
        if after_list:
            out += "\n\n"
        else:
            out = out.rstrip(" \t\n")
            if out:
                out += "\n\n"
        out += rendered
        after_list = True
    if after_list:
        out += "\n"
    return out


def convert(src):
    text = src.replace("\r\n", "\n").replace("\r", "\n")
    text = remove_comments(text)
    text = select_body(text)
    text = strip_lines(text)
    text = convert_display_math(text)
    text = convert_lists(text)
    text = replace_command(text, "subsubsection", lambda s: "#### " + s, True)
    text = replace_command(text, "subsection", lambda s: "### " + s, True)
    text = replace_command(text, "section", lambda s: "## " + s, True)
    text = replace_command(text, "emph", lambda s: "_" + s + "_")
    text = replace_command(text, "textbf", lambda s: "**" + s + "**")
    text = replace_command(text, "vspace", lambda s: "", True)
    text = re.sub(r"\\(?:medskip|smallskip|bigskip)(?![A-Za-z])", "", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text


def main(argv=None):
    parser = argparse.ArgumentParser(prog="l2m.py")
    parser.add_argument("input")
    parser.add_argument("-o", "--output")
    args = parser.parse_args(argv)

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
        result = convert(src)
    except ConvertError as e:
        sys.stderr.write(str(e) + "\n")
        return 1

    with open(out_path, "w", encoding="utf-8") as f:
        f.write(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
