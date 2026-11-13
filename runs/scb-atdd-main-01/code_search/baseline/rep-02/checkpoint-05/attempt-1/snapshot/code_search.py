#!/usr/bin/env python3
"""Rule-based code searcher for C++/JavaScript/Python/Rust/Java/Go/Haskell codebases."""
import argparse
import bisect
import codecs
import json
import os
import re
import sys

import pattern_search
import selectors_map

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
    ".rs": "rust",
    ".java": "java",
    ".go": "go",
    ".hs": "haskell",
    ".lhs": "haskell",
}
ALL_LANGS = ["python", "javascript", "cpp", "rust", "java", "go", "haskell"]
SUPPORTED_LANGS = set(ALL_LANGS)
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
        if kind not in ("exact", "regex", "pattern", "selector"):
            raise RuleError(
                "rule %s: 'kind' must be 'exact', 'regex', 'pattern' or 'selector'" % rid)
        pattern = r.get("pattern")
        if kind == "selector":
            sel = r.get("selector")
            if not isinstance(sel, str) or sel not in selectors_map.SELECTOR_SET:
                raise RuleError("rule %s: invalid 'selector'" % rid)
        elif not isinstance(pattern, str) or not pattern:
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
        if kind == "selector":
            rule["selector"] = r["selector"]
        fix = r.get("fix")
        if fix is not None:
            if not isinstance(fix, dict):
                raise RuleError("rule %s: 'fix' must be an object" % rid)
            if fix.get("kind") != "replace":
                raise RuleError("rule %s: 'fix.kind' must be 'replace'" % rid)
            tmpl = fix.get("template")
            if not isinstance(tmpl, str):
                raise RuleError("rule %s: 'fix.template' must be a string" % rid)
            rule["fix"] = tmpl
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


def find_matches_vars(rule, text):
    if rule["kind"] == "exact":
        for s, e in find_matches(rule, text):
            yield s, e, None
    else:
        for m in rule["regex"].finditer(text):
            if m.end() == m.start():
                continue
            gd = {k: v for k, v in m.groupdict().items() if v is not None}
            yield m.start(), m.end(), gd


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


PH_RE = re.compile(r"\$(\$|[A-Za-z_][A-Za-z0-9_]*)")


def expand_template(tmpl, match_text, caps):
    def rep(m):
        tok = m.group(1)
        if tok == "$":
            return "$"
        if tok == "MATCH":
            return match_text
        if caps and tok in caps:
            return caps[tok]
        return m.group(0)
    return PH_RE.sub(rep, tmpl)


def write_text(path, text, encoding, orig_raw):
    """Write text back, preserving BOM and CRLF style of the original where possible."""
    try:
        orig = orig_raw.decode(encoding)
    except (UnicodeDecodeError, LookupError):
        orig = ""
    if "\r\n" in orig and orig.count("\r\n") == orig.count("\n"):
        text = text.replace("\n", "\r\n")
    if orig.startswith("\ufeff"):
        text = "\ufeff" + text
    with open(path, "wb") as f:
        f.write(text.encode(encoding))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Search code with rules.")
    ap.add_argument("root_dir")
    ap.add_argument("--rules", required=True)
    ap.add_argument("--encoding", default="utf-8")
    grp = ap.add_mutually_exclusive_group()
    grp.add_argument("--dry-run", action="store_true")
    grp.add_argument("--apply-fixes", action="store_true")
    args = ap.parse_args(argv)
    mode = "apply" if args.apply_fixes else ("dry" if args.dry_run else None)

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
        results = []  # (sortkey, s, e, rid, caps, fix_vars)
        tree = None
        b2c = None
        seq = 0

        def ensure_tree():
            data = text.encode("utf-8")
            return pattern_search.parse_source(lang, data), byte_to_char_map(text, data)

        for rule in rules:
            if lang not in rule["languages"]:
                continue
            if rule["kind"] in ("pattern", "selector") and tree is None:
                tree, b2c = ensure_tree()
            if rule["kind"] == "pattern":
                for bs, be, binds in pattern_search.search(rule["compiled"][lang], tree):
                    s, e = b2c(bs), b2c(be)
                    caps = {}
                    fvars = {}
                    for name in sorted(binds):
                        btext, rngs = binds[name]
                        srt = sorted(rngs)
                        a0, z0 = srt[0]
                        caps["$" + name] = {
                            "text": btext.decode("utf-8", "replace"),
                            "ranges": [
                                {"start": mapper.pos(b2c(a)), "end": mapper.pos(b2c(z))}
                                for a, z in srt
                            ],
                        }
                        fvars[name] = text[b2c(a0):b2c(z0)]
                    seq += 1
                    results.append(((s, rule["id"], seq), s, e, rule, caps, fvars))
            elif rule["kind"] == "selector":
                for bs, be in selectors_map.search(rule["selector"], lang, tree):
                    s, e = b2c(bs), b2c(be)
                    seq += 1
                    results.append(((s, rule["id"], seq), s, e, rule, None, None))
            else:
                for s, e, fvars in find_matches_vars(rule, text):
                    seq += 1
                    results.append(((s, rule["id"], seq), s, e, rule, None, fvars))
        results.sort(key=lambda t: t[0])

        lines = []
        fixes = []
        for key, s, e, rule, caps, fvars in results:
            mt = text[s:e]
            obj = {
                "rule_id": rule["id"],
                "file": rel,
                "language": lang,
                "start": mapper.pos(s),
                "end": mapper.pos(e),
                "match": mt,
            }
            if caps is not None:
                obj["captures"] = caps
            lines.append(((s, rule["id"], 0, key[2]), obj))
            if mode is not None and "fix" in rule:
                fixes.append((key, s, e, rule, expand_template(rule["fix"], mt, fvars)))

        applied = []
        for key, s, e, rule, repl in fixes:
            overlap = any(s < ae and e > as_ or (s == e == as_ == ae)
                          for as_, ae, _r in applied)
            ok = not overlap
            if ok:
                applied.append((s, e, repl))
            fobj = {
                "event": "fix",
                "rule_id": rule["id"],
                "file": rel,
                "language": lang,
                "start": mapper.pos(s),
                "end": mapper.pos(e),
                "replacement": repl,
                "applied": bool(ok and mode == "apply"),
                "skipped_reason": None if ok else "overlap",
            }
            lines.append(((s, rule["id"], 1, key[2]), fobj))

        if mode == "apply" and applied:
            new = text
            for s, e, repl in sorted(applied, key=lambda t: (t[0], t[1]), reverse=True):
                new = new[:s] + repl + new[e:]
            if new != text:
                try:
                    with open(full, "rb") as f:
                        raw = f.read()
                    write_text(full, new, args.encoding, raw)
                except OSError as ex:
                    sys.stderr.write("error: cannot write %s: %s\n" % (rel, ex))

        lines.sort(key=lambda t: t[0])
        for _k, obj in lines:
            out.write(json.dumps(obj, ensure_ascii=False) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
