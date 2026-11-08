#!/usr/bin/env python3
"""Command-line code searcher for Python/JavaScript/C++ codebases (exact and regex rules)."""
import argparse
import bisect
import codecs
import json
import os
import re
import sys

import pattern_match

SUPPORTED_LANGUAGES = {"python", "javascript", "cpp"}
EXTENSIONS = {
    ".py": "python",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp",
    ".hh": "cpp", ".hpp": "cpp", ".hxx": "cpp",
}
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
    for idx, raw in enumerate(data):
        if not isinstance(raw, dict):
            raise RuleError("rule #%d must be an object" % idx)
        rid = raw.get("id")
        if not isinstance(rid, str) or not rid:
            raise RuleError("rule #%d: 'id' must be a non-empty string" % idx)
        if rid in seen:
            raise RuleError("duplicate rule id: %r" % rid)
        seen.add(rid)
        kind = raw.get("kind")
        if kind not in ("exact", "regex", "pattern"):
            raise RuleError("rule %r: 'kind' must be 'exact', 'regex' or 'pattern'" % rid)
        pattern = raw.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise RuleError("rule %r: 'pattern' must be a non-empty string" % rid)
        languages = raw.get("languages", sorted(SUPPORTED_LANGUAGES))
        if (not isinstance(languages, list)
                or not all(isinstance(l, str) for l in languages)
                or any(l not in SUPPORTED_LANGUAGES for l in languages)):
            raise RuleError("rule %r: invalid 'languages'" % rid)
        flags_raw = raw.get("regex_flags")
        compiled = None
        if kind == "regex":
            if flags_raw is None:
                flags_raw = []
            if not isinstance(flags_raw, list) or not all(
                    isinstance(f, str) and f in FLAG_MAP for f in flags_raw):
                raise RuleError("rule %r: invalid 'regex_flags'" % rid)
            flags = 0
            for f in flags_raw:
                flags |= FLAG_MAP[f]
            try:
                compiled = re.compile(pattern, flags)
            except re.error as exc:
                raise RuleError("rule %r: invalid regex: %s" % (rid, exc))
        elif flags_raw is not None:
            raise RuleError("rule %r: 'regex_flags' only allowed for regex rules" % rid)
        rules.append({
            "id": rid,
            "kind": kind,
            "pattern": pattern,
            "languages": set(languages),
            "regex": compiled,
            "compiled_patterns": {},
        })
    return rules


def iter_files(root):
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in filenames:
            ext = os.path.splitext(name)[1]
            lang = EXTENSIONS.get(ext)
            if lang is None:
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            out.append((rel, full, lang))
    out.sort(key=lambda t: t[0])
    return out


def read_text(path, encoding):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        text = data.decode(encoding)
    except (OSError, UnicodeDecodeError, LookupError):
        return None
    if text.startswith("﻿"):
        text = text[1:]
    # Universal newline normalization.
    return text.replace("\r\n", "\n").replace("\r", "\n")


def get_pattern(rule, lang):
    cache = rule["compiled_patterns"]
    if lang not in cache:
        try:
            cache[lang] = pattern_match.compile_pattern(rule["pattern"], lang)
        except Exception:
            cache[lang] = None
    return cache[lang]


def find_spans(rule, text):
    if rule["kind"] == "exact":
        pat = rule["pattern"]
        start = 0
        while True:
            idx = text.find(pat, start)
            if idx < 0:
                break
            yield idx, idx + len(pat)
            start = idx + len(pat)
    else:
        for m in rule["regex"].finditer(text):
            if m.end() == m.start():
                continue
            yield m.start(), m.end()


def make_locator(text):
    line_starts = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            line_starts.append(i + 1)

    def locate(offset):
        li = bisect.bisect_right(line_starts, offset) - 1
        return {"line": li + 1, "col": offset - line_starts[li] + 1}

    return locate


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search source code with rules.")
    parser.add_argument("root_dir")
    parser.add_argument("--rules", required=True)
    parser.add_argument("--encoding", default="utf-8")
    args = parser.parse_args(argv)

    try:
        codecs.lookup(args.encoding)
    except LookupError:
        sys.stderr.write("error: unknown encoding %r\n" % args.encoding)
        return 2
    if not os.path.isdir(args.root_dir):
        sys.stderr.write("error: root_dir is not a directory: %s\n" % args.root_dir)
        return 2
    try:
        rules = load_rules(args.rules)
    except RuleError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 2

    out = sys.stdout
    for rel, full, lang in iter_files(args.root_dir):
        applicable = [r for r in rules if lang in r["languages"]]
        if not applicable:
            continue
        text = read_text(full, args.encoding)
        if text is None:
            continue
        locate = make_locator(text)
        matches = []
        src_state = {}
        for rule in applicable:
            if rule["kind"] == "pattern":
                pnodes = get_pattern(rule, lang)
                if pnodes is None:
                    continue
                if not src_state:
                    src_bytes = text.encode("utf-8")
                    src_state["bytes"] = src_bytes
                    src_state["tree"] = pattern_match.build_source_tree(lang, src_bytes)
                    src_state["b2c"] = pattern_match.make_byte_to_char(text)
                b2c = src_state["b2c"]
                for bs, be, binds in pattern_match.find_pattern_matches(
                        pnodes, src_state["tree"], src_state["bytes"]):
                    caps = {}
                    for name in sorted(binds):
                        t, ranges = binds[name]
                        caps[name] = {
                            "text": t.decode("utf-8", "replace"),
                            "ranges": [{"start": locate(b2c(rs)), "end": locate(b2c(re_))}
                                       for rs, re_ in sorted(ranges)],
                        }
                    matches.append((b2c(bs), b2c(be), rule["id"], caps))
            else:
                for s, e in find_spans(rule, text):
                    matches.append((s, e, rule["id"], None))
        matches.sort(key=lambda m: (m[0], m[1], m[2]))
        for s, e, rid, caps in matches:
            rec = {
                "rule_id": rid,
                "file": rel,
                "language": lang,
                "start": locate(s),
                "end": locate(e),
                "match": text[s:e],
            }
            if caps is not None:
                rec["captures"] = caps
            out.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
