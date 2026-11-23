"""Format-specific load/dump handlers that try to preserve original styling."""

import configparser
import io
import json
import re
from collections.abc import Mapping

import tomlkit
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap


class Doc:
    def __init__(self, data, meta=None):
        self.data = data
        self.meta = meta or {}


def to_plain(x):
    if hasattr(x, "unwrap") and not isinstance(x, (str, int, float, bool)):
        try:
            x = x.unwrap()
        except Exception:
            pass
    if isinstance(x, Mapping):
        return {str(k): to_plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [to_plain(v) for v in x]
    return x


def newline_of(text):
    return "\r\n" if "\r\n" in text else "\n"


# --------------------------------------------------------------------------
# JSON
# --------------------------------------------------------------------------

class JsonFormat:
    supports_null = True

    @staticmethod
    def empty():
        return {}

    @staticmethod
    def convert_value(v):
        return v

    @staticmethod
    def canonical(data):
        return data

    @staticmethod
    def load(text):
        data = json.loads(text)
        stripped = text.strip()
        indent = None
        m = re.search(r"\n([ \t]+)\S", stripped)
        if m:
            ws = m.group(1)
            indent = ws if "\t" in ws else len(ws)
        elif "\n" in stripped:
            indent = 0
        compact_sep = None
        if indent is None and stripped:
            # single-line JSON: detect separator spacing
            has_space_colon = re.search(r'"\s*:\s', stripped) is not None
            has_space_comma = re.search(r",\s", stripped) is not None
            compact_sep = ("," + (" " if has_space_comma else ""),
                           ":" + (" " if has_space_colon else ""))
        ascii_escapes = re.search(r"\\u[0-9a-fA-F]{4}", text) is not None
        trailing = text[len(text.rstrip()):]
        return Doc(data, {
            "indent": indent,
            "sep": compact_sep,
            "ensure_ascii": ascii_escapes,
            "trailing": trailing,
            "nl": newline_of(text),
        })

    @staticmethod
    def dump(doc):
        m = doc.meta
        if m["indent"] is None:
            out = json.dumps(doc.data, separators=m["sep"] or (", ", ": "),
                             ensure_ascii=m["ensure_ascii"])
        else:
            out = json.dumps(doc.data, indent=m["indent"], ensure_ascii=m["ensure_ascii"])
        if m["nl"] != "\n":
            out = out.replace("\n", m["nl"])
        return out + m["trailing"]


# --------------------------------------------------------------------------
# YAML
# --------------------------------------------------------------------------

def _detect_yaml_indent(text):
    mapping = None
    sequence = None
    offset = None
    lines = [l for l in text.splitlines() if l.strip() and not l.lstrip().startswith("#")]
    for prev, line in zip(lines, lines[1:]):
        p_ind = len(prev) - len(prev.lstrip(" "))
        ind = len(line) - len(line.lstrip(" "))
        prev_s = prev.strip()
        if not prev_s.endswith(":") or prev_s.startswith("- "):
            continue
        if line.lstrip().startswith("- "):
            if offset is None and ind >= p_ind:
                offset = ind - p_ind
        elif mapping is None and ind > p_ind:
            mapping = ind - p_ind
        if mapping is not None and offset is not None:
            break
    mapping = mapping or 2
    if offset is None:
        offset = 0
    sequence = offset + 2
    if sequence < offset + 2:
        sequence = offset + 2
    return mapping, sequence, offset


def _make_yaml():
    y = YAML(typ="rt")
    y.preserve_quotes = True
    y.width = 4096
    return y


class YamlFormat:
    supports_null = True

    @staticmethod
    def empty():
        return CommentedMap()

    @staticmethod
    def convert_value(v):
        return v

    @staticmethod
    def canonical(data):
        return data

    @staticmethod
    def load(text):
        y = _make_yaml()
        data = y.load(text)
        explicit_start = text.lstrip().startswith("---")
        return Doc(data, {
            "indent": _detect_yaml_indent(text),
            "explicit_start": explicit_start,
            "nl": newline_of(text),
            "trailing_nl": text.endswith("\n") or text == "",
        })

    @staticmethod
    def dump(doc):
        y = _make_yaml()
        mapping, sequence, offset = doc.meta["indent"]
        y.indent(mapping=mapping, sequence=sequence, offset=offset)
        if doc.meta["explicit_start"]:
            y.explicit_start = True
        buf = io.StringIO()
        y.dump(doc.data, buf)
        out = buf.getvalue()
        if not doc.meta["trailing_nl"] and out.endswith("\n"):
            out = out[:-1]
        if doc.meta["nl"] != "\n":
            out = out.replace("\n", doc.meta["nl"])
        return out


# --------------------------------------------------------------------------
# TOML
# --------------------------------------------------------------------------

def _drop_nulls(v):
    if isinstance(v, Mapping):
        return {k: _drop_nulls(x) for k, x in v.items() if x is not None}
    if isinstance(v, list):
        return [_drop_nulls(x) for x in v if x is not None]
    return v


def is_tomlkit(x):
    return type(x).__module__.startswith("tomlkit")


def tomlkit_rename(mapping, old, new):
    container = getattr(mapping, "value", mapping)
    if not hasattr(container, "_insert_at"):
        container = mapping
    keys = list(mapping.keys())
    pos = keys.index(old)
    item = mapping.item(old) if hasattr(mapping, "item") else mapping[old]
    del mapping[old]
    try:
        body_idx = None
        # locate the body index of the key that now occupies `pos`
        if pos < len(keys) - 1:
            next_key = keys[pos + 1]
            for i, (k, _) in enumerate(container.body):
                if k is not None and k.key == next_key:
                    body_idx = i
                    break
        if body_idx is None:
            mapping[new] = item
        else:
            container._insert_at(body_idx, new, item)
    except Exception:
        if new not in mapping:
            mapping[new] = item


class TomlFormat:
    supports_null = False

    @staticmethod
    def empty():
        return tomlkit.document()

    @staticmethod
    def convert_value(v):
        return _drop_nulls(v)

    @staticmethod
    def canonical(data):
        return data

    @staticmethod
    def load(text):
        return Doc(tomlkit.parse(text))

    @staticmethod
    def dump(doc):
        return tomlkit.dumps(doc.data)


# --------------------------------------------------------------------------
# INI
# --------------------------------------------------------------------------

def ini_str(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return ""
    if isinstance(v, (int, float, str)):
        return str(v)
    # Non-scalar values (lists/objects) are stored as their Python string form.
    return str(to_plain(v))


def _ini_normalize(data):
    """Return {section: {key: str}} from arbitrary data."""
    out = {}
    loose = {}
    for sec, body in data.items():
        if isinstance(body, Mapping):
            out[sec] = {str(k): ini_str(v) for k, v in body.items()}
        else:
            loose[sec] = ini_str(body)
    if loose:
        default = out.get(configparser.DEFAULTSECT, {})
        default.update(loose)
        out = {configparser.DEFAULTSECT: default, **{k: v for k, v in out.items()
                                                      if k != configparser.DEFAULTSECT}}
    return out


_SECT_RE = re.compile(r"\[(?P<header>.+)\]")
_KV_RE = re.compile(r"^(?P<prefix>\s*(?P<key>.*?)\s*(?P<sep>[=:])[ \t]*)(?P<value>.*?)(?P<eol>\r?\n?)$",
                    re.DOTALL)


def _parse_ini_structure(text):
    lines = text.splitlines(keepends=True)
    preamble = []
    sections = []  # list of dicts: name, header, entries, tail
    cur = None
    pending = []
    cur_entry = None
    for line in lines:
        stripped = line.strip()
        if cur is not None and cur_entry is not None and stripped and line[:1] in (" ", "\t") \
                and not pending:
            cur_entry["lines"].append(line)
            continue
        if not stripped or stripped[0] in "#;":
            pending.append(line)
            cur_entry = None
            continue
        m = _SECT_RE.match(stripped)
        if m:
            if cur is None:
                preamble.extend(pending)
            else:
                cur["tail"].extend(pending)
            pending = []
            cur = {"name": m.group("header"), "header": line, "entries": [], "tail": []}
            sections.append(cur)
            cur_entry = None
            continue
        if cur is None:
            preamble.extend(pending)
            pending = []
            preamble.append(line)
            continue
        km = _KV_RE.match(line)
        key = km.group("key") if km else stripped
        cur_entry = {"key": key, "pre": pending, "lines": [line]}
        pending = []
        cur["entries"].append(cur_entry)
    if cur is None:
        preamble.extend(pending)
    else:
        cur["tail"].extend(pending)
    return preamble, sections


class IniFormat:
    supports_null = True

    @staticmethod
    def empty():
        return {}

    @staticmethod
    def convert_value(v):
        return v

    @staticmethod
    def canonical(data):
        return _ini_normalize(data)

    @staticmethod
    def load(text):
        cp = configparser.ConfigParser(interpolation=None)
        cp.optionxform = str
        cp.read_string(text)
        data = {}
        defaults = dict(cp.defaults())
        if defaults:
            data[configparser.DEFAULTSECT] = defaults
        for sec in cp.sections():
            data[sec] = dict(cp._sections[sec])
        preamble, sections = _parse_ini_structure(text)
        style = " = "
        for s in sections:
            for e in s["entries"]:
                m = _KV_RE.match(e["lines"][0])
                if m:
                    pre = m.group("prefix")[len(m.group("prefix").rstrip()):]
                    before = re.search(r"(\s*)[=:]", m.group("prefix")).group(1)
                    style = before + m.group("sep") + (pre if pre else "")
                    break
            else:
                continue
            break
        return Doc(data, {
            "orig": _ini_normalize(data),
            "preamble": preamble,
            "sections": sections,
            "style": style,
            "nl": newline_of(text),
        })

    @staticmethod
    def dump(doc):
        nl = doc.meta["nl"]
        style = doc.meta["style"]
        orig = doc.meta["orig"]
        new = _ini_normalize(doc.data)
        struct = {s["name"]: s for s in doc.meta["sections"]}
        out = list(doc.meta["preamble"])

        def ensure_nl():
            if out and not out[-1].endswith("\n"):
                out[-1] = out[-1] + nl

        def fmt_value(v):
            return v.replace("\n", nl + "\t")

        for sec, body in new.items():
            s = struct.get(sec)
            if s is None:
                ensure_nl()
                if out and out[-1].strip():
                    out.append(nl)
                out.append(f"[{sec}]{nl}")
                for k, v in body.items():
                    out.append(f"{k}{style}{fmt_value(v)}{nl}")
                continue
            ensure_nl()
            out.append(s["header"])
            entries = {e["key"]: e for e in s["entries"]}
            old_body = orig.get(sec, {})
            for k, v in body.items():
                e = entries.get(k)
                if e is not None and old_body.get(k) == v:
                    ensure_nl()
                    out.extend(e["pre"])
                    out.extend(e["lines"])
                elif e is not None:
                    ensure_nl()
                    out.extend(e["pre"])
                    m = _KV_RE.match(e["lines"][0])
                    eol = nl
                    if m:
                        out.append(m.group("prefix") + fmt_value(v) + eol)
                    else:
                        out.append(f"{k}{style}{fmt_value(v)}{eol}")
                else:
                    ensure_nl()
                    out.append(f"{k}{style}{fmt_value(v)}{nl}")
            if s["tail"]:
                ensure_nl()
                out.extend(s["tail"])
        return "".join(out)


FORMATS = {
    ".json": JsonFormat,
    ".yaml": YamlFormat,
    ".yml": YamlFormat,
    ".toml": TomlFormat,
    ".ini": IniFormat,
}


def format_for(name):
    lower = name.lower()
    for ext, fmt in FORMATS.items():
        if lower.endswith(ext):
            return fmt
    return None
