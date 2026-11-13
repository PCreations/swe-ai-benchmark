#!/usr/bin/env python3
"""Simple code searcher for Python/JavaScript/C++ codebases (exact and regex rules)."""
import argparse
import bisect
import codecs
import json
import os
import re
import sys

import pattern_search

LANG_EXT = {
    ".py": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".hh": "cpp",
    ".hpp": "cpp",
    ".hxx": "cpp",
}
SUPPORTED_LANGS = {"python", "javascript", "cpp"}
ALL_LANGS = ["python", "javascript", "cpp"]
FLAG_MAP = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


class RuleError(Exception):
    pass


def load_rules(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise RuleError("cannot read rules file: %s" % e)
    if not isinstance(data, list):
        raise RuleError("rules file must contain a JSON array")
    rules = []
    seen = set()
    for idx, r in enumerate(data):
        if not isinstance(r, dict):
            raise RuleError("rule %d is not an object" % idx)
        rid = r.get("id")
        if not isinstance(rid, str) or not rid:
            raise RuleError("rule %d: 'id' must be a non-empty string" % idx)
        if rid in seen:
            raise RuleError("duplicate rule id: %s" % rid)
        seen.add(rid)
        kind = r.get("kind")
        if kind not in ("exact", "regex", "pattern"):
            raise RuleError("rule %s: 'kind' must be 'exact', 'regex' or 'pattern'" % rid)
        pattern = r.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise RuleError("rule %s: 'pattern' must be a non-empty string" % rid)
        langs = r.get("languages", ALL_LANGS)
        if langs is None:
            langs = ALL_LANGS
        if not isinstance(langs, list) or not all(isinstance(l, str) for l in langs):
            raise RuleError("rule %s: 'languages' must be an array of strings" % rid)
        for l in langs:
            if l not in SUPPORTED_LANGS:
                raise RuleError("rule %s: unsupported language %r" % (rid, l))
        rule = {"id": rid, "kind": kind, "pattern": pattern, "languages": set(langs)}
        flags_val = r.get("regex_flags")
        if kind == "regex":
            flags = 0
            if flags_val is not None:
                if not isinstance(flags_val, list):
                    raise RuleError("rule %s: 'regex_flags' must be an array" % rid)
                for fl in flags_val:
                    if fl not in FLAG_MAP:
                        raise RuleError("rule %s: invalid regex flag %r" % (rid, fl))
                    flags |= FLAG_MAP[fl]
            try:
                rule["regex"] = re.compile(pattern, flags)
            except re.error as e:
                raise RuleError("rule %s: invalid regex: %s" % (rid, e))
        elif kind == "pattern":
            compiled = {}
            for l in sorted(set(langs)):
                try:
                    c = pattern_search.compile_pattern(pattern, l)
                except Exception:
                    c = None
                if c is not None:
                    compiled[l] = c
            if not compiled:
                raise RuleError("rule %s: pattern is not valid code" % rid)
            rule["compiled"] = compiled
            rule["languages"] = set(compiled)
        if kind != "regex" and flags_val is not None and flags_val != []:
            raise RuleError("rule %s: 'regex_flags' only allowed for regex rules" % rid)
        rules.append(rule)
    return rules


def iter_files(root):
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fn in filenames:
            ext = os.path.splitext(fn)[1]
            lang = LANG_EXT.get(ext)
            if lang is None:
                continue
            full = os.path.join(dirpath, fn)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            out.append((rel, full, lang))
    out.sort(key=lambda t: t[0])
    return out


def read_text(path, encoding):
    try:
        with open(path, "rb") as f:
            raw = f.read()
        text = raw.decode(encoding)
    except (OSError, UnicodeDecodeError, LookupError):
        return None
    if text.startswith("﻿"):
        text = text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n")


class PosMapper:
    def __init__(self, text):
        self.starts = [0]
        for m in re.finditer("\n", text):
            self.starts.append(m.end())

    def pos(self, offset):
        i = bisect.bisect_right(self.starts, offset) - 1
        return {"line": i + 1, "col": offset - self.starts[i] + 1}


def byte_to_char_map(text, data):
    if len(text) == len(data):
        return lambda b: b
    table = [0] * (len(data) + 1)
    bi = 0
    for ci, ch in enumerate(text):
        n = len(ch.encode("utf-8"))
        for k in range(n):
            table[bi + k] = ci
        bi += n
    table[bi] = len(text)
    return lambda b: table[b]


def find_matches(rule, text):
    if rule["kind"] == "exact":
        pat = rule["pattern"]
        start = 0
        while True:
            i = text.find(pat, start)
            if i < 0:
                break
            yield i, i + len(pat)
            start = i + len(pat)
    else:
        for m in rule["regex"].finditer(text):
            if m.end() == m.start():
                continue
            yield m.start(), m.end()


def main(argv=None):
    ap = argparse.ArgumentParser(description="Search Python code with rules.")
    ap.add_argument("root_dir")
    ap.add_argument("--rules", required=True)
    ap.add_argument("--encoding", default="utf-8")
    args = ap.parse_args(argv)

    try:
        codecs.lookup(args.encoding)
    except LookupError:
        sys.stderr.write("error: unknown encoding %r\n" % args.encoding)
        return 2
    if not os.path.isdir(args.root_dir):
        sys.stderr.write("error: root_dir is not a directory\n")
        return 2
    try:
        rules = load_rules(args.rules)
    except RuleError as e:
        sys.stderr.write("error: %s\n" % e)
        return 2

    out = sys.stdout
    for rel, full, lang in iter_files(args.root_dir):
        text = read_text(full, args.encoding)
        if text is None:
            continue
        mapper = PosMapper(text)
        results = []
        tree = None
        b2c = None
        for rule in rules:
            if lang not in rule["languages"]:
                continue
            if rule["kind"] == "pattern":
                if tree is None:
                    data = text.encode("utf-8")
                    tree = pattern_search.parse_source(lang, data)
                    b2c = byte_to_char_map(text, data)
                for bs, be, binds in pattern_search.search(rule["compiled"][lang], tree):
                    s, e = b2c(bs), b2c(be)
                    caps = {}
                    for name in sorted(binds):
                        btext, rngs = binds[name]
                        caps["$" + name] = {
                            "text": btext.decode("utf-8", "replace"),
                            "ranges": [
                                {"start": mapper.pos(b2c(a)), "end": mapper.pos(b2c(z))}
                                for a, z in sorted(rngs)
                            ],
                        }
                    results.append(((s, 1, e, rule["id"]), s, e, rule["id"], caps))
            else:
                for s, e in find_matches(rule, text):
                    results.append(((s, 0, 0, rule["id"]), s, e, rule["id"], None))
        results.sort(key=lambda t: t[0])
        for _k, s, e, rid, caps in results:
            obj = {
                "rule_id": rid,
                "file": rel,
                "language": lang,
                "start": mapper.pos(s),
                "end": mapper.pos(e),
                "match": text[s:e],
            }
            if caps is not None:
                obj["captures"] = caps
            out.write(json.dumps(obj, ensure_ascii=False) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
