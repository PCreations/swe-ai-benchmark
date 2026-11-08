#!/usr/bin/env python3
"""Command-line code searcher for Python, JavaScript and C++ codebases
(exact, regex and structure-aware pattern rules)."""

import argparse
import bisect
import codecs
import json
import os
import re
import sys

import pattern_match

SUPPORTED_LANGUAGES = ("python", "javascript", "cpp")
EXTENSIONS = {
    ".py": "python",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp",
    ".hh": "cpp", ".hpp": "cpp", ".hxx": "cpp",
}
REGEX_FLAGS = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


class RuleError(Exception):
    pass


class Rule:
    def __init__(self, rule_id, kind, pattern, languages, regex=None,
                 variants=None):
        self.id = rule_id
        self.kind = kind
        self.pattern = pattern
        self.languages = languages
        self.regex = regex
        self.variants = variants or {}  # language -> compiled pattern variants

    def find(self, text):
        """Yield (start_offset, end_offset) of matches in text."""
        if self.kind == "exact":
            step = len(self.pattern)
            pos = text.find(self.pattern)
            while pos != -1:
                yield pos, pos + step
                pos = text.find(self.pattern, pos + step)
        else:
            for mo in self.regex.finditer(text):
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
        if kind not in ("exact", "regex", "pattern"):
            raise RuleError(f"rule {rule_id!r}: 'kind' must be 'exact', 'regex' or 'pattern'")

        pattern = raw.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise RuleError(f"rule {rule_id!r}: 'pattern' must be a non-empty string")

        languages = raw.get("languages", list(SUPPORTED_LANGUAGES))
        if (not isinstance(languages, list)
                or not all(isinstance(lang, str) for lang in languages)
                or not set(languages) <= set(SUPPORTED_LANGUAGES)):
            raise RuleError(f"rule {rule_id!r}: 'languages' may only contain "
                            + ", ".join(repr(l) for l in SUPPORTED_LANGUAGES))

        regex = None
        if kind == "regex":
            flags_raw = raw.get("regex_flags", [])
            if (not isinstance(flags_raw, list)
                    or not all(isinstance(f, str) and f in REGEX_FLAGS for f in flags_raw)):
                raise RuleError(f"rule {rule_id!r}: 'regex_flags' must be a subset of i, m, s")
            flags = 0
            for f in flags_raw:
                flags |= REGEX_FLAGS[f]
            try:
                regex = re.compile(pattern, flags)
            except re.error as exc:
                raise RuleError(f"rule {rule_id!r}: invalid regex: {exc}")

        variants = None
        if kind == "pattern":
            variants = {}
            for lang in languages:
                try:
                    variants[lang] = pattern_match.compile_pattern(pattern, lang)
                except pattern_match.PatternError as exc:
                    raise RuleError(f"rule {rule_id!r}: invalid pattern: {exc}")

        rules.append(Rule(rule_id, kind, pattern, set(languages), regex, variants))
    return rules


def iter_source_files(root):
    """Yield (relative posix path, absolute path, language) for scanned files."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in filenames:
            lang = EXTENSIONS.get(os.path.splitext(name)[1])
            if lang is None:
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            yield rel, full, lang


def read_text(path, encoding):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        return data.decode(encoding)
    except (OSError, UnicodeDecodeError, LookupError):
        return None


def make_position_fn(text):
    line_starts = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            line_starts.append(i + 1)

    def position(offset):
        line_idx = bisect.bisect_right(line_starts, offset) - 1
        return {"line": line_idx + 1, "col": offset - line_starts[line_idx] + 1}

    return position


def search(root, rules, encoding):
    results = []
    for rel, full, lang in iter_source_files(root):
        applicable = [r for r in rules if lang in r.languages]
        if not applicable:
            continue
        text = read_text(full, encoding)
        if text is None:
            continue
        position = None
        source_index = None
        for rule in applicable:
            if rule.kind == "pattern":
                if source_index is None:
                    source_index = pattern_match.SourceIndex(text, lang)
                if position is None:
                    position = make_position_fn(text)
                for start, end, caps in pattern_match.find_pattern(
                        source_index, rule.variants[lang]):
                    captures = {}
                    for name in sorted(caps):
                        spans = caps[name]
                        captures[name] = {
                            "text": text[spans[0][0]:spans[0][1]],
                            "ranges": [{"start": position(a), "end": position(b)}
                                       for a, b in spans],
                        }
                    results.append({
                        "rule_id": rule.id,
                        "file": rel,
                        "language": lang,
                        "start": position(start),
                        "end": position(end),
                        "match": text[start:end],
                        "captures": captures,
                    })
                continue
            for start, end in rule.find(text):
                if position is None:
                    position = make_position_fn(text)
                s = position(start)
                results.append({
                    "rule_id": rule.id,
                    "file": rel,
                    "language": lang,
                    "start": s,
                    "end": position(end),
                    "match": text[start:end],
                })
    def sort_key(r):
        # Pattern matches sharing a start are ordered by end, then rule id.
        end = ((r["end"]["line"], r["end"]["col"]) if "captures" in r
               else (0, 0))
        return (r["file"], r["start"]["line"], r["start"]["col"], end,
                r["rule_id"])

    results.sort(key=sort_key)
    return results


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
        print(f"error: not a directory: {args.root_dir}", file=sys.stderr)
        return 2
    try:
        rules = load_rules(args.rules)
    except RuleError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    out = sys.stdout
    for res in search(args.root_dir, rules, args.encoding):
        out.write(json.dumps(res, ensure_ascii=False) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
