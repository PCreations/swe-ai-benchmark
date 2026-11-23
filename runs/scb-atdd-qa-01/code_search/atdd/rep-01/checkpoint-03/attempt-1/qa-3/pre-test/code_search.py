#!/usr/bin/env python3
"""Command-line code searcher for Python, JavaScript and C++ codebases.

Usage:
    python code_search.py <root_dir> --rules <rules_file> [--encoding <name>]

Prints one JSON object per match (JSON Lines) to STDOUT.
"""

import argparse
import bisect
import json
import os
import re
import sys

from pattern_match import PatternError, SourceIndex, compile_pattern, find_matches

LANGUAGE_EXTENSIONS = {
    "python": (".py",),
    "javascript": (".js", ".mjs", ".cjs"),
    "cpp": (".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx"),
}
SUPPORTED_LANGUAGES = set(LANGUAGE_EXTENSIONS)
REGEX_FLAG_MAP = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}
RULE_KINDS = ("exact", "regex", "pattern")


class RuleError(Exception):
    pass


class Rule:
    def __init__(self, rule_id, kind, pattern, languages, compiled):
        self.id = rule_id
        self.kind = kind
        self.pattern = pattern
        self.languages = languages
        self.compiled = compiled

    def finditer(self, text):
        for m in self.compiled.finditer(text):
            if m.end() == m.start():
                continue  # skip empty matches
            yield m.start(), m.end(), m.group(0)


def parse_rule(raw, index):
    if not isinstance(raw, dict):
        raise RuleError(f"rule #{index}: must be an object")
    rule_id = raw.get("id")
    if not isinstance(rule_id, str) or not rule_id:
        raise RuleError(f"rule #{index}: 'id' must be a non-empty string")
    kind = raw.get("kind")
    if kind not in RULE_KINDS:
        raise RuleError(f"rule {rule_id!r}: 'kind' must be one of {RULE_KINDS}")
    pattern = raw.get("pattern")
    if not isinstance(pattern, str) or not pattern:
        raise RuleError(f"rule {rule_id!r}: 'pattern' must be a non-empty string")

    languages = raw.get("languages", list(LANGUAGE_EXTENSIONS))
    if not isinstance(languages, list) or not all(isinstance(x, str) for x in languages):
        raise RuleError(f"rule {rule_id!r}: 'languages' must be an array of strings")
    for lang in languages:
        if lang not in SUPPORTED_LANGUAGES:
            raise RuleError(f"rule {rule_id!r}: unsupported language {lang!r}")

    flags_raw = raw.get("regex_flags")
    if kind == "pattern":
        if flags_raw:
            raise RuleError(f"rule {rule_id!r}: 'regex_flags' only allowed for regex rules")
        compiled = {}
        for lang in languages:
            try:
                compiled[lang] = compile_pattern(pattern, lang)
            except PatternError as exc:
                raise RuleError(f"rule {rule_id!r}: invalid pattern for {lang}: {exc}") from exc
    elif kind == "exact":
        if flags_raw:
            raise RuleError(f"rule {rule_id!r}: 'regex_flags' only allowed for regex rules")
        compiled = re.compile(re.escape(pattern))
    else:
        flags_raw = [] if flags_raw is None else flags_raw
        if not isinstance(flags_raw, list):
            raise RuleError(f"rule {rule_id!r}: 'regex_flags' must be an array")
        flags = 0
        for f in flags_raw:
            if f not in REGEX_FLAG_MAP:
                raise RuleError(f"rule {rule_id!r}: unsupported regex flag {f!r}")
            flags |= REGEX_FLAG_MAP[f]
        try:
            compiled = re.compile(pattern, flags)
        except re.error as exc:
            raise RuleError(f"rule {rule_id!r}: invalid regex: {exc}") from exc

    return Rule(rule_id, kind, pattern, list(languages), compiled)


def load_rules(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise RuleError(f"cannot read rules file: {exc}") from exc
    if not isinstance(data, list):
        raise RuleError("rules file must contain a JSON array")
    rules = []
    seen = set()
    for i, raw in enumerate(data):
        rule = parse_rule(raw, i)
        if rule.id in seen:
            raise RuleError(f"duplicate rule id {rule.id!r}")
        seen.add(rule.id)
        rules.append(rule)
    return rules


def language_for(filename):
    for lang, exts in LANGUAGE_EXTENSIONS.items():
        if any(filename.endswith(ext) for ext in exts):
            return lang
    return None


def iter_source_files(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            lang = language_for(name)
            if lang is None:
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            yield full, rel, lang


def read_text(path, encoding):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        return data.decode(encoding)
    except (OSError, UnicodeDecodeError, LookupError):
        return None


class PositionIndex:
    def __init__(self, text):
        self.line_starts = [0]
        idx = text.find("\n")
        while idx != -1:
            self.line_starts.append(idx + 1)
            idx = text.find("\n", idx + 1)

    def position(self, offset):
        line = bisect.bisect_right(self.line_starts, offset) - 1
        return {"line": line + 1, "col": offset - self.line_starts[line] + 1}


def search(root, rules, encoding):
    results = []
    for full, rel, lang in iter_source_files(root):
        applicable = [r for r in rules if lang in r.languages]
        if not applicable:
            continue
        text = read_text(full, encoding)
        if text is None:
            continue
        index = PositionIndex(text)
        source_index = None
        for rule in applicable:
            if rule.kind == "pattern":
                if source_index is None:
                    source_index = SourceIndex(text, lang)
                for start, end, caps in find_matches(source_index, rule.compiled[lang]):
                    captures = {}
                    for name in sorted(caps):
                        ranges = caps[name]
                        a, b = ranges[0]
                        captures[name] = {
                            "text": text[a:b],
                            "ranges": [
                                {"start": index.position(x), "end": index.position(y)}
                                for x, y in ranges
                            ],
                        }
                    results.append(
                        {
                            "rule_id": rule.id,
                            "file": rel,
                            "language": lang,
                            "start": index.position(start),
                            "end": index.position(end),
                            "match": text[start:end],
                            "captures": captures,
                        }
                    )
                continue
            for start, end, matched in rule.finditer(text):
                results.append(
                    {
                        "rule_id": rule.id,
                        "file": rel,
                        "language": lang,
                        "start": index.position(start),
                        "end": index.position(end),
                        "match": matched,
                    }
                )
    results.sort(
        key=lambda r: (
            r["file"],
            r["start"]["line"],
            r["start"]["col"],
            r["end"]["line"],
            r["end"]["col"],
            r["rule_id"],
        )
    )
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search Python, JavaScript and C++ code with rules.")
    parser.add_argument("root_dir")
    parser.add_argument("--rules", required=True)
    parser.add_argument("--encoding", default="utf-8")
    args = parser.parse_args(argv)

    if not os.path.isdir(args.root_dir):
        print(f"error: not a directory: {args.root_dir}", file=sys.stderr)
        return 2
    try:
        "".encode(args.encoding)
    except LookupError:
        print(f"error: unknown encoding: {args.encoding}", file=sys.stderr)
        return 2
    try:
        rules = load_rules(args.rules)
    except RuleError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    out = sys.stdout
    for result in search(args.root_dir, rules, args.encoding):
        out.write(json.dumps(result) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
