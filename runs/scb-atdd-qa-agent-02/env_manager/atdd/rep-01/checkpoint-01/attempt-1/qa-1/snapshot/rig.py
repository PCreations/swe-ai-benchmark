#!/usr/bin/env python3
"""rig: dry-run system provisioning planner."""

import argparse
import json
import os
import re
import sys

try:  # pragma: no cover - depends on environment
    import yaml as _pyyaml
except Exception:  # pragma: no cover
    _pyyaml = None

CONFIG_EXTS = (".yaml", ".yml", ".json")
OS_NAMES = ("macos", "linux")
PACKAGE_MANAGERS = ("brew", "apt", "yum")
ACTION_TYPES = ("link", "copy", "run")


class ParseError(Exception):
    pass


# ---------------------------------------------------------------------------
# Minimal YAML fallback (used only when PyYAML is unavailable)
# ---------------------------------------------------------------------------

_INT_RE = re.compile(r"^[-+]?\d+$")
_FLOAT_RE = re.compile(r"^[-+]?(\d+\.\d*|\.\d+|\d+(\.\d*)?[eE][-+]?\d+)$")


def _strip_comment(text):
    quote = None
    i = 0
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in "\"'" and (i == 0 or text[i - 1] in " \t:-[{,"):
            quote = c
        elif c == "#" and (i == 0 or text[i - 1] in " \t"):
            return text[:i].rstrip()
        i += 1
    return text.rstrip()


def _split_flow(body):
    items, depth, quote, cur = [], 0, None, ""
    for c in body:
        if quote:
            cur += c
            if c == quote:
                quote = None
            continue
        if c in "\"'":
            quote = c
        elif c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
        if c == "," and depth == 0:
            items.append(cur.strip())
            cur = ""
        else:
            cur += c
    if quote or depth:
        raise ParseError("unterminated flow collection")
    if cur.strip():
        items.append(cur.strip())
    return items


def _scalar(text):
    t = text.strip()
    if t == "":
        return None
    if t[0] == '"':
        if len(t) < 2 or not t.endswith('"'):
            raise ParseError("unterminated double-quoted string")
        try:
            return json.loads(t)
        except ValueError as e:
            raise ParseError("invalid double-quoted string: %s" % e)
    if t[0] == "'":
        if len(t) < 2 or not t.endswith("'"):
            raise ParseError("unterminated single-quoted string")
        return t[1:-1].replace("''", "'")
    if t[0] == "[":
        if not t.endswith("]"):
            raise ParseError("unterminated flow sequence")
        return [_scalar(x) for x in _split_flow(t[1:-1])]
    if t[0] == "{":
        if not t.endswith("}"):
            raise ParseError("unterminated flow mapping")
        out = {}
        for item in _split_flow(t[1:-1]):
            k, sep, v = item.partition(":")
            if not sep:
                raise ParseError("invalid flow mapping entry")
            out[_scalar(k)] = _scalar(v)
        return out
    if t[0] in "]}&*!|>%@`":
        raise ParseError("unsupported or invalid scalar %r" % t)
    low = t.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if low in ("null", "~"):
        return None
    if _INT_RE.match(t):
        return int(t)
    if _FLOAT_RE.match(t):
        return float(t)
    if ": " in t or t.endswith(":"):
        raise ParseError("mapping values are not allowed here")
    return t


def _split_key(content):
    """Return (key, rest) if content is a mapping entry, else None."""
    if content[:1] in ("{", "["):
        return None
    quote = None
    for i, c in enumerate(content):
        if quote:
            if c == quote:
                quote = None
            continue
        if c in "\"'" and i == 0:
            quote = c
        elif c == ":" and (i + 1 == len(content) or content[i + 1] in " \t"):
            return content[:i].strip(), content[i + 1:].strip()
    return None


def _mini_yaml(text):
    lines = []
    for n, raw in enumerate(text.splitlines(), 1):
        if "\t" in raw[: len(raw) - len(raw.lstrip())]:
            raise ParseError("line %d: tabs are not allowed for indentation" % n)
        stripped = _strip_comment(raw)
        if not stripped.strip() or stripped.strip() in ("---", "..."):
            continue
        indent = len(stripped) - len(stripped.lstrip(" "))
        lines.append([indent, stripped.strip(), n])

    def parse_block(i, indent):
        if lines[i][1] == "-" or lines[i][1].startswith("- "):
            return parse_list(i, indent)
        return parse_map(i, indent)

    def child(i, indent, allow_same_list=False):
        if i < len(lines):
            ni, nc, _ = lines[i]
            if ni > indent:
                return parse_block(i, ni)
            if allow_same_list and ni == indent and (nc == "-" or nc.startswith("- ")):
                return parse_list(i, ni)
        return None, i

    def parse_list(i, indent):
        out = []
        while i < len(lines) and lines[i][0] == indent:
            content = lines[i][1]
            if not (content == "-" or content.startswith("- ")):
                break
            rest = content[1:].lstrip(" ")
            if rest == "":
                val, i = child(i + 1, indent)
                out.append(val)
                continue
            col = indent + (len(content) - len(rest))
            if rest.startswith("- ") or _split_key(rest) is not None:
                lines[i] = [col, rest, lines[i][2]]
                val, i = parse_block(i, col)
                out.append(val)
                continue
            out.append(_scalar(rest))
            i += 1
        if i < len(lines) and lines[i][0] > indent:
            raise ParseError("line %d: bad indentation" % lines[i][2])
        return out, i

    def parse_map(i, indent):
        out = {}
        while i < len(lines) and lines[i][0] == indent:
            content, ln = lines[i][1], lines[i][2]
            if content == "-" or content.startswith("- "):
                break
            kv = _split_key(content)
            if kv is None:
                raise ParseError("line %d: expected a mapping entry" % ln)
            key, rest = kv
            key = _scalar(key) if key else None
            if rest == "":
                val, i = child(i + 1, indent, allow_same_list=True)
            else:
                val = _scalar(rest)
                i += 1
            out[key] = val
        if i < len(lines) and lines[i][0] > indent:
            raise ParseError("line %d: bad indentation" % lines[i][2])
        return out, i

    if not lines:
        return None
    if len(lines) == 1 and _split_key(lines[0][1]) is None and not lines[0][1].startswith("-"):
        return _scalar(lines[0][1])
    val, i = parse_block(0, lines[0][0])
    if i != len(lines):
        raise ParseError("line %d: unexpected content" % lines[i][2])
    return val


def load_file(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError) as e:
        raise ParseError(str(e))
    if path.endswith(".json"):
        try:
            return json.loads(text)
        except ValueError as e:
            raise ParseError(str(e))
    if _pyyaml is not None:
        try:
            return _pyyaml.safe_load(text)
        except _pyyaml.YAMLError as e:
            raise ParseError(" ".join(str(e).split()))
    if text.lstrip()[:1] in ("{", "["):
        try:
            return json.loads(text)
        except ValueError:
            pass
    return _mini_yaml(text)


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def discover(root):
    """Return sorted list of (relpath, data, parse_error)."""
    found = []
    if not os.path.isdir(root):
        return found
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in filenames:
            if not name.endswith(CONFIG_EXTS):
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            try:
                data = load_file(full)
            except ParseError as e:
                found.append((rel, None, "parse error: %s" % e))
                continue
            if isinstance(data, dict) and "version" in data:
                found.append((rel, data, None))
    found.sort(key=lambda t: t[0])
    return found


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _is_nonempty_str(v):
    return isinstance(v, str) and v != ""


def _fmt(v):
    return v if isinstance(v, str) else json.dumps(v)


def validate_config(data):
    errors = []
    version = data.get("version")
    if not isinstance(version, str):
        errors.append("version: must be a string")
    elif version != "1":
        errors.append("unsupported version '%s'" % version)

    if "schema" not in data:
        errors.append("schema: required")
    elif not isinstance(data["schema"], str):
        errors.append("schema: must be a string")
    elif data["schema"] != "module":
        errors.append("schema: unknown schema '%s'" % data["schema"])

    if "os" in data:
        osd = data["os"]
        if not isinstance(osd, dict):
            errors.append("os: must be an object")
        else:
            if "name" not in osd:
                errors.append("os.name: required")
            elif not isinstance(osd["name"], str):
                errors.append("os.name: must be a string")
            elif osd["name"] not in OS_NAMES:
                errors.append("os.name: unsupported os '%s' (expected 'macos' or 'linux')" % osd["name"])

            needs_pm = "packages" in osd or "applications" in osd
            if "package_manager" in osd:
                pm = osd["package_manager"]
                if not isinstance(pm, str):
                    errors.append("os.package_manager: must be a string")
                elif pm not in PACKAGE_MANAGERS:
                    errors.append("os.package_manager: unsupported package manager '%s' (expected 'brew', 'apt' or 'yum')" % pm)
            elif needs_pm:
                errors.append("os.package_manager: required when packages or applications are present")

            for key in ("packages", "applications"):
                if key not in osd:
                    continue
                items = osd[key]
                if not isinstance(items, list):
                    errors.append("os.%s: must be a list" % key)
                    continue
                for idx, item in enumerate(items):
                    if not isinstance(item, str):
                        errors.append("os.%s[%d]: must be a string" % (key, idx))
                    elif item == "":
                        errors.append("os.%s[%d]: must be a non-empty string" % (key, idx))

    if "actions" in data:
        actions = data["actions"]
        if not isinstance(actions, list):
            errors.append("actions: must be a list")
        else:
            for idx, act in enumerate(actions):
                if not isinstance(act, dict):
                    errors.append("actions[%d]: must be an object" % idx)
                    continue
                errors.extend(_validate_action(idx, act))
    return errors


def _validate_action(idx, act):
    errors = []
    p = "actions[%d]" % idx
    atype = act.get("type")
    if "type" not in act:
        errors.append("%s.type: required" % p)
    elif not isinstance(atype, str):
        errors.append("%s.type: must be a string" % p)
    elif atype not in ACTION_TYPES:
        errors.append("%s.type: unknown action type '%s'" % (p, atype))

    source = act.get("source")
    if "source" not in act:
        errors.append("%s.source: required" % p)
    elif not isinstance(source, str):
        errors.append("%s.source: must be a string" % p)
    elif source == "":
        errors.append("%s.source: must be a non-empty string" % p)
    elif source != "*" and source.startswith("/"):
        errors.append("%s.source: must be module-relative (must not start with '/')" % p)

    wildcard = source == "*"
    if act.get("destination") is None:
        if atype in ("link", "copy"):
            errors.append("%s.destination: required" % p)
    else:
        dest = act["destination"]
        if not isinstance(dest, str):
            errors.append("%s.destination: must be a string" % p)
        elif not (dest.startswith("/") or dest.startswith("~")):
            errors.append("%s.destination: must be absolute or start with '~'" % p)
        elif wildcard and not dest.endswith("/"):
            errors.append("%s.destination: must end with '/' for wildcard source" % p)

    for key in ("hidden", "elevated"):
        if key in act and not isinstance(act[key], bool):
            errors.append("%s.%s: must be a boolean" % (p, key))
    return errors


def module_name_for(rel):
    if "/" not in rel:
        return None
    return rel.rsplit("/", 1)[0]


def run_validation(root):
    """Return (payload, entries) where entries are dicts with rel, data, errors."""
    entries = []
    for rel, data, perr in discover(root):
        errors = [perr] if perr else validate_config(data)
        entries.append({"rel": rel, "data": data, "errors": errors})

    seen = {}
    for e in entries:
        data = e["data"]
        if data is None or data.get("schema") != "module":
            continue
        mod = module_name_for(e["rel"])
        if mod is None:
            continue
        if mod in seen:
            e["errors"].append("duplicate 'module' schema in '%s'" % mod)
        else:
            seen[mod] = e["rel"]

    files = []
    for e in entries:
        f = {"path": e["rel"], "valid": not e["errors"]}
        if e["errors"]:
            f["errors"] = list(e["errors"])
        files.append(f)
    payload = {"valid": all(f["valid"] for f in files), "files": files}
    return payload, entries


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------


class PlanError(Exception):
    def __init__(self, kind, details):
        super().__init__(kind)
        self.kind = kind
        self.details = details


def resolve_home(dest, home):
    if dest.startswith("~"):
        return home.rstrip("/") + dest[1:] if dest[1:2] in ("", "/") else home.rstrip("/") + "/" + dest[1:]
    return dest


def apply_hidden(dest):
    head, sep, tail = dest.rpartition("/")
    if tail and not tail.startswith("."):
        tail = "." + tail
    return head + sep + tail


def wildcard_files(module_dir):
    try:
        names = os.listdir(module_dir)
    except OSError:
        return []
    out = []
    for n in names:
        if n.startswith(".") or n.endswith(CONFIG_EXTS):
            continue
        if not os.path.isfile(os.path.join(module_dir, n)):
            continue
        out.append(n)
    return sorted(out)


def plan_module(name, data, module_dir, home):
    actions = []
    osd = data.get("os") or {}
    pm = osd.get("package_manager")
    for pkg in sorted(osd.get("packages") or []):
        actions.append({"type": "install_package", "manager": pm, "package": pkg})
    for app in sorted(osd.get("applications") or []):
        actions.append({"type": "install_application", "manager": pm, "application": app})

    for act in data.get("actions") or []:
        atype = act["type"]
        source = act["source"]
        hidden = act.get("hidden", False)
        elevated = act.get("elevated", False)
        dest = act.get("destination")
        if source == "*":
            pairs = [(f, (dest + f) if dest is not None else None) for f in wildcard_files(module_dir)]
        else:
            src_path = os.path.join(module_dir, source)
            if not os.path.exists(src_path):
                raise PlanError(
                    "file_not_found",
                    "module '%s': missing source file '%s'" % (name, source),
                )
            pairs = [(source, dest)]
        for src, d in pairs:
            item = {"type": atype, "source": os.path.normpath(os.path.join(module_dir, src))}
            if atype != "run":
                d = resolve_home(d, home)
                d = os.path.normpath(d)
                if d.startswith("//"):
                    d = "/" + d.lstrip("/")
                if hidden:
                    d = apply_hidden(d)
                item["destination"] = d
            item["elevated"] = elevated
            actions.append(item)
    return {"name": name, "actions": actions}


def build_plan(root, os_filter, module_filter):
    payload, entries = run_validation(root)
    if not payload["valid"]:
        raise PlanError("validation_failed", payload)
    if not entries:
        raise PlanError("no_configs", "no rig config files discovered in '%s'" % root)

    home = os.environ.get("HOME") or os.path.expanduser("~")
    abs_root = os.path.abspath(root)
    modules = {}
    for e in entries:
        mod = module_name_for(e["rel"])
        if mod is not None and e["data"].get("schema") == "module":
            modules[mod] = e["data"]

    out = []
    for name in sorted(modules):
        data = modules[name]
        osd = data.get("os")
        if os_filter is not None and osd is not None and osd.get("name") != os_filter:
            continue
        if module_filter is not None and name not in module_filter:
            continue
        module_dir = os.path.join(abs_root, *name.split("/"))
        out.append(plan_module(name, data, module_dir, home))
    return {"modules": out}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rig", description="Dry-run provisioning planner")
    sub = parser.add_subparsers(dest="command", required=True)
    pv = sub.add_parser("validate", help="validate rig configs")
    pv.add_argument("dir")
    pp = sub.add_parser("plan", help="generate a provisioning plan")
    pp.add_argument("dir")
    pp.add_argument("--os", dest="os_name", default=None)
    pp.add_argument("--module", dest="modules", nargs="+", action="extend", default=None)
    args = parser.parse_args(argv)

    if args.command == "validate":
        payload, _ = run_validation(args.dir)
        print(json.dumps(payload))
        return 0 if payload["valid"] else 1

    try:
        plan = build_plan(args.dir, args.os_name, args.modules)
    except PlanError as e:
        sys.stderr.write(json.dumps({"error": e.kind, "details": e.details}) + "\n")
        return 1
    print(json.dumps(plan))
    return 0


if __name__ == "__main__":
    sys.exit(main())
