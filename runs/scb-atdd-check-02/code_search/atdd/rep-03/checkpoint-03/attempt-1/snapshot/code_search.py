#!/usr/bin/env python3
"""Command-line code searcher for Python, JavaScript and C++ codebases (exact and regex rules)."""

import argparse
import bisect
import json
import os
import re
import sys

import pattern_matcher

LANGUAGE_EXTENSIONS = {
    "python": (".py",),
    "javascript": (".js", ".mjs", ".cjs"),
    "cpp": (".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx"),
}
SUPPORTED_LANGUAGES = set(LANGUAGE_EXTENSIONS)
REGEX_FLAG_MAP = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


class RuleError(Exception):
    pass


class Rule:
    def __init__(self, rule_id, kind, pattern, languages, compiled=None):
        self.id = rule_id
        self.kind = kind
        self.pattern = pattern
        self.languages = languages
        self.compiled = compiled
        self._pattern_cache = {}

    def compiled_pattern(self, lang):
        cp = self._pattern_cache.get(lang)
        if cp is None:
            cp = pattern_matcher.compile_pattern(self.pattern, lang)
            self._pattern_cache[lang] = cp
        return cp

    def find(self, text):
        """Yield (start_offset, end_offset) for each non-empty match."""
        if self.kind == "exact":
            pat = self.pattern
            n = len(pat)
            i = text.find(pat)
            while i != -1:
                yield i, i + n
                i = text.find(pat, i + n)
        else:
            for mo in self.compiled.finditer(text):
                if mo.end() > mo.start():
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
        if kind not in ("exact", "regex", "pattern"):
            raise RuleError(
                f"rule {rule_id!r}: 'kind' must be 'exact', 'regex' or 'pattern'"
            )

        pattern = raw.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise RuleError(f"rule {rule_id!r}: 'pattern' must be a non-empty string")

        languages = raw.get("languages", sorted(SUPPORTED_LANGUAGES))
        if (
            not isinstance(languages, list)
            or not all(isinstance(lang, str) for lang in languages)
            or any(lang not in SUPPORTED_LANGUAGES for lang in languages)
        ):
            raise RuleError(
                f"rule {rule_id!r}: 'languages' must be an array containing only "
                "'python', 'javascript' or 'cpp'"
            )

        compiled = None
        if "regex_flags" in raw:
            if kind != "regex":
                raise RuleError(
                    f"rule {rule_id!r}: 'regex_flags' only allowed for kind 'regex'"
                )
            flags_list = raw["regex_flags"]
            if not isinstance(flags_list, list) or not all(
                isinstance(f, str) and f in REGEX_FLAG_MAP for f in flags_list
            ):
                raise RuleError(
                    f"rule {rule_id!r}: 'regex_flags' must be a subset of ['i','m','s']"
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
                raise RuleError(f"rule {rule_id!r}: invalid regex: {exc}")

        rules.append(Rule(rule_id, kind, pattern, set(languages), compiled))
    return rules


def iter_source_files(root):
    """Yield (relative posix path, absolute path, language)."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in filenames:
            for lang, exts in LANGUAGE_EXTENSIONS.items():
                if name.endswith(exts):
                    full = os.path.join(dirpath, name)
                    rel = os.path.relpath(full, root).replace(os.sep, "/")
                    yield rel, full, lang
                    break


class LineIndex:
    def __init__(self, text):
        self.starts = [0]
        i = text.find("\n")
        while i != -1:
            self.starts.append(i + 1)
            i = text.find("\n", i + 1)

    def position(self, offset):
        line_idx = bisect.bisect_right(self.starts, offset) - 1
        return {"line": line_idx + 1, "col": offset - self.starts[line_idx] + 1}


class ByteToChar:
    """Maps UTF-8 byte offsets (tree-sitter) to str offsets."""

    def __init__(self, text, encoded):
        self.identity = len(text) == len(encoded)
        if not self.identity:
            table = []
            for i, ch in enumerate(text):
                table.extend([i] * len(ch.encode("utf-8", "surrogatepass")))
            table.append(len(text))
            self.table = table

    def __call__(self, byte_offset):
        return byte_offset if self.identity else self.table[byte_offset]


def search(root, rules, encoding):
    results = []
    for rel, full, lang in iter_source_files(root):
        applicable = [r for r in rules if lang in r.languages]
        if not applicable:
            continue
        try:
            with open(full, "rb") as fh:
                data = fh.read()
            text = data.decode(encoding)
        except (OSError, UnicodeDecodeError, LookupError):
            continue
        index = None
        tree = None
        offsets = None
        for rule in applicable:
            if rule.kind == "pattern":
                if tree is None:
                    encoded = text.encode("utf-8", "surrogatepass")
                    tree = pattern_matcher.get_parser(lang).parse(encoded)
                    offsets = ByteToChar(text, encoded)
                    if index is None:
                        index = LineIndex(text)
                compiled = rule.compiled_pattern(lang)
                for sb, eb, caps in pattern_matcher.find_matches(compiled, tree):
                    start, end = offsets(sb), offsets(eb)
                    captures = {}
                    for name in sorted(caps):
                        ranges = caps[name]
                        cs, ce = offsets(ranges[0][0]), offsets(ranges[0][1])
                        captures[name] = {
                            "text": text[cs:ce],
                            "ranges": [
                                {
                                    "start": index.position(offsets(a)),
                                    "end": index.position(offsets(b)),
                                }
                                for a, b in ranges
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
                        }
                    )
                continue
            for start, end in rule.find(text):
                if index is None:
                    index = LineIndex(text)
                s = index.position(start)
                e = index.position(end)
                results.append(
                    {
                        "rule_id": rule.id,
                        "file": rel,
                        "language": lang,
                        "start": s,
                        "end": e,
                        "match": text[start:end],
                    }
                )
    def sort_key(r):
        # Pattern matches sharing a start are ordered by end, then rule id;
        # exact/regex matches keep their (start, rule id) ordering.
        end = (r["end"]["line"], r["end"]["col"]) if "captures" in r else (0, 0)
        return (r["file"], r["start"]["line"], r["start"]["col"], end, r["rule_id"])

    results.sort(key=sort_key)
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search Python, JavaScript and C++ code with rules.")
    parser.add_argument("root_dir")
    parser.add_argument("--rules", required=True)
    parser.add_argument("--encoding", default="utf-8")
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

    out = sys.stdout.buffer
    for r in search(args.root_dir, rules, args.encoding):
        out.write((json.dumps(r, ensure_ascii=False) + "\n").encode("utf-8"))
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
