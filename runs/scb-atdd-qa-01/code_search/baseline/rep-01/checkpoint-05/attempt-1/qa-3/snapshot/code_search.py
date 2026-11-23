#!/usr/bin/env python3
"""Command-line code searcher for Python, JavaScript and C++ codebases (exact and regex rules)."""
import argparse
import bisect
import codecs
import json
import os
import re
import sys

from pattern_match import MV_TOKEN_RE, compile_pattern, find_matches, get_parser
from selectors_map import SELECTOR_SET, find_selector_nodes

LANG_EXTENSIONS = {
    ".py": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".hh": "cpp",
    ".hpp": "cpp",
    ".hxx": "cpp",
    ".rs": "rust",
    ".java": "java",
    ".go": "go",
    ".hs": "haskell",
    ".lhs": "haskell",
}
SUPPORTED_LANGUAGES = {"python", "javascript", "cpp", "rust", "java", "go",
                       "haskell"}
LANGUAGE_GROUPS = (("cpp", "javascript", "python"),
                   ("rust", "java", "go"), ("haskell",))
FLAG_MAP ={"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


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
            raise RuleError(
                "rule %r: 'kind' must be 'exact', 'regex', 'pattern' or 'selector'"
                % rid
            )
        selector = None
        pattern = None
        if kind == "selector":
            selector = raw.get("selector")
            if not isinstance(selector, str) or selector not in SELECTOR_SET:
                raise RuleError("rule %r: invalid 'selector'" % rid)
        else:
            pattern = raw.get("pattern")
            if not isinstance(pattern, str) or not pattern:
                raise RuleError(
                    "rule %r: 'pattern' must be a non-empty string" % rid
                )
        fix = None
        if "fix" in raw:
            fix_raw = raw["fix"]
            if not isinstance(fix_raw, dict):
                raise RuleError("rule %r: 'fix' must be an object" % rid)
            if fix_raw.get("kind") != "replace":
                raise RuleError("rule %r: 'fix.kind' must be 'replace'" % rid)
            template = fix_raw.get("template")
            if not isinstance(template, str):
                raise RuleError("rule %r: 'fix.template' must be a string" % rid)
            fix = {"kind": "replace", "template": template}
        languages = raw.get("languages", sorted(SUPPORTED_LANGUAGES))
        if not isinstance(languages, list) or not all(
            isinstance(l, str) for l in languages
        ):
            raise RuleError("rule %r: 'languages' must be an array of strings" % rid)
        for lang in languages:
            if lang not in SUPPORTED_LANGUAGES:
                raise RuleError("rule %r: unsupported language %r" % (rid, lang))
        flags_raw = raw.get("regex_flags")
        compiled = None
        if kind == "regex":
            flags = 0
            if flags_raw is not None:
                if not isinstance(flags_raw, list):
                    raise RuleError("rule %r: 'regex_flags' must be an array" % rid)
                for f in flags_raw:
                    if not isinstance(f, str) or f not in FLAG_MAP:
                        raise RuleError("rule %r: invalid regex flag %r" % (rid, f))
                    flags |= FLAG_MAP[f]
            try:
                compiled = re.compile(pattern, flags)
            except re.error as exc:
                raise RuleError("rule %r: invalid regex: %s" % (rid, exc))
        elif flags_raw is not None:
            raise RuleError("rule %r: 'regex_flags' only allowed for regex rules" % rid)
        compiled_patterns = None
        if kind == "pattern":
            compiled_patterns = {}
            for group in LANGUAGE_GROUPS:
                group_langs = [l for l in languages if l in group]
                group_hits = {}
                for lang in group_langs:
                    roots = compile_pattern(pattern, lang)
                    if roots is not None:
                        group_hits[lang] = roots
                if not group_hits:
                    # Not strictly valid in any language of this group: fall
                    # back to error-tolerant parsing.  Groups are handled
                    # separately so that very permissive grammars (e.g.
                    # Haskell) do not suppress the fallback for others.
                    for lang in group_langs:
                        roots = compile_pattern(pattern, lang, allow_loose=True)
                        if roots is not None:
                            group_hits[lang] = roots
                compiled_patterns.update(group_hits)
            # The pattern must be a valid snippet of every listed language.
            for lang in languages:
                if lang in compiled_patterns:
                    continue
                if compile_pattern(pattern, lang, allow_loose=True) is None:
                    raise RuleError(
                        "rule %r: pattern is not valid %s code" % (rid, lang))
            languages = [l for l in languages if l in compiled_patterns]
        rules.append(
            {
                "id": rid,
                "kind": kind,
                "pattern": pattern,
                "languages": set(languages),
                "regex": compiled,
                "compiled_patterns": compiled_patterns,
                "selector": selector,
                "fix": fix,
                "metavars": pattern_metavars(pattern) if kind == "pattern" else set(),
            }
        )
    return rules


def iter_files(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            ext = os.path.splitext(name)[1]
            lang = LANG_EXTENSIONS.get(ext)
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
        pos = text.find(pat)
        while pos != -1:
            yield pos, pos + n
            pos = text.find(pat, pos + n)
    else:
        for m in rule["regex"].finditer(text):
            yield m.start(), m.end()


TEMPLATE_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)")


def pattern_metavars(pattern):
    names = set()
    if pattern:
        for m in MV_TOKEN_RE.finditer(pattern):
            if m.group(0) != "$$":
                names.add(m.group(1))
    return names


def expand_template(template, match_text, captures, metavars=()):
    """Expand `$NAME`, `$MATCH` and `$$` placeholders in a fix template."""

    def repl(m):
        if m.group(0) == "$$":
            return "$"
        name = m.group(1)
        if name == "MATCH":
            return match_text
        cap = captures.get("$" + name)
        if cap is not None:
            return cap["text"]
        if name in metavars:
            # metavariable of the pattern that did not bind (absent optional)
            return ""
        return m.group(0)

    return TEMPLATE_RE.sub(repl, template)


def _ranges_overlap(a_s, a_e, b_s, b_e):
    if a_s < b_e and b_s < a_e:
        return True
    # identical ranges (including empty insertion points) conflict
    return a_s == b_s and a_e == b_e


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

    fix_mode = args.dry_run or args.apply_fixes
    results = []
    for full, rel, lang in iter_files(args.root_dir):
        applicable = [r for r in rules if lang in r["languages"]]
        if not applicable:
            continue
        try:
            with open(full, "r", encoding=args.encoding) as fh:
                text = fh.read()
        except (UnicodeError, OSError):
            continue
        bom = ""
        if text.startswith("﻿"):
            bom, text = "﻿", text[1:]
        line_starts = [0]
        for i, ch in enumerate(text):
            if ch == "\n":
                line_starts.append(i + 1)

        def pos(offset):
            li = bisect.bisect_right(line_starts, offset) - 1
            return li + 1, offset - line_starts[li] + 1

        tree = None
        src_bytes = None
        byte_to_char = None
        # (char_start, char_end, rule, captures_or_None)
        found = []
        for rule in applicable:
            if rule["kind"] in ("pattern", "selector"):
                if tree is None:
                    src_bytes = text.encode("utf-8")
                    tree = get_parser(lang).parse(src_bytes)
                    byte_to_char = [0] * (len(src_bytes) + 1)
                    b = 0
                    for ci, ch in enumerate(text):
                        n = len(ch.encode("utf-8"))
                        for k in range(n):
                            byte_to_char[b + k] = ci
                        b += n
                    byte_to_char[b] = len(text)
            if rule["kind"] == "selector":
                for node in find_selector_nodes(rule["selector"], lang, tree):
                    ns = byte_to_char[node.start_byte]
                    ne = byte_to_char[node.end_byte]
                    while ne > ns and text[ne - 1] in " \t\r\n":
                        ne -= 1
                    found.append((ns, ne, rule, None))
                continue
            if rule["kind"] == "pattern":
                roots = rule["compiled_patterns"][lang]
                for node, binds in find_matches(roots, tree, src_bytes, lang):
                    s = byte_to_char[node.start_byte]
                    e = byte_to_char[node.end_byte]
                    while e > s and text[e - 1] in " \t\r\n":
                        e -= 1
                    captures = {}
                    for name in sorted(binds, key=lambda n: "$" + n):
                        btext, nodes = binds[name]
                        ranges = []
                        for bn in sorted(nodes, key=lambda x: (x.start_byte, x.end_byte)):
                            bsl, bsc = pos(byte_to_char[bn.start_byte])
                            bs = byte_to_char[bn.start_byte]
                            be = byte_to_char[bn.end_byte]
                            while be > bs and text[be - 1] in " \t\r\n":
                                be -= 1
                            bel, bec = pos(be)
                            ranges.append(
                                {
                                    "start": {"line": bsl, "col": bsc},
                                    "end": {"line": bel, "col": bec},
                                }
                            )
                        captures["$" + name] = {
                            "text": btext.decode("utf-8").rstrip(" \t\r\n"),
                            "ranges": ranges,
                        }
                    found.append((s, e, rule, captures))
                continue
            for s, e in find_spans(rule, text):
                found.append((s, e, rule, None))

        candidates = []
        for s, e, rule, captures in found:
            sl, sc = pos(s)
            el, ec = pos(e)
            key = (rel, sl, sc, rule["id"], el, ec, 0)
            obj = {
                "rule_id": rule["id"],
                "file": rel,
                "language": lang,
                "start": {"line": sl, "col": sc},
                "end": {"line": el, "col": ec},
                "match": text[s:e],
            }
            if rule["kind"] == "pattern":
                # pattern matches always carry a (possibly empty) captures map
                obj["captures"] = captures or {}
            results.append((key, obj))
            if fix_mode and rule["fix"] is not None:
                replacement = expand_template(
                    rule["fix"]["template"], text[s:e], captures or {},
                    rule["metavars"],
                )
                fobj = {
                    "event": "fix",
                    "rule_id": rule["id"],
                    "file": rel,
                    "language": lang,
                    "start": {"line": sl, "col": sc},
                    "end": {"line": el, "col": ec},
                    "replacement": replacement,
                    "applied": False,
                    "skipped_reason": None,
                }
                candidates.append(((sl, sc, rule["id"], el, ec), s, e, fobj))
                results.append(((rel, sl, sc, rule["id"], el, ec, 1), fobj))

        if args.apply_fixes and candidates:
            candidates.sort(key=lambda c: c[0])
            accepted = []
            for _, s, e, fobj in candidates:
                if any(_ranges_overlap(s, e, a_s, a_e) for a_s, a_e, _ in accepted):
                    fobj["skipped_reason"] = "overlap"
                    continue
                fobj["applied"] = True
                accepted.append((s, e, fobj["replacement"]))
            if accepted:
                new_text = text
                for s, e, rep in sorted(accepted, key=lambda a: (a[0], a[1]),
                                        reverse=True):
                    new_text = new_text[:s] + rep + new_text[e:]
                try:
                    with open(full, "r", encoding=args.encoding, newline="") as fh:
                        raw_text = fh.read()
                    newline = "\r\n" if "\r\n" in raw_text else None
                    with open(full, "w", encoding=args.encoding, newline=newline) as fh:
                        fh.write(bom + new_text)
                except (OSError, UnicodeError) as exc:
                    sys.stderr.write("error: cannot write %s: %s\n" % (full, exc))
                    for _, _, _, fobj in candidates:
                        fobj["applied"] = False

    results.sort(key=lambda t: t[0])
    out = sys.stdout
    for _, obj in results:
        out.write(json.dumps(obj, separators=(",", ":")) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
