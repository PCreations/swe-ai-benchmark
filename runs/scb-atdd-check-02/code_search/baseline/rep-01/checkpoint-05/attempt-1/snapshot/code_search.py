#!/usr/bin/env python3
"""Command-line code searcher for Python, JavaScript, C++, Rust, Java, Go and Haskell codebases (exact and regex rules)."""
import argparse
import bisect
import codecs
import json
import os
import re
import sys

SUPPORTED_LANGUAGES = {"python", "javascript", "cpp", "rust", "java", "go", "haskell"}
EXTENSIONS = {
    ".py": "python",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp",
    ".hh": "cpp", ".hpp": "cpp", ".hxx": "cpp",
    ".rs": "rust", ".java": "java", ".go": "go", ".hs": "haskell", ".lhs": "haskell",
}
REGEX_FLAG_MAP = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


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
            raise RuleError("rule #%d is not an object" % idx)
        rid = raw.get("id")
        if not isinstance(rid, str) or not rid:
            raise RuleError("rule #%d: 'id' must be a non-empty string" % idx)
        if rid in seen:
            raise RuleError("duplicate rule id: %s" % rid)
        seen.add(rid)
        kind = raw.get("kind")
        if kind not in ("exact", "regex", "pattern", "selector"):
            raise RuleError("rule %s: 'kind' must be 'exact', 'regex', 'pattern' or 'selector'"
                            % rid)
        if kind == "selector":
            from selectors_engine import SELECTOR_SET
            selector = raw.get("selector")
            if not isinstance(selector, str) or selector not in SELECTOR_SET:
                raise RuleError("rule %s: invalid 'selector'" % rid)
            pattern = None
        else:
            selector = None
            pattern = raw.get("pattern")
            if not isinstance(pattern, str) or not pattern:
                raise RuleError("rule %s: 'pattern' must be a non-empty string" % rid)
        languages = raw.get("languages", sorted(SUPPORTED_LANGUAGES))
        if (not isinstance(languages, list)
                or not all(isinstance(l, str) for l in languages)
                or any(l not in SUPPORTED_LANGUAGES for l in languages)):
            raise RuleError("rule %s: invalid 'languages'" % rid)
        rule = {"id": rid, "kind": kind, "pattern": pattern, "selector": selector,
                "languages": set(languages), "fix": None}
        if "fix" in raw:
            fix = raw["fix"]
            if (not isinstance(fix, dict) or fix.get("kind") != "replace"
                    or not isinstance(fix.get("template"), str)):
                raise RuleError("rule %s: invalid 'fix'" % rid)
            rule["fix"] = fix["template"]
        if "regex_flags" in raw:
            if kind != "regex":
                raise RuleError("rule %s: 'regex_flags' only allowed for regex rules" % rid)
            flags_list = raw["regex_flags"]
            if not isinstance(flags_list, list) or not all(
                    isinstance(f, str) and f in REGEX_FLAG_MAP for f in flags_list):
                raise RuleError("rule %s: invalid 'regex_flags'" % rid)
        else:
            flags_list = []
        if kind == "regex":
            flags = 0
            for f in flags_list:
                flags |= REGEX_FLAG_MAP[f]
            try:
                rule["regex"] = re.compile(pattern, flags)
            except re.error as exc:
                raise RuleError("rule %s: invalid regex: %s" % (rid, exc))
        if kind == "pattern":
            from pattern_engine import compile_pattern, PatternError
            rule["compiled"] = {}
            for lang in sorted(rule["languages"]):
                try:
                    rule["compiled"][lang] = compile_pattern(pattern, lang)
                except PatternError:
                    pass
            if not rule["compiled"]:
                raise RuleError("rule %s: pattern is not valid code" % rid)
        rules.append(rule)
    return rules


def iter_files(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            ext = os.path.splitext(name)[1]
            lang = EXTENSIONS.get(ext)
            if lang is None:
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            yield full, rel, lang


def read_text(path, encoding):
    try:
        with open(path, "r", encoding=encoding) as fh:
            return fh.read()
    except (UnicodeError, OSError, LookupError):
        return None


class Positioner:
    def __init__(self, text):
        self.starts = [0]
        for i, ch in enumerate(text):
            if ch == "\n":
                self.starts.append(i + 1)

    def pos(self, offset):
        idx = bisect.bisect_right(self.starts, offset) - 1
        return {"line": idx + 1, "col": offset - self.starts[idx] + 1}


def find_matches(rule, text):
    if rule["kind"] == "exact":
        pat = rule["pattern"]
        start = text.find(pat)
        while start != -1:
            yield start, start + len(pat)
            start = text.find(pat, start + len(pat))
    else:
        for m in rule["regex"].finditer(text):
            if m.end() > m.start():
                yield m.start(), m.end()


def ensure_tree(text, lang, ctx):
    from pattern_engine import get_parser
    if "tree" not in ctx:
        src = text.encode("utf-8", "surrogatepass")
        ctx["src"] = src
        ctx["tree"] = get_parser(lang).parse(src)
        if len(src) == len(text):
            ctx["b2c"] = None
        else:
            b2c = [0] * (len(src) + 1)
            bi = 0
            for ci, ch in enumerate(text):
                b2c[bi] = ci
                bi += len(ch.encode("utf-8", "surrogatepass"))
            b2c[bi] = len(text)
            ctx["b2c"] = b2c
    b2c = ctx["b2c"]
    return (lambda b: b) if b2c is None else (lambda b: b2c[b])


def make_match(rule, rel, lang, text, positioner, s, e, captures=None):
    start, end = positioner.pos(s), positioner.pos(e)
    obj = {
        "rule_id": rule["id"],
        "file": rel,
        "language": lang,
        "start": start,
        "end": end,
        "match": text[s:e],
    }
    if captures is not None:
        obj["captures"] = captures
    return {"key": (rel, start["line"], start["col"], rule["id"], end["line"], end["col"]),
            "obj": obj, "s": s, "e": e, "rule": rule}


def run_pattern(rule, compiled, text, lang, rel, positioner, ctx, results):
    from pattern_engine import find_pattern_matches
    conv = ensure_tree(text, lang, ctx)
    for sb, eb, binds in find_pattern_matches(compiled, ctx["src"], ctx["tree"]):
        s, e = conv(sb), conv(eb)
        captures = {}
        for name in sorted(binds):
            nodes = sorted(binds[name], key=lambda n: (n.start_byte, n.end_byte))
            first = nodes[0]
            captures[name] = {
                "text": text[conv(first.start_byte):conv(first.end_byte)],
                "ranges": [{"start": positioner.pos(conv(n.start_byte)),
                            "end": positioner.pos(conv(n.end_byte))} for n in nodes],
            }
        results.append(make_match(rule, rel, lang, text, positioner, s, e, captures))


def run_selector(rule, text, lang, rel, positioner, ctx, results):
    from selectors_engine import find_selector_matches
    conv = ensure_tree(text, lang, ctx)
    for sb, eb in find_selector_matches(rule["selector"], ctx["tree"], lang):
        s, e = conv(sb), conv(eb)
        while e > s and text[e - 1] in " \t\r\n":
            e -= 1
        if e > s:
            results.append(make_match(rule, rel, lang, text, positioner, s, e))


_TEMPLATE_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)")


def expand_template(template, match_text, captures):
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
    return _TEMPLATE_RE.sub(repl, template)


def write_fixed(full, encoding, text, edits):
    """Apply edits (list of (s, e, replacement), offsets in `text`) to file `full`."""
    try:
        with open(full, "r", encoding=encoding, newline="") as fh:
            raw = fh.read()
    except (OSError, UnicodeError):
        return False
    newline = None
    if "\r\n" in raw:
        newline = "\r\n"
    elif "\r" in raw:
        newline = "\r"
    pieces = []
    pos = 0
    for s, e, rep in sorted(edits):
        pieces.append(text[pos:s])
        pieces.append(rep)
        pos = e
    pieces.append(text[pos:])
    new_text = "".join(pieces)
    try:
        with open(full, "w", encoding=encoding, newline=newline) as fh:
            fh.write(new_text)
    except (OSError, UnicodeError):
        return False
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search code with rules.")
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
        print("error: unknown encoding: %s" % args.encoding, file=sys.stderr)
        return 2
    if not os.path.isdir(args.root_dir):
        print("error: root_dir is not a directory: %s" % args.root_dir, file=sys.stderr)
        return 2
    try:
        rules = load_rules(args.rules)
    except RuleError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2

    fix_mode = args.dry_run or args.apply_fixes
    lines = []
    for full, rel, lang in iter_files(args.root_dir):
        applicable = [r for r in rules if lang in r["languages"]]
        if not applicable:
            continue
        text = read_text(full, args.encoding)
        if text is None:
            continue
        positioner = Positioner(text)
        ctx = {}
        results = []
        for rule in applicable:
            if rule["kind"] == "pattern":
                compiled = rule["compiled"].get(lang)
                if compiled is None:
                    continue
                run_pattern(rule, compiled, text, lang, rel, positioner, ctx, results)
            elif rule["kind"] == "selector":
                run_selector(rule, text, lang, rel, positioner, ctx, results)
            else:
                for s, e in find_matches(rule, text):
                    results.append(make_match(rule, rel, lang, text, positioner, s, e))
        results.sort(key=lambda r: r["key"])
        edits = []
        applied_until = []  # list of (s, e) of accepted fixes
        for r in results:
            lines.append((r["key"], 0, r["obj"]))
            if not fix_mode or r["rule"]["fix"] is None:
                continue
            obj = r["obj"]
            replacement = expand_template(r["rule"]["fix"], obj["match"],
                                          obj.get("captures") or {})
            s, e = r["s"], r["e"]
            overlap = any(s < ae and as_ < e for as_, ae in applied_until)
            if args.apply_fixes:
                applied = not overlap
                reason = "overlap" if overlap else None
            else:
                applied = False
                reason = None
            if not overlap:
                applied_until.append((s, e))
                edits.append((s, e, replacement))
            lines.append((r["key"], 1, {
                "event": "fix",
                "rule_id": obj["rule_id"],
                "file": rel,
                "language": lang,
                "start": obj["start"],
                "end": obj["end"],
                "replacement": replacement,
                "applied": applied,
                "skipped_reason": reason,
            }))
        if args.apply_fixes and edits:
            write_fixed(full, args.encoding, text, edits)

    lines.sort(key=lambda l: (l[0], l[1]))
    out = sys.stdout
    for _k, _t, obj in lines:
        out.write(json.dumps(obj, ensure_ascii=False) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
