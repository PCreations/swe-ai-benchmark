#!/usr/bin/env python3
"""Command-line code searcher for Python/JavaScript/C++/Rust/Java/Go/Haskell codebases (exact, regex, pattern and selector rules, with optional auto-fixes)."""

import argparse
import bisect
import codecs
import json
import os
import re
import sys

import node_select
import structural

LANG_EXTENSIONS = {
    "python": (".py",),
    "javascript": (".js", ".mjs", ".cjs"),
    "cpp": (".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx"),
    "rust": (".rs",),
    "java": (".java",),
    "go": (".go",),
    "haskell": (".hs", ".lhs"),
}
SUPPORTED_LANGUAGES = set(LANG_EXTENSIONS)
REGEX_FLAGS = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


class RuleError(Exception):
    pass


class Rule:
    def __init__(self, rule_id, kind, pattern, languages, regex=None, fix=None):
        self.id = rule_id
        self.fix = fix
        self.kind = kind
        self.pattern = pattern
        self.languages = languages
        self.regex = regex
        self._variants = {}

    def variants(self, lang):
        if lang not in self._variants:
            self._variants[lang] = structural.compile_pattern(self.pattern, lang)
        return self._variants[lang]

    def find(self, text):
        """Yield (start_offset, end_offset) for each match in text."""
        if self.kind == "exact":
            n = len(self.pattern)
            pos = text.find(self.pattern)
            while pos != -1:
                yield pos, pos + n
                pos = text.find(self.pattern, pos + n)
        else:
            for mo in self.regex.finditer(text):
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
        rule_id = raw.get("id")
        if not isinstance(rule_id, str) or not rule_id:
            raise RuleError(f"rule #{idx}: 'id' must be a non-empty string")
        if rule_id in seen:
            raise RuleError(f"duplicate rule id: {rule_id!r}")
        seen.add(rule_id)
        kind = raw.get("kind")
        if kind not in ("exact", "regex", "pattern", "selector"):
            raise RuleError(
                f"rule {rule_id!r}: 'kind' must be 'exact', 'regex', 'pattern' or 'selector'"
            )
        if kind == "selector":
            pattern = raw.get("selector")
            if not isinstance(pattern, str) or pattern not in node_select.NODE_TYPES:
                raise RuleError(f"rule {rule_id!r}: invalid 'selector'")
        else:
            pattern = raw.get("pattern")
            if not isinstance(pattern, str) or not pattern:
                raise RuleError(f"rule {rule_id!r}: 'pattern' must be a non-empty string")
        fix = None
        if "fix" in raw:
            fix = raw["fix"]
            if (
                not isinstance(fix, dict)
                or fix.get("kind") != "replace"
                or not isinstance(fix.get("template"), str)
            ):
                raise RuleError(f"rule {rule_id!r}: invalid 'fix'")
            fix = fix["template"]
        languages = raw.get("languages", list(LANG_EXTENSIONS))
        if (
            not isinstance(languages, list)
            or not all(isinstance(lang, str) for lang in languages)
            or any(lang not in SUPPORTED_LANGUAGES for lang in languages)
        ):
            raise RuleError(f"rule {rule_id!r}: invalid 'languages'")
        regex = None
        if "regex_flags" in raw:
            if kind != "regex":
                raise RuleError(f"rule {rule_id!r}: 'regex_flags' only allowed for regex rules")
            flags_list = raw["regex_flags"]
            if not isinstance(flags_list, list) or not all(
                isinstance(f, str) and f in REGEX_FLAGS for f in flags_list
            ):
                raise RuleError(f"rule {rule_id!r}: invalid 'regex_flags'")
        else:
            flags_list = []
        if kind == "regex":
            flags = 0
            for f in flags_list:
                flags |= REGEX_FLAGS[f]
            try:
                regex = re.compile(pattern, flags)
            except re.error as exc:
                raise RuleError(f"rule {rule_id!r}: invalid regex: {exc}") from exc
        rules.append(Rule(rule_id, kind, pattern, list(languages), regex, fix))
    return rules


def iter_source_files(root):
    """Yield (relative posix path, absolute path, language)."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in filenames:
            for lang, exts in LANG_EXTENSIONS.items():
                if name.endswith(exts):
                    full = os.path.join(dirpath, name)
                    if not os.path.isfile(full):
                        continue
                    rel = os.path.relpath(full, root).replace(os.sep, "/")
                    yield rel, full, lang
                    break


def read_text(path, encoding):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        return data.decode(encoding)
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def line_starts(text):
    starts = [0]
    pos = text.find("\n")
    while pos != -1:
        starts.append(pos + 1)
        pos = text.find("\n", pos + 1)
    return starts


def to_line_col(starts, offset):
    idx = bisect.bisect_right(starts, offset) - 1
    return idx + 1, offset - starts[idx] + 1


def pos_obj(starts, offset):
    line, col = to_line_col(starts, offset)
    return {"line": line, "col": col}


def search(root, rules, encoding):
    results = []
    for rel, full, lang in iter_source_files(root):
        applicable = [r for r in rules if lang in r.languages]
        if not applicable:
            continue
        text = read_text(full, encoding)
        if text is None:
            continue
        starts = None
        toks = None
        nodes = None
        for rule in applicable:
            if rule.kind == "selector":
                if starts is None:
                    starts = line_starts(text)
                if nodes is None:
                    nodes = node_select.select_all(text, lang)
                for s, e in nodes.get(rule.pattern, []):
                    results.append(
                        _Match(rule, rel, full, lang, s, e, {
                            "rule_id": rule.id,
                            "file": rel,
                            "language": lang,
                            "start": pos_obj(starts, s),
                            "end": pos_obj(starts, e),
                            "match": text[s:e],
                        }, {})
                    )
                continue
            if rule.kind == "pattern":
                if toks is None:
                    toks = structural.tokenize(text, lang)
                if starts is None:
                    starts = line_starts(text)
                for s, e, caps in structural.find_matches(rule.variants(lang), toks, lang):
                    results.append(
                        _Match(rule, rel, full, lang, s, e, {
                            "rule_id": rule.id,
                            "file": rel,
                            "language": lang,
                            "start": pos_obj(starts, s),
                            "end": pos_obj(starts, e),
                            "match": text[s:e],
                            "captures": {
                                name: {
                                    "text": text[occ[0][0]:occ[0][1]],
                                    "ranges": [
                                        {"start": pos_obj(starts, a), "end": pos_obj(starts, b)}
                                        for a, b in occ
                                    ],
                                }
                                for name, occ in sorted(caps.items())
                            },
                        }, {name: text[occ[0][0]:occ[0][1]] for name, occ in caps.items()})
                    )
                continue
            for s, e in rule.find(text):
                if starts is None:
                    starts = line_starts(text)
                sl, sc = to_line_col(starts, s)
                el, ec = to_line_col(starts, e)
                results.append(
                    _Match(rule, rel, full, lang, s, e, {
                        "rule_id": rule.id,
                        "file": rel,
                        "language": lang,
                        "start": {"line": sl, "col": sc},
                        "end": {"line": el, "col": ec},
                        "match": text[s:e],
                    }, {})
                )
    results.sort(key=lambda m: m.key)
    return results


class _Match:
    __slots__ = ("rule", "file", "full", "lang", "s", "e", "obj", "caps", "key")

    def __init__(self, rule, rel, full, lang, s, e, obj, caps):
        self.rule = rule
        self.file = rel
        self.full = full
        self.lang = lang
        self.s = s
        self.e = e
        self.obj = obj
        self.caps = caps
        self.key = (
            rel,
            obj["start"]["line"],
            obj["start"]["col"],
            rule.id,
            obj["end"]["line"],
            obj["end"]["col"],
        )


_TEMPLATE_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)")


def expand_template(template, match_text, caps):
    def sub(mo):
        name = mo.group(1)
        if name is None:
            return "$"
        if name == "MATCH":
            return match_text
        key = "$" + name
        if key in caps:
            return caps[key]
        if name in caps:
            return caps[name]
        return mo.group(0)

    return _TEMPLATE_RE.sub(sub, template)


def plan_fixes(matches, apply):
    """Return (lines, edits): output lines in order and per-file edit lists."""
    lines = []
    edits = {}
    last_end = {}
    for m in matches:
        lines.append(m.obj)
        if m.rule.fix is None or apply is None:
            continue
        replacement = expand_template(m.rule.fix, m.obj["match"], m.caps)
        applied = False
        skipped = None
        if apply:
            if m.s < last_end.get(m.full, -1):
                skipped = "overlap"
            else:
                applied = True
                last_end[m.full] = m.e
                edits.setdefault(m.full, []).append((m.s, m.e, replacement))
        lines.append(
            {
                "event": "fix",
                "rule_id": m.rule.id,
                "file": m.file,
                "language": m.lang,
                "start": m.obj["start"],
                "end": m.obj["end"],
                "replacement": replacement,
                "applied": applied,
                "skipped_reason": skipped,
            }
        )
    return lines, edits


def write_edits(edits, encoding):
    for path, items in edits.items():
        with open(path, "rb") as fh:
            text = fh.read().decode(encoding)
        parts = []
        pos = 0
        for s, e, rep in sorted(items):
            parts.append(text[pos:s])
            parts.append(rep)
            pos = e
        parts.append(text[pos:])
        with open(path, "wb") as fh:
            fh.write("".join(parts).encode(encoding))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search source code with exact/regex/pattern rules.")
    parser.add_argument("root_dir")
    parser.add_argument("--rules", required=True)
    parser.add_argument("--encoding", default="utf-8")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply-fixes", action="store_true")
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
        with open(args.rules, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        rules = parse_rules(data)
    except (OSError, ValueError, RuleError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    out = sys.stdout.buffer
    apply = True if args.apply_fixes else (False if args.dry_run else None)
    lines, edits = plan_fixes(search(args.root_dir, rules, args.encoding), apply)
    if apply:
        try:
            write_edits(edits, args.encoding)
        except (OSError, UnicodeError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    for res in lines:
        out.write((json.dumps(res, ensure_ascii=False) + "\n").encode("utf-8"))
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
