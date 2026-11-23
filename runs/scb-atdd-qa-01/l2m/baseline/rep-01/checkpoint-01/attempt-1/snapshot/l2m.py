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
        return text
    body = text[idx + len(begin):]
    eidx = body.find(end)
    if eidx != -1:
        body = body[:eidx]
    return body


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


def delete_commands(text):
    text = replace_command(text, "vspace", lambda a: "", True)
    text = re.sub(r"\\(?:medskip|smallskip|bigskip)(?![A-Za-z])", "", text)
    return text


def normalize_blank_lines(text):
    return re.sub(r"\n{3,}", "\n\n", text)


def convert(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = remove_comments(text)
    text = select_body(text)
    text = strip_lines(text)
    text = convert_display_math(text)
    text = convert_commands(text)
    text = delete_commands(text)
    text = normalize_blank_lines(text)
    text = text.strip("\n")
    return text + "\n" if text else ""


def main(argv=None):
    parser = argparse.ArgumentParser(prog="l2m.py", description="Convert LaTeX to Markdown.")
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
        base = os.path.basename(args.input)
        root, ext = os.path.splitext(base)
        out_path = (root if ext else base) + ".md"

    with open(out_path, "w", encoding="utf-8") as f:
        f.write(convert(source))
    return 0


if __name__ == "__main__":
    sys.exit(main())
