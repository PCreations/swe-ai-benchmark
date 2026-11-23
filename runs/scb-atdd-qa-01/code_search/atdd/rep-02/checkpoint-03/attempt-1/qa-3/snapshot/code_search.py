#!/usr/bin/env python3
"""Command-line code searcher for Python, JavaScript and C++ codebases (exact and regex rules)."""
import argparse
import bisect
import codecs
import json
import os
import re
import sys

from pattern_match import CompiledPattern, PatternError

LANGUAGE_EXTENSIONS = {
    "python": (".py",),
    "javascript": (".js", ".mjs", ".cjs"),
    "cpp": (".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx"),
}
SUPPORTED_LANGUAGES = set(LANGUAGE_EXTENSIONS)
REGEX_FLAGS = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


class RuleError(Exception):
    pass


class Rule:
    def __init__(self, rule_id, kind, pattern, languages, regex, compiled=None):
        self.compiled = compiled
        self.id = rule_id
        self.kind = kind
        self.pattern = pattern
        self.languages = languages
        self.regex = regex

    def finditer(self, text):
        if self.kind == "exact":
            start = 0
            plen = len(self.pattern)
            while True:
                idx = text.find(self.pattern, start)
                if idx < 0:
                    return
                yield idx, idx + plen
                start = idx + plen
        else:
            for m in self.regex.finditer(text):
                yield m.start(), m.end()


def load_rules(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuleError(f"cannot read rules file: {exc}")
    if not isinstance(data, list):
        raise RuleError("rules file must contain a JSON array")

    rules = []
    seen = set()
    for i, raw in enumerate(data):
        if not isinstance(raw, dict):
            raise RuleError(f"rule #{i} must be an object")
        rule_id = raw.get("id")
        if not isinstance(rule_id, str) or not rule_id:
            raise RuleError(f"rule #{i}: 'id' must be a non-empty string")
        if rule_id in seen:
            raise RuleError(f"duplicate rule id: {rule_id}")
        seen.add(rule_id)

        kind = raw.get("kind")
        if kind not in ("exact", "regex", "pattern"):
            raise RuleError(f"rule {rule_id}: 'kind' must be 'exact', 'regex' or 'pattern'")

        pattern = raw.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise RuleError(f"rule {rule_id}: 'pattern' must be a non-empty string")

        languages = raw.get("languages", sorted(SUPPORTED_LANGUAGES))
        if (
            not isinstance(languages, list)
            or not all(isinstance(l, str) for l in languages)
            or any(l not in SUPPORTED_LANGUAGES for l in languages)
        ):
            raise RuleError(f"rule {rule_id}: invalid 'languages'")

        regex = None
        if "regex_flags" in raw and kind != "regex":
            raise RuleError(f"rule {rule_id}: 'regex_flags' only allowed for regex rules")
        if kind == "regex":
            flags_list = raw.get("regex_flags", [])
            if not isinstance(flags_list, list) or any(
                f not in REGEX_FLAGS for f in flags_list
            ):
                raise RuleError(f"rule {rule_id}: invalid 'regex_flags'")
            flags = 0
            for f in flags_list:
                flags |= REGEX_FLAGS[f]
            try:
                regex = re.compile(pattern, flags)
            except re.error as exc:
                raise RuleError(f"rule {rule_id}: invalid regex: {exc}")

        compiled = None
        if kind == "pattern":
            try:
                compiled = CompiledPattern(pattern, set(languages))
            except PatternError as exc:
                raise RuleError(f"rule {rule_id}: invalid pattern: {exc}")

        rules.append(Rule(rule_id, kind, pattern, set(languages), regex, compiled))
    return rules


def language_for(filename):
    for lang, exts in LANGUAGE_EXTENSIONS.items():
        if filename.endswith(exts):
            return lang
    return None


def iter_files(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in filenames:
            lang = language_for(name)
            if lang is None:
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            yield full, rel, lang


class Positioner:
    def __init__(self, text):
        self.line_starts = [0]
        idx = text.find("\n")
        while idx >= 0:
            self.line_starts.append(idx + 1)
            idx = text.find("\n", idx + 1)
        self.byte_offsets = None
        if not text.isascii():
            offsets = []
            total = 0
            for ch in text:
                offsets.append(total)
                total += len(ch.encode("utf-8", "surrogatepass"))
            offsets.append(total)
            self.byte_offsets = offsets

    def pos_bytes(self, byte_offset):
        return self.pos(self.char_offset(byte_offset))

    def char_offset(self, byte_offset):
        if self.byte_offsets is None:
            return byte_offset
        return bisect.bisect_left(self.byte_offsets, byte_offset)

    def pos(self, offset):
        line = bisect.bisect_right(self.line_starts, offset) - 1
        return {"line": line + 1, "col": offset - self.line_starts[line] + 1}


def pattern_results(rule, rel, lang, text, positioner):
    out = []
    for start_b, end_b, binds in rule.compiled.find(lang, text):
        start = positioner.char_offset(start_b)
        end = positioner.char_offset(end_b)
        captures = {}
        for name in sorted("$" + n for n in binds):
            cap_bytes, ranges = binds[name[1:]]
            captures[name] = {
                "text": cap_bytes.decode("utf-8", "surrogatepass"),
                "ranges": [
                    {"start": positioner.pos_bytes(a), "end": positioner.pos_bytes(b)}
                    for a, b in sorted(ranges)
                ],
            }
        out.append(
            {
                "rule_id": rule.id,
                "file": rel,
                "language": lang,
                "start": positioner.pos(start),
                "end": positioner.pos(end),
                "match": text[start:end],
                "captures": captures,
            }
        )
    return out


def search(root, rules, encoding):
    results = []
    for full, rel, lang in iter_files(root):
        applicable = [r for r in rules if lang in r.languages]
        if not applicable:
            continue
        try:
            with open(full, "rb") as fh:
                text = fh.read().decode(encoding)
        except (OSError, UnicodeDecodeError, LookupError):
            continue
        positioner = Positioner(text)
        for rule in applicable:
            if rule.kind == "pattern":
                results.extend(pattern_results(rule, rel, lang, text, positioner))
                continue
            for start, end in rule.finditer(text):
                results.append(
                    {
                        "rule_id": rule.id,
                        "file": rel,
                        "language": lang,
                        "start": positioner.pos(start),
                        "end": positioner.pos(end),
                        "match": text[start:end],
                    }
                )
    results.sort(
        key=lambda o: (
            o["file"],
            o["start"]["line"],
            o["start"]["col"],
            o["end"]["line"],
            o["end"]["col"],
            o["rule_id"],
        )
    )
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search Python, JavaScript and C++ code with rules.")
    parser.add_argument("root_dir")
    parser.add_argument("--rules", required=True)
    parser.add_argument("--encoding", default="utf-8")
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
        rules = load_rules(args.rules)
    except RuleError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    out = sys.stdout
    for obj in search(args.root_dir, rules, args.encoding):
        out.write(json.dumps(obj) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
