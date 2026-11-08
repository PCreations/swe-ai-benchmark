#!/usr/bin/env python3
"""Command-line code searcher for Python/JavaScript/C++/Rust/Java/Go/Haskell codebases."""
import argparse
import bisect
import codecs
import json
import os
import re
import sys

import pattern_match
import selectors_map

SUPPORTED_LANGUAGES = {"python", "javascript", "cpp", "rust", "java", "go", "haskell"}
EXTENSIONS = {
    ".py": "python",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp",
    ".hh": "cpp", ".hpp": "cpp", ".hxx": "cpp",
    ".rs": "rust",
    ".java": "java",
    ".go": "go",
    ".hs": "haskell", ".lhs": "haskell",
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
        if kind not in ("exact", "regex", "pattern", "selector"):
            raise RuleError("rule %r: 'kind' must be 'exact', 'regex', 'pattern' or 'selector'" % rid)
        selector = None
        if kind == "selector":
            selector = raw.get("selector")
            if not isinstance(selector, str) or selector not in selectors_map.SELECTOR_SET:
                raise RuleError("rule %r: invalid 'selector'" % rid)
            pattern = raw.get("pattern")
        else:
            pattern = raw.get("pattern")
            if not isinstance(pattern, str) or not pattern:
                raise RuleError("rule %r: 'pattern' must be a non-empty string" % rid)
        fix = None
        if "fix" in raw:
            fx = raw["fix"]
            if not isinstance(fx, dict):
                raise RuleError("rule %r: 'fix' must be an object" % rid)
            if fx.get("kind") != "replace":
                raise RuleError("rule %r: 'fix.kind' must be 'replace'" % rid)
            tmpl = fx.get("template")
            if not isinstance(tmpl, str):
                raise RuleError("rule %r: 'fix.template' must be a string" % rid)
            fix = {"kind": "replace", "template": tmpl}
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
            "selector": selector,
            "fix": fix,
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
    """Return (normalized_text, raw_text, norm_to_raw_offsets) or None."""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
        raw = data.decode(encoding)
    except (OSError, UnicodeDecodeError, LookupError):
        return None
    start = 1 if raw.startswith("\ufeff") else 0
    if "\r" not in raw:
        text = raw[start:]
        return text, raw, (lambda off, _s=start: off + _s)
    out = []
    offs = []
    i = start
    n = len(raw)
    while i < n:
        ch = raw[i]
        offs.append(i)
        if ch == "\r":
            out.append("\n")
            i += 2 if (i + 1 < n and raw[i + 1] == "\n") else 1
        else:
            out.append(ch)
            i += 1
    offs.append(n)
    return "".join(out), raw, (lambda off, _o=offs: _o[off])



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


FIX_PH_RE = re.compile(r"\$(\$|[A-Za-z_][A-Za-z0-9_]*)")


def expand_template(template, match_text, caps):
    def repl(m):
        name = m.group(1)
        if name == "$":
            return "$"
        if name == "MATCH":
            return match_text
        key = "$" + name
        if caps and key in caps:
            return caps[key]["text"]
        return m.group(0)

    return FIX_PH_RE.sub(repl, template)


def dump(rec):
    return json.dumps(rec, ensure_ascii=False, separators=(",", ":"))


def collect_matches(rules, lang, text):
    matches = []
    src_state = {}

    def ensure_tree():
        if not src_state:
            src_bytes = text.encode("utf-8")
            src_state["bytes"] = src_bytes
            src_state["tree"] = pattern_match.build_source_tree(lang, src_bytes)
            src_state["b2c"] = pattern_match.make_byte_to_char(text)
        return src_state

    for rule in rules:
        if rule["kind"] == "pattern":
            pnodes = get_pattern(rule, lang)
            if pnodes is None:
                continue
            st = ensure_tree()
            b2c = st["b2c"]
            for bs, be, binds in pattern_match.find_pattern_matches(
                    pnodes, st["tree"], st["bytes"]):
                caps = {}
                for name in sorted(binds):
                    t, ranges = binds[name]
                    caps[name] = {
                        "text": t.decode("utf-8", "replace"),
                        "ranges": [(b2c(rs), b2c(re_)) for rs, re_ in sorted(ranges)],
                    }
                matches.append((b2c(bs), b2c(be), rule, caps))
        elif rule["kind"] == "selector":
            st = ensure_tree()
            if "ts_tree" not in st:
                st["ts_tree"] = pattern_match.get_parser(lang).parse(st["bytes"])
            b2c = st["b2c"]
            for bs, be in selectors_map.find_selector_matches(
                    rule["selector"], lang, st["bytes"], st["ts_tree"]):
                matches.append((b2c(bs), b2c(be), rule, None))
        else:
            for s, e in find_spans(rule, text):
                matches.append((s, e, rule, None))
    # Stable sort: keeps generation (pre-order) order for ties.
    matches.sort(key=lambda m: (m[0], m[2]["id"]))
    return matches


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

    fix_mode = "dry" if args.dry_run else ("apply" if args.apply_fixes else None)
    out = sys.stdout
    for rel, full, lang in iter_files(args.root_dir):
        applicable = [r for r in rules if lang in r["languages"]]
        if not applicable:
            continue
        loaded = read_text(full, args.encoding)
        if loaded is None:
            continue
        text, raw, to_raw = loaded
        locate = make_locator(text)
        matches = collect_matches(applicable, lang, text)

        lines = []  # (start, rule_id, kind_order, seq, json)
        edits = []
        applied_ranges = []
        seq = 0
        for s, e, rule, caps in matches:
            rid = rule["id"]
            rec = {
                "rule_id": rid,
                "file": rel,
                "language": lang,
                "start": locate(s),
                "end": locate(e),
                "match": text[s:e],
            }
            if caps is not None:
                rec["captures"] = {
                    k: {"text": v["text"],
                        "ranges": [{"start": locate(a), "end": locate(b)} for a, b in v["ranges"]]}
                    for k, v in caps.items()
                }
            lines.append((s, rid, 0, seq, dump(rec)))
            seq += 1
            if fix_mode is None or rule["fix"] is None:
                continue
            replacement = expand_template(rule["fix"]["template"], text[s:e], caps)
            applied = False
            reason = None
            if fix_mode == "apply":
                overlap = any(s < pe and ps < e or (s == e == ps) for ps, pe in applied_ranges)
                if overlap:
                    reason = "overlap"
                else:
                    applied = True
                    applied_ranges.append((s, e))
                    edits.append((s, e, replacement))
            frec = {
                "event": "fix",
                "rule_id": rid,
                "file": rel,
                "language": lang,
                "start": rec["start"],
                "end": rec["end"],
                "replacement": replacement,
                "applied": applied,
                "skipped_reason": reason,
            }
            lines.append((s, rid, 1, seq, dump(frec)))
            seq += 1

        if edits:
            new_raw = raw
            for s, e, rep in sorted(edits, key=lambda x: x[0], reverse=True):
                rs, re_ = to_raw(s), to_raw(e)
                new_raw = new_raw[:rs] + rep + new_raw[re_:]
            try:
                with open(full, "wb") as fh:
                    fh.write(new_raw.encode(args.encoding))
            except (OSError, UnicodeEncodeError) as exc:
                sys.stderr.write("error: cannot write %s: %s\n" % (full, exc))

        lines.sort(key=lambda l: (l[0], l[1], l[2], l[3]))
        for l in lines:
            out.write(l[4] + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
