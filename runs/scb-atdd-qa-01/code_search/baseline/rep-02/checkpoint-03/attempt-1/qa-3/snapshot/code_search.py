#!/usr/bin/env python3
"""Simple code searcher for Python, JavaScript and C++ codebases."""
import argparse
import bisect
import json
import os
import re
import sys
from functools import cmp_to_key

from pattern_match import PatternError, compile_pattern, search_patterns

LANG_EXTENSIONS = {
    "python": (".py",),
    "javascript": (".js", ".mjs", ".cjs"),
    "cpp": (".cc", ".cpp", ".cxx", ".c++", ".h", ".hh", ".hpp", ".hxx", ".h++",
            ".ipp", ".tpp", ".inl"),
}
SUPPORTED_LANGUAGES = set(LANG_EXTENSIONS)
FLAG_MAP = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


class RuleError(Exception):
    pass


def load_rules(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise RuleError("cannot read rules file: %s" % exc)
    if not isinstance(data, list):
        raise RuleError("rules file must contain a JSON array")

    rules = []
    seen = set()
    for idx, rule in enumerate(data):
        if not isinstance(rule, dict):
            raise RuleError("rule #%d is not an object" % idx)
        rid = rule.get("id")
        if not isinstance(rid, str) or not rid:
            raise RuleError("rule #%d: 'id' must be a non-empty string" % idx)
        if rid in seen:
            raise RuleError("duplicate rule id: %r" % rid)
        seen.add(rid)

        kind = rule.get("kind")
        if kind not in ("exact", "regex", "pattern"):
            raise RuleError("rule %r: 'kind' must be 'exact', 'regex' or 'pattern'" % rid)
        pattern = rule.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise RuleError("rule %r: 'pattern' must be a non-empty string" % rid)

        languages = rule.get("languages", sorted(SUPPORTED_LANGUAGES))
        if (not isinstance(languages, list)
                or not all(isinstance(l, str) for l in languages)
                or any(l not in SUPPORTED_LANGUAGES for l in languages)):
            raise RuleError("rule %r: invalid 'languages'" % rid)

        flags = 0
        if "regex_flags" in rule:
            rflags = rule["regex_flags"]
            if kind != "regex":
                raise RuleError("rule %r: 'regex_flags' only allowed for regex rules" % rid)
            if not isinstance(rflags, list) or not all(
                    isinstance(f, str) and f in FLAG_MAP for f in rflags):
                raise RuleError("rule %r: invalid 'regex_flags'" % rid)
            for f in rflags:
                flags |= FLAG_MAP[f]

        if kind == "pattern":
            try:
                variants = compile_pattern(pattern, sorted(set(languages)))
            except PatternError as exc:
                raise RuleError("rule %r: invalid pattern: %s" % (rid, exc))
            except Exception as exc:  # parser unavailable etc.
                raise RuleError("rule %r: cannot compile pattern: %s" % (rid, exc))
            rules.append({"id": rid, "kind": "pattern", "variants": variants,
                          "languages": set(languages)})
            continue
        if kind == "regex":
            try:
                compiled = re.compile(pattern, flags)
            except re.error as exc:
                raise RuleError("rule %r: invalid regex: %s" % (rid, exc))
        else:
            compiled = re.compile(re.escape(pattern))

        rules.append({"id": rid, "kind": kind, "regex": compiled, "languages": set(languages)})
    return rules


def iter_files(root):
    """Yield (relative posix path, absolute path) for all files under root."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in filenames:
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            out.append((rel, full))
    out.sort(key=lambda x: x[0])
    return out


def language_for(path):
    for lang, exts in LANG_EXTENSIONS.items():
        if path.endswith(exts):
            return lang
    return None


def make_position(line_starts, offset):
    line_idx = bisect.bisect_right(line_starts, offset) - 1
    return {"line": line_idx + 1, "col": offset - line_starts[line_idx] + 1}


def search_file(rel, text, lang, rules):
    line_starts = [0]
    for m in re.finditer("\n", text):
        line_starts.append(m.end())
    results = []
    pat_rules = [(r["id"], r["variants"][lang]) for r in rules
                 if r["kind"] == "pattern" and lang in r["variants"]]
    if pat_rules:
        def mk(off):
            return make_position(line_starts, off)
        for r in search_patterns(text, lang, pat_rules, mk):
            results.append({
                "rule_id": r["rule_id"], "file": rel, "language": lang,
                "start": r["start"], "end": r["end"], "match": r["match"],
                "captures": r["captures"], "_pattern": True,
            })
    for rule in rules:
        if rule["kind"] == "pattern" or lang not in rule["languages"]:
            continue
        for m in rule["regex"].finditer(text):
            if m.end() == m.start():
                continue
            start = make_position(line_starts, m.start())
            end = make_position(line_starts, m.end())
            results.append({
                "rule_id": rule["id"],
                "file": rel,
                "language": lang,
                "start": start,
                "end": end,
                "match": m.group(0),
            })
    return results


def _cmp(a, b):
    return (a > b) - (a < b)


def compare_results(a, b):
    c = _cmp((a["file"], a["start"]["line"], a["start"]["col"]),
             (b["file"], b["start"]["line"], b["start"]["col"]))
    if c:
        return c
    ea = (a["end"]["line"], a["end"]["col"])
    eb = (b["end"]["line"], b["end"]["col"])
    if a.get("_pattern") or b.get("_pattern"):
        return _cmp(ea, eb) or _cmp(a["rule_id"], b["rule_id"])
    return _cmp(a["rule_id"], b["rule_id"]) or _cmp(ea, eb)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search Python code with rules.")
    parser.add_argument("root_dir")
    parser.add_argument("--rules", required=True)
    parser.add_argument("--encoding", default="utf-8")
    args = parser.parse_args(argv)

    if not os.path.isdir(args.root_dir):
        sys.stderr.write("error: root_dir is not a directory: %s\n" % args.root_dir)
        return 2
    try:
        "".encode(args.encoding)
    except LookupError:
        sys.stderr.write("error: unknown encoding: %s\n" % args.encoding)
        return 2
    try:
        rules = load_rules(args.rules)
    except RuleError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 2

    results = []
    for rel, full in iter_files(args.root_dir):
        lang = language_for(rel)
        if lang is None:
            continue
        try:
            with open(full, "rb") as fh:
                raw = fh.read()
            text = raw.decode(args.encoding)
        except (OSError, UnicodeDecodeError, LookupError):
            continue
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        results.extend(search_file(rel, text, lang, rules))

    results.sort(key=cmp_to_key(compare_results))
    out = sys.stdout
    for r in results:
        r.pop("_pattern", None)
        out.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
