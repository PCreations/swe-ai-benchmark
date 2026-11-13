"""Output, logging, colorization, prompting and result formatting for appctl."""

import csv
import io
import json
import os
import select
import sys
import time

try:  # pragma: no cover
    import yaml as _yaml
except ImportError:  # pragma: no cover
    _yaml = None

START_TIME = time.time()

REDACTED = "[REDACTED]"
LOG_DELIMITER = "=" * 72

# ---------------------------------------------------------------------------
# Colorization
# ---------------------------------------------------------------------------

COLORS = {
    "Error": "\x1b[31;1m",    # bright red
    "Warning": "\x1b[33;1m",  # bright yellow
    "Success": "\x1b[32;1m",  # bright green
    "Debug": "\x1b[34;1m",    # bright blue
}
RESET = "\x1b[0m"
BOX = "\x1b[37;41m"          # white on red background


class _ColorState:
    setting = "auto"


def set_color(setting):
    """setting: True (force), False (disable), or 'auto'."""
    if isinstance(setting, str):
        low = setting.strip().lower()
        if low in ("1", "true", "yes", "on", "always", "force"):
            setting = True
        elif low in ("0", "false", "no", "off", "never"):
            setting = False
        else:
            setting = "auto"
    elif setting is None:
        setting = "auto"
    _ColorState.setting = setting


def color_enabled():
    s = _ColorState.setting
    if s is True:
        return True
    if s is False:
        return False
    try:
        tty = sys.stdout.isatty()
    except (AttributeError, ValueError):
        tty = False
    return bool(tty) and os.name != "nt" and not sys.platform.startswith("win")


def colorize_prefix(label, kind=None):
    """Return '<label>:' optionally wrapped in the color for `kind`."""
    kind = kind or label
    text = "%s:" % label
    if color_enabled() and kind in COLORS:
        return "%s%s%s" % (COLORS[kind], text, RESET)
    return text


# ---------------------------------------------------------------------------
# File logging
# ---------------------------------------------------------------------------

class _Log:
    enabled = True
    started = False
    path_override = None


def log_path():
    if _Log.path_override:
        return _Log.path_override
    import appctl_config
    return os.path.join(appctl_config.root_dir(), "logs", "appctl.log")


def disable_file_log():
    _Log.enabled = False


def file_log_enabled():
    return _Log.enabled


def timestamp():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def write_log(label, message):
    """Append an entry to the log file. Never raises."""
    if not _Log.enabled:
        return
    try:
        path = log_path()
        d = os.path.dirname(path)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            if not _Log.started:
                fh.write(LOG_DELIMITER + "\n")
                _Log.started = True
            prefix = "[%s] " % timestamp()
            if label:
                prefix += "%s: " % label
            fh.write(prefix + str(message) + "\n")
    except (OSError, ValueError):
        pass


# ---------------------------------------------------------------------------
# Message categories
# ---------------------------------------------------------------------------

class _Flags:
    quiet = False
    debug = False  # False, True, or a group name


def set_quiet(value):
    _Flags.quiet = bool(value)


def set_debug(value):
    if value is None or value is False:
        _Flags.debug = False
    elif value is True or (isinstance(value, str) and value.strip() == ""):
        _Flags.debug = True
    elif isinstance(value, str) and value.strip().lower() in ("false", "0", "no", "off"):
        _Flags.debug = False
    elif isinstance(value, str) and value.strip().lower() in ("true", "1", "yes", "on"):
        _Flags.debug = True
    else:
        _Flags.debug = str(value)


def debug_setting():
    return _Flags.debug


def _write(stream, text):
    stream.write(text)
    try:
        stream.flush()
    except (OSError, ValueError):
        pass


def write_error(message, sensitive=False):
    """Write an error message (no exit)."""
    message = str(message)
    _write(sys.stderr, "%s %s\n" % (colorize_prefix("Error"), message))
    if sensitive:
        write_log("Error", "%s (details withheld: contains sensitive data)" % REDACTED)
    else:
        write_log("Error", message)


def write_error_box(lines, sensitive=False):
    """Display a multi-line error in a highlighted box on STDERR."""
    lines = [str(l) for l in lines]
    if not lines:
        lines = [""]
    lines[0] = "Error: " + lines[0]
    width = max(len(l) for l in lines)
    use_color = color_enabled()

    def box_line(text):
        body = " %s " % text.ljust(width)
        return "\t%s%s%s" % (BOX, body, RESET) if use_color else "\t%s" % body

    out = ["", box_line("")]
    out.extend(box_line(l) for l in lines)
    out.append(box_line(""))
    out.append("")
    _write(sys.stderr, "\n".join(out) + "\n")
    if sensitive:
        write_log("Error", "%s (details withheld: contains sensitive data)" % REDACTED)
    else:
        write_log("Error", "\n".join(lines)[len("Error: "):])


def warning(message):
    message = str(message)
    _write(sys.stderr, "%s %s\n" % (colorize_prefix("Warning"), message))
    write_log("Warning", message)


def success(message):
    if _Flags.quiet:
        return
    _write(sys.stdout, "%s %s\n" % (colorize_prefix("Success"), message))


def info(message, sensitive=False, redacted=None):
    """General informational output: STDOUT + log file, suppressed by --quiet."""
    message = str(message)
    if not _Flags.quiet:
        _write(sys.stdout, message + "\n")
    if sensitive:
        write_log("Info", redacted if redacted is not None else REDACTED)
    else:
        write_log("Info", message)


def elapsed():
    return "%.3fs" % (time.time() - START_TIME)


def debug(message, group=None, log_message=None):
    setting = _Flags.debug
    if not setting:
        return
    if setting is not True and group != setting:
        return
    label = "Debug (%s)" % group if group else "Debug"
    text = "%s (%s)" % (message, elapsed())
    _write(sys.stderr, "%s %s\n" % (colorize_prefix(label, "Debug"), text))
    logged = log_message if log_message is not None else message
    write_log(label, "%s (%s)" % (logged, elapsed()))


# ---------------------------------------------------------------------------
# User input
# ---------------------------------------------------------------------------

def prompt(question):
    """Show question, read one line from STDIN, return it lowercased & trimmed."""
    _write(sys.stdout, question)
    try:
        answer = sys.stdin.readline()
    except (OSError, ValueError, AttributeError):
        answer = ""
    return (answer or "").strip().lower()


def confirm(question, assoc=None):
    """Ask a [y/n] question. Returns True if confirmed, False otherwise."""
    if assoc and assoc.get("yes") not in (None, False):
        return True
    answer = prompt("%s [y/n] " % question)
    if answer != "y":
        warning("Operation cancelled.")
        return False
    return True


def read_stdin_value(timeout=0.5):
    """Read all of STDIN if it's piped and has data; otherwise return None."""
    stdin = sys.stdin
    if stdin is None:
        return None
    try:
        if stdin.isatty():
            return None
    except (ValueError, AttributeError):
        return None
    try:
        ready, _, _ = select.select([stdin], [], [], timeout)
    except (OSError, ValueError, TypeError):
        ready = [stdin]
    if not ready:
        return None
    try:
        data = stdin.read()
    except (OSError, ValueError):
        return None
    if data is None or data == "":
        return None
    return data


# ---------------------------------------------------------------------------
# Result formatting
# ---------------------------------------------------------------------------

FORMATS = ("table", "csv", "json", "yaml", "count", "ids")


class FormatError(Exception):
    pass


def stringify(value):
    if value is None:
        return ""
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (list, dict, tuple)):
        return json.dumps(value)
    return str(value)


def ascii_table(headers, rows):
    widths = [len(h) for h in headers]
    for r in rows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    sep = "+" + "+".join("-" * (w + 2) for w in widths) + "+"

    def fmt(cells):
        return "|" + "|".join(" %s " % c.ljust(widths[i]) for i, c in enumerate(cells)) + "|"

    out = [sep, fmt(headers), sep]
    out.extend(fmt(r) for r in rows)
    out.append(sep)
    return "\n".join(out)


def csv_text(headers, rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(headers)
    for r in rows:
        w.writerow(r)
    return buf.getvalue().rstrip("\n")


def _yaml_dump(data):
    if _yaml is not None:
        return _yaml.safe_dump(data, default_flow_style=False, sort_keys=False,
                               explicit_start=True, allow_unicode=True).rstrip("\n")
    import appctl_config
    if isinstance(data, list) and data and all(isinstance(d, dict) for d in data):
        lines = ["---"]
        for d in data:
            sub = appctl_config.dump_yaml(d, 1)
            lines.append("- " + sub[0].strip())
            lines.extend(sub[1:])
        return "\n".join(lines)
    return "\n".join(["---"] + appctl_config.dump_yaml(data))


class Formatter:
    """Render a list of items (or a single item) according to --format etc."""

    def __init__(self, assoc, fields=None, prefix=None, all_fields=None, id_field=None):
        self.assoc = assoc or {}
        self.fmt = self.assoc.get("format") or "table"
        if self.fmt is True:
            self.fmt = "table"
        self.default_fields = list(fields or [])
        self.prefix = prefix
        self.all_fields = list(all_fields or [])
        self.id_field = id_field

    # -- field resolution -------------------------------------------------
    def _available(self, items):
        keys = []
        for f in self.default_fields + self.all_fields:
            if f not in keys:
                keys.append(f)
        for it in items:
            for k in it.keys():
                if k not in keys:
                    keys.append(k)
        return keys

    def resolve_field(self, name, available):
        name = str(name).strip()
        if name in available:
            return name
        low = name.lower()
        for k in available:
            if k.lower() == low:
                return k
        if self.prefix:
            pref = ("%s_%s" % (self.prefix, name))
            for k in available:
                if k == pref:
                    return k
            for k in available:
                if k.lower() == pref.lower():
                    return k
        raise FormatError("Invalid field: %s." % name)

    def selected_fields(self, items):
        available = self._available(items)
        raw = self.assoc.get("fields")
        if raw not in (None, False, True, ""):
            names = [f.strip() for f in str(raw).split(",") if f.strip()]
            out = []
            for n in names:
                r = self.resolve_field(n, available)
                if r not in out:
                    out.append(r)
            return out
        if self.default_fields:
            return list(self.default_fields)
        return available

    def _id_of(self, item):
        if self.id_field and self.id_field in item:
            return item[self.id_field]
        for k in item:
            if k.lower() == "id":
                return item[k]
        for k in item:
            if k.lower().endswith("id"):
                return item[k]
        return next(iter(item.values()), "")

    # -- rendering ---------------------------------------------------------
    def render_items(self, items):
        return self._render(list(items), single=False)

    def render_item(self, item):
        return self._render([item], single=True)

    def _render(self, items, single):
        fmt = self.fmt
        field = self.assoc.get("field")
        if field not in (None, False, True, ""):
            key = self.resolve_field(field, self._available(items))
            values = [it.get(key) for it in items]
            if fmt == "json":
                return json.dumps(values[0] if single else values, indent=4)
            return "\n".join(stringify(v) for v in values)

        if fmt not in FORMATS:
            raise FormatError("Invalid format: %s." % fmt)
        if fmt == "count":
            return str(len(items))
        if fmt == "ids":
            return " ".join(stringify(self._id_of(it)) for it in items)

        fields = self.selected_fields(items)
        rows = [dict((f, it.get(f)) for f in fields) for it in items]

        if fmt == "json":
            return json.dumps(rows[0] if single else rows, indent=4)
        if fmt == "yaml":
            return _yaml_dump(rows[0] if single else rows)
        if fmt == "csv":
            if single:
                return csv_text(["Field", "Value"], [[f, stringify(rows[0][f])] for f in fields])
            return csv_text(fields, [[stringify(r[f]) for f in fields] for r in rows])
        # table
        if len(rows) == 1:
            return ascii_table(["Field", "Value"], [[f, stringify(rows[0][f])] for f in fields])
        return ascii_table(fields, [[stringify(r[f]) for f in fields] for r in rows])
