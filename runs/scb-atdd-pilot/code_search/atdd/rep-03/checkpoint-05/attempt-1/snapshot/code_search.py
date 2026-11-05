#!/usr/bin/env python3
"""Command-line code searcher for Python, JavaScript, C++, Rust, Java, Go
and Haskell codebases.

Usage:
    python code_search.py <root_dir> --rules <rules_file> [--encoding <name>]
                          [--dry-run | --apply-fixes]

Prints one JSON object per match (JSON Lines) to STDOUT. With --dry-run or
--apply-fixes, rules carrying a ``fix`` also produce fix lines (and with
--apply-fixes the replacements are written to disk).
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
import selectors_map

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
RULE_KINDS = ("exact", "regex", "pattern", "selector")
FIX_KINDS = ("replace",)
_TEMPLATE_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)")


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
    selector: Optional[str] = None
    # Replacement template of the rule's fix (None: the rule has no fix).
    fix_template: Optional[str] = None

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

    selector = None
    if kind == "selector":
        selector = obj.get("selector")
        if not isinstance(selector, str) or selector not in selectors_map.SELECTORS:
            raise RuleError(f"{where}: 'selector' must be one of the supported node types")
        pattern = ""
    else:
        pattern = obj.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise RuleError(f"{where}: 'pattern' must be a non-empty string")

    fix_template = None
    if "fix" in obj:
        fix = obj["fix"]
        if not isinstance(fix, dict):
            raise RuleError(f"{where}: 'fix' must be an object")
        if fix.get("kind") not in FIX_KINDS:
            raise RuleError(f"{where}: 'fix.kind' must be one of {', '.join(FIX_KINDS)}")
        fix_template = fix.get("template")
        if not isinstance(fix_template, str):
            raise RuleError(f"{where}: 'fix.template' must be a string")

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

    return Rule(rid, kind, pattern, frozenset(languages), compiled, structural,
                selector, fix_template)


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

    def offset(self, position: dict) -> int:
        return self.starts[position["line"] - 1] + position["col"] - 1


class ByteLineIndex:
    """Converts tree-sitter (row, byte column) points into 1-based
    (line, col) positions counted in Unicode code points."""

    def __init__(self, data: bytes):
        self.lines = data.split(b"\n")

    def position(self, point) -> dict:
        row, bcol = point
        col = len(self.lines[row][:bcol].decode("utf-8", "replace"))
        return {"line": row + 1, "col": col + 1}


def _node_match(rule: Rule, rel: str, lang: str, node, bindex: ByteLineIndex,
                cindex: LineIndex) -> dict:
    start = bindex.position(node.start_point)
    end = bindex.position(node.end_point)
    return {
        "rule_id": rule.id,
        "file": rel,
        "language": lang,
        "start": start,
        "end": end,
        "match": node.text.decode("utf-8"),
        "_span": (cindex.offset(start), cindex.offset(end)),
    }


def scan_tree_rules(rel: str, lang: str, text: str, rules: List[Rule],
                    cindex: LineIndex) -> List[dict]:
    """Run 'pattern' and 'selector' rules over the file's syntax tree."""
    data = text.encode("utf-8")
    tree = pattern_matcher.get_parser(lang).parse(data)
    bindex = ByteLineIndex(data)
    results = []
    for rule in rules:
        if rule.kind == "selector":
            for node in selectors_map.find_nodes(rule.selector, tree, lang):
                result = _node_match(rule, rel, lang, node, bindex, cindex)
                # Some nodes (e.g. C++ preprocessor directives) include the
                # trailing line break; report the node without it.
                stripped = result["match"].rstrip()
                if not stripped:
                    continue
                if len(stripped) != len(result["match"]):
                    s, _ = result["_span"]
                    e = s + len(stripped)
                    result["match"] = stripped
                    result["end"] = cindex.position(e)
                    result["_span"] = (s, e)
                results.append(result)
            continue
        # Rules with a fix report nested matches too, so that every candidate
        # fix is listed (and overlapping ones get skipped).
        nested = rule.fix_template is not None
        for node, bindings in pattern_matcher.find_matches(
            rule.structural[lang], tree, nested=nested
        ):
            captures = {}
            for name in sorted(bindings):
                nodes = bindings[name]
                captures[name] = {
                    "text": nodes[0].text.decode("utf-8"),
                    "ranges": [
                        {
                            "start": bindex.position(n.start_point),
                            "end": bindex.position(n.end_point),
                        }
                        for n in nodes
                    ],
                }
            result = _node_match(rule, rel, lang, node, bindex, cindex)
            span = result.pop("_span")
            result["captures"] = captures
            result["_span"] = span
            results.append(result)
    return results


@dataclass
class SourceFile:
    full: str
    text: str


def scan(root: str, rules: List[Rule], encoding: str, files: Optional[dict] = None
         ) -> List[dict]:
    """Return sorted match dicts. Each carries a private '_span' entry with
    character offsets; when ``files`` is given it is filled with
    rel path -> SourceFile for each scanned file."""
    results = []
    for rel, full, lang in iter_source_files(root):
        applicable = [r for r in rules if lang in r.languages]
        if not applicable:
            continue
        text = read_text(full, encoding)
        if text is None:
            continue
        if files is not None:
            files[rel] = SourceFile(full, text)
        index = LineIndex(text)
        tree_rules = [r for r in applicable if r.kind in ("pattern", "selector")]
        if tree_rules:
            results.extend(scan_tree_rules(rel, lang, text, tree_rules, index))
        for rule in applicable:
            if rule.kind in ("pattern", "selector"):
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
                        "_span": (start, end),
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
# Fixes
# --------------------------------------------------------------------------

def expand_template(template: str, match: dict) -> str:
    captures = match.get("captures", {})

    def repl(mo):
        if mo.group(0) == "$$":
            return "$"
        name = mo.group(1)
        if name == "MATCH":
            return match["match"]
        cap = captures.get("$" + name)
        return cap["text"] if cap is not None else mo.group(0)

    return _TEMPLATE_RE.sub(repl, template)


def plan_fixes(matches: List[dict], rules_by_id: dict, apply: bool) -> List[tuple]:
    """Return (match, fix line or None) pairs, in output order.

    Fixes are considered in match order; a fix overlapping an earlier
    accepted fix of the same file is skipped."""
    out = []
    accepted: dict = {}  # file -> list of (start, end)
    for match in matches:
        rule = rules_by_id[match["rule_id"]]
        if rule.fix_template is None:
            out.append((match, None))
            continue
        s, e = match["_span"]
        taken = accepted.setdefault(match["file"], [])
        overlap = any(s < te and ts < e for ts, te in taken)
        if not overlap:
            taken.append((s, e))
        fix = {
            "event": "fix",
            "rule_id": match["rule_id"],
            "file": match["file"],
            "language": match["language"],
            "start": match["start"],
            "end": match["end"],
            "replacement": expand_template(rule.fix_template, match),
            "applied": apply and not overlap,
            "skipped_reason": "overlap" if overlap else None,
        }
        out.append((match, fix))
    return out


def write_fixes(plan: List[tuple], files: dict, encoding: str) -> None:
    edits: dict = {}
    for match, fix in plan:
        if fix is not None and fix["applied"]:
            edits.setdefault(match["file"], []).append((match["_span"], fix["replacement"]))
    for rel, items in edits.items():
        src = files[rel]
        text = src.text
        for (s, e), replacement in sorted(items, key=lambda x: x[0], reverse=True):
            text = text[:s] + replacement + text[e:]
        with open(src.full, "wb") as fh:
            fh.write(text.encode(encoding))


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Search Python code with rules.")
    p.add_argument("root_dir")
    p.add_argument("--rules", required=True)
    p.add_argument("--encoding", default="utf-8")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true",
                      help="preview fixes without writing files")
    mode.add_argument("--apply-fixes", action="store_true",
                      help="apply fixes and write files")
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

    files: dict = {}
    matches = scan(args.root_dir, rules, args.encoding, files)
    fixing = args.dry_run or args.apply_fixes
    if fixing:
        plan = plan_fixes(matches, {r.id: r for r in rules}, args.apply_fixes)
    else:
        plan = [(m, None) for m in matches]
    if args.apply_fixes:
        write_fixes(plan, files, args.encoding)

    out = sys.stdout.buffer
    for match, fix in plan:
        match.pop("_span", None)
        out.write((json.dumps(match, ensure_ascii=False) + "\n").encode("utf-8"))
        if fix is not None:
            out.write((json.dumps(fix, ensure_ascii=False) + "\n").encode("utf-8"))
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
