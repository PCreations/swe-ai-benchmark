#!/usr/bin/env python3
"""Command-line code searcher for Python, JavaScript and C++ codebases (exact and regex rules)."""
import argparse
import bisect
import codecs
import json
import os
import re
import sys

LANG_EXTENSIONS = {
    ".py": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".hh": "cpp",
    ".hpp": "cpp",
    ".hxx": "cpp",
}
SUPPORTED_LANGUAGES = {"python", "javascript", "cpp"}
FLAG_MAP = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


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
            raise RuleError("rule #%d must be an object" % idx)
        rid = raw.get("id")
        if not isinstance(rid, str) or not rid:
            raise RuleError("rule #%d: 'id' must be a non-empty string" % idx)
        if rid in seen:
            raise RuleError("duplicate rule id: %r" % rid)
        seen.add(rid)
        kind = raw.get("kind")
        if kind not in ("exact", "regex"):
            raise RuleError("rule %r: 'kind' must be 'exact' or 'regex'" % rid)
        pattern = raw.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise RuleError("rule %r: 'pattern' must be a non-empty string" % rid)
        languages = raw.get("languages", sorted(SUPPORTED_LANGUAGES))
        if not isinstance(languages, list) or not all(
            isinstance(l, str) for l in languages
        ):
            raise RuleError("rule %r: 'languages' must be an array of strings" % rid)
        for lang in languages:
            if lang not in SUPPORTED_LANGUAGES:
                raise RuleError("rule %r: unsupported language %r" % (rid, lang))
        flags_raw = raw.get("regex_flags")
        compiled = None
        if kind == "regex":
            flags = 0
            if flags_raw is not None:
                if not isinstance(flags_raw, list):
                    raise RuleError("rule %r: 'regex_flags' must be an array" % rid)
                for f in flags_raw:
                    if not isinstance(f, str) or f not in FLAG_MAP:
                        raise RuleError("rule %r: invalid regex flag %r" % (rid, f))
                    flags |= FLAG_MAP[f]
            try:
                compiled = re.compile(pattern, flags)
            except re.error as exc:
                raise RuleError("rule %r: invalid regex: %s" % (rid, exc))
        elif flags_raw is not None:
            raise RuleError("rule %r: 'regex_flags' only allowed for regex rules" % rid)
        rules.append(
            {
                "id": rid,
                "kind": kind,
                "pattern": pattern,
                "languages": set(languages),
                "regex": compiled,
            }
        )
    return rules


def iter_files(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            ext = os.path.splitext(name)[1]
            lang = LANG_EXTENSIONS.get(ext)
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
        n = len(pat)
        pos = text.find(pat)
        while pos != -1:
            yield pos, pos + n
            pos = text.find(pat, pos + n)
    else:
        for m in rule["regex"].finditer(text):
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
        sys.stderr.write("error: unknown encoding %r\n" % args.encoding)
        return 2
    if not os.path.isdir(args.root_dir):
        sys.stderr.write("error: root_dir is not a directory: %s\n" % args.root_dir)
        return 2
    try:
        rules = load_rules(args.rules)
    except RuleError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 2

    results = []
    for full, rel, lang in iter_files(args.root_dir):
        applicable = [r for r in rules if lang in r["languages"]]
        if not applicable:
            continue
        try:
            with open(full, "r", encoding=args.encoding) as fh:
                text = fh.read()
        except (UnicodeError, OSError):
            continue
        line_starts = [0]
        for i, ch in enumerate(text):
            if ch == "\n":
                line_starts.append(i + 1)

        def pos(offset):
            li = bisect.bisect_right(line_starts, offset) - 1
            return li + 1, offset - line_starts[li] + 1

        for rule in applicable:
            for s, e in find_spans(rule, text):
                sl, sc = pos(s)
                el, ec = pos(e)
                results.append(
                    (
                        (rel, sl, sc, rule["id"], el, ec),
                        {
                            "rule_id": rule["id"],
                            "file": rel,
                            "language": lang,
                            "start": {"line": sl, "col": sc},
                            "end": {"line": el, "col": ec},
                            "match": text[s:e],
                        },
                    )
                )

    results.sort(key=lambda t: t[0])
    out = sys.stdout
    for _, obj in results:
        out.write(json.dumps(obj, separators=(",", ":")) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
