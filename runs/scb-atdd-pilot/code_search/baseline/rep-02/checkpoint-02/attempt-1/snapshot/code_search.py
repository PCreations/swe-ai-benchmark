#!/usr/bin/env python3
"""Simple code searcher for Python/JavaScript/C++ codebases (exact and regex rules)."""
import argparse
import bisect
import codecs
import json
import os
import re
import sys

LANG_EXT = {
    ".py": "python",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp",
    ".hh": "cpp", ".hpp": "cpp", ".hxx": "cpp",
}
SUPPORTED_LANGS = {"python", "javascript", "cpp"}
FLAG_MAP = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


class RuleError(Exception):
    pass


def load_rules(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise RuleError(f"cannot read rules file: {e}")
    if not isinstance(data, list):
        raise RuleError("rules file must contain a JSON array")
    rules = []
    seen = set()
    for i, r in enumerate(data):
        if not isinstance(r, dict):
            raise RuleError(f"rule #{i} must be an object")
        rid = r.get("id")
        if not isinstance(rid, str) or not rid:
            raise RuleError(f"rule #{i}: 'id' must be a non-empty string")
        if rid in seen:
            raise RuleError(f"duplicate rule id: {rid}")
        seen.add(rid)
        kind = r.get("kind")
        if kind not in ("exact", "regex"):
            raise RuleError(f"rule {rid}: 'kind' must be 'exact' or 'regex'")
        pattern = r.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise RuleError(f"rule {rid}: 'pattern' must be a non-empty string")
        langs = r.get("languages", sorted(SUPPORTED_LANGS))
        if not isinstance(langs, list) or not all(isinstance(l, str) for l in langs):
            raise RuleError(f"rule {rid}: 'languages' must be an array of strings")
        for l in langs:
            if l not in SUPPORTED_LANGS:
                raise RuleError(f"rule {rid}: unsupported language {l!r}")
        rule = {"id": rid, "kind": kind, "pattern": pattern, "languages": set(langs)}
        if kind == "regex":
            flags_list = r.get("regex_flags", [])
            if not isinstance(flags_list, list):
                raise RuleError(f"rule {rid}: 'regex_flags' must be an array")
            flags = 0
            for fl in flags_list:
                if not isinstance(fl, str) or fl not in FLAG_MAP:
                    raise RuleError(f"rule {rid}: invalid regex flag {fl!r}")
                flags |= FLAG_MAP[fl]
            try:
                rule["regex"] = re.compile(pattern, flags)
            except re.error as e:
                raise RuleError(f"rule {rid}: invalid regex: {e}")
        elif "regex_flags" in r:
            raise RuleError(f"rule {rid}: 'regex_flags' only allowed for regex rules")
        rules.append(rule)
    return rules


def iter_files(root):
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in filenames:
            ext = os.path.splitext(name)[1]
            lang = LANG_EXT.get(ext)
            if lang is None:
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            out.append((rel, full, lang))
    out.sort(key=lambda t: t[0])
    return out


def find_spans(rule, text):
    if rule["kind"] == "exact":
        pat = rule["pattern"]
        start = 0
        while True:
            idx = text.find(pat, start)
            if idx < 0:
                break
            yield idx, idx + len(pat)
            start = idx + len(pat)
    else:
        for m in rule["regex"].finditer(text):
            if m.end() > m.start():
                yield m.start(), m.end()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search source code with rules.")
    parser.add_argument("root_dir")
    parser.add_argument("--rules", required=True)
    parser.add_argument("--encoding", default="utf-8")
    args = parser.parse_args(argv)

    try:
        codecs.lookup(args.encoding)
    except LookupError:
        print(f"error: unknown encoding {args.encoding!r}", file=sys.stderr)
        return 2
    if not os.path.isdir(args.root_dir):
        print(f"error: root_dir not a directory: {args.root_dir}", file=sys.stderr)
        return 2
    try:
        rules = load_rules(args.rules)
    except RuleError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    out = sys.stdout
    for rel, full, lang in iter_files(args.root_dir):
        try:
            with open(full, "rb") as f:
                raw = f.read()
            text = raw.decode(args.encoding)
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        applicable = [r for r in rules if lang in r["languages"]]
        if not applicable:
            continue
        line_starts = [0]
        for i, ch in enumerate(text):
            if ch == "\n":
                line_starts.append(i + 1)

        def pos(offset):
            li = bisect.bisect_right(line_starts, offset) - 1
            return {"line": li + 1, "col": offset - line_starts[li] + 1}

        matches = []
        for rule in applicable:
            for s, e in find_spans(rule, text):
                matches.append((s, rule["id"], e))
        matches.sort(key=lambda t: (t[0], t[1]))
        for s, rid, e in matches:
            obj = {
                "rule_id": rid,
                "file": rel,
                "language": lang,
                "start": pos(s),
                "end": pos(e),
                "match": text[s:e],
            }
            out.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
