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
FLAG_MAP = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


class RuleError(Exception):
    pass


def load_rules(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise RuleError(f"cannot read rules file: {exc}")
    if not isinstance(data, list):
        raise RuleError("rules file must contain a JSON array")
    rules = []
    seen = set()
    for idx, raw in enumerate(data):
        if not isinstance(raw, dict):
            raise RuleError(f"rule #{idx} must be an object")
        rid = raw.get("id")
        if not isinstance(rid, str) or not rid:
            raise RuleError(f"rule #{idx}: 'id' must be a non-empty string")
        if rid in seen:
            raise RuleError(f"duplicate rule id: {rid}")
        seen.add(rid)
        kind = raw.get("kind")
        if kind not in ("exact", "regex"):
            raise RuleError(f"rule {rid}: 'kind' must be 'exact' or 'regex'")
        pattern = raw.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise RuleError(f"rule {rid}: 'pattern' must be a non-empty string")
        languages = raw.get("languages", sorted(SUPPORTED_LANGUAGES))
        if (not isinstance(languages, list)
                or not all(isinstance(l, str) for l in languages)
                or not set(languages) <= SUPPORTED_LANGUAGES):
            raise RuleError(f"rule {rid}: 'languages' may only contain "
                            "'python', 'javascript', 'cpp'")
        rule = {"id": rid, "kind": kind, "pattern": pattern,
                "languages": set(languages)}
        if kind == "regex":
            flags_list = raw.get("regex_flags", [])
            if not isinstance(flags_list, list) or not all(
                    isinstance(f, str) and f in FLAG_MAP for f in flags_list):
                raise RuleError(f"rule {rid}: 'regex_flags' must be a subset of i, m, s")
            flags = 0
            for f in flags_list:
                flags |= FLAG_MAP[f]
            try:
                rule["regex"] = re.compile(pattern, flags)
            except re.error as exc:
                raise RuleError(f"rule {rid}: invalid regex: {exc}")
        elif "regex_flags" in raw:
            raise RuleError(f"rule {rid}: 'regex_flags' only allowed for regex rules")
        rules.append(rule)
    return rules


def iter_source_files(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in filenames:
            ext = os.path.splitext(name)[1]
            lang = EXTENSIONS.get(ext)
            if lang is None:
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            yield full, rel, lang


def find_spans(rule, text):
    if rule["kind"] == "exact":
        pat = rule["pattern"]
        start = text.find(pat)
        while start != -1:
            yield start, start + len(pat)
            start = text.find(pat, start + len(pat))
    else:
        for mo in rule["regex"].finditer(text):
            if mo.end() > mo.start():
                yield mo.start(), mo.end()


def to_line_col(line_starts, offset):
    idx = bisect.bisect_right(line_starts, offset) - 1
    return idx + 1, offset - line_starts[idx] + 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search Python, JavaScript and C++ code with rules.")
    parser.add_argument("root_dir")
    parser.add_argument("--rules", required=True)
    parser.add_argument("--encoding", default="utf-8")
    args = parser.parse_args(argv)

    try:
        codecs.lookup(args.encoding)
    except LookupError:
        print(f"error: unknown encoding: {args.encoding}", file=sys.stderr)
        return 2
    if not os.path.isdir(args.root_dir):
        print(f"error: not a directory: {args.root_dir}", file=sys.stderr)
        return 2
    try:
        rules = load_rules(args.rules)
    except RuleError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    results = []
    for full, rel, lang in iter_source_files(args.root_dir):
        try:
            with open(full, "rb") as fh:
                text = fh.read().decode(args.encoding)
        except (OSError, UnicodeDecodeError, UnicodeError):
            continue
        line_starts = [0] + [mo.end() for mo in re.finditer("\n", text)]
        for rule in rules:
            if lang not in rule["languages"]:
                continue
            for s, e in find_spans(rule, text):
                sl, sc = to_line_col(line_starts, s)
                el, ec = to_line_col(line_starts, e)
                results.append((rel, sl, sc, rule["id"], {
                    "rule_id": rule["id"],
                    "file": rel,
                    "language": lang,
                    "start": {"line": sl, "col": sc},
                    "end": {"line": el, "col": ec},
                    "match": text[s:e],
                }))

    results.sort(key=lambda r: r[:4])
    out = sys.stdout
    for r in results:
        out.write(json.dumps(r[4]) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
