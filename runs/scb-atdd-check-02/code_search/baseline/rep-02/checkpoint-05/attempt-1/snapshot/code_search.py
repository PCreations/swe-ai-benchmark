#!/usr/bin/env python3
"""Simple code searcher for Python codebases (exact and regex rules)."""
import argparse
import bisect
import codecs
import json
import os
import re
import sys

import pattern_match
import selectors_ast

SUPPORTED_LANGUAGES = {"python", "javascript", "cpp", "rust", "java", "go", "haskell"}
EXT_TO_LANG = {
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
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise RuleError(f"cannot read rules file: {e}")
    if not isinstance(data, list):
        raise RuleError("rules file must contain a JSON array")
    rules = []
    seen = set()
    for idx, r in enumerate(data):
        if not isinstance(r, dict):
            raise RuleError(f"rule #{idx} is not an object")
        rid = r.get("id")
        if not isinstance(rid, str) or not rid:
            raise RuleError(f"rule #{idx}: 'id' must be a non-empty string")
        if rid in seen:
            raise RuleError(f"duplicate rule id: {rid}")
        seen.add(rid)
        kind = r.get("kind")
        if kind not in ("exact", "regex", "pattern", "selector"):
            raise RuleError(
                f"rule {rid}: 'kind' must be 'exact', 'regex', 'pattern' or 'selector'")
        selector = None
        pattern = r.get("pattern")
        if kind == "selector":
            selector = r.get("selector")
            if not isinstance(selector, str) or selector not in selectors_ast.SELECTOR_SET:
                raise RuleError(f"rule {rid}: invalid 'selector' {selector!r}")
        elif not isinstance(pattern, str) or not pattern:
            raise RuleError(f"rule {rid}: 'pattern' must be a non-empty string")
        langs = r.get("languages", sorted(SUPPORTED_LANGUAGES))
        if not isinstance(langs, list) or not all(isinstance(l, str) for l in langs):
            raise RuleError(f"rule {rid}: 'languages' must be an array of strings")
        for l in langs:
            if l not in SUPPORTED_LANGUAGES:
                raise RuleError(f"rule {rid}: unsupported language {l!r}")
        flags_val = r.get("regex_flags")
        compiled = None
        if kind == "regex":
            flags = 0
            if flags_val is not None:
                if not isinstance(flags_val, list):
                    raise RuleError(f"rule {rid}: 'regex_flags' must be an array")
                for fl in flags_val:
                    if fl not in FLAG_MAP:
                        raise RuleError(f"rule {rid}: invalid regex flag {fl!r}")
                    flags |= FLAG_MAP[fl]
            try:
                compiled = re.compile(pattern, flags)
            except re.error as e:
                raise RuleError(f"rule {rid}: invalid regex: {e}")
        elif flags_val is not None:
            raise RuleError(f"rule {rid}: 'regex_flags' only allowed for regex rules")
        compiled_pat = {}
        if kind == "pattern":
            errors = []
            for l in langs:
                try:
                    compiled_pat[l] = pattern_match.compile_pattern(pattern, l)
                except pattern_match.PatternError as e:
                    errors.append(str(e))
            if not compiled_pat:
                raise RuleError(
                    f"rule {rid}: invalid pattern: {'; '.join(errors) or 'no languages'}")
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
        sel_match = {}
        if kind == "selector":
            for l in langs:
                m = selectors_ast.make_matcher(selector, l)
                if m is not None:
                    sel_match[l] = m
        rules.append({"id": rid, "kind": kind, "pattern": pattern,
                      "languages": set(langs), "regex": compiled,
                      "compiled": compiled_pat, "selector": sel_match, "fix": fix})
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
            yield rel, full, lang


def find_spans(rule, text):
    if rule["kind"] == "exact":
        pat = rule["pattern"]
        n = len(pat)
        i = text.find(pat)
        while i != -1:
            yield i, i + n
            i = text.find(pat, i + n)
    else:
        for m in rule["regex"].finditer(text):
            if m.end() > m.start():
                yield m.start(), m.end()


def _parse_source(text, lang):
    src = text.encode("utf-8", "surrogatepass")
    tree = pattern_match.get_parser(lang).parse(src)
    if len(src) == len(text):
        def b2c(b):
            return b
    else:
        table = []
        for i, ch in enumerate(text):
            table.extend([i] * len(ch.encode("utf-8", "surrogatepass")))
        table.append(len(text))

        def b2c(b):
            return table[b]
    return src, tree.root_node, b2c


TEMPLATE_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)")


def expand_template(tmpl, match_text, captures):
    def repl(m):
        if m.group(0) == "$$":
            return "$"
        name = m.group(1)
        if name == "MATCH":
            return match_text
        cap = captures.get("$" + name)
        if cap is not None:
            return cap["text"]
        return m.group(0)
    return TEMPLATE_RE.sub(repl, tmpl)


def main(argv=None):
    p = argparse.ArgumentParser(description="Search source code with rules.")
    p.add_argument("root_dir")
    p.add_argument("--rules", required=True)
    p.add_argument("--encoding", default="utf-8")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply-fixes", action="store_true")
    args = p.parse_args(argv)

    try:
        codecs.lookup(args.encoding)
    except LookupError:
        print(f"error: unknown encoding {args.encoding!r}", file=sys.stderr)
        return 2
    if not os.path.isdir(args.root_dir):
        print(f"error: root_dir is not a directory: {args.root_dir}", file=sys.stderr)
        return 2
    try:
        rules = load_rules(args.rules)
    except RuleError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    fix_mode = args.dry_run or args.apply_fixes
    results = []
    seq = 0
    for rel, full, lang in iter_files(args.root_dir):
        try:
            with open(full, "rb") as f:
                raw = f.read()
            text = raw.decode(args.encoding)
        except (OSError, UnicodeDecodeError, LookupError):
            continue
        line_starts = [0]
        for m in re.finditer("\n", text):
            line_starts.append(m.end())

        def pos(offset):
            li = bisect.bisect_right(line_starts, offset) - 1
            return {"line": li + 1, "col": offset - line_starts[li] + 1}

        tree_info = None
        file_fixes = []
        for rule in rules:
            if lang not in rule["languages"]:
                continue
            spans = []  # (char_start, char_end, captures or None, end_key)
            if rule["kind"] in ("pattern", "selector"):
                if rule["kind"] == "pattern":
                    pseq = rule["compiled"].get(lang)
                else:
                    pseq = rule["selector"].get(lang)
                if pseq is None:
                    continue
                if tree_info is None:
                    tree_info = _parse_source(text, lang)
                src_bytes, root, b2c = tree_info
                if rule["kind"] == "pattern":
                    for bs, be, binds in pattern_match.find_matches(pseq, root, src_bytes):
                        s, e = b2c(bs), b2c(be)
                        caps = {}
                        for name in sorted("$" + n for n in binds):
                            ctext, rngs = binds[name[1:]]
                            caps[name] = {
                                "text": ctext.decode("utf-8", "surrogatepass"),
                                "ranges": [{"start": pos(b2c(a)), "end": pos(b2c(z))}
                                           for a, z in sorted(rngs)],
                            }
                        spans.append((s, e, caps, e))
                else:
                    for i, (bs, be) in enumerate(selectors_ast.find_nodes(pseq, root, src_bytes)):
                        spans.append((b2c(bs), b2c(be), None, i))
            else:
                for s, e in find_spans(rule, text):
                    spans.append((s, e, None, 0))
            for s, e, caps, tie in spans:
                sp, ep = pos(s), pos(e)
                seq += 1
                obj = {
                    "rule_id": rule["id"],
                    "file": rel,
                    "language": lang,
                    "start": sp,
                    "end": ep,
                    "match": text[s:e],
                }
                if caps is not None:
                    obj["captures"] = caps
                key = (rel, sp["line"], sp["col"], rule["id"])
                results.append((key + (0, tie, seq), obj))
                if fix_mode and rule["fix"] is not None:
                    fobj = {
                        "event": "fix",
                        "rule_id": rule["id"],
                        "file": rel,
                        "language": lang,
                        "start": sp,
                        "end": ep,
                        "replacement": expand_template(rule["fix"], text[s:e], caps or {}),
                        "applied": False,
                        "skipped_reason": None,
                    }
                    fkey = key + (1, tie, seq)
                    results.append((fkey, fobj))
                    file_fixes.append((fkey, s, e, fobj))

        if args.apply_fixes and file_fixes:
            file_fixes.sort(key=lambda x: x[0])
            accepted = []
            for _, s, e, fobj in file_fixes:
                conflict = False
                for a, z in accepted:
                    if (s < z and a < e) or (s == a and (s == e or a == z)) \
                            or (s == e and a < s < z) or (a == z and s < a < e):
                        conflict = True
                        break
                if conflict:
                    fobj["skipped_reason"] = "overlap"
                    continue
                fobj["applied"] = True
                accepted.append((s, e))
            if accepted:
                reps = sorted(((s, e, f["replacement"]) for _, s, e, f in file_fixes
                               if f["applied"]), key=lambda x: (x[0], x[1]))
                parts = []
                last = 0
                for s, e, rep in reps:
                    parts.append(text[last:s])
                    parts.append(rep)
                    last = e
                parts.append(text[last:])
                new_text = "".join(parts)
                try:
                    with open(full, "wb") as f:
                        f.write(new_text.encode(args.encoding, "surrogatepass"))
                except (OSError, UnicodeEncodeError) as ex:
                    print(f"error: cannot write {rel}: {ex}", file=sys.stderr)

    results.sort(key=lambda r: r[0])
    out = sys.stdout
    for _, obj in results:
        out.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
