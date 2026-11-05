"""Shared helpers for checkpoint 5 acceptance tests (refactorings and `errors`)."""
import json
import re
import subprocess
import sys

import pytest

from conftest import MARK, run_sith


class Refactor:
    def __init__(self, root):
        self.root = root

    def write(self, rel, content):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def read(self, rel):
        return (self.root / rel).read_text(encoding="utf-8")

    def prep(self, rel, source):
        assert source.count(MARK) == 1
        before = source.split(MARK)[0]
        lines = before.split("\n")
        path = self.write(rel, source.replace(MARK, ""))
        return path, len(lines), len(lines[-1])

    def run(self, *args):
        return run_sith(*args, "--project", str(self.root), cwd=str(self.root))

    def ok(self, res):
        assert res.returncode == 0, res.stdout + res.stderr
        data = json.loads(res.stdout)
        assert isinstance(data, dict)
        assert "changed_files" in data
        assert isinstance(data["changed_files"], dict)
        if "renames" in data:
            assert isinstance(data["renames"], dict)
        return data

    def fails(self, res, message=None):
        assert res.returncode == 1, res.stdout + res.stderr
        assert "changed_files" not in res.stdout
        assert "@@" not in res.stdout
        if message is not None:
            assert message in (res.stdout + res.stderr)
        return res

    # --- commands ---------------------------------------------------------
    def rename(self, rel, source, new_name, *flags):
        path, line, col = self.prep(rel, source)
        return self.run("rename", path, line, col, "--new-name", new_name, *flags)

    def inline(self, rel, source, *flags):
        path, line, col = self.prep(rel, source)
        return self.run("inline", path, line, col, *flags)

    def extract(self, cmd, rel, source, start, until, name, *flags):
        path = self.write(rel, source)
        return self.run(
            cmd, path, start[0], start[1], "--until", "%d:%d" % until, "--name", name, *flags
        )


@pytest.fixture
def rf(tmp_path):
    return Refactor(tmp_path)


def run_code(code):
    """Execute python code in a subprocess and return its stdout."""
    res = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=30
    )
    assert res.returncode == 0, res.stderr
    return res.stdout


HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def apply_diff(original, diff_lines):
    """Apply the hunks of a single-file unified diff to `original` text."""
    old = original.splitlines(keepends=True)
    out, pos, i = [], 0, 0
    while i < len(diff_lines):
        m = HUNK.match(diff_lines[i])
        if not m:
            i += 1
            continue
        start = int(m.group(1))
        old_len = int(m.group(2)) if m.group(2) is not None else 1
        if old_len == 0:
            start += 1
        out.extend(old[pos:start - 1])
        pos = start - 1
        i += 1
        while i < len(diff_lines) and not HUNK.match(diff_lines[i]) and not diff_lines[i].startswith("--- "):
            dl = diff_lines[i]
            if dl.startswith("\\"):
                if out and out[-1].endswith("\n"):
                    out[-1] = out[-1][:-1]
            elif dl.startswith(" "):
                out.append(dl[1:] + "\n")
                pos += 1
            elif dl.startswith("-"):
                pos += 1
            elif dl.startswith("+"):
                out.append(dl[1:] + "\n")
            elif dl == "":
                out.append("\n")
                pos += 1
            i += 1
        if i < len(diff_lines) and diff_lines[i].startswith("--- "):
            break
    out.extend(old[pos:])
    return "".join(out)


def split_diff(text):
    """Split multi-file unified diff into {header_new_path_line: [lines]}."""
    files = {}
    lines = text.split("\n")
    cur = None
    for idx, ln in enumerate(lines):
        if ln.startswith("+++ "):
            cur = ln[4:].split("\t")[0].strip()
            files[cur] = []
        elif ln.startswith("--- ") and idx + 1 < len(lines) and lines[idx + 1].startswith("+++ "):
            cur = None
        elif cur is not None:
            files[cur].append(ln)
    for body in files.values():
        while body and body[-1] == "":
            body.pop()
    return files
