#!/usr/bin/env python3
"""Simple code searcher for Python, JavaScript, C++, Rust, Java, Go and Haskell."""
import argparse
import bisect
import json
import os
import re
import sys
from functools import cmp_to_key

from pattern_match import (PatternError, compile_pattern, parser_available,
                           search_patterns)
from selector import ALLOWED_SET, search_selectors

LANG_EXTENSIONS = {
    "python": (".py",),
    "javascript": (".js", ".mjs", ".cjs"),
    "cpp": (".cc", ".cpp", ".cxx", ".c++", ".h", ".hh", ".hpp", ".hxx", ".h++",
            ".ipp", ".tpp", ".inl"),
    "rust": (".rs",),
    "java": (".java",),
    "go": (".go",),
    "haskell": (".hs", ".lhs"),
}
SUPPORTED_LANGUAGES = set(LANG_EXTENSIONS)
LANG_ALIASES = {"c++": "cpp", "js": "javascript", "py": "python", "rs": "rust",
                "golang": "go", "hs": "haskell"}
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
    for idx, rule in enumerate(data):
        if not isinstance(rule, dict):
            raise RuleError("rule #%d is not an object" % idx)
        rid = rule.get("id")
        if not isinstance(rid, str) or not rid:
            raise RuleError("rule #%d: 'id' must be a non-empty string" % idx)

        kind = rule.get("kind")
        if kind not in ("exact", "regex", "pattern", "selector"):
            raise RuleError("rule %r: 'kind' must be 'exact', 'regex', 'pattern' "
                            "or 'selector'" % rid)

        languages = rule.get("languages")
        if languages is None or languages == []:
            languages = sorted(SUPPORTED_LANGUAGES)
        if isinstance(languages, list):
            languages = [LANG_ALIASES.get(l.lower(), l.lower()) if isinstance(l, str) else l
                         for l in languages]
        if (not isinstance(languages, list)
                or not all(isinstance(l, str) for l in languages)
                or any(l not in SUPPORTED_LANGUAGES for l in languages)):
            raise RuleError("rule %r: invalid 'languages'" % rid)

        fix = None
        if "fix" in rule:
            fx = rule["fix"]
            if not isinstance(fx, dict) or fx.get("kind") != "replace" \
                    or not isinstance(fx.get("template"), str):
                raise RuleError("rule %r: invalid 'fix'" % rid)
            fix = fx["template"]
        mvars = set()
        if kind == "pattern" and isinstance(rule.get("pattern"), str):
            mvars = {"$" + m.group(1) for m in
                     re.finditer(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)", rule["pattern"])
                     if m.group(1)}

        if kind == "selector":
            sel = rule.get("selector")
            if not isinstance(sel, str) or sel not in ALLOWED_SET:
                raise RuleError("rule %r: invalid 'selector'" % rid)
            if "regex_flags" in rule:
                raise RuleError("rule %r: 'regex_flags' only allowed for regex rules" % rid)
            rules.append({"id": rid, "kind": "selector", "selector": sel,
                          "languages": set(languages), "fix": fix})
            continue

        pattern = rule.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise RuleError("rule %r: 'pattern' must be a non-empty string" % rid)

        flags = 0
        if "regex_flags" in rule:
            rflags = rule["regex_flags"]
            if kind != "regex":
                raise RuleError("rule %r: 'regex_flags' only allowed for regex rules" % rid)
            if not isinstance(rflags, list) or not all(
                    isinstance(f, str) and f in FLAG_MAP for f in rflags):
                raise RuleError("rule %r: invalid 'regex_flags'" % rid)
            for f in rflags:
                flags |= FLAG_MAP[f]

        if kind == "pattern":
            try:
                variants = compile_pattern(pattern, sorted(set(languages)))
            except PatternError as exc:
                raise RuleError("rule %r: invalid pattern: %s" % (rid, exc))
            except Exception as exc:  # parser unavailable etc.
                raise RuleError("rule %r: cannot compile pattern: %s" % (rid, exc))
            rules.append({"id": rid, "kind": "pattern", "variants": variants,
                          "languages": set(languages), "fix": fix,
                          "mvars": mvars})
            continue
        if kind == "regex":
            try:
                compiled = re.compile(pattern, flags)
            except re.error as exc:
                raise RuleError("rule %r: invalid regex: %s" % (rid, exc))
        else:
            compiled = re.compile(re.escape(pattern))

        rules.append({"id": rid, "kind": kind, "regex": compiled, "languages": set(languages),
                      "fix": fix})
    return rules


def iter_files(root):
    """Yield (relative posix path, absolute path) for all files under root."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in filenames:
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            out.append((rel, full))
    out.sort(key=lambda x: x[0])
    return out


def language_for(path):
    for lang, exts in LANG_EXTENSIONS.items():
        if path.lower().endswith(exts):
            return lang
    return None


_LHS_BEGIN = re.compile(rb"^\\begin\{code\}\s*$")
_LHS_END = re.compile(rb"^\\end\{code\}\s*$")


def unliterate(data):
    """Turn literate Haskell (bird tracks or \\begin{code} blocks) into plain
    Haskell source of identical byte length, blanking out prose."""
    lines = data.split(b"\n")
    latex = any(_LHS_BEGIN.match(l) for l in lines)
    out = []
    in_code = False
    for line in lines:
        if latex:
            if not in_code:
                if _LHS_BEGIN.match(line):
                    in_code = True
                out.append(b" " * len(line))
            elif _LHS_END.match(line):
                in_code = False
                out.append(b" " * len(line))
            else:
                out.append(line)
        elif line.startswith(b">"):
            out.append(b" " + line[1:])
        else:
            out.append(b" " * len(line))
    return b"\n".join(out)


def make_position(line_starts, offset):
    line_idx = bisect.bisect_right(line_starts, offset) - 1
    return {"line": line_idx + 1, "col": offset - line_starts[line_idx] + 1}


def search_file(rel, text, lang, rules):
    line_starts = [0]
    for m in re.finditer("\n", text):
        line_starts.append(m.end())
    results = []
    parse_data = None
    if rel.lower().endswith(".lhs"):
        parse_data = unliterate(text.encode("utf-8", "surrogatepass"))
    pat_rules = [(ri, r["variants"][lang]) for ri, r in enumerate(rules)
                 if r["kind"] == "pattern" and lang in r["variants"]]
    if pat_rules and parser_available(lang):
        def mk(off):
            return make_position(line_starts, off)
        for r in search_patterns(text, lang, pat_rules, mk, parse_data):
            results.append({
                "rule_id": rules[r["rule_id"]]["id"], "file": rel, "language": lang,
                "start": r["start"], "end": r["end"], "match": r["match"],
                "captures": r["captures"], "_ri": r["rule_id"],
            })
    sel_rules = [(ri, r["selector"]) for ri, r in enumerate(rules)
                 if r["kind"] == "selector" and lang in r["languages"]]
    if sel_rules and parser_available(lang):
        data = text.encode("utf-8", "surrogatepass")
        if len(data) == len(text):
            b2c = None
        else:
            b2c = [0] * (len(data) + 1)
            bi = 0
            for ci, ch in enumerate(text):
                n = len(ch.encode("utf-8", "surrogatepass"))
                for k in range(n):
                    b2c[bi + k] = ci
                bi += n
            b2c[bi] = len(text)

        def conv(b):
            return b if b2c is None else b2c[b]

        def mk2(off):
            return make_position(line_starts, off)
        for r in search_selectors(text, lang, sel_rules, mk2, conv, data,
                                  parse_data):
            results.append({
                "rule_id": rules[r["rule_id"]]["id"], "file": rel, "language": lang,
                "start": r["start"], "end": r["end"], "match": r["match"],
                "_ri": r["rule_id"],
            })
    for ri, rule in enumerate(rules):
        if rule["kind"] in ("pattern", "selector") or lang not in rule["languages"]:
            continue
        for m in rule["regex"].finditer(text):
            if m.end() == m.start():
                continue
            start = make_position(line_starts, m.start())
            end = make_position(line_starts, m.end())
            results.append({
                "rule_id": rule["id"],
                "file": rel,
                "language": lang,
                "start": start,
                "end": end,
                "match": m.group(0),
                "_ri": ri,
            })
    return results


def _cmp(a, b):
    return (a > b) - (a < b)


def compare_results(a, b):
    c = _cmp((a["file"], a["start"]["line"], a["start"]["col"]),
             (b["file"], b["start"]["line"], b["start"]["col"]))
    if c:
        return c
    ea = (a["end"]["line"], a["end"]["col"])
    eb = (b["end"]["line"], b["end"]["col"])
    return _cmp(a["rule_id"], b["rule_id"]) or _cmp(ea, eb)


TEMPLATE_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)")


def expand_template(template, match, mvars=()):
    caps = match.get("captures") or {}

    def sub(m):
        if m.group(0) == "$$":
            return "$"
        name = m.group(1)
        if name == "MATCH":
            return match["match"]
        cap = caps.get("$" + name)
        if cap is not None:
            return cap["text"]
        if "$" + name in mvars:
            return ""  # optional metavariable that did not bind
        return m.group(0)
    return TEMPLATE_RE.sub(sub, template)


def norm_to_orig(orig):
    """Map offsets in newline-normalized text to offsets in the original."""
    omap = []
    i, n = 0, len(orig)
    while i < n:
        omap.append(i)
        if orig[i] == "\r" and i + 1 < n and orig[i + 1] == "\n":
            i += 2
        else:
            i += 1
    omap.append(n)
    return omap


def fix_sort_key(r):
    return (r["file"], r["start"]["line"], r["start"]["col"], r["rule_id"])


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search code with rules.")
    parser.add_argument("root_dir")
    parser.add_argument("--rules", required=True)
    parser.add_argument("--encoding", default="utf-8")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true")
    group.add_argument("--apply-fixes", action="store_true")
    args = parser.parse_args(argv)

    if not os.path.isdir(args.root_dir):
        sys.stderr.write("error: root_dir is not a directory: %s\n" % args.root_dir)
        return 2
    try:
        "".encode(args.encoding)
    except LookupError:
        sys.stderr.write("error: unknown encoding: %s\n" % args.encoding)
        return 2
    try:
        rules = load_rules(args.rules)
    except RuleError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 2
    fix_mode = args.dry_run or args.apply_fixes

    results = []
    file_info = {}
    for rel, full in iter_files(args.root_dir):
        lang = language_for(rel)
        if lang is None:
            continue
        try:
            with open(full, "rb") as fh:
                raw = fh.read()
            text = raw.decode(args.encoding)
        except (OSError, UnicodeDecodeError, LookupError):
            continue
        orig = text
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        file_info[rel] = (full, text, orig)
        results.extend(search_file(rel, text, lang, rules))

    results.sort(key=cmp_to_key(compare_results))
    rule_idx = [r.pop("_ri") for r in results]

    lines = []
    if not fix_mode:
        lines = results
    else:
        # candidate fixes in conflict-resolution order
        cands = []
        for idx, r in enumerate(results):
            rule = rules[rule_idx[idx]]
            tmpl = rule["fix"]
            if tmpl is None:
                continue
            cands.append((fix_sort_key(r), (r["end"]["line"], r["end"]["col"]), idx, r,
                          expand_template(tmpl, r, rule.get("mvars", ()))))
        cands.sort(key=lambda c: (c[0], c[1], c[2]))
        fix_lines = {}
        edits = {}  # file -> list of (start_off, end_off, replacement)
        accepted = {}  # file -> list of (s, e)
        for key, _, idx, r, repl in cands:
            full, text, _ = file_info[r["file"]]
            ls = [0] + [m.end() for m in re.finditer("\n", text)]
            s = ls[r["start"]["line"] - 1] + r["start"]["col"] - 1
            e = ls[r["end"]["line"] - 1] + r["end"]["col"] - 1
            prev = accepted.setdefault(r["file"], [])
            overlap = any(s < pe and ps < e for ps, pe in prev)
            if not overlap:
                prev.append((s, e))
                edits.setdefault(r["file"], []).append((s, e, repl))
            fix_lines[idx] = {
                "event": "fix", "rule_id": r["rule_id"], "file": r["file"],
                "language": r["language"], "start": r["start"], "end": r["end"],
                "replacement": repl,
                "applied": bool(args.apply_fixes and not overlap),
                "skipped_reason": "overlap" if (overlap and args.apply_fixes) else None,
            }
        if args.apply_fixes:
            for rel, eds in edits.items():
                full, text, orig = file_info[rel]
                omap = norm_to_orig(orig)
                text = orig
                for s, e, repl in sorted(eds, key=lambda x: x[0], reverse=True):
                    text = text[:omap[s]] + repl + text[omap[e]:]
                try:
                    with open(full, "wb") as fh:
                        fh.write(text.encode(args.encoding, "surrogateescape"))
                except (OSError, UnicodeEncodeError) as exc:
                    sys.stderr.write("error: cannot write %s: %s\n" % (rel, exc))
        tagged = []
        for idx, r in enumerate(results):
            tagged.append((fix_sort_key(r), 0, idx, r))
        for idx, fl in fix_lines.items():
            tagged.append((fix_sort_key(fl), 1, idx, fl))
        tagged.sort(key=lambda t: (t[0], t[1], t[2]))
        lines = [t[3] for t in tagged]

    sys.stdout.flush()
    out = getattr(sys.stdout, "buffer", None)
    for r in lines:
        line = json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n"
        if out is not None:
            out.write(line.encode("utf-8", "surrogatepass"))
        else:
            sys.stdout.write(line)
    (out or sys.stdout).flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
