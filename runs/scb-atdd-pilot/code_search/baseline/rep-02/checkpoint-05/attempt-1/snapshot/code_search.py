#!/usr/bin/env python3
"""Simple code searcher for Python/JavaScript/C++/Rust/Java/Go/Haskell codebases (exact and regex rules)."""
import argparse
import bisect
import codecs
import json
import os
import re
import sys
from functools import cmp_to_key

import node_selectors
import pattern_match

LANG_EXT = {
    ".py": "python",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp",
    ".hh": "cpp", ".hpp": "cpp", ".hxx": "cpp",
    ".rs": "rust",
    ".java": "java",
    ".go": "go",
    ".hs": "haskell", ".lhs": "haskell",
}
SUPPORTED_LANGS = {"python", "javascript", "cpp", "rust", "java", "go", "haskell"}
FLAG_MAP = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


class RuleError(Exception):
    pass


def load_rules(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise RuleError(f"cannot read rules file: {e}")
    if not isinstance(data, list):
        raise RuleError("rules file must contain a JSON array")
    rules = []
    seen = set()
    for i, r in enumerate(data):
        if not isinstance(r, dict):
            raise RuleError(f"rule #{i} must be an object")
        rid = r.get("id")
        if not isinstance(rid, str) or not rid:
            raise RuleError(f"rule #{i}: 'id' must be a non-empty string")
        if rid in seen:
            raise RuleError(f"duplicate rule id: {rid}")
        seen.add(rid)
        kind = r.get("kind")
        if kind not in ("exact", "regex", "pattern", "selector"):
            raise RuleError(
                f"rule {rid}: 'kind' must be 'exact', 'regex', 'pattern' or 'selector'")
        pattern = r.get("pattern")
        if kind == "selector":
            sel = r.get("selector")
            if not isinstance(sel, str) or sel not in node_selectors.SELECTOR_SET:
                raise RuleError(f"rule {rid}: invalid 'selector' {sel!r}")
        elif not isinstance(pattern, str) or not pattern:
            raise RuleError(f"rule {rid}: 'pattern' must be a non-empty string")
        langs = r.get("languages", sorted(SUPPORTED_LANGS))
        if not isinstance(langs, list) or not all(isinstance(l, str) for l in langs):
            raise RuleError(f"rule {rid}: 'languages' must be an array of strings")
        for l in langs:
            if l not in SUPPORTED_LANGS:
                raise RuleError(f"rule {rid}: unsupported language {l!r}")
        rule = {"id": rid, "kind": kind, "pattern": pattern, "languages": set(langs)}
        if kind == "selector":
            rule["selector"] = r["selector"]
        if "fix" in r:
            fix = r["fix"]
            if not isinstance(fix, dict):
                raise RuleError(f"rule {rid}: 'fix' must be an object")
            if fix.get("kind") != "replace":
                raise RuleError(f"rule {rid}: 'fix.kind' must be 'replace'")
            tmpl = fix.get("template")
            if not isinstance(tmpl, str):
                raise RuleError(f"rule {rid}: 'fix.template' must be a string")
            rule["fix"] = tmpl
        if kind == "regex":
            flags_list = r.get("regex_flags", [])
            if not isinstance(flags_list, list):
                raise RuleError(f"rule {rid}: 'regex_flags' must be an array")
            flags = 0
            for fl in flags_list:
                if not isinstance(fl, str) or fl not in FLAG_MAP:
                    raise RuleError(f"rule {rid}: invalid regex flag {fl!r}")
                flags |= FLAG_MAP[fl]
            try:
                rule["regex"] = re.compile(pattern, flags)
            except re.error as e:
                raise RuleError(f"rule {rid}: invalid regex: {e}")
        if kind == "pattern":
            rule["compiled"] = {}
            for l in rule["languages"]:
                try:
                    rule["compiled"][l] = pattern_match.compile_pattern(pattern, l)
                except Exception:
                    rule["compiled"][l] = None
        if kind != "regex" and "regex_flags" in r:
            raise RuleError(f"rule {rid}: 'regex_flags' only allowed for regex rules")
        rules.append(rule)
    return rules


TEMPLATE_TOKEN = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)")


def expand_template(tmpl, match_text, caps):
    def sub(m):
        if m.group(0) == "$$":
            return "$"
        name = m.group(1)
        if name == "MATCH":
            return match_text
        c = (caps or {}).get("$" + name)
        return c["text"] if c is not None else ""
    return TEMPLATE_TOKEN.sub(sub, tmpl)


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"


def iter_files(root):
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in filenames:
            ext = os.path.splitext(name)[1]
            lang = LANG_EXT.get(ext)
            if lang is None:
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            out.append((rel, full, lang))
    out.sort(key=lambda t: t[0])
    return out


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
            if m.end() > m.start():
                yield m.start(), m.end()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search source code with rules.")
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
        print(f"error: unknown encoding {args.encoding!r}", file=sys.stderr)
        return 2
    if not os.path.isdir(args.root_dir):
        print(f"error: root_dir not a directory: {args.root_dir}", file=sys.stderr)
        return 2
    try:
        rules = load_rules(args.rules)
    except RuleError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    out = sys.stdout
    for rel, full, lang in iter_files(args.root_dir):
        try:
            with open(full, "rb") as f:
                raw = f.read()
            text = raw.decode(args.encoding)
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        applicable = [r for r in rules if lang in r["languages"]]
        if not applicable:
            continue
        line_starts = [0]
        for i, ch in enumerate(text):
            if ch == "\n":
                line_starts.append(i + 1)

        def pos(offset):
            li = bisect.bisect_right(line_starts, offset) - 1
            return {"line": li + 1, "col": offset - line_starts[li] + 1}

        matches = []
        tree = None
        src_bytes = None
        b2c = None
        for rule in applicable:
            if rule["kind"] == "selector":
                if tree is None:
                    src_bytes = text.encode("utf-8", "surrogatepass")
                    tree = pattern_match.get_parser(lang).parse(src_bytes)
                    b2c = pattern_match.ByteToChar(text, src_bytes)
                for sb, eb in node_selectors.find_selector_matches(rule["selector"], lang, tree):
                    matches.append((b2c(sb), rule["id"], b2c(eb), None, False))
            elif rule["kind"] == "pattern":
                compiled = rule["compiled"].get(lang)
                if compiled is None:
                    continue
                if tree is None:
                    src_bytes = text.encode("utf-8", "surrogatepass")
                    tree = pattern_match.get_parser(lang).parse(src_bytes)
                    b2c = pattern_match.ByteToChar(text, src_bytes)
                for sb, eb, binds in pattern_match.find_pattern_matches(compiled, tree, src_bytes):
                    caps = {}
                    for name in sorted(binds, key=lambda n: "$" + n):
                        t, rngs = binds[name]
                        rngs = sorted(rngs)
                        caps["$" + name] = {
                            "text": text[b2c(rngs[0][0]):b2c(rngs[0][1])],
                            "ranges": [{"start": pos(b2c(a)), "end": pos(b2c(b))}
                                       for a, b in rngs],
                        }
                    matches.append((b2c(sb), rule["id"], b2c(eb), caps, True))
            else:
                for s, e in find_spans(rule, text):
                    matches.append((s, rule["id"], e, None, False))

        def cmp(a, b):
            if a[0] != b[0]:
                return -1 if a[0] < b[0] else 1
            if (a[4] or b[4]) and a[2] != b[2]:
                return -1 if a[2] < b[2] else 1
            if a[1] != b[1]:
                return -1 if a[1] < b[1] else 1
            return 0

        matches.sort(key=cmp_to_key(cmp))
        rules_by_id = {r["id"]: r for r in applicable}
        fix_mode = args.dry_run or args.apply_fixes
        lines = []  # (start, rule_id, seq, json)
        edits = []
        taken = []  # applied (start, end) ranges
        for seq, (s, rid, e, caps, is_pat) in enumerate(matches):
            obj = {
                "rule_id": rid,
                "file": rel,
                "language": lang,
                "start": pos(s),
                "end": pos(e),
                "match": text[s:e],
            }
            if is_pat:
                obj["captures"] = caps
            lines.append((s, rid, 0, seq, dump(obj)))
            tmpl = rules_by_id[rid].get("fix")
            if not fix_mode or tmpl is None:
                continue
            replacement = expand_template(tmpl, text[s:e], caps)
            overlap = any(s < te and ts < e or (s == e == ts == te) for ts, te in taken)
            if not overlap:
                taken.append((s, e))
                edits.append((s, e, replacement))
            fobj = {
                "event": "fix",
                "rule_id": rid,
                "file": rel,
                "language": lang,
                "start": pos(s),
                "end": pos(e),
                "replacement": replacement,
                "applied": bool(args.apply_fixes and not overlap),
                "skipped_reason": "overlap" if overlap else None,
            }
            lines.append((s, rid, 1, seq, dump(fobj)))
        rank = {}
        for seq, m in enumerate(matches):
            rank.setdefault((m[0], m[1]), seq)
        lines.sort(key=lambda t: (rank[(t[0], t[1])], t[2], t[3]))
        for line in lines:
            out.write(line[4])
        if args.apply_fixes and edits:
            new_text = text
            for s, e, rep_text in sorted(edits, key=lambda t: t[0], reverse=True):
                new_text = new_text[:s] + rep_text + new_text[e:]
            if new_text != text:
                try:
                    with open(full, "wb") as f:
                        f.write(new_text.encode(args.encoding))
                except (OSError, UnicodeEncodeError) as ex:
                    print(f"error: cannot write {rel}: {ex}", file=sys.stderr)
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
