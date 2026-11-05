#!/usr/bin/env python3
"""Command-line code searcher for Python, JavaScript and C++ codebases.

Usage:
    python code_search.py <root_dir> --rules <rules_file> [--encoding <name>]

Prints one JSON object per match (JSON Lines) to STDOUT.
"""
from __future__ import annotations

import argparse
import bisect
import codecs
import json
import os
import re
import sys
from dataclasses import dataclass
from typing import Dict, Iterator, List, Optional, Pattern, Sequence

import structural

EXTENSION_LANGUAGES = {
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
SUPPORTED_LANGUAGES = frozenset(EXTENSION_LANGUAGES.values())
REGEX_FLAG_MAP = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}
RULE_KEYS = {"id", "kind", "pattern", "languages", "regex_flags"}


class RuleError(Exception):
    """Raised when the rules file is invalid."""


@dataclass(frozen=True)
class Rule:
    id: str
    kind: str
    pattern: str
    languages: frozenset
    regex: Optional[Pattern] = None
    compiled: Optional[Dict[str, "structural.CompiledPattern"]] = None

    def find(self, text: str) -> Iterator[tuple]:
        """Yield (start_offset, end_offset) of each match in text."""
        if self.kind == "exact":
            step = len(self.pattern)
            pos = text.find(self.pattern)
            while pos != -1:
                yield pos, pos + step
                pos = text.find(self.pattern, pos + step)
        else:
            for mo in self.regex.finditer(text):
                yield mo.start(), mo.end()


# --------------------------------------------------------------------------
# Rule loading / validation
# --------------------------------------------------------------------------

def _parse_rule(raw: object, index: int) -> Rule:
    where = f"rule #{index}"
    if not isinstance(raw, dict):
        raise RuleError(f"{where}: must be an object")
    unknown = set(raw) - RULE_KEYS
    if unknown:
        raise RuleError(f"{where}: unknown field(s): {', '.join(sorted(unknown))}")

    rule_id = raw.get("id")
    if not isinstance(rule_id, str) or not rule_id:
        raise RuleError(f"{where}: 'id' must be a non-empty string")
    where = f"rule {rule_id!r}"

    kind = raw.get("kind")
    if kind not in ("exact", "regex", "pattern"):
        raise RuleError(f"{where}: 'kind' must be 'exact', 'regex' or 'pattern'")

    pattern = raw.get("pattern")
    if not isinstance(pattern, str) or not pattern:
        raise RuleError(f"{where}: 'pattern' must be a non-empty string")

    languages = raw.get("languages", sorted(SUPPORTED_LANGUAGES))
    if not isinstance(languages, list) or not all(isinstance(x, str) for x in languages):
        raise RuleError(f"{where}: 'languages' must be an array of strings")
    bad = [lang for lang in languages if lang not in SUPPORTED_LANGUAGES]
    if bad:
        raise RuleError(f"{where}: unsupported language(s): {', '.join(bad)}")

    regex = None
    if "regex_flags" in raw and kind != "regex":
        raise RuleError(f"{where}: 'regex_flags' is only allowed for kind 'regex'")
    if kind == "regex":
        flags_raw = raw.get("regex_flags", [])
        if not isinstance(flags_raw, list) or not all(isinstance(f, str) for f in flags_raw):
            raise RuleError(f"{where}: 'regex_flags' must be an array of strings")
        flags = 0
        for f in flags_raw:
            if f not in REGEX_FLAG_MAP:
                raise RuleError(f"{where}: unsupported regex flag {f!r}")
            flags |= REGEX_FLAG_MAP[f]
        try:
            regex = re.compile(pattern, flags)
        except re.error as exc:
            raise RuleError(f"{where}: invalid regex: {exc}") from exc

    compiled = None
    if kind == "pattern":
        compiled = {}
        for lang in languages:
            cp = structural.compile_pattern(pattern, lang)
            if cp is not None:
                compiled[lang] = cp
        if not compiled:
            raise RuleError(f"{where}: pattern is not valid code in any of its languages")

    return Rule(rule_id, kind, pattern, frozenset(languages), regex, compiled)


def load_rules(path: str) -> List[Rule]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuleError(f"cannot read rules file: {exc}") from exc
    if not isinstance(data, list):
        raise RuleError("rules file must contain a JSON array")
    rules = [_parse_rule(raw, i) for i, raw in enumerate(data)]
    seen = set()
    for rule in rules:
        if rule.id in seen:
            raise RuleError(f"duplicate rule id {rule.id!r}")
        seen.add(rule.id)
    return rules


# --------------------------------------------------------------------------
# File discovery and searching
# --------------------------------------------------------------------------

def iter_source_files(root: str) -> Iterator[tuple]:
    """Yield (relative_posix_path, absolute_path, language) for supported files."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in filenames:
            language = EXTENSION_LANGUAGES.get(os.path.splitext(name)[1])
            if language is None:
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            yield rel, full, language


def read_text(path: str, encoding: str) -> Optional[str]:
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        return data.decode(encoding)
    except (OSError, UnicodeDecodeError, LookupError):
        return None


class LineIndex:
    """Maps character offsets to 1-based (line, col)."""

    def __init__(self, text: str):
        self.starts = [0]
        pos = text.find("\n")
        while pos != -1:
            self.starts.append(pos + 1)
            pos = text.find("\n", pos + 1)

    def position(self, offset: int) -> dict:
        line_idx = bisect.bisect_right(self.starts, offset) - 1
        return {"line": line_idx + 1, "col": offset - self.starts[line_idx] + 1}


def _pattern_matches(rule: Rule, rel: str, language: str, tree: "structural.SourceTree",
                     index: LineIndex) -> List[dict]:
    compiled = rule.compiled.get(language)
    if compiled is None:
        return []

    def position(byte_offset: int) -> dict:
        return index.position(tree.char_offset(byte_offset))

    results = []
    for m in structural.find_matches(compiled, tree.root, tree.data):
        captures = {}
        for name in sorted(m.captures):
            captures[name] = {
                "text": m.texts[name],
                "ranges": [{"start": position(s), "end": position(e)}
                           for s, e in sorted(m.captures[name])],
            }
        results.append({
            "rule_id": rule.id,
            "file": rel,
            "language": language,
            "start": position(m.start_byte),
            "end": position(m.end_byte),
            "match": tree.data[m.start_byte:m.end_byte].decode("utf-8"),
            "captures": captures,
        })
    return results


def search_file(rel: str, text: str, language: str, rules: Sequence[Rule]) -> List[dict]:
    index = LineIndex(text)
    tree = None
    results = []
    for rule in rules:
        if language not in rule.languages:
            continue
        if rule.kind == "pattern":
            if tree is None:
                tree = structural.SourceTree(text, language)
            results.extend(_pattern_matches(rule, rel, language, tree, index))
            continue
        for start, end in rule.find(text):
            results.append({
                "rule_id": rule.id,
                "file": rel,
                "language": language,
                "start": index.position(start),
                "end": index.position(end),
                "match": text[start:end],
            })
    return results


def sort_key(match: dict) -> tuple:
    return (match["file"], match["start"]["line"], match["start"]["col"],
            match["end"]["line"], match["end"]["col"], match["rule_id"])


def search(root: str, rules: Sequence[Rule], encoding: str) -> List[dict]:
    matches = []
    for rel, full, language in iter_source_files(root):
        text = read_text(full, encoding)
        if text is None:
            continue
        matches.extend(search_file(rel, text, language, rules))
    matches.sort(key=sort_key)
    return matches


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Search Python, JavaScript and C++ codebases with rules.")
    parser.add_argument("root_dir", help="path to the codebase to scan")
    parser.add_argument("--rules", required=True, help="path to JSON array of rules")
    parser.add_argument("--encoding", default="utf-8", help="file encoding (default utf-8)")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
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

    out = sys.stdout.buffer
    for match in search(args.root_dir, rules, args.encoding):
        out.write((json.dumps(match) + "\n").encode("utf-8"))
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
