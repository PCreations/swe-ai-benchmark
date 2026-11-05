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
from typing import Iterator, List, Optional, Pattern

import pattern_matcher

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
RULE_KINDS = ("exact", "regex", "pattern")


class RuleError(ValueError):
    """Raised when the rules file is invalid."""


@dataclass(frozen=True)
class Rule:
    id: str
    kind: str
    pattern: str
    languages: frozenset
    compiled: Optional[Pattern[str]] = None
    # For kind "pattern": language -> compiled pattern variants.
    structural: Optional[dict] = None

    def find(self, text: str) -> Iterator[tuple]:
        """Yield (start, end) offsets of non-empty matches in text."""
        if self.kind == "exact":
            step = len(self.pattern)
            pos = text.find(self.pattern)
            while pos != -1:
                yield pos, pos + step
                pos = text.find(self.pattern, pos + step)
        else:
            for mo in self.compiled.finditer(text):
                if mo.end() > mo.start():
                    yield mo.start(), mo.end()


# --------------------------------------------------------------------------
# Rule loading / validation
# --------------------------------------------------------------------------

def parse_rule(obj, index: int) -> Rule:
    where = f"rule #{index}"
    if not isinstance(obj, dict):
        raise RuleError(f"{where}: must be an object")

    rid = obj.get("id")
    if not isinstance(rid, str) or not rid:
        raise RuleError(f"{where}: 'id' must be a non-empty string")
    where = f"rule {rid!r}"

    kind = obj.get("kind")
    if kind not in RULE_KINDS:
        raise RuleError(f"{where}: 'kind' must be one of {', '.join(RULE_KINDS)}")

    pattern = obj.get("pattern")
    if not isinstance(pattern, str) or not pattern:
        raise RuleError(f"{where}: 'pattern' must be a non-empty string")

    languages = obj.get("languages", sorted(SUPPORTED_LANGUAGES))
    if not isinstance(languages, list) or not all(isinstance(x, str) for x in languages):
        raise RuleError(f"{where}: 'languages' must be an array of strings")
    unknown = [x for x in languages if x not in SUPPORTED_LANGUAGES]
    if unknown:
        raise RuleError(f"{where}: unsupported language(s): {unknown}")

    compiled = None
    if "regex_flags" in obj and kind != "regex":
        raise RuleError(f"{where}: 'regex_flags' is only allowed for kind 'regex'")
    if kind == "regex":
        flags_list = obj.get("regex_flags", [])
        if not isinstance(flags_list, list) or not all(
            isinstance(f, str) and f in REGEX_FLAG_MAP for f in flags_list
        ):
            raise RuleError(f"{where}: 'regex_flags' must be a subset of ['i', 'm', 's']")
        flags = 0
        for f in flags_list:
            flags |= REGEX_FLAG_MAP[f]
        try:
            compiled = re.compile(pattern, flags)
        except re.error as exc:
            raise RuleError(f"{where}: invalid regex: {exc}") from exc

    structural = None
    if kind == "pattern":
        structural = {}
        for lang in set(languages):
            try:
                structural[lang] = pattern_matcher.compile_pattern(pattern, lang)
            except pattern_matcher.PatternError as exc:
                raise RuleError(f"{where}: {exc}") from exc

    return Rule(rid, kind, pattern, frozenset(languages), compiled, structural)


def load_rules(path: str) -> List[Rule]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuleError(f"cannot read rules file: {exc}") from exc
    if not isinstance(data, list):
        raise RuleError("rules file must contain a JSON array")
    rules = [parse_rule(obj, i) for i, obj in enumerate(data)]
    seen = set()
    for r in rules:
        if r.id in seen:
            raise RuleError(f"duplicate rule id: {r.id!r}")
        seen.add(r.id)
    return rules


# --------------------------------------------------------------------------
# Scanning
# --------------------------------------------------------------------------

def iter_source_files(root: str) -> Iterator[tuple]:
    """Yield (relative posix path, absolute path, language)."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in filenames:
            lang = EXTENSION_LANGUAGES.get(os.path.splitext(name)[1])
            if lang is None:
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            yield rel, full, lang


def read_text(path: str, encoding: str) -> Optional[str]:
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        return data.decode(encoding)
    except (OSError, UnicodeDecodeError, LookupError):
        return None


class LineIndex:
    """Converts character offsets into 1-based (line, col) positions."""

    def __init__(self, text: str):
        self.starts = [0]
        pos = text.find("\n")
        while pos != -1:
            self.starts.append(pos + 1)
            pos = text.find("\n", pos + 1)

    def position(self, offset: int) -> dict:
        line = bisect.bisect_right(self.starts, offset) - 1
        return {"line": line + 1, "col": offset - self.starts[line] + 1}


class ByteLineIndex:
    """Converts tree-sitter (row, byte column) points into 1-based
    (line, col) positions counted in Unicode code points."""

    def __init__(self, data: bytes):
        self.lines = data.split(b"\n")

    def position(self, point) -> dict:
        row, bcol = point
        col = len(self.lines[row][:bcol].decode("utf-8", "replace"))
        return {"line": row + 1, "col": col + 1}


def scan_patterns(rel: str, lang: str, text: str, rules: List[Rule]) -> List[dict]:
    data = text.encode("utf-8")
    tree = pattern_matcher.get_parser(lang).parse(data)
    index = ByteLineIndex(data)
    results = []
    for rule in rules:
        for node, bindings in pattern_matcher.find_matches(rule.structural[lang], tree):
            captures = {}
            for name in sorted(bindings):
                nodes = bindings[name]
                captures[name] = {
                    "text": nodes[0].text.decode("utf-8"),
                    "ranges": [
                        {
                            "start": index.position(n.start_point),
                            "end": index.position(n.end_point),
                        }
                        for n in nodes
                    ],
                }
            results.append(
                {
                    "rule_id": rule.id,
                    "file": rel,
                    "language": lang,
                    "start": index.position(node.start_point),
                    "end": index.position(node.end_point),
                    "match": node.text.decode("utf-8"),
                    "captures": captures,
                }
            )
    return results


def scan(root: str, rules: List[Rule], encoding: str) -> List[dict]:
    results = []
    for rel, full, lang in iter_source_files(root):
        applicable = [r for r in rules if lang in r.languages]
        if not applicable:
            continue
        text = read_text(full, encoding)
        if text is None:
            continue
        index = LineIndex(text)
        pattern_rules = [r for r in applicable if r.kind == "pattern"]
        if pattern_rules:
            results.extend(scan_patterns(rel, lang, text, pattern_rules))
        for rule in applicable:
            if rule.kind == "pattern":
                continue
            for start, end in rule.find(text):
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
    # Ordering: file base name, then full relative path, then position, then
    # rule id. Base name first is what the checkpoint-2 spec example requires
    # (app.js < src/engine.cpp < main.py); it coincides with plain path order
    # for files sharing a directory.
    results.sort(
        key=lambda r: (
            r["file"].rsplit("/", 1)[-1],
            r["file"],
            r["start"]["line"],
            r["start"]["col"],
            # Pattern matches sharing a start are ordered by end position.
            (r["end"]["line"], r["end"]["col"]) if "captures" in r else (0, 0),
            r["rule_id"],
        )
    )
    return results


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Search Python code with rules.")
    p.add_argument("root_dir")
    p.add_argument("--rules", required=True)
    p.add_argument("--encoding", default="utf-8")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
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

    out = sys.stdout.buffer
    for match in scan(args.root_dir, rules, args.encoding):
        out.write((json.dumps(match, ensure_ascii=False) + "\n").encode("utf-8"))
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
