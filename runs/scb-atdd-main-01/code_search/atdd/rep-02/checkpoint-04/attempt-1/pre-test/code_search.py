#!/usr/bin/env python3
"""Command-line code searcher for Python/JavaScript/C++ codebases (exact, regex and pattern rules)."""

import argparse
import bisect
import codecs
import json
import os
import re
import sys

import structural

LANG_EXTENSIONS = {
    "python": (".py",),
    "javascript": (".js", ".mjs", ".cjs"),
    "cpp": (".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx"),
}
SUPPORTED_LANGUAGES = set(LANG_EXTENSIONS)
REGEX_FLAGS = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


class RuleError(Exception):
    pass


class Rule:
    def __init__(self, rule_id, kind, pattern, languages, regex=None):
        self.id = rule_id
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
        if kind not in ("exact", "regex", "pattern"):
            raise RuleError(f"rule {rule_id!r}: 'kind' must be 'exact', 'regex' or 'pattern'")
        pattern = raw.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise RuleError(f"rule {rule_id!r}: 'pattern' must be a non-empty string")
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
        rules.append(Rule(rule_id, kind, pattern, list(languages), regex))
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
        for rule in applicable:
            if rule.kind == "pattern":
                if toks is None:
                    toks = structural.tokenize(text, lang)
                if starts is None:
                    starts = line_starts(text)
                for s, e, caps in structural.find_matches(rule.variants(lang), toks, lang):
                    results.append(
                        {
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
                        }
                    )
                continue
            for s, e in rule.find(text):
                if starts is None:
                    starts = line_starts(text)
                sl, sc = to_line_col(starts, s)
                el, ec = to_line_col(starts, e)
                results.append(
                    {
                        "rule_id": rule.id,
                        "file": rel,
                        "language": lang,
                        "start": {"line": sl, "col": sc},
                        "end": {"line": el, "col": ec},
                        "match": text[s:e],
                    }
                )
    results.sort(
        key=lambda r: (
            r["file"],
            r["start"]["line"],
            r["start"]["col"],
            r["end"]["line"],
            r["end"]["col"],
            r["rule_id"],
        )
    )
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search source code with exact/regex/pattern rules.")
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
        with open(args.rules, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        rules = parse_rules(data)
    except (OSError, ValueError, RuleError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    out = sys.stdout.buffer
    for res in search(args.root_dir, rules, args.encoding):
        out.write((json.dumps(res, ensure_ascii=False) + "\n").encode("utf-8"))
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
