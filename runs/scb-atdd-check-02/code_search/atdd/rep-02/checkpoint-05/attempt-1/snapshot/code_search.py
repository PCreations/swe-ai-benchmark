#!/usr/bin/env python3
"""Command-line code searcher for Python, JavaScript and C++ codebases (exact, regex and pattern rules)."""

import argparse
import bisect
import codecs
import json
import os
import re
import sys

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
FLAG_MAP = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


class RuleError(Exception):
    pass


class Rule:
    def __init__(self, rule_id, kind, pattern, languages, regex, selector=None, fix=None):
        self.id = rule_id
        self.selector = selector
        self.fix = fix
        self.kind = kind
        self.pattern = pattern
        self.languages = languages
        self.regex = regex
        self._compiled = {}

    def compiled(self, lang):
        """Return the compiled structural pattern for `lang` (pattern rules only)."""
        if lang not in self._compiled:
            import pattern_match

            self._compiled[lang] = pattern_match.compile_pattern(self.pattern, lang)
        return self._compiled[lang]

    def find(self, text):
        """Yield (start_offset, end_offset) of non-empty matches in text."""
        if self.kind == "exact":
            n = len(self.pattern)
            i = text.find(self.pattern)
            while i != -1:
                yield i, i + n
                i = text.find(self.pattern, i + n)
        else:
            for mo in self.regex.finditer(text):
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

        selector = None
        pattern = None
        if kind == "selector":
            import selectors_map

            selector = raw.get("selector")
            if not isinstance(selector, str) or selector not in selectors_map.SELECTOR_TYPES:
                raise RuleError(f"rule {rule_id!r}: 'selector' must be a known node type")
        else:
            pattern = raw.get("pattern")
            if not isinstance(pattern, str) or not pattern:
                raise RuleError(f"rule {rule_id!r}: 'pattern' must be a non-empty string")

        fix = None
        if "fix" in raw:
            fix_raw = raw["fix"]
            if not isinstance(fix_raw, dict):
                raise RuleError(f"rule {rule_id!r}: 'fix' must be an object")
            if fix_raw.get("kind") != "replace":
                raise RuleError(f"rule {rule_id!r}: 'fix.kind' must be 'replace'")
            template = fix_raw.get("template")
            if not isinstance(template, str):
                raise RuleError(f"rule {rule_id!r}: 'fix.template' must be a string")
            fix = template

        languages = raw.get("languages", sorted(SUPPORTED_LANGUAGES))
        if (
            not isinstance(languages, list)
            or not all(isinstance(lang, str) for lang in languages)
            or not set(languages) <= SUPPORTED_LANGUAGES
        ):
            allowed = ", ".join(repr(lang) for lang in sorted(SUPPORTED_LANGUAGES))
            raise RuleError(f"rule {rule_id!r}: 'languages' may only contain {allowed}")

        regex = None
        if "regex_flags" in raw:
            if kind != "regex":
                raise RuleError(f"rule {rule_id!r}: 'regex_flags' only allowed for regex rules")
            flags_list = raw["regex_flags"]
            if not isinstance(flags_list, list) or not all(
                isinstance(f, str) and f in FLAG_MAP for f in flags_list
            ):
                raise RuleError(f"rule {rule_id!r}: 'regex_flags' must be a subset of i, m, s")
        else:
            flags_list = []
        if kind == "regex":
            flags = 0
            for f in flags_list:
                flags |= FLAG_MAP[f]
            try:
                regex = re.compile(pattern, flags)
            except re.error as exc:
                raise RuleError(f"rule {rule_id!r}: invalid regex: {exc}")

        rule = Rule(rule_id, kind, pattern, set(languages), regex, selector, fix)
        if kind == "pattern":
            import pattern_match

            for lang in sorted(rule.languages):
                try:
                    rule.compiled(lang)
                except pattern_match.PatternError as exc:
                    raise RuleError(f"rule {rule_id!r}: {exc}")
        rules.append(rule)
    return rules


def iter_source_files(root):
    """Yield (relative posix path, absolute path, language) for scannable files."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in filenames:
            for lang, exts in LANG_EXTENSIONS.items():
                if name.endswith(exts):
                    full = os.path.join(dirpath, name)
                    rel = os.path.relpath(full, root).replace(os.sep, "/")
                    yield rel, full, lang
                    break


def offset_to_pos(line_starts, offset):
    line_idx = bisect.bisect_right(line_starts, offset) - 1
    return {"line": line_idx + 1, "col": offset - line_starts[line_idx] + 1}


def scan_file(text, rel, lang, rules):
    line_starts = [0]
    idx = text.find("\n")
    while idx != -1:
        line_starts.append(idx + 1)
        idx = text.find("\n", idx + 1)

    results = []
    tree = None
    for rule in rules:
        if lang not in rule.languages:
            continue
        if rule.kind == "pattern":
            if tree is None:
                tree = SourceTree(text, lang, literate=rel.endswith(".lhs"))
            results.extend(scan_pattern(rule, tree, rel, lang, line_starts))
            continue
        if rule.kind == "selector":
            if tree is None:
                tree = SourceTree(text, lang, literate=rel.endswith(".lhs"))
            results.extend(scan_selector(rule, tree, rel, lang, line_starts))
            continue
        for start, end in rule.find(text):
            results.append(
                {
                    "_span": (start, end),
                    "rule_id": rule.id,
                    "file": rel,
                    "language": lang,
                    "start": offset_to_pos(line_starts, start),
                    "end": offset_to_pos(line_starts, end),
                    "match": text[start:end],
                }
            )
    return results


class SourceTree:
    """Parsed source plus a UTF-8 byte offset -> character offset mapping."""

    def __init__(self, text, lang, literate=False):
        import pattern_match

        self.text = text
        parse_text = pattern_match.deliterate(text) if literate else text
        self.tree = pattern_match.parse_source(lang, parse_text)
        if text.isascii():
            self.byte_to_char = None
        else:
            mapping = []
            for i, ch in enumerate(text):
                mapping.extend([i] * len(ch.encode("utf-8", "surrogatepass")))
            mapping.append(len(text))
            self.byte_to_char = mapping

    def char_offset(self, byte_offset):
        if self.byte_to_char is None:
            return byte_offset
        return self.byte_to_char[byte_offset]

    def span(self, node):
        return self.char_offset(node.start_byte), self.char_offset(node.end_byte)


def scan_pattern(rule, src, rel, lang, line_starts):
    import pattern_match

    spans = []
    for node, bindings in pattern_match.find_matches(rule.compiled(lang), src.tree):
        start, end = src.span(node)
        if end <= start:
            continue
        spans.append((start, end, bindings))

    # Report only outermost matches: drop matches nested inside another match of this rule.
    spans.sort(key=lambda t: (t[0], -t[1]))
    kept = []
    max_end = -1
    for start, end, bindings in spans:
        if end <= max_end:
            continue
        kept.append((start, end, bindings))
        max_end = end

    results = []
    for start, end, bindings in kept:
        captures = {}
        for name in sorted(bindings):
            nodes = bindings[name]
            ranges = []
            for n in nodes:
                s, e = src.span(n)
                ranges.append(
                    {"start": offset_to_pos(line_starts, s), "end": offset_to_pos(line_starts, e)}
                )
            s0, e0 = src.span(nodes[0])
            captures[name] = {"text": src.text[s0:e0], "ranges": ranges}
        results.append(
            {
                "_span": (start, end),
                "rule_id": rule.id,
                "file": rel,
                "language": lang,
                "start": offset_to_pos(line_starts, start),
                "end": offset_to_pos(line_starts, end),
                "match": src.text[start:end],
                "captures": captures,
            }
        )
    return results


def scan_selector(rule, src, rel, lang, line_starts):
    import selectors_map

    results = []
    seen = set()
    for node in selectors_map.find_nodes(rule.selector, src.tree, lang):
        start, end = src.span(node)
        if end <= start or (start, end) in seen:
            continue
        seen.add((start, end))
        results.append(
            {
                "_span": (start, end),
                "rule_id": rule.id,
                "file": rel,
                "language": lang,
                "start": offset_to_pos(line_starts, start),
                "end": offset_to_pos(line_starts, end),
                "match": src.text[start:end],
            }
        )
    return results


_TEMPLATE_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)")


def expand_template(template, match):
    captures = match.get("captures") or {}

    def repl(mo):
        if mo.group(0) == "$$":
            return "$"
        name = mo.group(1)
        if name == "MATCH":
            return match["match"]
        cap = captures.get("$" + name)
        if cap is not None:
            return cap["text"]
        return mo.group(0)

    return _TEMPLATE_RE.sub(repl, template)


def make_fix(match, replacement, applied, skipped_reason):
    return {
        "event": "fix",
        "rule_id": match["rule_id"],
        "file": match["file"],
        "language": match["language"],
        "start": match["start"],
        "end": match["end"],
        "replacement": replacement,
        "applied": applied,
        "skipped_reason": skipped_reason,
    }


def sort_key(r):
    return (
        r["file"],
        r["start"]["line"],
        r["start"]["col"],
        r["end"]["line"],
        r["end"]["col"],
        r["rule_id"],
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search Python, JavaScript and C++ codebases with rules.")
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
        rules = load_rules(args.rules)
    except RuleError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    rules_by_id = {r.id: r for r in rules}
    fixing = args.dry_run or args.apply_fixes
    lines = []
    for rel, full, lang in iter_source_files(args.root_dir):
        try:
            with open(full, "rb") as fh:
                text = fh.read().decode(args.encoding)
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        file_matches = scan_file(text, rel, lang, rules)
        file_matches.sort(key=sort_key)
        edits = []
        last_end = -1
        for m in file_matches:
            span = m.pop("_span")
            lines.append(m)
            rule = rules_by_id[m["rule_id"]]
            if not fixing or rule.fix is None:
                continue
            replacement = expand_template(rule.fix, m)
            if args.dry_run:
                lines.append(make_fix(m, replacement, False, None))
            elif span[0] < last_end:
                lines.append(make_fix(m, replacement, False, "overlap"))
            else:
                edits.append((span[0], span[1], replacement))
                last_end = span[1]
                lines.append(make_fix(m, replacement, True, None))
        if edits:
            parts = []
            pos = 0
            for start, end, replacement in edits:
                parts.append(text[pos:start])
                parts.append(replacement)
                pos = end
            parts.append(text[pos:])
            try:
                with open(full, "wb") as fh:
                    fh.write("".join(parts).encode(args.encoding))
            except (OSError, UnicodeEncodeError) as exc:
                print(f"error: cannot write {rel}: {exc}", file=sys.stderr)

    # Stable sort keeps each fix line right after its match line.
    lines.sort(key=sort_key)
    out = sys.stdout
    for r in lines:
        out.write(json.dumps(r, ensure_ascii=False) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
