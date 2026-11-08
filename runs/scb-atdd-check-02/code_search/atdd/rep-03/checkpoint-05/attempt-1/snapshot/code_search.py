#!/usr/bin/env python3
"""Command-line code searcher for Python, JavaScript, C++, Rust, Java, Go and Haskell codebases (exact and regex rules)."""

import argparse
import bisect
import json
import os
import re
import sys

import pattern_matcher
import selectors_ast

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


class RuleError(Exception):
    pass


class Rule:
    def __init__(self, rule_id, kind, pattern, languages, compiled=None, fix=None):
        self.id = rule_id
        self.fix = fix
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
        if kind not in ("exact", "regex", "pattern", "selector"):
            raise RuleError(
                f"rule {rule_id!r}: 'kind' must be 'exact', 'regex', 'pattern' or 'selector'"
            )

        if kind == "selector":
            pattern = raw.get("selector")
            if not isinstance(pattern, str) or pattern not in selectors_ast.ALLOWED_SELECTORS:
                raise RuleError(f"rule {rule_id!r}: 'selector' must be a known node type")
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
                raise RuleError(
                    f"rule {rule_id!r}: 'fix' must be an object with kind 'replace' "
                    "and a string 'template'"
                )
            fix = fix["template"]

        languages = raw.get("languages", sorted(SUPPORTED_LANGUAGES))
        if (
            not isinstance(languages, list)
            or not all(isinstance(lang, str) for lang in languages)
            or any(lang not in SUPPORTED_LANGUAGES for lang in languages)
        ):
            raise RuleError(
                f"rule {rule_id!r}: 'languages' must be an array containing only "
                + ", ".join(repr(l) for l in sorted(SUPPORTED_LANGUAGES))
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

        rules.append(Rule(rule_id, kind, pattern, set(languages), compiled, fix))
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


class Match:
    """A match plus the internal data needed to build and apply its fix."""

    __slots__ = ("result", "rule", "start", "end", "file_info", "capture_texts")

    def __init__(self, result, rule, start, end, file_info, capture_texts=None):
        self.result = result
        self.rule = rule
        self.start = start
        self.end = end
        self.file_info = file_info
        self.capture_texts = capture_texts or {}

    def sort_key(self):
        r = self.result
        # Structural matches (pattern/selector) sharing a start are ordered by
        # end, then rule id; exact/regex matches keep (start, rule id) ordering.
        if self.rule.kind in ("pattern", "selector"):
            end = (r["end"]["line"], r["end"]["col"])
        else:
            end = (0, 0)
        return (r["file"], r["start"]["line"], r["start"]["col"], end, r["rule_id"])


class FileInfo:
    __slots__ = ("rel", "full", "lang", "text")

    def __init__(self, rel, full, lang, text):
        self.rel = rel
        self.full = full
        self.lang = lang
        self.text = text


def search(root, rules, encoding):
    """Return the sorted list of Match objects."""
    matches = []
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
        info = FileInfo(rel, full, lang, text)
        index = LineIndex(text)
        tree = None
        offsets = None

        def base(rule, start, end):
            return {
                "rule_id": rule.id,
                "file": rel,
                "language": lang,
                "start": index.position(start),
                "end": index.position(end),
                "match": text[start:end],
            }

        for rule in applicable:
            if rule.kind in ("pattern", "selector"):
                if tree is None:
                    encoded = text.encode("utf-8", "surrogatepass")
                    tree = pattern_matcher.get_parser(lang).parse(encoded)
                    offsets = ByteToChar(text, encoded)
            if rule.kind == "selector":
                for sb, eb in selectors_ast.find_selector_matches(rule.pattern, lang, tree):
                    start, end = offsets(sb), offsets(eb)
                    matches.append(Match(base(rule, start, end), rule, start, end, info))
                continue
            if rule.kind == "pattern":
                compiled = rule.compiled_pattern(lang)
                for sb, eb, caps in pattern_matcher.find_matches(compiled, tree):
                    start, end = offsets(sb), offsets(eb)
                    captures = {}
                    capture_texts = {}
                    for name in sorted(caps):
                        ranges = caps[name]
                        cs, ce = offsets(ranges[0][0]), offsets(ranges[0][1])
                        capture_texts[name] = text[cs:ce]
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
                    result = base(rule, start, end)
                    result["captures"] = captures
                    matches.append(Match(result, rule, start, end, info, capture_texts))
                continue
            for start, end in rule.find(text):
                matches.append(Match(base(rule, start, end), rule, start, end, info))

    matches.sort(key=Match.sort_key)
    return matches


_TEMPLATE_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)")


def expand_template(template, match):
    def repl(mo):
        if mo.group(0) == "$$":
            return "$"
        name = mo.group(1)
        if name == "MATCH":
            return match.file_info.text[match.start:match.end]
        value = match.capture_texts.get("$" + name)
        return value if value is not None else mo.group(0)

    return _TEMPLATE_RE.sub(repl, template)


def build_output(matches, mode):
    """Return (output dicts, {FileInfo: [(start, end, replacement)]} edits to apply).

    mode is None (matches only), "dry-run" or "apply".
    """
    output = []
    edits = {}
    applied_end = {}
    for m in matches:
        output.append(m.result)
        if mode is None or m.rule.fix is None:
            continue
        replacement = expand_template(m.rule.fix, m)
        applied = False
        skipped = None
        if mode == "apply":
            key = m.file_info.full
            if m.start < applied_end.get(key, -1):
                skipped = "overlap"
            else:
                applied = True
                applied_end[key] = m.end
                edits.setdefault(key, (m.file_info, []))[1].append(
                    (m.start, m.end, replacement)
                )
        r = m.result
        output.append(
            {
                "event": "fix",
                "rule_id": r["rule_id"],
                "file": r["file"],
                "language": r["language"],
                "start": r["start"],
                "end": r["end"],
                "replacement": replacement,
                "applied": applied,
                "skipped_reason": skipped,
            }
        )
    return output, edits


def apply_edits(edits, encoding):
    for full, (info, items) in edits.items():
        text = info.text
        parts = []
        pos = 0
        for start, end, replacement in items:
            parts.append(text[pos:start])
            parts.append(replacement)
            pos = end
        parts.append(text[pos:])
        new_text = "".join(parts)
        with open(full, "wb") as fh:
            fh.write(new_text.encode(encoding))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search Python, JavaScript, C++, Rust, Java, Go and Haskell code with rules.")
    parser.add_argument("root_dir")
    parser.add_argument("--rules", required=True)
    parser.add_argument("--encoding", default="utf-8")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true")
    group.add_argument("--apply-fixes", action="store_true")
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

    mode = "apply" if args.apply_fixes else ("dry-run" if args.dry_run else None)
    output, edits = build_output(search(args.root_dir, rules, args.encoding), mode)
    if edits:
        try:
            apply_edits(edits, args.encoding)
        except (OSError, UnicodeEncodeError) as exc:
            print(f"error: cannot write fixes: {exc}", file=sys.stderr)
            return 1

    out = sys.stdout.buffer
    for r in output:
        out.write((json.dumps(r, ensure_ascii=False) + "\n").encode("utf-8"))
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
