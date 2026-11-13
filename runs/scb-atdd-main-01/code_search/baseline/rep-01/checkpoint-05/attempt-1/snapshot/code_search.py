#!/usr/bin/env python3
"""Simple code searcher for Python/JavaScript/C++ codebases (exact and regex rules)."""
import argparse
import bisect
import json
import os
import re
import sys

from selectors_map import SELECTOR_SET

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
        raise RuleError("cannot read rules file: %s" % e)
    if not isinstance(data, list):
        raise RuleError("rules file must contain a JSON array")
    rules = []
    seen = set()
    for i, r in enumerate(data):
        if not isinstance(r, dict):
            raise RuleError("rule %d is not an object" % i)
        rid = r.get("id")
        if not isinstance(rid, str) or not rid:
            raise RuleError("rule %d: 'id' must be a non-empty string" % i)
        if rid in seen:
            raise RuleError("duplicate rule id: %s" % rid)
        seen.add(rid)
        kind = r.get("kind")
        if kind not in ("exact", "regex", "pattern", "selector"):
            raise RuleError("rule %s: invalid kind" % rid)
        langs = r.get("languages", sorted(SUPPORTED_LANGS))
        if not isinstance(langs, list) or not all(isinstance(x, str) for x in langs):
            raise RuleError("rule %s: 'languages' must be an array of strings" % rid)
        if any(x not in SUPPORTED_LANGS for x in langs):
            raise RuleError("rule %s: unsupported language" % rid)
        fix = parse_fix(r, rid)
        flags_val = r.get("regex_flags")
        if kind == "selector":
            sel = r.get("selector")
            if not isinstance(sel, str) or sel not in SELECTOR_SET:
                raise RuleError("rule %s: invalid 'selector'" % rid)
            if flags_val is not None:
                raise RuleError("rule %s: 'regex_flags' only allowed for regex rules" % rid)
            rules.append({"id": rid, "kind": "selector", "selector": sel,
                          "languages": set(langs), "fix": fix})
            continue
        pattern = r.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise RuleError("rule %s: 'pattern' must be a non-empty string" % rid)
        if kind == "pattern":
            if flags_val is not None:
                raise RuleError("rule %s: 'regex_flags' only allowed for regex rules" % rid)
            rules.append({"id": rid, "kind": "pattern", "pattern": pattern,
                          "languages": set(langs), "compiled": {}, "fix": fix})
            continue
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
                compiled = re.compile(pattern, flags)
            except re.error as e:
                raise RuleError("rule %s: invalid regex: %s" % (rid, e))
        else:
            if flags_val is not None:
                raise RuleError("rule %s: 'regex_flags' only allowed for regex rules" % rid)
            compiled = re.compile(re.escape(pattern))
        rules.append({"id": rid, "kind": kind, "regex": compiled, "languages": set(langs),
                      "fix": fix})
    return rules


def parse_fix(r, rid):
    if "fix" not in r:
        return None
    fix = r["fix"]
    if fix is None:
        return None
    if not isinstance(fix, dict):
        raise RuleError("rule %s: 'fix' must be an object" % rid)
    if fix.get("kind") != "replace":
        raise RuleError("rule %s: fix.kind must be 'replace'" % rid)
    tmpl = fix.get("template")
    if not isinstance(tmpl, str):
        raise RuleError("rule %s: fix.template must be a string" % rid)
    return {"kind": "replace", "template": tmpl}


TEMPLATE_TOKEN = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)")


def expand_template(tmpl, match_text, captures):
    def repl(m):
        if m.group(0) == "$$":
            return "$"
        name = m.group(1)
        if name == "MATCH":
            return match_text
        key = "$" + name
        if key in captures:
            return captures[key]
        return m.group(0)
    return TEMPLATE_TOKEN.sub(repl, tmpl)


def iter_files(root):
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
            yield full, rel, lang


def scan_text(text, rules, rel, lang):
    line_starts = [0]
    for m in re.finditer("\n", text):
        line_starts.append(m.end())

    def pos(off):
        ln = bisect.bisect_right(line_starts, off) - 1
        return {"line": ln + 1, "col": off - line_starts[ln] + 1}

    results = []
    source = None

    def add(rule, sc, ec, caps=None, cap_texts=None):
        res = {
            "rule_id": rule["id"],
            "file": rel,
            "language": lang,
            "start": pos(sc),
            "end": pos(ec),
            "match": text[sc:ec],
        }
        if caps is not None:
            res["captures"] = caps
        res["_range"] = (sc, ec)
        if rule.get("fix") is not None:
            res["_replacement"] = expand_template(rule["fix"]["template"], text[sc:ec],
                                                  cap_texts or {})
        results.append(res)

    for rule in rules:
        if lang not in rule["languages"]:
            continue
        if rule["kind"] == "selector":
            import pattern_match
            import selectors_map
            if source is None:
                source = pattern_match.Source(text, lang)
            for sb, eb in selectors_map.find_nodes(source, rule["selector"], lang):
                sc, ec = source.char(sb), source.char(eb)
                while ec > sc and text[ec - 1] in " \t\r\n":
                    ec -= 1
                if ec > sc:
                    add(rule, sc, ec)
            continue
        if rule["kind"] == "pattern":
            import pattern_match
            if lang not in rule["compiled"]:
                rule["compiled"][lang] = pattern_match.compile_pattern(rule["pattern"], lang)
            compiled = rule["compiled"][lang]
            if not compiled:
                continue
            if source is None:
                source = pattern_match.Source(text, lang)
            for sb, eb, binds in pattern_match.find_matches(source, compiled):
                sc, ec = source.char(sb), source.char(eb)
                caps = {}
                for name in sorted(binds):
                    txt, rngs = binds[name]
                    caps[name] = {"text": txt, "ranges": [
                        {"start": pos(source.char(a)), "end": pos(source.char(z))}
                        for a, z in rngs]}
                add(rule, sc, ec, caps, {k: v[0] for k, v in binds.items()})
            continue
        for m in rule["regex"].finditer(text):
            if m.end() == m.start():
                continue
            groups = {}
            if rule["kind"] == "regex":
                for gname, gval in m.groupdict().items():
                    if gval is not None:
                        groups["$" + gname] = gval
            add(rule, m.start(), m.end(), None, groups)
    return results


def _match_key(r):
    return (r["file"], r["start"]["line"], r["start"]["col"],
            r["end"]["line"], r["end"]["col"], r["rule_id"])


def main(argv=None):
    p = argparse.ArgumentParser(description="Search Python, JavaScript and C++ code with rules.")
    p.add_argument("root_dir")
    p.add_argument("--rules", required=True)
    p.add_argument("--encoding", default="utf-8")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply-fixes", action="store_true")
    args = p.parse_args(argv)

    if not os.path.isdir(args.root_dir):
        print("error: root_dir is not a directory: %s" % args.root_dir, file=sys.stderr)
        return 2
    try:
        "".encode(args.encoding)
    except LookupError:
        print("error: unknown encoding: %s" % args.encoding, file=sys.stderr)
        return 2
    try:
        rules = load_rules(args.rules)
    except RuleError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2

    fix_mode = args.dry_run or args.apply_fixes
    lines = []  # (sort_key, order, obj)
    for full, rel, lang in iter_files(args.root_dir):
        try:
            with open(full, "r", encoding=args.encoding) as f:
                text = f.read()
        except (UnicodeDecodeError, UnicodeError, OSError):
            continue
        results = scan_text(text, rules, rel, lang)
        fixes = []
        for r in results:
            rng = r.pop("_range")
            repl = r.pop("_replacement", None)
            lines.append((_match_key(r), 0, r))
            if fix_mode and repl is not None:
                fixes.append((rng, repl, r))
        if not fix_mode or not fixes:
            continue
        # conflict resolution order: start, rule_id (then end)
        fixes.sort(key=lambda x: (x[0][0], x[2]["rule_id"], x[0][1]))
        applied = []
        last_end = -1
        for (sc, ec), repl, r in fixes:
            obj = {
                "event": "fix",
                "rule_id": r["rule_id"],
                "file": r["file"],
                "language": r["language"],
                "start": r["start"],
                "end": r["end"],
                "replacement": repl,
                "applied": False,
                "skipped_reason": None,
            }
            if args.apply_fixes:
                if applied and sc < last_end:
                    obj["skipped_reason"] = "overlap"
                else:
                    obj["applied"] = True
                    applied.append((sc, ec, repl))
                    last_end = max(last_end, ec)
            lines.append((_match_key(r), 1, obj))
        if args.apply_fixes and applied:
            new_text = text
            for sc, ec, repl in sorted(applied, reverse=True):
                new_text = new_text[:sc] + repl + new_text[ec:]
            try:
                with open(full, "rb") as f:
                    raw = f.read()
                crlf = b"\r\n" in raw
                with open(full, "w", encoding=args.encoding,
                          newline="\r\n" if crlf else "\n") as f:
                    f.write(new_text)
            except OSError as e:
                print("error: cannot write %s: %s" % (rel, e), file=sys.stderr)

    lines.sort(key=lambda x: (x[0], x[1]))
    out = sys.stdout
    for _, _, obj in lines:
        out.write(json.dumps(obj, ensure_ascii=False) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
