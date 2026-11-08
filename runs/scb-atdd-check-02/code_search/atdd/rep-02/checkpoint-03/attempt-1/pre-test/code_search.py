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
    "python": (".py",),
    "javascript": (".js", ".mjs", ".cjs"),
    "cpp": (".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx"),
}
SUPPORTED_LANGUAGES = set(LANG_EXTENSIONS)
FLAG_MAP = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


class RuleError(Exception):
    pass


class Rule:
    def __init__(self, rule_id, kind, pattern, languages, regex):
        self.id = rule_id
        self.kind = kind
        self.pattern = pattern
        self.languages = languages
        self.regex = regex

    def find(self, text):
        """Yield (start_offset, end_offset) of non-empty matches in text."""
        if self.kind == "exact":
            n = len(self.pattern)
            i = text.find(self.pattern)
            while i != -1:
                yield i, i + n
                i = text.find(self.pattern, i + n)
        else:
            for mo in self.regex.finditer(text):
                if mo.end() > mo.start():
                    yield mo.start(), mo.end()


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
        rule_id = raw.get("id")
        if not isinstance(rule_id, str) or not rule_id:
            raise RuleError(f"rule #{idx}: 'id' must be a non-empty string")
        if rule_id in seen:
            raise RuleError(f"duplicate rule id: {rule_id!r}")
        seen.add(rule_id)

        kind = raw.get("kind")
        if kind not in ("exact", "regex"):
            raise RuleError(f"rule {rule_id!r}: 'kind' must be 'exact' or 'regex'")

        pattern = raw.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise RuleError(f"rule {rule_id!r}: 'pattern' must be a non-empty string")

        languages = raw.get("languages", sorted(SUPPORTED_LANGUAGES))
        if (
            not isinstance(languages, list)
            or not all(isinstance(lang, str) for lang in languages)
            or not set(languages) <= SUPPORTED_LANGUAGES
        ):
            allowed = ", ".join(repr(lang) for lang in sorted(SUPPORTED_LANGUAGES))
            raise RuleError(f"rule {rule_id!r}: 'languages' may only contain {allowed}")

        regex = None
        if "regex_flags" in raw:
            if kind != "regex":
                raise RuleError(f"rule {rule_id!r}: 'regex_flags' only allowed for regex rules")
            flags_list = raw["regex_flags"]
            if not isinstance(flags_list, list) or not all(
                isinstance(f, str) and f in FLAG_MAP for f in flags_list
            ):
                raise RuleError(f"rule {rule_id!r}: 'regex_flags' must be a subset of i, m, s")
        else:
            flags_list = []
        if kind == "regex":
            flags = 0
            for f in flags_list:
                flags |= FLAG_MAP[f]
            try:
                regex = re.compile(pattern, flags)
            except re.error as exc:
                raise RuleError(f"rule {rule_id!r}: invalid regex: {exc}")

        rules.append(Rule(rule_id, kind, pattern, set(languages), regex))
    return rules


def iter_source_files(root):
    """Yield (relative posix path, absolute path, language) for scannable files."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in filenames:
            for lang, exts in LANG_EXTENSIONS.items():
                if name.endswith(exts):
                    full = os.path.join(dirpath, name)
                    rel = os.path.relpath(full, root).replace(os.sep, "/")
                    yield rel, full, lang
                    break


def offset_to_pos(line_starts, offset):
    line_idx = bisect.bisect_right(line_starts, offset) - 1
    return {"line": line_idx + 1, "col": offset - line_starts[line_idx] + 1}


def scan_file(text, rel, lang, rules):
    line_starts = [0]
    idx = text.find("\n")
    while idx != -1:
        line_starts.append(idx + 1)
        idx = text.find("\n", idx + 1)

    results = []
    for rule in rules:
        if lang not in rule.languages:
            continue
        for start, end in rule.find(text):
            results.append(
                {
                    "rule_id": rule.id,
                    "file": rel,
                    "language": lang,
                    "start": offset_to_pos(line_starts, start),
                    "end": offset_to_pos(line_starts, end),
                    "match": text[start:end],
                }
            )
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search Python, JavaScript and C++ codebases with rules.")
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

    matches = []
    for rel, full, lang in iter_source_files(args.root_dir):
        try:
            with open(full, "rb") as fh:
                text = fh.read().decode(args.encoding)
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        matches.extend(scan_file(text, rel, lang, rules))

    matches.sort(
        key=lambda r: (r["file"], r["start"]["line"], r["start"]["col"], r["rule_id"])
    )
    out = sys.stdout
    for r in matches:
        out.write(json.dumps(r, ensure_ascii=False) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
