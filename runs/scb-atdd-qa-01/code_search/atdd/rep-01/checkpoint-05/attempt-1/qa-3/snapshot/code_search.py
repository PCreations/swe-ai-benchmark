#!/usr/bin/env python3
"""Command-line code searcher for Python, JavaScript, C++, Rust, Java, Go and Haskell.

Usage:
    python code_search.py <root_dir> --rules <rules_file> [--encoding <name>]
                          [--dry-run | --apply-fixes]

Prints one JSON object per match (JSON Lines) to STDOUT, plus one fix event per
match whose rule carries a `fix` when --dry-run or --apply-fixes is given.
"""

import argparse
import bisect
import json
import os
import re
import sys

from pattern_match import PatternError, SourceIndex, compile_pattern, find_matches
from selectors_ast import SELECTOR_TYPES, find_nodes

LANGUAGE_EXTENSIONS = {
    "python": (".py",),
    "javascript": (".js", ".mjs", ".cjs"),
    "cpp": (".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx"),
    "rust": (".rs",),
    "java": (".java",),
    "go": (".go",),
    "haskell": (".hs", ".lhs"),
}
SUPPORTED_LANGUAGES = set(LANGUAGE_EXTENSIONS)
REGEX_FLAG_MAP = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}
RULE_KINDS = ("exact", "regex", "pattern", "selector")
PLACEHOLDER_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)")


class RuleError(Exception):
    pass


class Rule:
    def __init__(self, rule_id, kind, pattern, languages, compiled, fix=None):
        self.id = rule_id
        self.kind = kind
        self.pattern = pattern
        self.languages = languages
        self.compiled = compiled
        self.fix = fix  # template string or None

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
    fix = parse_fix(raw, rule_id)
    if kind == "selector":
        pattern = raw.get("selector")
        if not isinstance(pattern, str) or pattern not in SELECTOR_TYPES:
            raise RuleError(f"rule {rule_id!r}: 'selector' must be one of the supported node types")
    else:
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
    if kind == "selector":
        if flags_raw:
            raise RuleError(f"rule {rule_id!r}: 'regex_flags' only allowed for regex rules")
        compiled = None
    elif kind == "pattern":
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

    return Rule(rule_id, kind, pattern, list(languages), compiled, fix)


def parse_fix(raw, rule_id):
    if "fix" not in raw or raw["fix"] is None:
        return None
    fix = raw["fix"]
    if not isinstance(fix, dict):
        raise RuleError(f"rule {rule_id!r}: 'fix' must be an object")
    if fix.get("kind") != "replace":
        raise RuleError(f"rule {rule_id!r}: 'fix.kind' must be \"replace\"")
    template = fix.get("template")
    if not isinstance(template, str):
        raise RuleError(f"rule {rule_id!r}: 'fix.template' must be a string")
    return template


def expand_template(template, matched, captures):
    """Expand `$NAME`, `$MATCH` and `$$` in a fix template."""
    values = dict(captures)
    values["$MATCH"] = matched

    def repl(m):
        if m.group(0) == "$$":
            return "$"
        name = m.group(0)
        if name in values:
            return values[name]
        # Longest known placeholder that prefixes the identifier.
        for cut in range(len(name) - 1, 1, -1):
            if name[:cut] in values:
                return values[name[:cut]] + name[cut:]
        return name

    return PLACEHOLDER_RE.sub(repl, template)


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


def unliterate(text):
    """Blank out the prose of a literate Haskell file, keeping offsets intact.

    Supports both bird-track (``> code``) and ``\\begin{code}``/``\\end{code}`` styles.
    """
    lines = text.split("\n")
    latex = any(line.strip().startswith("\\begin{code}") for line in lines)
    out = []
    in_code = False
    for line in lines:
        stripped = line.strip()
        if latex:
            if stripped.startswith("\\begin{code}"):
                in_code = True
                out.append(" " * len(line))
                continue
            if stripped.startswith("\\end{code}"):
                in_code = False
                out.append(" " * len(line))
                continue
            out.append(line if in_code else " " * len(line))
        elif line.startswith(">"):
            out.append(" " + line[1:])
        else:
            out.append(" " * len(line))
    return "\n".join(out)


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
        # Structural analysis (patterns/selectors) sees only the code part of
        # literate Haskell files; offsets are preserved by the masking.
        code_text = unliterate(text) if rel.endswith(".lhs") else text
        for rule in applicable:
            if rule.kind == "selector":
                for start, end in find_nodes(code_text, lang, rule.pattern):
                    results.append(
                        {
                            "rule_id": rule.id,
                            "file": rel,
                            "language": lang,
                            "start": index.position(start),
                            "end": index.position(end),
                            "match": text[start:end],
                            "_span": (start, end),
                            "_fix": rule.fix,
                            "_caps": {},
                        }
                    )
                continue
            if rule.kind == "pattern":
                if source_index is None:
                    source_index = SourceIndex(code_text, lang)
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
                            "_span": (start, end),
                            "_fix": rule.fix,
                            # Absent optional metavariables expand to "".
                            "_caps": dict(
                                {n: "" for n in optional_metavars(rule.pattern)},
                                **{k: v["text"] for k, v in captures.items()},
                            ),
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
                        "_span": (start, end),
                        "_fix": rule.fix,
                        "_caps": {},
                    }
                )
    results.sort(key=legacy_sort_key)
    return results


OPTIONAL_META_RE = re.compile(r"\$\$|\$([A-Z_][A-Z0-9_]*)\?")


def optional_metavars(pattern):
    """Names (with `$`) of the optional metavariables `$NAME?` of a pattern."""
    return {"$" + m.group(1) for m in OPTIONAL_META_RE.finditer(pattern) if m.group(1)}


def legacy_sort_key(r):
    """Ordering used without fix flags (earlier checkpoints): end before rule id."""
    return (
        r["file"],
        r["start"]["line"],
        r["start"]["col"],
        r["end"]["line"],
        r["end"]["col"],
        r["rule_id"],
    )


def sort_key(r):
    """Fix-mode ordering: file, start line, start col, rule id (then outer before inner)."""
    return (
        r["file"],
        r["start"]["line"],
        r["start"]["col"],
        r["rule_id"],
        # Same rule, same start: keep the plain-search order (end ascending,
        # i.e. the inner, shorter match first).
        r["end"]["line"],
        r["end"]["col"],
    )


def build_fixes(results, mode, root, encoding):
    """Return {id(match): fix_event} for matches with fixes; writes files in apply mode."""
    events = {}
    per_file = {}
    for r in results:  # already in processing order
        if r["_fix"] is None:
            continue
        start, end = r["_span"]
        event = {
            "event": "fix",
            "rule_id": r["rule_id"],
            "file": r["file"],
            "language": r["language"],
            "start": r["start"],
            "end": r["end"],
            "replacement": expand_template(r["_fix"], r["match"], r["_caps"]),
            "applied": False,
            "skipped_reason": None,
        }
        events[id(r)] = event
        if mode != "apply":
            continue
        applied = per_file.setdefault(r["file"], [])
        if any(start < b and a < end or (start == end and a < start < b)
               or (a == b and start < a < end) for a, b, _ in applied):
            event["skipped_reason"] = "overlap"
            continue
        event["applied"] = True
        applied.append((start, end, event["replacement"]))
    if mode == "apply":
        for rel, edits in per_file.items():
            if not edits:
                continue
            path = os.path.join(root, *rel.split("/"))
            text = read_text(path, encoding)
            if text is None:
                continue
            for a, b, repl in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
                text = text[:a] + repl + text[b:]
            with open(path, "wb") as fh:
                fh.write(text.encode(encoding))
    return events


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search Python, JavaScript and C++ code with rules.")
    parser.add_argument("root_dir")
    parser.add_argument("--rules", required=True)
    parser.add_argument("--encoding", default="utf-8")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply-fixes", action="store_true")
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

    mode = "apply" if args.apply_fixes else ("dry" if args.dry_run else None)
    results = search(args.root_dir, rules, args.encoding)
    events = {}
    if mode:
        # Fixes are processed in (file, start, rule_id) order; output lines
        # keep the plain-search order of match lines.
        events = build_fixes(sorted(results, key=sort_key), mode, args.root_dir, args.encoding)
    out = sys.stdout
    lines = []
    for i, result in enumerate(results):
        key = (result["file"], result["start"]["line"], result["start"]["col"], result["rule_id"])
        public = {k: v for k, v in result.items() if not k.startswith("_")}
        lines.append((key, 0, i, public))
        event = events.get(id(result))
        if event is not None:
            lines.append((key, 1, i, event))
    # Results are already in global order; each fix line directly follows
    # the match line it belongs to.
    for _key, _kind, _i, obj in lines:
        out.write(json.dumps(obj) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
