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
        raise RuleError(f"cannot read rules file: {e}")
    if not isinstance(data, list):
        raise RuleError("rules file must contain a JSON array")
    rules = []
    seen = set()
    for i, r in enumerate(data):
        if not isinstance(r, dict):
            raise RuleError(f"rule #{i} is not an object")
        rid = r.get("id")
        if not isinstance(rid, str) or not rid:
            raise RuleError(f"rule #{i}: 'id' must be a non-empty string")
        if rid in seen:
            raise RuleError(f"duplicate rule id: {rid}")
        seen.add(rid)
        kind = r.get("kind")
        if kind not in ("exact", "regex", "pattern"):
            raise RuleError(f"rule {rid}: 'kind' must be 'exact', 'regex' or 'pattern'")
        pattern = r.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise RuleError(f"rule {rid}: 'pattern' must be a non-empty string")
        langs = r.get("languages", sorted(SUPPORTED_LANGS))
        if not isinstance(langs, list) or not all(isinstance(x, str) for x in langs):
            raise RuleError(f"rule {rid}: 'languages' must be an array of strings")
        for lang in langs:
            if lang not in SUPPORTED_LANGS:
                raise RuleError(f"rule {rid}: unsupported language {lang!r}")
        compiled = None
        if kind == "regex":
            flags_list = r.get("regex_flags", [])
            if flags_list is None:
                flags_list = []
            if not isinstance(flags_list, list):
                raise RuleError(f"rule {rid}: 'regex_flags' must be an array")
            flags = 0
            for fl in flags_list:
                if fl not in FLAG_MAP:
                    raise RuleError(f"rule {rid}: invalid regex flag {fl!r}")
                flags |= FLAG_MAP[fl]
            try:
                compiled = re.compile(pattern, flags)
            except re.error as e:
                raise RuleError(f"rule {rid}: invalid regex: {e}")
        elif "regex_flags" in r:
            raise RuleError(f"rule {rid}: 'regex_flags' only allowed for regex rules")
        cands = None
        if kind == "pattern":
            from pattern_match import compile_pattern
            cands = {}
            for lang in langs:
                try:
                    c = compile_pattern(pattern, lang)
                except Exception:
                    c = []
                if c:
                    cands[lang] = c
            if not cands:
                raise RuleError(f"rule {rid}: pattern is not valid code in any target language")
        rules.append({
            "id": rid,
            "kind": kind,
            "pattern": pattern,
            "languages": set(langs),
            "regex": compiled,
            "cands": cands,
        })
    return rules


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
        n = len(pat)
        i = text.find(pat)
        while i != -1:
            yield i, i + n, pat
            i = text.find(pat, i + n)
    else:
        for m in rule["regex"].finditer(text):
            s, e = m.span()
            if s == e:
                continue
            yield s, e, m.group(0)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Search code with rules.")
    ap.add_argument("root_dir")
    ap.add_argument("--rules", required=True)
    ap.add_argument("--encoding", default="utf-8")
    args = ap.parse_args(argv)

    try:
        rules = load_rules(args.rules)
    except RuleError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if not os.path.isdir(args.root_dir):
        print(f"error: not a directory: {args.root_dir}", file=sys.stderr)
        return 2
    try:
        "".encode(args.encoding)
    except LookupError:
        print(f"error: unknown encoding: {args.encoding}", file=sys.stderr)
        return 2

    out = sys.stdout
    has_pattern = any(r["kind"] == "pattern" for r in rules)

    def find_matches_cached(cands, src):
        from pattern_match import find_matches
        return find_matches(cands, src)

    for rel, full, lang in iter_files(args.root_dir):
        try:
            with open(full, "r", encoding=args.encoding) as f:
                text = f.read()
        except (UnicodeDecodeError, UnicodeError, OSError):
            continue
        line_starts = [0]
        for m in re.finditer("\n", text):
            line_starts.append(m.end())

        def pos(off):
            li = bisect.bisect_right(line_starts, off) - 1
            return {"line": li + 1, "col": off - line_starts[li] + 1}

        matches = []
        src = None
        for rule in rules:
            if lang not in rule["languages"]:
                continue
            if rule["kind"] == "pattern":
                cands = rule["cands"].get(lang)
                if not cands:
                    continue
                if src is None:
                    from pattern_match import Source
                    src = Source(text, lang)
                for bs, be, binds in find_matches_cached(cands, src):
                    s, e = src.c(bs), src.c(be)
                    caps = {}
                    for name in sorted(binds):
                        nodes = sorted(binds[name], key=lambda n: n.start_byte)
                        caps[name] = {
                            "text": src.node_text(nodes[0]),
                            "ranges": [{"start": pos(src.c(n.start_byte)),
                                        "end": pos(src.c(n.end_byte))} for n in nodes],
                        }
                    matches.append((s, e, rule["id"], text[s:e], caps))
            else:
                for s, e, txt in find_spans(rule, text):
                    matches.append((s, e, rule["id"], txt, None))
        if has_pattern:
            matches.sort(key=lambda t: (t[0], t[1], t[2]))
        else:
            matches.sort(key=lambda t: (t[0], t[2]))
        for s, e, rid, txt, caps in matches:
            obj = {
                "rule_id": rid,
                "file": rel,
                "language": lang,
                "start": pos(s),
                "end": pos(e),
                "match": txt,
            }
            if caps is not None:
                obj["captures"] = caps
            out.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
