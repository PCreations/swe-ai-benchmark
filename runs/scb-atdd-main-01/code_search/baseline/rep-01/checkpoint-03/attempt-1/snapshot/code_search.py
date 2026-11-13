#!/usr/bin/env python3
"""Simple code searcher for Python/JavaScript/C++ codebases (exact and regex rules)."""
import argparse
import bisect
import json
import os
import re
import sys

LANG_EXT = {
    ".py": "python",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp",
    ".hh": "cpp", ".hpp": "cpp", ".hxx": "cpp",
}
SUPPORTED_LANGS = {"python", "javascript", "cpp"}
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
        if kind not in ("exact", "regex", "pattern"):
            raise RuleError("rule %s: invalid kind" % rid)
        pattern = r.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise RuleError("rule %s: 'pattern' must be a non-empty string" % rid)
        langs = r.get("languages", sorted(SUPPORTED_LANGS))
        if not isinstance(langs, list) or not all(isinstance(x, str) for x in langs):
            raise RuleError("rule %s: 'languages' must be an array of strings" % rid)
        if any(x not in SUPPORTED_LANGS for x in langs):
            raise RuleError("rule %s: unsupported language" % rid)
        flags_val = r.get("regex_flags")
        if kind == "pattern":
            if flags_val is not None:
                raise RuleError("rule %s: 'regex_flags' only allowed for regex rules" % rid)
            rules.append({"id": rid, "kind": "pattern", "pattern": pattern,
                          "languages": set(langs), "compiled": {}})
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
        rules.append({"id": rid, "kind": kind, "regex": compiled, "languages": set(langs)})
    return rules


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
    for rule in rules:
        if lang not in rule["languages"]:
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
                results.append({
                    "rule_id": rule["id"],
                    "file": rel,
                    "language": lang,
                    "start": pos(sc),
                    "end": pos(ec),
                    "match": text[sc:ec],
                    "captures": caps,
                })
            continue
        for m in rule["regex"].finditer(text):
            if m.end() == m.start():
                continue
            results.append({
                "rule_id": rule["id"],
                "file": rel,
                "language": lang,
                "start": pos(m.start()),
                "end": pos(m.end()),
                "match": m.group(0),
            })
    return results


def main(argv=None):
    p = argparse.ArgumentParser(description="Search Python, JavaScript and C++ code with rules.")
    p.add_argument("root_dir")
    p.add_argument("--rules", required=True)
    p.add_argument("--encoding", default="utf-8")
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

    results = []
    for full, rel, lang in iter_files(args.root_dir):
        try:
            with open(full, "r", encoding=args.encoding) as f:
                text = f.read()
        except (UnicodeDecodeError, UnicodeError, OSError):
            continue
        results.extend(scan_text(text, rules, rel, lang))

    results.sort(key=lambda r: (r["file"], r["start"]["line"], r["start"]["col"],
                                r["end"]["line"], r["end"]["col"], r["rule_id"]))
    out = sys.stdout
    for r in results:
        out.write(json.dumps(r, ensure_ascii=False) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
