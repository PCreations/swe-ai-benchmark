"""Output, logging, formatting and user interaction helpers for appctl."""

import csv
import io
import json
import os
import platform
import re
import sys
import time
from datetime import datetime, timezone

START_TIME = time.monotonic()

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
RESET = "\x1b[0m"
PREFIX_COLORS = {
    "Error:": "\x1b[31;1m",    # bold red
    "Warning:": "\x1b[33;1m",  # bold yellow
    "Success:": "\x1b[32;1m",  # bold green
    "Debug:": "\x1b[36;1m",    # bold cyan
}
ERROR_BOX = "\x1b[41;37;1m"   # white on red background
LOG_DELIMITER = "=" * 72

_TRUE = ("1", "true", "yes", "on", "always")
_FALSE = ("0", "false", "no", "off", "never")


class OutputError(Exception):
    """Raised by helpers to signal an error; handled by the caller."""

    def __init__(self, message, code=1, sensitive=False):
        super().__init__(message)
        self.message = message
        self.code = code
        self.sensitive = sensitive


def strip_prefix(message, prefix):
    if message.startswith(prefix + " "):
        return message[len(prefix) + 1:]
    if message.startswith(prefix):
        return message[len(prefix):].lstrip()
    return message


class Output:
    def __init__(self):
        self.color_setting = "auto"
        self.quiet = False
        self.debug = False  # False | True | group name
        self.log_enabled = True
        self.log_path = None
        self._log_started = False

    # -- configuration ---------------------------------------------------
    def configure(self, values):
        self.color_setting = values.get("color", "auto")
        q = values.get("quiet", False)
        self.quiet = _truthy(q) if not isinstance(q, bool) else q
        d = values.get("debug", False)
        if isinstance(d, str):
            low = d.strip().lower()
            if low in _TRUE or low == "":
                d = True
            elif low in _FALSE:
                d = False
            else:
                d = d.strip()
        self.debug = d

    @property
    def color(self):
        v = self.color_setting
        if isinstance(v, bool):
            return v
        if v is None:
            v = "auto"
        low = str(v).strip().lower()
        if low in _TRUE:
            return True
        if low in _FALSE:
            return False
        try:
            tty = sys.stdout.isatty()
        except (AttributeError, ValueError):
            tty = False
        return tty and platform.system() != "Windows" and os.name != "nt"

    # -- low-level -------------------------------------------------------
    def colorize(self, text):
        if not self.color:
            return text
        for prefix, code in PREFIX_COLORS.items():
            if text.startswith(prefix):
                return code + prefix + RESET + text[len(prefix):]
        return text

    def _write(self, stream, text):
        stream.write(text + "\n")
        stream.flush()

    # -- logging ---------------------------------------------------------
    def start_log(self, path, invocation):
        self.log_path = path
        if not self.log_enabled:
            return
        self._append([LOG_DELIMITER,
                      "%s Invocation: %s" % (_timestamp(), invocation)])

    def log(self, text):
        if not self.log_enabled or not self.log_path:
            return
        text = ANSI_RE.sub("", text)
        ts = _timestamp()
        self._append(["%s %s" % (ts, line) for line in text.split("\n")])

    def _append(self, lines):
        try:
            os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
        except OSError:
            pass

    # -- message categories ---------------------------------------------
    def error_text(self, message, sensitive=False):
        """Write an error message (without exiting)."""
        if not message.startswith("Error:"):
            message = "Error: " + message
        lines = message.split("\n")
        if len(lines) > 1 and self.color:
            width = max(len(l) for l in lines)
            rendered = "\n".join(ERROR_BOX + " " + l.ljust(width) + " "
                                 + RESET for l in lines)
        else:
            rendered = self.colorize(message)
        self._write(sys.stderr, rendered)
        if not sensitive:
            self.log(message)

    def error(self, message, code=1, sensitive=False):
        raise OutputError(message, code, sensitive)

    def warning(self, message):
        message = "Warning: " + strip_prefix(message, "Warning:")
        self._write(sys.stderr, self.colorize(message))
        self.log(message)

    def success(self, message):
        if self.quiet:
            return
        message = "Success: " + strip_prefix(message, "Success:")
        self._write(sys.stdout, self.colorize(message))

    def info(self, message, sensitive=False):
        if self.quiet:
            return
        self._write(sys.stdout, message)
        if not sensitive:
            self.log(message)

    def debug_msg(self, message, group=None):
        if not self.debug:
            return
        active = self.debug if isinstance(self.debug, str) else None
        if active is not None and group != active:
            return
        elapsed = time.monotonic() - START_TIME
        tag = ("(%s) " % active) if active else ""
        text = "Debug: %s%s (%.3fs)" % (tag, message, elapsed)
        self._write(sys.stderr, self.colorize(text))
        self.log(text)

    # -- user input -----------------------------------------------------
    def prompt(self, question):
        sys.stdout.write(question)
        sys.stdout.flush()
        try:
            line = sys.stdin.readline()
        except (OSError, ValueError, AttributeError):
            line = ""
        if not line.endswith("\n"):
            sys.stdout.write("\n")
            sys.stdout.flush()
        return line.strip().lower()

    def confirm(self, question, assoc=None):
        if assoc and assoc.get("yes"):
            return True
        answer = self.prompt("%s [y/n] " % question)
        if answer != "y":
            self.warning("Operation cancelled.")
            return False
        return True


def _truthy(v):
    return str(v).strip().lower() in _TRUE


def _timestamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


OUT = Output()


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------

FORMATS = ("table", "csv", "json", "yaml", "count", "ids")


def _cell(value):
    if isinstance(value, (list, dict)):
        return json.dumps(value)
    if value is None:
        return ""
    if value is True:
        return "true"
    if value is False:
        return "false"
    return str(value)


def _resolve_field(item, name, prefix=None):
    if name in item:
        return name
    lowered = {k.lower(): k for k in item}
    if name.lower() in lowered:
        return lowered[name.lower()]
    if prefix:
        pname = "%s_%s" % (prefix, name)
        if pname.lower() in lowered:
            return lowered[pname.lower()]
        lp = (prefix + "_").lower()
        if name.lower().startswith(lp) and name.lower()[len(lp):] in lowered:
            return lowered[name.lower()[len(lp):]]
    return None


def _yaml_scalar(value):
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        return str(value)
    s = str(value)
    if s == "" or re.search(r"[:#\[\]{},&*!|>'\"%@`]|^\s|\s$|^-", s) or \
            s.lower() in ("null", "true", "false", "yes", "no", "~") or \
            re.match(r"^[-+]?\d", s):
        return json.dumps(s)
    return s


def to_yaml(value, indent=0):
    pad = "  " * indent
    lines = []
    if isinstance(value, dict):
        if not value:
            return pad + "{}"
        for k, v in value.items():
            if isinstance(v, (dict, list)) and v:
                lines.append("%s%s:" % (pad, _yaml_scalar(k)))
                lines.append(to_yaml(v, indent + 1))
            else:
                lines.append("%s%s: %s" % (pad, _yaml_scalar(k),
                                           _yaml_inline(v)))
    elif isinstance(value, list):
        if not value:
            return pad + "[]"
        for v in value:
            if isinstance(v, (dict, list)) and v:
                sub = to_yaml(v, indent + 1).split("\n")
                lines.append("%s- %s" % (pad, sub[0].lstrip()))
                lines.extend(sub[1:])
            else:
                lines.append("%s- %s" % (pad, _yaml_inline(v)))
    else:
        return pad + _yaml_scalar(value)
    return "\n".join(lines)


def _yaml_inline(v):
    if isinstance(v, dict):
        return "{}"
    if isinstance(v, list):
        return "[]"
    return _yaml_scalar(v)


def format_items(items, fmt="table", fields=None, field=None,
                 default_fields=None, prefix=None, id_field="id"):
    """Render result items; returns the text to print (no trailing \\n)."""
    items = [dict(i) for i in items]
    fmt = (fmt or "table").lower()
    if fmt not in FORMATS:
        raise OutputError("Error: Invalid format: %s." % fmt)

    if field is not None:
        out = []
        for item in items:
            key = _resolve_field(item, field, prefix)
            if key is None:
                raise OutputError("Error: Invalid field: %s." % field)
            v = item[key]
            out.append(json.dumps(v) if isinstance(v, (list, dict))
                       and fmt != "json" else
                       (json.dumps(v, indent=4) if fmt == "json"
                        else _cell(v)))
        return "\n".join(out)

    if fields:
        if isinstance(fields, str):
            fields = [f.strip() for f in fields.split(",") if f.strip()]
        columns = []
        for f in fields:
            key = None
            if items:
                key = _resolve_field(items[0], f, prefix)
            elif default_fields:
                key = _resolve_field({k: None for k in default_fields}, f,
                                     prefix)
            if key is None:
                raise OutputError("Error: Invalid field: %s." % f)
            columns.append(key)
    elif default_fields:
        columns = list(default_fields)
    else:
        columns = []
        for item in items:
            for k in item:
                if k not in columns:
                    columns.append(k)
    rows = [{c: item.get(c) for c in columns} for item in items]

    if fmt == "count":
        return str(len(rows))
    if fmt == "ids":
        key = id_field
        return " ".join(_cell(item.get(key)) for item in items)
    if fmt == "json":
        return json.dumps(rows, indent=4)
    if fmt == "yaml":
        return "---\n" + to_yaml(rows)
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(columns)
        for r in rows:
            w.writerow([_cell(r[c]) for c in columns])
        return buf.getvalue().rstrip("\n")
    # table
    if len(rows) == 1:
        width = max((len(c) for c in columns), default=0)
        return "\n".join("%s  %s" % (c.ljust(width), _cell(rows[0][c]))
                         for c in columns)
    widths = {c: len(c) for c in columns}
    for r in rows:
        for c in columns:
            widths[c] = max(widths[c], len(_cell(r[c])))
    sep = "+" + "+".join("-" * (widths[c] + 2) for c in columns) + "+"

    def line(vals):
        return "|" + "|".join(" %s " % v.ljust(widths[c])
                              for c, v in zip(columns, vals)) + "|"
    out = [sep, line(columns), sep]
    out += [line([_cell(r[c]) for c in columns]) for r in rows]
    out.append(sep)
    return "\n".join(out)
