#!/usr/bin/env python3
"""Command-line code searcher for Python, JavaScript, C++, Rust, Java, Go and Haskell
codebases.

Usage:
    python code_search.py <root_dir> --rules <rules_file> [--encoding <name>]
                          [--dry-run | --apply-fixes]

Prints one JSON object per match (JSON Lines) to STDOUT; with --dry-run or
--apply-fixes, a fix line follows each match whose rule has a fix.
"""
import argparse
import bisect
import codecs
import json
import os
import re
import sys

import selectors_ast
from pattern_rules import ByteToChar, PatternMatcher, ts_parse

LANGUAGE_EXTENSIONS = {
    "python": (".py",),
    "javascript": (".js", ".mjs", ".cjs"),
    "cpp": (".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx"),
    "rust": (".rs",),
    "java": (".java",),
    "go": (".go",),
    "haskell": (".hs", ".lhs"),
}
ALL_LANGUAGES = ["python", "javascript", "cpp", "rust", "java", "go", "haskell"]
SUPPORTED_LANGUAGES = set(LANGUAGE_EXTENSIONS)
REGEX_FLAG_MAP = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}
TEMPLATE_RE = re.compile(r"\$\$|\$([A-Z_][A-Z0-9_]*)")


class RuleError(Exception):
    pass


class Rule:
    def __init__(self, rule_id, kind, pattern, languages, compiled=None, fix=None):
        self.id = rule_id
        self.kind = kind
        self.pattern = pattern
        self.languages = languages
        self.compiled = compiled
        self.fix = fix  # template string, or None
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
        if kind not in ("exact", "regex", "pattern", "selector"):
            raise RuleError(
                f"rule {rid!r}: 'kind' must be 'exact', 'regex', 'pattern' or 'selector'"
            )
        if kind == "selector":
            pattern = raw.get("selector")
            if not isinstance(pattern, str) or pattern not in selectors_ast.SELECTORS:
                raise RuleError(f"rule {rid!r}: 'selector' must be a known node type")
        else:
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
                + ", ".join(repr(l) for l in ALL_LANGUAGES)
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
        fix = None
        if "fix" in raw:
            fix_obj = raw["fix"]
            if (
                not isinstance(fix_obj, dict)
                or fix_obj.get("kind") != "replace"
                or not isinstance(fix_obj.get("template"), str)
            ):
                raise RuleError(
                    f"rule {rid!r}: 'fix' must be an object with kind 'replace' "
                    "and a string 'template'"
                )
            fix = fix_obj["template"]
        rules.append(Rule(rid, kind, pattern, list(languages), compiled, fix))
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


def make_match(rule, rel, lang, text, index, start, end):
    """Build a match record; private keys (prefixed '_') are stripped on output."""
    return {
        "rule_id": rule.id,
        "file": rel,
        "language": lang,
        "start": index.position(start),
        "end": index.position(end),
        "match": text[start:end],
        "_span": (start, end),
        "_rule": rule,
    }


def search_tree(rel, text, lang, rules, index):
    """Run pattern and selector rules against the file's syntax tree."""
    data = text.encode("utf-8", "surrogatepass")
    tree = ts_parse(lang, data)
    to_char = ByteToChar(text, data)
    results = []
    for rule in rules:
        if rule.kind == "selector":
            for node in selectors_ast.find(lang, rule.pattern, tree.root_node):
                start, end = to_char(node.start_byte), to_char(node.end_byte)
                results.append(make_match(rule, rel, lang, text, index, start, end))
            continue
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
            match = make_match(rule, rel, lang, text, index, start, end)
            match["captures"] = captures
            results.append(match)
    return results


def search_file(rel, text, lang, rules):
    index = None
    results = []
    tree_rules = []
    for rule in rules:
        if lang not in rule.languages:
            continue
        if rule.kind in ("pattern", "selector"):
            tree_rules.append(rule)
            continue
        for start, end in rule.find(text):
            if index is None:
                index = PositionIndex(text)
            results.append(make_match(rule, rel, lang, text, index, start, end))
    if tree_rules:
        if index is None:
            index = PositionIndex(text)
        results.extend(search_tree(rel, text, lang, tree_rules, index))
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


def expand_template(template, match):
    """Expand $$, $MATCH and $NAME (capture) placeholders in a fix template."""
    captures = match.get("captures", {})

    def repl(mo):
        if mo.group(0) == "$$":
            return "$"
        name = mo.group(1)
        key = "$" + name
        if key in captures:
            return captures[key]["text"]
        if name == "MATCH":
            return match["match"]
        return mo.group(0)

    return TEMPLATE_RE.sub(repl, template)


def plan_fixes(matches, apply):
    """Return [(match, fix_line)] for fixable matches, resolving overlaps.

    Matches must already be in output order. A fix overlapping an earlier
    applied fix in the same file is skipped (only in apply mode).
    """
    planned = []
    taken = {}  # file -> list of applied (start, end) spans
    for match in matches:
        rule = match["_rule"]
        if rule.fix is None:
            continue
        start, end = match["_span"]
        applied, reason = False, None
        if apply:
            spans = taken.setdefault(match["file"], [])
            overlap = any(
                (start < e and s < end) or (start == s and end == e)
                or (start == end and s < start < e) or (s == e and start < s < end)
                for s, e in spans
            )
            if overlap:
                reason = "overlap"
            else:
                applied = True
                spans.append((start, end))
        line = {
            "event": "fix",
            "rule_id": match["rule_id"],
            "file": match["file"],
            "language": match["language"],
            "start": match["start"],
            "end": match["end"],
            "replacement": expand_template(rule.fix, match),
            "applied": applied,
            "skipped_reason": reason,
        }
        planned.append((match, line))
    return planned


def rewrite_files(planned, texts, root, encoding):
    """Apply all applied fixes to the files on disk."""
    edits = {}
    for match, line in planned:
        if line["applied"]:
            edits.setdefault(match["file"], []).append((match["_span"], line["replacement"]))
    for rel, file_edits in edits.items():
        text = texts[rel]
        file_edits.sort(key=lambda e: e[0], reverse=True)
        for (start, end), replacement in file_edits:
            text = text[:start] + replacement + text[end:]
        with open(os.path.join(root, *rel.split("/")), "wb") as fh:
            fh.write(text.encode(encoding))


def public(record):
    return {k: v for k, v in record.items() if not k.startswith("_")}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search Python, JavaScript and C++ code with rules.")
    parser.add_argument("root_dir")
    parser.add_argument("--rules", required=True)
    parser.add_argument("--encoding", default="utf-8")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="preview fixes without writing")
    mode.add_argument("--apply-fixes", action="store_true", help="write fixes to disk")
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
    texts = {}
    for rel, abspath, lang in iter_source_files(args.root_dir):
        text = read_text(abspath, args.encoding)
        if text is None:
            continue
        found = search_file(rel, text, lang, rules)
        if found:
            texts[rel] = text
        matches.extend(found)

    matches = sort_matches(matches)
    fix_mode = args.dry_run or args.apply_fixes
    planned = plan_fixes(matches, args.apply_fixes) if fix_mode else []
    fix_for = {id(m): line for m, line in planned}

    if args.apply_fixes:
        try:
            rewrite_files(planned, texts, args.root_dir, args.encoding)
        except (OSError, UnicodeEncodeError) as exc:
            print(f"error: cannot write fixes: {exc}", file=sys.stderr)
            return 1

    out = sys.stdout.buffer
    for match in matches:
        records = [public(match)]
        if id(match) in fix_for:
            records.append(fix_for[id(match)])
        for rec in records:
            out.write(json.dumps(rec, ensure_ascii=False).encode("utf-8") + b"\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
