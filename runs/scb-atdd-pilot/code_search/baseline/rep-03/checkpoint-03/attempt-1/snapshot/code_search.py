#!/usr/bin/env python3
"""Simple code searcher for Python, JavaScript and C++ codebases."""
import argparse
import bisect
import codecs
import json
import os
import re
import sys

SUPPORTED_LANGUAGES = {"python", "javascript", "cpp"}
EXT_TO_LANG = {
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
            raise RuleError("rule #%d is not an object" % i)
        rid = r.get("id")
        if not isinstance(rid, str) or not rid:
            raise RuleError("rule #%d: 'id' must be a non-empty string" % i)
        if rid in seen:
            raise RuleError("duplicate rule id: %s" % rid)
        seen.add(rid)
        kind = r.get("kind")
        if kind not in ("exact", "regex", "pattern"):
            raise RuleError("rule %s: invalid kind %r" % (rid, kind))
        pattern = r.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise RuleError("rule %s: 'pattern' must be a non-empty string" % rid)
        langs = r.get("languages", sorted(SUPPORTED_LANGUAGES))
        if (not isinstance(langs, list)
                or not all(isinstance(l, str) for l in langs)
                or any(l not in SUPPORTED_LANGUAGES for l in langs)):
            raise RuleError("rule %s: invalid languages" % rid)
        compiled = None
        if kind == "regex":
            flags_list = r.get("regex_flags", [])
            if flags_list is None:
                flags_list = []
            if not isinstance(flags_list, list):
                raise RuleError("rule %s: regex_flags must be an array" % rid)
            flags = 0
            for fl in flags_list:
                if fl not in FLAG_MAP:
                    raise RuleError("rule %s: invalid regex flag %r" % (rid, fl))
                flags |= FLAG_MAP[fl]
            try:
                compiled = re.compile(pattern, flags)
            except re.error as e:
                raise RuleError("rule %s: invalid regex: %s" % (rid, e))
        elif "regex_flags" in r and r["regex_flags"] not in (None, []):
            raise RuleError("rule %s: regex_flags only allowed for regex rules" % rid)
        variants = None
        if kind == "pattern":
            import pattern_match
            variants = {}
            for lg in langs:
                v = pattern_match.compile_pattern(pattern, lg)
                if v:
                    variants[lg] = v
            if not variants:
                raise RuleError("rule %s: pattern cannot be parsed" % rid)
        rules.append({
            "id": rid,
            "variants": variants,
            "kind": kind,
            "pattern": pattern,
            "languages": set(langs),
            "regex": compiled,
        })
    return rules


def iter_files(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in filenames:
            ext = os.path.splitext(name)[1]
            lang = EXT_TO_LANG.get(ext)
            if lang is None:
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            yield full, rel, lang


def find_spans(rule, text):
    if rule["kind"] == "exact":
        pat = rule["pattern"]
        n = len(pat)
        idx = text.find(pat)
        while idx != -1:
            yield idx, idx + n
            idx = text.find(pat, idx + n)
    else:
        for m in rule["regex"].finditer(text):
            if m.end() == m.start():
                continue
            yield m.start(), m.end()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Code searcher")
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
        sys.stderr.write("error: root_dir is not a directory\n")
        return 2
    try:
        rules = load_rules(args.rules)
    except RuleError as e:
        sys.stderr.write("error: %s\n" % e)
        return 2

    results = []
    for full, rel, lang in iter_files(args.root_dir):
        applicable = [r for r in rules if lang in r["languages"]]
        if not applicable:
            continue
        try:
            with open(full, "rb") as f:
                raw = f.read()
            text = raw.decode(args.encoding)
        except (OSError, UnicodeError, LookupError):
            continue
        line_starts = [0]
        for m in re.finditer("\n", text):
            line_starts.append(m.end())

        def pos(offset):
            li = bisect.bisect_right(line_starts, offset) - 1
            return li + 1, offset - line_starts[li] + 1

        tree = None
        bsrc = None
        b2c = None
        for rule in applicable:
            if rule["kind"] == "pattern":
                variants = rule["variants"].get(lang)
                if not variants:
                    continue
                import pattern_match
                if tree is None:
                    bsrc = text.encode("utf-8")
                    tree = pattern_match.get_parser(lang).parse(bsrc)
                    if len(bsrc) != len(text):
                        b2c = [0] * (len(bsrc) + 1)
                        bi = 0
                        for ci, ch in enumerate(text):
                            n = len(ch.encode("utf-8"))
                            for k in range(n):
                                b2c[bi + k] = ci
                            bi += n
                        b2c[bi] = len(text)

                def cpos(boff):
                    return pos(b2c[boff] if b2c is not None else boff)

                def rng(node):
                    sl_, sc_ = cpos(node.start_byte)
                    el_, ec_ = cpos(node.end_byte)
                    return {"start": {"line": sl_, "col": sc_},
                            "end": {"line": el_, "col": ec_}}

                for node, bnd in pattern_match.find_matches(variants, tree, bsrc):
                    r = rng(node)
                    caps = {}
                    for name in sorted(bnd):
                        btxt, nodes = bnd[name]
                        caps[name] = {
                            "text": btxt.decode("utf-8"),
                            "ranges": [rng(x) for x in sorted(nodes, key=lambda x: x.start_byte)],
                        }
                    results.append((rel, r["start"]["line"], r["start"]["col"],
                                    r["end"]["line"], r["end"]["col"], rule["id"], {
                        "rule_id": rule["id"],
                        "file": rel,
                        "language": lang,
                        "start": r["start"],
                        "end": r["end"],
                        "match": bsrc[node.start_byte:node.end_byte].decode("utf-8"),
                        "captures": caps,
                    }))
                continue
            for s, e in find_spans(rule, text):
                sl, sc = pos(s)
                el, ec = pos(e)
                results.append((rel, sl, sc, el, ec, rule["id"], {
                    "rule_id": rule["id"],
                    "file": rel,
                    "language": lang,
                    "start": {"line": sl, "col": sc},
                    "end": {"line": el, "col": ec},
                    "match": text[s:e],
                }))

    results.sort(key=lambda t: t[:6])
    out = sys.stdout
    for item in results:
        out.write(json.dumps(item[6], ensure_ascii=False, separators=(",", ":")) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sys.exit(main())
