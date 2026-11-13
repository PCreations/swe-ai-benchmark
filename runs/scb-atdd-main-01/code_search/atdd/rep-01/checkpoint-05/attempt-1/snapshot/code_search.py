#!/usr/bin/env python3
"""Command-line code searcher for C++, JavaScript, Python, Rust, Java, Go and Haskell codebases (exact, regex and pattern rules)."""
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
        raise RuleError(f"cannot read rules file: {exc}")
    if not isinstance(data, list):
        raise RuleError("rules file must contain a JSON array")
    rules = []
    seen = set()
    for idx, raw in enumerate(data):
        if not isinstance(raw, dict):
            raise RuleError(f"rule #{idx} must be an object")
        rid = raw.get("id")
        if not isinstance(rid, str) or not rid:
            raise RuleError(f"rule #{idx}: 'id' must be a non-empty string")
        if rid in seen:
            raise RuleError(f"duplicate rule id: {rid}")
        seen.add(rid)
        kind = raw.get("kind")
        if kind not in ("exact", "regex", "pattern", "selector"):
            raise RuleError(f"rule {rid}: 'kind' must be 'exact', 'regex', 'pattern' or 'selector'")
        pattern = raw.get("pattern")
        if kind == "selector":
            import selector as selector_mod
            sel = raw.get("selector")
            if not isinstance(sel, str) or sel not in selector_mod.SELECTOR_SET:
                raise RuleError(f"rule {rid}: 'selector' must be a supported node type")
        elif not isinstance(pattern, str) or not pattern:
            raise RuleError(f"rule {rid}: 'pattern' must be a non-empty string")
        languages = raw.get("languages", sorted(SUPPORTED_LANGUAGES))
        if (not isinstance(languages, list)
                or not all(isinstance(l, str) for l in languages)
                or not set(languages) <= SUPPORTED_LANGUAGES):
            raise RuleError(f"rule {rid}: 'languages' may only contain "
                            "'cpp', 'javascript', 'python', 'rust', 'java', 'go', 'haskell'")
        rule = {"id": rid, "kind": kind, "pattern": pattern,
                "languages": set(languages)}
        if kind == "selector":
            rule["selector"] = raw["selector"]
        if "fix" in raw:
            fx = raw["fix"]
            if not isinstance(fx, dict) or fx.get("kind") != "replace":
                raise RuleError(f"rule {rid}: 'fix.kind' must be 'replace'")
            tmpl = fx.get("template")
            if not isinstance(tmpl, str):
                raise RuleError(f"rule {rid}: 'fix.template' must be a string")
            rule["fix"] = tmpl
        if kind == "regex":
            flags_list = raw.get("regex_flags", [])
            if not isinstance(flags_list, list) or not all(
                    isinstance(f, str) and f in FLAG_MAP for f in flags_list):
                raise RuleError(f"rule {rid}: 'regex_flags' must be a subset of i, m, s")
            flags = 0
            for f in flags_list:
                flags |= FLAG_MAP[f]
            try:
                rule["regex"] = re.compile(pattern, flags)
            except re.error as exc:
                raise RuleError(f"rule {rid}: invalid regex: {exc}")
        elif kind == "pattern":
            rule["compiled"] = {}
        elif "regex_flags" in raw:
            raise RuleError(f"rule {rid}: 'regex_flags' only allowed for regex rules")
        rules.append(rule)
    return rules


def iter_source_files(root):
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
            yield full, rel, lang


def find_spans(rule, text):
    if rule["kind"] == "exact":
        pat = rule["pattern"]
        start = text.find(pat)
        while start != -1:
            yield start, start + len(pat)
            start = text.find(pat, start + len(pat))
    else:
        for mo in rule["regex"].finditer(text):
            if mo.end() > mo.start():
                yield mo.start(), mo.end()


def to_line_col(line_starts, offset):
    idx = bisect.bisect_right(line_starts, offset) - 1
    return idx + 1, offset - line_starts[idx] + 1


class PatternContext:
    """Lazily parsed view of one source file for pattern rules."""

    def __init__(self, text, lang):
        import pattern_match
        self.pm = pattern_match
        self.lang = lang
        self.data = text.encode("utf-8")
        self.tree = pattern_match.parse(lang, self.data)
        # byte offset -> character offset
        b2c = [0] * (len(self.data) + 1)
        b = 0
        for ci, ch in enumerate(text):
            n = len(ch.encode("utf-8", "surrogatepass"))
            for k in range(n):
                b2c[b + k] = ci
            b += n
        b2c[b] = len(text)
        self.b2c = b2c
        self.text = text

    def search(self, rule, rel, line_starts, results):
        compiled = rule["compiled"]
        if self.lang not in compiled:
            compiled[self.lang] = self.pm.compile_pattern(rule["pattern"], self.lang)
        cp = compiled[self.lang]
        if cp is None:
            return
        b2c = self.b2c

        def pos(byte):
            line, col = to_line_col(line_starts, b2c[byte])
            return {"line": line, "col": col}

        for sb, eb, binds in self.pm.find_matches(cp, self.data, self.tree.root_node):
            s, e = b2c[sb], b2c[eb]
            captures = {}
            for name, _, bs, be in binds:
                entry = captures.get(name)
                if entry is None:
                    entry = captures[name] = {"text": self.text[b2c[bs]:b2c[be]], "ranges": []}
                entry["ranges"].append({"start": pos(bs), "end": pos(be)})
            for entry in captures.values():
                entry["ranges"].sort(key=lambda r: (r["start"]["line"], r["start"]["col"]))
            start, end = pos(sb), pos(eb)
            results.append((rel, start["line"], start["col"], end["line"], end["col"], rule["id"], {
                "rule_id": rule["id"],
                "file": rel,
                "language": self.lang,
                "start": start,
                "end": end,
                "match": self.text[s:e],
                "captures": {k: captures[k] for k in sorted(captures)},
            }, s, e, {k: v["text"] for k, v in captures.items()}))

    def search_selector(self, rule, rel, line_starts, results):
        import selector as selector_mod
        b2c = self.b2c
        for sb, eb in selector_mod.find_nodes(rule["selector"], self.tree.root_node, self.lang):
            s, e = b2c[sb], b2c[eb]
            sl, sc = to_line_col(line_starts, s)
            el, ec = to_line_col(line_starts, e)
            results.append(make_plain(rel, self.lang, rule, self.text, s, e, sl, sc, el, ec))


def make_plain(rel, lang, rule, text, s, e, sl, sc, el, ec):
    return (rel, sl, sc, el, ec, rule["id"], {
        "rule_id": rule["id"],
        "file": rel,
        "language": lang,
        "start": {"line": sl, "col": sc},
        "end": {"line": el, "col": ec},
        "match": text[s:e],
    }, s, e, {})


_TEMPLATE_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)")


def expand_template(template, match_text, captures):
    def sub(mo):
        if mo.group(0) == "$$":
            return "$"
        name = mo.group(1)
        if name == "MATCH":
            return match_text
        key = "$" + name
        if key in captures:
            return captures[key]
        return mo.group(0)
    return _TEMPLATE_RE.sub(sub, template)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Search C++, JavaScript, Python, Rust, Java, Go and Haskell code with rules.")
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
        print(f"error: unknown encoding: {args.encoding}", file=sys.stderr)
        return 2
    if not os.path.isdir(args.root_dir):
        print(f"error: not a directory: {args.root_dir}", file=sys.stderr)
        return 2
    try:
        rules = load_rules(args.rules)
    except RuleError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    results = []
    files = {}
    for full, rel, lang in iter_source_files(args.root_dir):
        try:
            with open(full, "rb") as fh:
                text = fh.read().decode(args.encoding)
        except (OSError, UnicodeDecodeError, UnicodeError):
            continue
        files[rel] = (full, text, lang)
        line_starts = [0] + [mo.end() for mo in re.finditer("\n", text)]
        ctx = None
        for rule in rules:
            if lang not in rule["languages"]:
                continue
            if rule["kind"] in ("pattern", "selector"):
                if ctx is None:
                    ctx = PatternContext(text, lang)
                if rule["kind"] == "pattern":
                    ctx.search(rule, rel, line_starts, results)
                else:
                    ctx.search_selector(rule, rel, line_starts, results)
                continue
            for s, e in find_spans(rule, text):
                sl, sc = to_line_col(line_starts, s)
                el, ec = to_line_col(line_starts, e)
                results.append(make_plain(rel, lang, rule, text, s, e, sl, sc, el, ec))

    results.sort(key=lambda r: r[:6])
    rule_by_id = {r["id"]: r for r in rules}
    fix_mode = args.dry_run or args.apply_fixes
    lines = []
    edits = {}  # rel -> list of (start, end, replacement)
    fix_lines = {}
    # conflict resolution order: file, start line, start col, rule_id
    for idx in sorted(range(len(results)),
                      key=lambda k: (results[k][0], results[k][1], results[k][2], results[k][5])):
        r = results[idx]
        rule = rule_by_id[r[5]]
        if not fix_mode or "fix" not in rule:
            continue
        rec = r[6]
        s, e = r[7], r[8]
        replacement = expand_template(rule["fix"], rec["match"], r[9])
        applied = False
        skipped = None
        if args.apply_fixes:
            # edits are kept sorted by start; check against all applied fixes in the file
            if any(s < pe and ps < e for ps, pe, _ in edits.get(rec["file"], ())):
                skipped = "overlap"
            else:
                applied = True
                edits.setdefault(rec["file"], []).append((s, e, replacement))
        fix_lines[idx] = ({
            "event": "fix",
            "rule_id": rec["rule_id"],
            "file": rec["file"],
            "language": rec["language"],
            "start": rec["start"],
            "end": rec["end"],
            "replacement": replacement,
            "applied": applied,
            "skipped_reason": skipped,
        })
    for idx, r in enumerate(results):
        lines.append(r[6])
        if idx in fix_lines:
            lines.append(fix_lines[idx])

    for rel, file_edits in edits.items():
        full, text, _ = files[rel]
        parts = []
        pos = 0
        for s, e, repl in sorted(file_edits):
            parts.append(text[pos:s])
            parts.append(repl)
            pos = e
        parts.append(text[pos:])
        with open(full, "wb") as fh:
            fh.write("".join(parts).encode(args.encoding))

    out = sys.stdout
    for rec in lines:
        out.write(json.dumps(rec) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
