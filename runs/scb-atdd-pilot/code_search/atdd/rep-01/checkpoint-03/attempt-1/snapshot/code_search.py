#!/usr/bin/env python3
"""Command-line code searcher for Python, JavaScript and C++ codebases.

Usage:
    python code_search.py <root_dir> --rules <rules_file> [--encoding <name>]

Prints one JSON object per match (JSON Lines) to STDOUT.
"""
import argparse
import bisect
import codecs
import json
import os
import re
import sys

from pattern_rules import ByteToChar, PatternMatcher, ts_parse

LANGUAGE_EXTENSIONS = {
    "python": (".py",),
    "javascript": (".js", ".mjs", ".cjs"),
    "cpp": (".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx"),
}
ALL_LANGUAGES = ["python", "javascript", "cpp"]
SUPPORTED_LANGUAGES = set(LANGUAGE_EXTENSIONS)
REGEX_FLAG_MAP = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


class RuleError(Exception):
    pass


class Rule:
    def __init__(self, rule_id, kind, pattern, languages, compiled=None):
        self.id = rule_id
        self.kind = kind
        self.pattern = pattern
        self.languages = languages
        self.compiled = compiled
        self.matcher = PatternMatcher(pattern) if kind == "pattern" else None

    def find(self, text):
        """Yield (start_offset, end_offset) for each match in text."""
        if self.kind == "exact":
            pat = self.pattern
            n = len(pat)
            pos = text.find(pat)
            while pos != -1:
                yield pos, pos + n
                pos = text.find(pat, pos + n)
        else:
            for mo in self.compiled.finditer(text):
                if mo.end() > mo.start():
                    yield mo.start(), mo.end()


def parse_rules(data):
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
            raise RuleError(f"rule {rid!r}: duplicate id")
        seen.add(rid)
        kind = raw.get("kind")
        if kind not in ("exact", "regex", "pattern"):
            raise RuleError(f"rule {rid!r}: 'kind' must be 'exact', 'regex' or 'pattern'")
        pattern = raw.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise RuleError(f"rule {rid!r}: 'pattern' must be a non-empty string")
        languages = raw.get("languages", ALL_LANGUAGES)
        if (
            not isinstance(languages, list)
            or not all(isinstance(l, str) for l in languages)
            or any(l not in SUPPORTED_LANGUAGES for l in languages)
        ):
            raise RuleError(
                f"rule {rid!r}: 'languages' must be an array containing only "
                "'python', 'javascript' or 'cpp'"
            )
        compiled = None
        if "regex_flags" in raw:
            if kind != "regex":
                raise RuleError(f"rule {rid!r}: 'regex_flags' only allowed for regex")
            flags_list = raw["regex_flags"]
            if not isinstance(flags_list, list) or any(
                f not in REGEX_FLAG_MAP for f in flags_list
            ):
                raise RuleError(
                    f"rule {rid!r}: 'regex_flags' must be a subset of ['i', 'm', 's']"
                )
        else:
            flags_list = []
        if kind == "regex":
            flags = 0
            for f in flags_list:
                flags |= REGEX_FLAG_MAP[f]
            try:
                compiled = re.compile(pattern, flags)
            except re.error as exc:
                raise RuleError(f"rule {rid!r}: invalid regex: {exc}")
        rules.append(Rule(rid, kind, pattern, list(languages), compiled))
    return rules


def iter_source_files(root):
    """Yield (relative_posix_path, absolute_path, language) for scannable files."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in filenames:
            for lang, exts in LANGUAGE_EXTENSIONS.items():
                if name.endswith(exts):
                    abspath = os.path.join(dirpath, name)
                    if not os.path.isfile(abspath):
                        continue
                    rel = os.path.relpath(abspath, root).replace(os.sep, "/")
                    yield rel, abspath, lang
                    break


def read_text(path, encoding):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        return data.decode(encoding)
    except (OSError, UnicodeDecodeError, LookupError):
        return None


class PositionIndex:
    """Converts character offsets to 1-based (line, col)."""

    def __init__(self, text):
        self.line_starts = [0]
        for i, ch in enumerate(text):
            if ch == "\n":
                self.line_starts.append(i + 1)

    def position(self, offset):
        line_idx = bisect.bisect_right(self.line_starts, offset) - 1
        return {"line": line_idx + 1, "col": offset - self.line_starts[line_idx] + 1}


def search_patterns(rel, text, lang, rules, index):
    data = text.encode("utf-8", "surrogatepass")
    tree = ts_parse(lang, data)
    to_char = ByteToChar(text, data)
    results = []
    for rule in rules:
        for sb, eb, bindings in rule.matcher.find(lang, data, tree.root_node):
            captures = {}
            for name in sorted(bindings):
                nodes = bindings[name]
                captures[name] = {
                    "text": text[to_char(nodes[0].start_byte):to_char(nodes[0].end_byte)],
                    "ranges": [
                        {
                            "start": index.position(to_char(n.start_byte)),
                            "end": index.position(to_char(n.end_byte)),
                        }
                        for n in nodes
                    ],
                }
            start, end = to_char(sb), to_char(eb)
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
    return results


def search_file(rel, text, lang, rules):
    index = None
    results = []
    pattern_rules = []
    for rule in rules:
        if lang not in rule.languages:
            continue
        if rule.kind == "pattern":
            pattern_rules.append(rule)
            continue
        for start, end in rule.find(text):
            if index is None:
                index = PositionIndex(text)
            results.append(
                {
                    "rule_id": rule.id,
                    "file": rel,
                    "language": lang,
                    "start": index.position(start),
                    "end": index.position(end),
                    "match": text[start:end],
                }
            )
    if pattern_rules:
        if index is None:
            index = PositionIndex(text)
        results.extend(search_patterns(rel, text, lang, pattern_rules, index))
    return results


def sort_key(match):
    return (match["file"], match["start"]["line"], match["start"]["col"])


def tie_key(match):
    return (match["end"]["line"], match["end"]["col"], match["rule_id"])


def sort_matches(matches):
    """Order by file, then start position.

    Ties at the same start are broken by rule_id; when every match sharing the
    start comes from a pattern rule, they are ordered by end position first.
    """
    matches.sort(key=lambda m: sort_key(m) + (m["rule_id"],))
    out = []
    i = 0
    while i < len(matches):
        j = i
        while j < len(matches) and sort_key(matches[j]) == sort_key(matches[i]):
            j += 1
        group = matches[i:j]
        if all("captures" in m for m in group):
            group.sort(key=tie_key)
        out.extend(group)
        i = j
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search Python, JavaScript and C++ code with rules.")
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
        print(f"error: root_dir {args.root_dir!r} is not a directory", file=sys.stderr)
        return 2

    try:
        with open(args.rules, "r", encoding="utf-8") as fh:
            rules = parse_rules(json.load(fh))
    except (OSError, ValueError) as exc:
        print(f"error: cannot read rules: {exc}", file=sys.stderr)
        return 2
    except RuleError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    matches = []
    for rel, abspath, lang in iter_source_files(args.root_dir):
        text = read_text(abspath, args.encoding)
        if text is None:
            continue
        matches.extend(search_file(rel, text, lang, rules))

    matches = sort_matches(matches)
    out = sys.stdout.buffer
    for match in matches:
        out.write(json.dumps(match, ensure_ascii=False).encode("utf-8") + b"\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
