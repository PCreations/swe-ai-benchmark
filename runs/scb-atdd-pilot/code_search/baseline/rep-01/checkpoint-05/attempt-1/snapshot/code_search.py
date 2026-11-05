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
            raise RuleError(f"rule #{i} is not an object")
        rid = r.get("id")
        if not isinstance(rid, str) or not rid:
            raise RuleError(f"rule #{i}: 'id' must be a non-empty string")
        if rid in seen:
            raise RuleError(f"duplicate rule id: {rid}")
        seen.add(rid)
        kind = r.get("kind")
        if kind not in ("exact", "regex", "pattern", "selector"):
            raise RuleError(f"rule {rid}: 'kind' must be 'exact', 'regex', 'pattern' or 'selector'")
        selector = None
        if kind == "selector":
            from node_selectors import SELECTOR_SET
            selector = r.get("selector")
            if not isinstance(selector, str) or selector not in SELECTOR_SET:
                raise RuleError(f"rule {rid}: invalid 'selector'")
            pattern = None
        else:
            pattern = r.get("pattern")
            if not isinstance(pattern, str) or not pattern:
                raise RuleError(f"rule {rid}: 'pattern' must be a non-empty string")
        fix = None
        if "fix" in r:
            fx = r["fix"]
            if not isinstance(fx, dict):
                raise RuleError(f"rule {rid}: 'fix' must be an object")
            if fx.get("kind") != "replace":
                raise RuleError(f"rule {rid}: 'fix.kind' must be 'replace'")
            tmpl = fx.get("template")
            if not isinstance(tmpl, str):
                raise RuleError(f"rule {rid}: 'fix.template' must be a string")
            fix = tmpl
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
            "selector": selector,
            "fix": fix,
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
            out.append((rel, full, lang, ext == ".lhs"))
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


TEMPLATE_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)")


def expand_template(tmpl, match_text, caps):
    def repl(m):
        if m.group(0) == "$$":
            return "$"
        name = m.group(1)
        if name == "MATCH":
            return match_text
        c = caps.get("$" + name) if caps else None
        if c is None:
            return m.group(0)
        return c["text"]
    return TEMPLATE_RE.sub(repl, tmpl)


def dumps(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Search code with rules.")
    ap.add_argument("root_dir")
    ap.add_argument("--rules", required=True)
    ap.add_argument("--encoding", default="utf-8")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply-fixes", action="store_true")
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
    fix_mode = args.dry_run or args.apply_fixes

    for rel, full, lang, literate in iter_files(args.root_dir):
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
            if rule["kind"] in ("pattern", "selector"):
                if rule["kind"] == "pattern":
                    cands = rule["cands"].get(lang)
                    if not cands:
                        continue
                if src is None:
                    from pattern_match import Source
                    src = Source(text, lang, literate=literate)
                if rule["kind"] == "selector":
                    from node_selectors import select_nodes
                    for n in select_nodes(src.tree.root_node, lang, rule["selector"]):
                        s, e = src.c(n.start_byte), src.c(n.end_byte)
                        while e > s and text[e - 1] in " \t\r\n":
                            e -= 1
                        matches.append((s, e, rule, text[s:e], None))
                    continue
                from pattern_match import find_matches
                for bs, be, binds in find_matches(cands, src):
                    s, e = src.c(bs), src.c(be)
                    caps = {}
                    for name in sorted(binds):
                        nodes = sorted(binds[name], key=lambda n: n.start_byte)
                        caps[name] = {
                            "text": src.node_text(nodes[0]),
                            "ranges": [{"start": pos(src.c(n.start_byte)),
                                        "end": pos(src.c(n.end_byte))} for n in nodes],
                        }
                    matches.append((s, e, rule, text[s:e], caps))
            else:
                for s, e, txt in find_spans(rule, text):
                    matches.append((s, e, rule, txt, None))
        # sort by start, then rule id; enclosing (longer) spans first on ties
        matches.sort(key=lambda t: (t[0], t[2]["id"], -t[1]))

        edits = []
        last_end = None
        taken = []
        for s, e, rule, txt, caps in matches:
            obj = {
                "rule_id": rule["id"],
                "file": rel,
                "language": lang,
                "start": pos(s),
                "end": pos(e),
                "match": txt,
            }
            if caps is not None:
                obj["captures"] = caps
            out.write(dumps(obj) + "\n")
            if not fix_mode or rule["fix"] is None:
                continue
            repl = expand_template(rule["fix"], txt, caps)
            overlap = any(s < te and ts < e or (s == e == ts == te) or
                          (s == e and ts < s < te) or (ts == te and s < ts < e)
                          for ts, te in taken)
            if not overlap:
                taken.append((s, e))
                edits.append((s, e, repl))
            fobj = {
                "event": "fix",
                "rule_id": rule["id"],
                "file": rel,
                "language": lang,
                "start": pos(s),
                "end": pos(e),
                "replacement": repl,
                "applied": bool(args.apply_fixes and not overlap),
                "skipped_reason": "overlap" if overlap else None,
            }
            out.write(dumps(fobj) + "\n")
        if args.apply_fixes and edits:
            try:
                with open(full, "r", encoding=args.encoding, newline="") as f:
                    raw = f.read()
                # map offsets of newline-normalized text onto raw text
                n2r = []
                i = 0
                while i < len(raw):
                    n2r.append(i)
                    i += 2 if raw.startswith("\r\n", i) else 1
                n2r.append(len(raw))
                new = raw
                for s, e, repl in sorted(edits, key=lambda t: t[0], reverse=True):
                    new = new[:n2r[s]] + repl + new[n2r[e]:]
                with open(full, "w", encoding=args.encoding, newline="") as f:
                    f.write(new)
            except OSError as ex:
                print(f"error: cannot write {rel}: {ex}", file=sys.stderr)
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
