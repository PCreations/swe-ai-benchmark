#!/usr/bin/env python3
"""Command-line code searcher for Python, JavaScript and C++ codebases (exact and regex rules)."""
import argparse
import bisect
import codecs
import json
import os
import re
import sys

SUPPORTED_LANGUAGES = {"python", "javascript", "cpp"}
EXTENSIONS = {
    ".py": "python",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp",
    ".hh": "cpp", ".hpp": "cpp", ".hxx": "cpp",
}
REGEX_FLAG_MAP = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


class RuleError(Exception):
    pass


def load_rules(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise RuleError("cannot read rules file: %s" % exc)
    if not isinstance(data, list):
        raise RuleError("rules file must contain a JSON array")
    rules = []
    seen = set()
    for idx, raw in enumerate(data):
        if not isinstance(raw, dict):
            raise RuleError("rule #%d is not an object" % idx)
        rid = raw.get("id")
        if not isinstance(rid, str) or not rid:
            raise RuleError("rule #%d: 'id' must be a non-empty string" % idx)
        if rid in seen:
            raise RuleError("duplicate rule id: %s" % rid)
        seen.add(rid)
        kind = raw.get("kind")
        if kind not in ("exact", "regex"):
            raise RuleError("rule %s: 'kind' must be 'exact' or 'regex'" % rid)
        pattern = raw.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise RuleError("rule %s: 'pattern' must be a non-empty string" % rid)
        languages = raw.get("languages", sorted(SUPPORTED_LANGUAGES))
        if (not isinstance(languages, list)
                or not all(isinstance(l, str) for l in languages)
                or any(l not in SUPPORTED_LANGUAGES for l in languages)):
            raise RuleError("rule %s: invalid 'languages'" % rid)
        rule = {"id": rid, "kind": kind, "pattern": pattern,
                "languages": set(languages)}
        if "regex_flags" in raw:
            if kind != "regex":
                raise RuleError("rule %s: 'regex_flags' only allowed for regex rules" % rid)
            flags_list = raw["regex_flags"]
            if not isinstance(flags_list, list) or not all(
                    isinstance(f, str) and f in REGEX_FLAG_MAP for f in flags_list):
                raise RuleError("rule %s: invalid 'regex_flags'" % rid)
        else:
            flags_list = []
        if kind == "regex":
            flags = 0
            for f in flags_list:
                flags |= REGEX_FLAG_MAP[f]
            try:
                rule["regex"] = re.compile(pattern, flags)
            except re.error as exc:
                raise RuleError("rule %s: invalid regex: %s" % (rid, exc))
        rules.append(rule)
    return rules


def iter_files(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            ext = os.path.splitext(name)[1]
            lang = EXTENSIONS.get(ext)
            if lang is None:
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            yield full, rel, lang


def read_text(path, encoding):
    try:
        with open(path, "r", encoding=encoding) as fh:
            return fh.read()
    except (UnicodeError, OSError, LookupError):
        return None


class Positioner:
    def __init__(self, text):
        self.starts = [0]
        for i, ch in enumerate(text):
            if ch == "\n":
                self.starts.append(i + 1)

    def pos(self, offset):
        idx = bisect.bisect_right(self.starts, offset) - 1
        return {"line": idx + 1, "col": offset - self.starts[idx] + 1}


def find_matches(rule, text):
    if rule["kind"] == "exact":
        pat = rule["pattern"]
        start = text.find(pat)
        while start != -1:
            yield start, start + len(pat)
            start = text.find(pat, start + len(pat))
    else:
        for m in rule["regex"].finditer(text):
            if m.end() > m.start():
                yield m.start(), m.end()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search code with rules.")
    parser.add_argument("root_dir")
    parser.add_argument("--rules", required=True)
    parser.add_argument("--encoding", default="utf-8")
    args = parser.parse_args(argv)

    try:
        codecs.lookup(args.encoding)
    except LookupError:
        print("error: unknown encoding: %s" % args.encoding, file=sys.stderr)
        return 2
    if not os.path.isdir(args.root_dir):
        print("error: root_dir is not a directory: %s" % args.root_dir, file=sys.stderr)
        return 2
    try:
        rules = load_rules(args.rules)
    except RuleError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2

    results = []
    for full, rel, lang in iter_files(args.root_dir):
        applicable = [r for r in rules if lang in r["languages"]]
        if not applicable:
            continue
        text = read_text(full, args.encoding)
        if text is None:
            continue
        positioner = None
        for rule in applicable:
            for s, e in find_matches(rule, text):
                if positioner is None:
                    positioner = Positioner(text)
                start = positioner.pos(s)
                results.append((rel, start["line"], start["col"], rule["id"], {
                    "rule_id": rule["id"],
                    "file": rel,
                    "language": lang,
                    "start": start,
                    "end": positioner.pos(e),
                    "match": text[s:e],
                }))

    results.sort(key=lambda r: r[:4])
    out = sys.stdout
    for r in results:
        out.write(json.dumps(r[4], ensure_ascii=False) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
