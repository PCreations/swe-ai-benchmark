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


class ConversionError(Exception):
    pass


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


def convert_lists(text):
    out = []
    stack = []
    # Kind of the last emitted list line: "enum", "bullet" or None.
    last = {"kind": None}

    def emit_item(frame, content):
        if frame.kind == "itemize":
            out.append("-   " + content)
            last["kind"] = "bullet"
            return
        if frame.level == 0:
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


def normalize_blank_lines(text):
    return re.sub(r"\n{3,}", "\n\n", text)


def convert(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = remove_comments(text)
    text = select_body(text)
    text = strip_lines(text)
    text = convert_lists(text)
    text = convert_display_math(text)
    text = convert_commands(text)
    text = normalize_blank_lines(text)
    return text.strip("\n") + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Convert LaTeX to Markdown.")
    parser.add_argument("input")
    parser.add_argument("-o", "--output")
    args = parser.parse_args(argv)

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
        result = convert(source)
    except ConversionError as exc:
        sys.stderr.write("Error: %s\n" % exc)
        return 1

    with open(out_path, "w", encoding="utf-8") as f:
        f.write(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
