#!/usr/bin/env python3
"""Command-line code searcher for Python, JavaScript, C++, Rust, Java, Go and
Haskell codebases.

Usage:
    python code_search.py <root_dir> --rules <rules_file> [--encoding <name>]
                          [--dry-run | --apply-fixes]

Prints one JSON object per match (JSON Lines) to STDOUT; with --dry-run or
--apply-fixes, also one "fix" event per match whose rule has a fix.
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

import selectors_map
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
    ".rs": "rust",
    ".java": "java",
    ".go": "go",
    ".hs": "haskell",
    ".lhs": "haskell",
}
SUPPORTED_LANGUAGES = frozenset(EXTENSION_LANGUAGES.values())
REGEX_FLAG_MAP = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}
RULE_KEYS = {"id", "kind", "pattern", "languages", "regex_flags", "selector", "fix"}
RULE_KINDS = ("exact", "regex", "pattern", "selector")
FIX_KEYS = {"kind", "template"}
_TEMPLATE_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)")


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
    selector: Optional[str] = None
    fix_template: Optional[str] = None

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
    if kind not in RULE_KINDS:
        raise RuleError(f"{where}: 'kind' must be one of {', '.join(RULE_KINDS)}")

    selector = None
    pattern = ""
    if kind == "selector":
        if "pattern" in raw:
            raise RuleError(f"{where}: 'pattern' is not allowed for kind 'selector'")
        selector = raw.get("selector")
        if not isinstance(selector, str) or selector not in selectors_map.SELECTOR_NAMES:
            raise RuleError(f"{where}: 'selector' must be a supported node type")
    else:
        if "selector" in raw:
            raise RuleError(f"{where}: 'selector' is only allowed for kind 'selector'")
        pattern = raw.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise RuleError(f"{where}: 'pattern' must be a non-empty string")

    fix_template = None
    if "fix" in raw:
        fix = raw["fix"]
        if not isinstance(fix, dict):
            raise RuleError(f"{where}: 'fix' must be an object")
        unknown = set(fix) - FIX_KEYS
        if unknown:
            raise RuleError(f"{where}: unknown fix field(s): {', '.join(sorted(unknown))}")
        if fix.get("kind") != "replace":
            raise RuleError(f"{where}: fix 'kind' must be 'replace'")
        fix_template = fix.get("template")
        if not isinstance(fix_template, str):
            raise RuleError(f"{where}: fix 'template' must be a string")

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

    return Rule(rule_id, kind, pattern, frozenset(languages), regex, compiled,
                selector, fix_template)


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


@dataclass
class Match:
    """A match plus its character offsets in the file text (not serialized)."""
    data: dict
    start: int
    end: int
    rule: Rule
    text: str           # full file text, needed for fixes


def _match_dict(rule: Rule, rel: str, language: str, index: LineIndex, text: str,
                start: int, end: int) -> dict:
    return {
        "rule_id": rule.id,
        "file": rel,
        "language": language,
        "start": index.position(start),
        "end": index.position(end),
        "match": text[start:end],
    }


def _pattern_matches(rule: Rule, rel: str, language: str, tree: "structural.SourceTree",
                     index: LineIndex) -> List[Match]:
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
        start, end = tree.char_offset(m.start_byte), tree.char_offset(m.end_byte)
        data = _match_dict(rule, rel, language, index, tree.text, start, end)
        data["captures"] = captures
        results.append(Match(data, start, end, rule, tree.text))
    return results


def search_file(rel: str, text: str, language: str, rules: Sequence[Rule]) -> List[Match]:
    index = LineIndex(text)
    tree = None
    results: List[Match] = []
    for rule in rules:
        if language not in rule.languages:
            continue
        if rule.kind in ("pattern", "selector") and tree is None:
            tree = structural.SourceTree(text, language)
        if rule.kind == "pattern":
            results.extend(_pattern_matches(rule, rel, language, tree, index))
            continue
        if rule.kind == "selector":
            spans = [(tree.char_offset(s), tree.char_offset(e)) for s, e in
                     selectors_map.find_selector_matches(rule.selector, language, tree.root)]
        else:
            spans = rule.find(text)
        for start, end in spans:
            results.append(Match(_match_dict(rule, rel, language, index, text, start, end),
                                 start, end, rule, text))
    return results


def sort_key(match: dict) -> tuple:
    return (match["file"], match["start"]["line"], match["start"]["col"],
            match["end"]["line"], match["end"]["col"], match["rule_id"])


def search(root: str, rules: Sequence[Rule], encoding: str) -> List[Match]:
    matches: List[Match] = []
    for rel, full, language in iter_source_files(root):
        text = read_text(full, encoding)
        if text is None:
            continue
        matches.extend(search_file(rel, text, language, rules))
    matches.sort(key=lambda m: sort_key(m.data))
    return matches


# --------------------------------------------------------------------------
# Fixes
# --------------------------------------------------------------------------

def expand_template(template: str, match: Match) -> str:
    """Expand ``$$``, ``$MATCH`` and ``$NAME`` (capture) placeholders."""
    captures = match.data.get("captures", {})

    def repl(mo: "re.Match") -> str:
        if mo.group(0) == "$$":
            return "$"
        name = mo.group(1)
        if name == "MATCH":
            return match.data["match"]
        cap = captures.get("$" + name)
        if cap is not None:
            return cap["text"]
        return mo.group(0)

    return _TEMPLATE_RE.sub(repl, template)


def _overlaps(a: tuple, b: tuple) -> bool:
    if a == b:
        return True
    return max(a[0], b[0]) < min(a[1], b[1])


def plan_fixes(matches: Sequence[Match], apply: bool) -> List[tuple]:
    """Return [(match, fix_event)] for matches with fixes, after conflict resolution.

    Fixes are considered in order of file, start position, then rule id (the
    longer, enclosing match first as a final tie-breaker); a fix overlapping an earlier accepted
    fix is skipped.  The result is returned in that processing order.
    """
    def process_key(m: Match) -> tuple:
        d = m.data
        return (d["file"], d["start"]["line"], d["start"]["col"], d["rule_id"],
                -d["end"]["line"], -d["end"]["col"])

    planned = []
    accepted: Dict[str, List[tuple]] = {}
    for m in sorted(matches, key=process_key):
        if m.rule.fix_template is None:
            continue
        span = (m.start, m.end)
        taken = accepted.setdefault(m.data["file"], [])
        conflict = any(_overlaps(span, other) for other in taken)
        if not conflict:
            taken.append(span)
        event = {
            "event": "fix",
            "rule_id": m.data["rule_id"],
            "file": m.data["file"],
            "language": m.data["language"],
            "start": m.data["start"],
            "end": m.data["end"],
            "replacement": expand_template(m.rule.fix_template, m),
            "applied": apply and not conflict,
            "skipped_reason": "overlap" if apply and conflict else None,
        }
        planned.append((m, event))
    return planned


def write_fixes(root: str, planned: Sequence[tuple], encoding: str) -> None:
    by_file: Dict[str, List[tuple]] = {}
    for m, event in planned:
        if event["applied"]:
            by_file.setdefault(m.data["file"], []).append((m.start, m.end,
                                                           event["replacement"], m.text))
    for rel, edits in by_file.items():
        text = edits[0][3]
        parts = []
        pos = 0
        for start, end, replacement, _ in sorted(edits, key=lambda e: (e[0], e[1])):
            parts.append(text[pos:start])
            parts.append(replacement)
            pos = end
        parts.append(text[pos:])
        with open(os.path.join(root, *rel.split("/")), "wb") as fh:
            fh.write("".join(parts).encode(encoding))


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Search Python, JavaScript and C++ codebases with rules.")
    parser.add_argument("root_dir", help="path to the codebase to scan")
    parser.add_argument("--rules", required=True, help="path to JSON array of rules")
    parser.add_argument("--encoding", default="utf-8", help="file encoding (default utf-8)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="preview fixes without writing")
    mode.add_argument("--apply-fixes", action="store_true", help="write fixes to disk")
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

    matches = search(args.root_dir, rules, args.encoding)
    fixes: Dict[int, dict] = {}
    if args.dry_run or args.apply_fixes:
        planned = plan_fixes(matches, apply=args.apply_fixes)
        fixes = {id(m): event for m, event in planned}
        if args.apply_fixes:
            write_fixes(args.root_dir, planned, args.encoding)

    out = sys.stdout.buffer
    for m in matches:
        out.write((json.dumps(m.data) + "\n").encode("utf-8"))
        event = fixes.get(id(m))
        if event is not None:
            out.write((json.dumps(event) + "\n").encode("utf-8"))
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
