"""Configuration loading for appctl: YAML files, inheritance, aliases."""

import json
import os
import re

try:  # pragma: no cover - import guard
    import yaml as _yaml
except ImportError:  # pragma: no cover
    _yaml = None


ALIAS_RE = re.compile(r"^@[A-Za-z0-9_.\-]+$")

PROJECT_FILES = ("appctl.local.yml", "appctl.yml")

ALL_ALIAS_DESC = "Run command against every registered alias."


class ConfigError(Exception):
    pass


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

def root_dir():
    env = os.environ.get("APPCTL_ROOT_DIR")
    if env:
        return env.rstrip("/") or "/"
    return os.path.join(os.path.expanduser("~"), ".appctl")


def global_config_path():
    env = os.environ.get("APPCTL_CONFIG_PATH")
    if env:
        return env
    return os.path.join(root_dir(), "config", "config.yml")


def packages_dir():
    env = os.environ.get("APPCTL_PACKAGES_DIR")
    if env:
        return env.rstrip("/") or "/"
    return os.path.join(root_dir(), "packages")


def find_project_config(start=None):
    try:
        d = os.path.abspath(start or os.getcwd())
    except OSError:
        return None
    while True:
        for name in PROJECT_FILES:
            candidate = os.path.join(d, name)
            if os.path.isfile(candidate):
                return candidate
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


# ---------------------------------------------------------------------------
# YAML
# ---------------------------------------------------------------------------

def _scalar(v):
    v = v.strip()
    if v == "" or v in ("~", "null", "Null", "NULL"):
        return None
    if (v[0] == v[-1]) and v[0] in "\"'" and len(v) >= 2:
        return v[1:-1]
    low = v.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        return [_scalar(x) for x in inner.split(",")] if inner else []
    if v.startswith("{") and v.endswith("}"):
        inner = v[1:-1].strip()
        out = {}
        if inner:
            for part in inner.split(","):
                k, _, val = part.partition(":")
                out[_scalar(k)] = _scalar(val)
        return out
    if re.match(r"^-?\d+$", v):
        return int(v)
    return v


def _fallback_yaml(text):
    """Very small YAML subset parser (mappings, lists, scalars)."""
    lines = []
    for raw in text.splitlines():
        stripped = raw.split(" #")[0].rstrip() if not raw.lstrip().startswith("#") else ""
        if not stripped.strip() or stripped.strip() == "---":
            continue
        indent = len(stripped) - len(stripped.lstrip())
        lines.append((indent, stripped.strip()))

    def parse_block(i, indent):
        if i >= len(lines):
            return None, i
        if lines[i][1].startswith("- ") or lines[i][1] == "-":
            out = []
            while i < len(lines) and lines[i][0] == indent and lines[i][1].startswith("-"):
                item = lines[i][1][1:].strip()
                i += 1
                if item:
                    out.append(_scalar(item))
                else:
                    val, i = parse_block(i, lines[i][0]) if i < len(lines) else (None, i)
                    out.append(val)
            return out, i
        out = {}
        while i < len(lines) and lines[i][0] == indent:
            content = lines[i][1]
            m = re.match(r"^(\"[^\"]*\"|'[^']*'|[^:]+):(\s+(.*))?$", content)
            if not m:
                raise ConfigError("Unable to parse YAML line: %s" % content)
            key = _scalar(m.group(1))
            rest = (m.group(3) or "").strip()
            i += 1
            if rest:
                out[key] = _scalar(rest)
            elif i < len(lines) and (lines[i][0] > indent or
                                     (lines[i][0] == indent and lines[i][1].startswith("-"))):
                out[key], i = parse_block(i, lines[i][0])
            else:
                out[key] = None
        return out, i

    if not lines:
        return None
    val, _ = parse_block(0, lines[0][0])
    return val


def load_yaml(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return {}
    try:
        if _yaml is not None:
            data = _yaml.safe_load(text)
        else:
            data = _fallback_yaml(text)
    except Exception as e:  # noqa
        raise ConfigError("Unable to parse config file '%s': %s" % (path, e))
    if not isinstance(data, dict):
        return {}
    return data


def _dump_scalar(v):
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, (int, float)):
        return str(v)
    s = str(v)
    if s == "" or re.search(r"(^[\s\-?:,\[\]{}#&*!|>'\"%`])|(: )|( #)|(\s$)", s) \
            or s.lower() in ("true", "false", "yes", "no", "null", "on", "off", "~") \
            or re.match(r"^-?\d+(\.\d+)?$", s):
        return json.dumps(s)
    return s


def _dump_key(k):
    k = str(k)
    if ALIAS_RE.match(k):
        return k
    return _dump_scalar(k)


def dump_yaml(data, indent=0):
    """Render a mapping as YAML (keys like @alias stay unquoted)."""
    pad = "  " * indent
    out = []
    if isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, dict):
                if v:
                    out.append("%s%s:" % (pad, _dump_key(k)))
                    out.extend(dump_yaml(v, indent + 1))
                else:
                    out.append("%s%s: {}" % (pad, _dump_key(k)))
            elif isinstance(v, list):
                if v:
                    out.append("%s%s:" % (pad, _dump_key(k)))
                    out.extend(dump_yaml(v, indent + 1))
                else:
                    out.append("%s%s: []" % (pad, _dump_key(k)))
            else:
                out.append("%s%s: %s" % (pad, _dump_key(k), _dump_scalar(v)))
    elif isinstance(data, list):
        for v in data:
            if isinstance(v, (dict, list)) and v:
                sub = dump_yaml(v, indent + 1)
                out.append("%s- %s" % (pad, sub[0].strip()))
                out.extend(sub[1:])
            else:
                out.append("%s- %s" % (pad, _dump_key(v) if isinstance(v, str) else _dump_scalar(v)))
    return out


# ---------------------------------------------------------------------------
# Loading with inheritance
# ---------------------------------------------------------------------------

def _merge(base, new, append):
    out = dict(base)
    for k, v in new.items():
        if append and isinstance(v, list) and isinstance(out.get(k), list):
            out[k] = list(out[k]) + list(v)
        else:
            out[k] = v
    return out


def load_config_file(path, spec, _seen=None):
    """Load a config file (resolving `_: inherit`).

    Returns (values, aliases, merge_flag) where aliases maps
    name -> (value, defining_dir).
    """
    _seen = set(_seen or ())
    real = os.path.realpath(path)
    if real in _seen:
        return {}, {}, False
    _seen.add(real)
    data = load_yaml(path)
    base_dir = os.path.dirname(os.path.abspath(path))
    meta = data.get("_") if isinstance(data.get("_"), dict) else {}
    append = bool(meta.get("merge"))

    values, aliases = {}, {}
    inherit = meta.get("inherit")
    if inherit:
        inherit = os.path.expanduser(str(inherit))
        if not os.path.isabs(inherit):
            inherit = os.path.join(base_dir, inherit)
        if os.path.isfile(inherit):
            values, aliases, _ = load_config_file(inherit, spec, _seen)

    own_values = {}
    own_aliases = {}
    for k, v in data.items():
        if k == "_":
            continue
        k = str(k)
        if k.startswith("@"):
            own_aliases[k] = (v, base_dir)
        elif k in spec and spec[k].get("file"):
            own_values[k] = v
    values = _merge(values, own_values, append)
    for name, entry in own_aliases.items():
        aliases[name] = entry
    return values, aliases, append


def absolutize_alias(value, base_dir):
    if isinstance(value, dict) and "path" in value and "ssh" not in value \
            and isinstance(value["path"], str):
        p = os.path.expanduser(value["path"])
        if not os.path.isabs(p):
            p = os.path.normpath(os.path.join(base_dir, p))
        value = dict(value)
        value["path"] = p
    return value


class Config:
    def __init__(self, spec):
        self.spec = spec
        self.global_path = global_config_path()
        self.project_path = find_project_config()
        self.values = {}
        self.sources = {}
        self.aliases = {}
        self.alias_sources = {}

    def load(self):
        for name, s in self.spec.items():
            if "default" in s:
                d = s["default"]
                self.values[name] = list(d) if isinstance(d, list) else d
                self.sources[name] = "default"
        for label, path in (("global", self.global_path), ("project", self.project_path)):
            if not path or not os.path.isfile(path):
                continue
            vals, aliases, append = load_config_file(path, self.spec)
            for k, v in vals.items():
                if append and isinstance(v, list) and isinstance(self.values.get(k), list) \
                        and self.sources.get(k) != "default":
                    self.values[k] = list(self.values[k]) + list(v)
                else:
                    self.values[k] = v
                self.sources[k] = label
            for name, (val, base_dir) in aliases.items():
                self.aliases[name] = absolutize_alias(val, base_dir)
                self.alias_sources[name] = path
        runtime_alias = os.environ.get("APPCTL_RUNTIME_ALIAS")
        if runtime_alias:
            try:
                decoded = json.loads(runtime_alias)
            except ValueError:
                decoded = None
            if isinstance(decoded, dict):
                for name, val in decoded.items():
                    if str(name).startswith("@"):
                        self.aliases[str(name)] = absolutize_alias(val, os.getcwd())
                        self.alias_sources[str(name)] = "runtime"
        real = [a for a in self.aliases if a != "@all"]
        if real and "@all" not in self.aliases:
            self.aliases = dict([("@all", ALL_ALIAS_DESC)] + list(self.aliases.items()))
        return self

    def registered_aliases(self):
        """Aliases excluding the auto-registered @all."""
        return [a for a in self.aliases if a != "@all"]


def ensure_global_defaults(path, explicit):
    """Make sure the global config contains `locale` and `installer_version`."""
    data = {}
    exists = os.path.isfile(path)
    if exists:
        try:
            data = load_yaml(path)
        except ConfigError:
            return
    missing = []
    if "locale" not in data:
        missing.append(("locale", "en_US"))
    if "installer_version" not in data:
        missing.append(("installer_version", "stable"))
    if not missing:
        return
    try:
        d = os.path.dirname(path)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        prefix = ""
        if exists:
            with open(path, "r", encoding="utf-8") as fh:
                content = fh.read()
            if content and not content.endswith("\n"):
                prefix = "\n"
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(prefix + "".join("%s: %s\n" % kv for kv in missing))
    except OSError as e:
        if explicit:
            raise ConfigError("Unable to write the global config file '%s': %s."
                              % (path, e.strerror or e))
