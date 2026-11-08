#!/usr/bin/env python3
"""Command-line code searcher for Python, JavaScript, C++, Rust, Java, Go and
Haskell codebases
(exact, regex, structure-aware pattern and AST selector rules), with
optional auto-fixes."""

import argparse
import bisect
import codecs
import json
import os
import re
import sys

import pattern_match
import selectors_ast

SUPPORTED_LANGUAGES = ("python", "javascript", "cpp", "rust", "java", "go",
                       "haskell")
EXTENSIONS = {
    ".py": "python",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp",
    ".hh": "cpp", ".hpp": "cpp", ".hxx": "cpp",
    ".rs": "rust",
    ".java": "java",
    ".go": "go",
    ".hs": "haskell", ".lhs": "haskell",
}
REGEX_FLAGS = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


class RuleError(Exception):
    pass


class Rule:
    def __init__(self, rule_id, kind, pattern, languages, regex=None,
                 variants=None, selector=None, fix_template=None):
        self.id = rule_id
        self.selector = selector
        self.fix_template = fix_template  # None when the rule has no fix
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
        if kind not in ("exact", "regex", "pattern", "selector"):
            raise RuleError(f"rule {rule_id!r}: 'kind' must be 'exact', 'regex', "
                            "'pattern' or 'selector'")

        pattern = selector = None
        if kind == "selector":
            selector = raw.get("selector")
            if not isinstance(selector, str) or selector not in selectors_ast.SELECTORS:
                raise RuleError(f"rule {rule_id!r}: 'selector' must be one of the "
                                "supported node types")
        else:
            pattern = raw.get("pattern")
            if not isinstance(pattern, str) or not pattern:
                raise RuleError(f"rule {rule_id!r}: 'pattern' must be a non-empty string")

        fix_template = None
        if "fix" in raw:
            fix = raw["fix"]
            if not isinstance(fix, dict):
                raise RuleError(f"rule {rule_id!r}: 'fix' must be an object")
            if fix.get("kind") != "replace":
                raise RuleError(f"rule {rule_id!r}: 'fix.kind' must be 'replace'")
            fix_template = fix.get("template")
            if not isinstance(fix_template, str):
                raise RuleError(f"rule {rule_id!r}: 'fix.template' must be a string")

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

        rules.append(Rule(rule_id, kind, pattern, set(languages), regex, variants,
                          selector, fix_template))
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


_PLACEHOLDER_RE = re.compile(r"\$(?:\$|([A-Za-z_][A-Za-z0-9_]*))")


def expand_template(template, matched, captures, kind):
    """Expand `$NAME`, `$MATCH` and `$$` in a fix template."""
    def sub(mo):
        name = mo.group(1)
        if name is None:
            return "$"
        if name == "MATCH":
            return matched
        key = "$" + name
        if key in captures:
            return captures[key]
        # Unbound metavariable of a pattern (e.g. an absent optional one)
        # expands to nothing; other unknown placeholders are kept verbatim.
        return "" if kind == "pattern" else mo.group(0)
    return _PLACEHOLDER_RE.sub(sub, template)


class FileResult:
    """Matches (and fix candidates) for a single file."""

    def __init__(self, rel, full, lang, text):
        self.rel = rel
        self.full = full
        self.lang = lang
        self.text = text
        self.entries = []  # (sort_key, record, fix or None)


def scan_file(rel, full, lang, text, rules):
    fr = FileResult(rel, full, lang, text)
    position = make_position_fn(text)
    source_index = None
    source_tree = None
    for rule in rules:
        if rule.kind == "pattern":
            if source_index is None:
                source_index = pattern_match.SourceIndex(text, lang)
            found = (
                (start, end, caps) for start, end, caps in pattern_match.find_pattern(
                    source_index, rule.variants[lang],
                    nested=rule.fix_template is not None))
        elif rule.kind == "selector":
            if source_tree is None:
                source_tree = selectors_ast.SourceTree(text, lang)
            found = ((a, b, None) for a, b in
                     selectors_ast.find_selector(source_tree, rule.selector))
        else:
            found = ((a, b, None) for a, b in rule.find(text))
        for start, end, caps in found:
            record = {
                "rule_id": rule.id,
                "file": rel,
                "language": lang,
                "start": position(start),
                "end": position(end),
                "match": text[start:end],
            }
            cap_texts = {}
            if caps is not None:
                captures = {}
                for name in sorted(caps):
                    spans = caps[name]
                    cap_texts[name] = text[spans[0][0]:spans[0][1]]
                    captures[name] = {
                        "text": cap_texts[name],
                        "ranges": [{"start": position(a), "end": position(b)}
                                   for a, b in spans],
                    }
                record["captures"] = captures
            fix = None
            if rule.fix_template is not None:
                fix = (start, end, expand_template(
                    rule.fix_template, text[start:end], cap_texts, rule.kind))
            key = (record["start"]["line"], record["start"]["col"], rule.id,
                   record["end"]["line"], record["end"]["col"])
            fr.entries.append((key, record, fix))
    fr.entries.sort(key=lambda e: e[0])
    return fr


def fix_record(record, replacement, applied, skipped_reason):
    return {
        "event": "fix",
        "rule_id": record["rule_id"],
        "file": record["file"],
        "language": record["language"],
        "start": record["start"],
        "end": record["end"],
        "replacement": replacement,
        "applied": applied,
        "skipped_reason": skipped_reason,
    }


def process_file(fr, mode, encoding):
    """Return output lines for a file; apply fixes to disk if requested."""
    out = []
    accepted = []  # (start, end, replacement) of fixes applied in this file
    for _, record, fix in fr.entries:
        out.append(record)
        if fix is None or mode is None:
            continue
        start, end, replacement = fix
        if mode == "dry-run":
            out.append(fix_record(record, replacement, False, None))
            continue
        overlaps = any(start < b and a < end or
                       (start == end and a < start < b) or
                       (a == b and start < a < end)
                       for a, b, _ in accepted)
        if overlaps:
            out.append(fix_record(record, replacement, False, "overlap"))
        else:
            accepted.append((start, end, replacement))
            out.append(fix_record(record, replacement, True, None))
    if mode == "apply" and accepted:
        text = fr.text
        for start, end, replacement in sorted(accepted, key=lambda f: (f[0], f[1]),
                                              reverse=True):
            text = text[:start] + replacement + text[end:]
        try:
            data = text.encode(encoding)
            with open(fr.full, "wb") as fh:
                fh.write(data)
        except (OSError, UnicodeEncodeError) as exc:
            print(f"warning: cannot write {fr.rel}: {exc}", file=sys.stderr)
    return out


def search(root, rules, encoding, mode=None):
    """Return all output lines (matches, and fix lines when mode is set).

    mode: None (matches only), "dry-run" or "apply"."""
    files = []
    for rel, full, lang in iter_source_files(root):
        applicable = [r for r in rules if lang in r.languages]
        if not applicable:
            continue
        text = read_text(full, encoding)
        if text is None:
            continue
        files.append(scan_file(rel, full, lang, text, applicable))
    files.sort(key=lambda fr: fr.rel)
    results = []
    for fr in files:
        results.extend(process_file(fr, mode, encoding))
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search source code with rules.")
    parser.add_argument("root_dir")
    parser.add_argument("--rules", required=True)
    parser.add_argument("--encoding", default="utf-8")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true",
                       help="preview fixes without writing files")
    group.add_argument("--apply-fixes", action="store_true",
                       help="apply fixes and write files")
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

    mode = "apply" if args.apply_fixes else ("dry-run" if args.dry_run else None)
    out = sys.stdout
    for res in search(args.root_dir, rules, args.encoding, mode):
        out.write(json.dumps(res, ensure_ascii=False) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
