"""Fake system clipboard tool used by the acceptance tests.

Invoked as: fakeclip.py TOOLNAME [args...] where TOOLNAME is one of
pbcopy, pbpaste, xclip, xsel, wl-copy, wl-paste.  Clipboard state lives in
the file $FAKE_CLIP_STORE; every write is appended as a JSON line to
$FAKE_CLIP_LOG.  If $FAKE_CLIP_HIJACK is set, any non-empty write is
immediately replaced by that value (simulating another application taking
over the clipboard).
"""
import json
import os
import sys
import time


def store_path():
    return os.environ["FAKE_CLIP_STORE"]


def log(op, value):
    with open(os.environ["FAKE_CLIP_LOG"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"op": op, "value": value, "t": time.time()}) + "\n")


def do_write(value):
    log("set", value)
    hijack = os.environ.get("FAKE_CLIP_HIJACK")
    if hijack and value:
        value = hijack
    with open(store_path(), "w", encoding="utf-8") as fh:
        fh.write(value)


def do_read():
    try:
        with open(store_path(), "r", encoding="utf-8") as fh:
            data = fh.read()
    except FileNotFoundError:
        data = ""
    sys.stdout.write(data)
    sys.stdout.flush()


def read_stdin():
    data = sys.stdin.buffer.read()
    return data.decode("utf-8", "replace")


def main():
    tool = sys.argv[1]
    args = sys.argv[2:]
    if tool in ("pbpaste", "wl-paste"):
        do_read()
    elif tool == "pbcopy":
        do_write(read_stdin())
    elif tool == "xclip":
        if "-o" in args or "-out" in args:
            do_read()
        else:
            do_write(read_stdin())
    elif tool == "xsel":
        if any(a in args for a in ("-o", "--output")):
            do_read()
        elif any(a in args for a in ("-c", "--clear", "-d", "--delete")):
            do_write("")
        else:
            do_write(read_stdin())
    elif tool == "wl-copy":
        if "--clear" in args or "-c" in args:
            do_write("")
        else:
            positional = [a for a in args if not a.startswith("-")]
            do_write(" ".join(positional) if positional else read_stdin())
    return 0


if __name__ == "__main__":
    sys.exit(main())
