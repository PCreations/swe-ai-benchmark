"""Configuration loading for appctl: minimal YAML, inheritance, discovery."""

import json
import os
import re

PROJECT_FILES = ("appctl.local.yml", "appctl.yml")
ALIAS_RE = re.compile(r"^@[A-Za-z0-9_.\-]+$")

# name -> spec. runtime: accepted as --flag; file: accepted in config files.
GLOBAL_PARAM_SPECS = {
    "disabled_commands": {"runtime": False, "file": True, "default": []},
    "projects_path": {"runtime": False, "file": True, "default": None},
    "locale": {"runtime": False, "file": True, "default": "en_US"},
    "cert-email": {"runtime": False, "file": True, "default": None},
    "env": {"runtime": False, "file": True, "default": None},
    "admin-email": {"runtime": False, "file": True, "default": None},
    "sysctl": {"runtime": False, "file": True, "default": None},
    "skip-tty": {"runtime": False, "file": True, "default": False},
    "custom-compose": {"runtime": False, "file": True, "default": None},
    "installer_version": {"runtime": False, "file": True,
                          "default": "stable"},
    "color": {"runtime": True, "file": True, "default": "auto"},
    "debug": {"runtime": True, "file": False, "default": False},
    "quiet": {"runtime": True, "file": False, "default": False},
}

AUTO_CREATE_DEFAULTS = (("locale", "en_US"), ("installer_version", "stable"))


class ConfigError(Exception):
    pass


# ---------------------------------------------------------------------------
# Minimal YAML subset parser
# ---------------------------------------------------------------------------

def _strip_comment(line):
    out = []
    quote = None
    i = 0
    while i < len(line):
        c = line[i]
        if quote:
            if c == "\\" and quote == '"' and i + 1 < len(line):
                out.append(c)
                out.append(line[i + 1])
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in "\"'":
            if not out or out[-1] in " \t:-[{,":
                quote = c
        elif c == "#" and (not out or out[-1] in " \t"):
            break
        out.append(c)
        i += 1
    return "".join(out).rstrip()


def _split_flow(text):
    items, depth, quote, cur = [], 0, None, []
    for c in text:
        if quote:
            cur.append(c)
            if c == quote:
                quote = None
            continue
        if c in "\"'":
            quote = c
        elif c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
        elif c == "," and depth == 0:
            items.append("".join(cur).strip())
            cur = []
            continue
        cur.append(c)
    if "".join(cur).strip():
        items.append("".join(cur).strip())
    return items


def _find_key_sep(text):
    """Return index of the ':' separating key and value, or -1."""
    quote = None
    if text[:1] in "\"'":
        quote = text[0]
        end = text.find(quote, 1)
        while quote == '"' and end > 0 and text[end - 1] == "\\":
            end = text.find(quote, end + 1)
        if end < 0:
            return -1
        rest = text[end + 1:]
        if rest.startswith(":") and (len(rest) == 1 or rest[1] in " \t"):
            return end + 1
        return -1
    for i, c in enumerate(text):
        if c == ":" and (i + 1 == len(text) or text[i + 1] in " \t"):
            return i
        if c in "[{":
            return -1
    return -1


def _scalar(text):
    text = text.strip()
    if text == "":
        return None
    if text[0] == '"' and text[-1] == '"' and len(text) >= 2:
        try:
            return json.loads(text)
        except ValueError:
            return text[1:-1]
    if text[0] == "'" and text[-1] == "'" and len(text) >= 2:
        return text[1:-1].replace("''", "'")
    if text[0] == "[" and text[-1] == "]":
        return [_scalar(x) for x in _split_flow(text[1:-1])]
    if text[0] == "{" and text[-1] == "}":
        out = {}
        for item in _split_flow(text[1:-1]):
            idx = _find_key_sep(item)
            if idx < 0:
                out[_scalar(item)] = None
            else:
                out[_scalar(item[:idx])] = _scalar(item[idx + 1:])
        return out
    low = text.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if low in ("null", "~"):
        return None
    if re.match(r"^[-+]?\d+$", text):
        return int(text)
    if re.match(r"^[-+]?\d*\.\d+$", text):
        return float(text)
    return text


def yaml_load(text):
    lines = []
    for raw in text.splitlines():
        if raw.strip() in ("---", "..."):
            continue
        line = _strip_comment(raw.replace("\t", "  "))
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        lines.append((indent, line.strip()))
    if not lines:
        return None
    value, pos = _parse_block(lines, 0, lines[0][0])
    if pos != len(lines):
        raise ConfigError("Invalid YAML near: %s" % lines[pos][1])
    return value


def _parse_block(lines, pos, indent):
    first = lines[pos][1]
    if first == "-" or first.startswith("- "):
        return _parse_seq(lines, pos, indent)
    if _find_key_sep(first) >= 0:
        return _parse_map(lines, pos, indent)
    return _scalar(first), pos + 1


def _parse_value_after(lines, pos, indent, inline):
    """Parse a value whose inline part is `inline`; children are deeper."""
    if inline != "":
        return _scalar(inline), pos
    if pos < len(lines) and lines[pos][0] > indent:
        return _parse_block(lines, pos, lines[pos][0])
    # sequence at same indent as key is allowed in YAML for mappings
    if pos < len(lines) and lines[pos][0] == indent and \
            (lines[pos][1] == "-" or lines[pos][1].startswith("- ")):
        return _parse_seq(lines, pos, indent)
    return None, pos


def _parse_map(lines, pos, indent):
    out = {}
    while pos < len(lines):
        ind, text = lines[pos]
        if ind < indent:
            break
        if ind > indent:
            raise ConfigError("Invalid YAML indentation near: %s" % text)
        idx = _find_key_sep(text)
        if idx < 0:
            break
        key = _scalar(text[:idx])
        value, pos = _parse_value_after(lines, pos + 1, indent,
                                        text[idx + 1:].strip())
        out[key] = value
    return out, pos


def _parse_seq(lines, pos, indent):
    out = []
    while pos < len(lines):
        ind, text = lines[pos]
        if ind != indent or not (text == "-" or text.startswith("- ")):
            break
        rest = text[1:].strip()
        if rest == "":
            value, pos = _parse_value_after(lines, pos + 1, indent, "")
            out.append(value)
            continue
        sub_indent = indent + (len(text) - len(text[1:].lstrip()))
        if _find_key_sep(rest) >= 0 and rest[0] not in "[{":
            # inline mapping start: re-inject as a block at sub_indent
            new_lines = lines[:pos] + [(sub_indent, rest)] + lines[pos + 1:]
            value, npos = _parse_map(new_lines, pos, sub_indent)
            lines[:] = new_lines
            out.append(value)
            pos = npos
            continue
        out.append(_scalar(rest))
        pos += 1
    return out, pos


def _yaml_quote(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    return json.dumps(value) if not re.match(r"^[A-Za-z0-9_.\-/]+$",
                                             str(value)) else str(value)


# ---------------------------------------------------------------------------
# File loading with inheritance
# ---------------------------------------------------------------------------

def merge_values(base, override, append):
    if isinstance(base, dict) and isinstance(override, dict):
        out = dict(base)
        for k, v in override.items():
            out[k] = merge_values(base[k], v, append) if k in base else v
        return out
    if append and isinstance(base, list) and isinstance(override, list):
        return list(base) + list(override)
    return override


def load_file(path, _seen=None):
    """Load a config file, resolving `_: {inherit, merge}`.

    Returns (data, alias_dirs) where alias_dirs maps alias name to the
    directory of the file that defined it.
    """
    path = os.path.abspath(path)
    seen = set(_seen or ())
    if path in seen:
        raise ConfigError("Error: Circular config inheritance: %s" % path)
    seen.add(path)
    try:
        with open(path, encoding="utf-8") as fh:
            data = yaml_load(fh.read())
    except OSError as e:
        raise ConfigError("Error: Cannot read config file '%s': %s"
                          % (path, e.strerror or e))
    except ConfigError as e:
        raise ConfigError("Error: Invalid config file '%s': %s" % (path, e))
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigError("Error: Config file '%s' must contain a mapping."
                          % path)
    here = os.path.dirname(path)
    meta = data.pop("_", None) or {}
    if not isinstance(meta, dict):
        meta = {}
    alias_dirs = {k: here for k in data if isinstance(k, str)
                  and k.startswith("@")}
    inherit = meta.get("inherit")
    if inherit:
        base_path = os.path.expanduser(str(inherit))
        if not os.path.isabs(base_path):
            base_path = os.path.join(here, base_path)
        base, base_dirs = load_file(base_path, seen)
        data = merge_values(base, data, bool(meta.get("merge")))
        merged_dirs = dict(base_dirs)
        merged_dirs.update(alias_dirs)
        alias_dirs = merged_dirs
    return data, alias_dirs


def find_project_config(start):
    d = os.path.abspath(start)
    while True:
        for name in PROJECT_FILES:
            p = os.path.join(d, name)
            if os.path.isfile(p):
                return p
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def root_dir():
    r = os.environ.get("APPCTL_ROOT_DIR")
    if r:
        return r
    return os.path.join(os.path.expanduser("~"), ".appctl")


def global_config_path():
    p = os.environ.get("APPCTL_CONFIG_PATH")
    if p:
        return p
    return os.path.join(root_dir(), "config", "config.yml")


def packages_dir():
    p = os.environ.get("APPCTL_PACKAGES_DIR")
    if p:
        return p
    return os.path.join(root_dir(), "packages")


def ensure_global_config(path):
    """Create the global config / add missing auto defaults."""
    existing = {}
    text = ""
    if os.path.isfile(path):
        existing, _ = load_file(path)
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    missing = [(k, v) for k, v in AUTO_CREATE_DEFAULTS if k not in existing]
    if not missing:
        return
    if text and not text.endswith("\n"):
        text += "\n"
    for k, v in missing:
        text += "%s: %s\n" % (k, _yaml_quote(v))
    try:
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
    except OSError as e:
        raise ConfigError("Error: Cannot write global config file '%s': %s"
                          % (path, e.strerror or e))


class Config:
    def __init__(self):
        self.values = {k: (list(s["default"]) if isinstance(s["default"], list)
                           else s["default"])
                       for k, s in GLOBAL_PARAM_SPECS.items()}
        self.aliases = {}  # name -> definition
        self.global_path = None
        self.project_path = None

    def _apply_file(self, data, alias_dirs):
        for key, value in data.items():
            if not isinstance(key, str):
                continue
            if key.startswith("@"):
                self.aliases[key] = _absolutize(value, alias_dirs.get(key))
            elif key in GLOBAL_PARAM_SPECS and GLOBAL_PARAM_SPECS[key]["file"]:
                self.values[key] = value

    def apply_runtime(self, runtime):
        for key, value in runtime.items():
            spec = GLOBAL_PARAM_SPECS.get(key)
            if spec and spec["runtime"]:
                self.values[key] = value

    @property
    def disabled_commands(self):
        v = self.values.get("disabled_commands") or []
        if isinstance(v, str):
            v = [v]
        return [" ".join(str(x).split()) for x in v if x is not None]


def _absolutize(value, base_dir):
    if isinstance(value, dict) and "path" in value and "ssh" not in value \
            and base_dir and value["path"] is not None:
        p = os.path.expanduser(str(value["path"]))
        if not os.path.isabs(p):
            p = os.path.normpath(os.path.join(base_dir, p))
        value = dict(value)
        value["path"] = p
    return value


def load_config(cwd=None):
    cfg = Config()
    gpath = global_config_path()
    cfg.global_path = gpath
    ensure_global_config(gpath)
    if os.path.isfile(gpath):
        cfg._apply_file(*load_file(gpath))
    ppath = find_project_config(cwd or os.getcwd())
    cfg.project_path = ppath
    if ppath:
        cfg._apply_file(*load_file(ppath))
    raw = os.environ.get("APPCTL_RUNTIME_ALIAS")
    if raw:
        try:
            rt = json.loads(raw)
        except ValueError:
            raise ConfigError("Error: APPCTL_RUNTIME_ALIAS must be a "
                              "JSON-encoded object.")
        if not isinstance(rt, dict):
            raise ConfigError("Error: APPCTL_RUNTIME_ALIAS must be a "
                              "JSON-encoded object.")
        base = cwd or os.getcwd()
        for k, v in rt.items():
            if isinstance(k, str) and k.startswith("@"):
                cfg.aliases[k] = _absolutize(v, base)
    if cfg.aliases and "@all" not in cfg.aliases:
        cfg.aliases["@all"] = None  # auto-registered broadcast
    return cfg
