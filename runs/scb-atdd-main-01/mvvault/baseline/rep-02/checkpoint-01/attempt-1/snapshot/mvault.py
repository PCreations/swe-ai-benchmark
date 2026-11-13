#!/usr/bin/env python3
"""mvault - local vaults for media-platform metadata with tracked-field history."""

import json
import os
import re
import shutil
import sys
import tempfile
import urllib.request
from datetime import datetime, timedelta, timezone

CATEGORIES = ("episodes", "streams", "clips")
TRACKED = ("title", "description", "views", "likes", "preview")
DT_FORMAT = "%Y-%m-%dT%H:%M:%S"
FETCH_TIMEOUT = 30

USAGE = """usage: mvault.py <subcommand> [args...]

Create local vaults for media-platform metadata and record tracked-field
history by sync timestamp.

subcommands:
  init <name> <url>   Create a new vault directory <name> with an empty catalog
                      whose source is <url>
  sync <name>         Fetch the vault source and update the catalog history

options:
  -h, --help          Show this help text and exit
"""


class MvaultError(Exception):
    pass


class FetchError(MvaultError):
    pass


def eprint(msg):
    sys.stderr.write(msg.rstrip("\n") + "\n")


# ---------------------------------------------------------------- datetimes

_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def normalize_datetime(text):
    """Normalize ISO 8601 datetime or date-only text to YYYY-MM-DDTHH:MM:SS."""
    if not isinstance(text, str):
        raise ValueError("not a string")
    s = text.strip()
    if _DATE_ONLY.match(s):
        return datetime.strptime(s, "%Y-%m-%d").strftime(DT_FORMAT)
    if s.endswith("Z") or s.endswith("z"):
        s = s[:-1] + "+00:00"
    # Allow a space separator as well as 'T'.
    if len(s) > 10 and s[10] == " ":
        s = s[:10] + "T" + s[11:]
    # Python 3.9 fromisoformat only accepts 3 or 6 fractional digits; trim/pad.
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?)(\.\d+)?(.*)$", s)
    if not m:
        raise ValueError("invalid datetime: %r" % text)
    base, frac, rest = m.group(1), m.group(2), m.group(3)
    if frac:
        frac = "." + (frac[1:] + "000000")[:6]
    else:
        frac = ""
    if rest and re.match(r"^[+-]\d{4}$", rest):
        rest = rest[:3] + ":" + rest[3:]
    if rest and re.match(r"^[+-]\d{2}$", rest):
        rest = rest + ":00"
    dt = datetime.fromisoformat(base + frac + rest)
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.replace(microsecond=0).strftime(DT_FORMAT)


def parse_ts(text):
    return datetime.strptime(normalize_datetime(text), DT_FORMAT)


def format_ts(dt):
    return dt.strftime(DT_FORMAT)


# ---------------------------------------------------------------- history


def history_latest_key(history):
    if not history:
        return None
    return max(history.keys(), key=parse_ts)


def history_current(history):
    key = history_latest_key(history)
    if key is None:
        return None, False
    return history[key], True


# ---------------------------------------------------------------- vault io


def catalog_path(name):
    return os.path.join(name, "catalog.json")


def backup_path(name):
    return os.path.join(name, "catalog.bak")


def dump_catalog(catalog):
    return json.dumps(catalog, indent=2, ensure_ascii=False) + "\n"


def write_atomic(path, text):
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".catalog-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_catalog(name, catalog):
    path = catalog_path(name)
    if os.path.exists(path):
        shutil.copyfile(path, backup_path(name))
    write_atomic(path, dump_catalog(catalog))


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def load_vault(name):
    if not os.path.isdir(name):
        raise MvaultError("vault '%s' does not exist" % name)
    path = catalog_path(name)
    if not os.path.isfile(path):
        raise MvaultError("vault '%s' is invalid: missing catalog.json" % name)
    try:
        with open(path, "r", encoding="utf-8") as f:
            catalog = json.load(f)
    except (OSError, ValueError) as exc:
        raise MvaultError("vault '%s' is invalid: cannot read catalog.json (%s)"
                          % (name, exc))
    problem = validate_catalog(catalog)
    if problem:
        raise MvaultError("vault '%s' is invalid: %s" % (name, problem))
    return catalog


def validate_catalog(catalog):
    if not isinstance(catalog, dict):
        return "catalog root is not an object"
    if not _is_int(catalog.get("version")) or catalog.get("version") != 3:
        return "unsupported catalog version"
    if not isinstance(catalog.get("source"), str):
        return "catalog source is not a string"
    for cat in CATEGORIES:
        entries = catalog.get(cat)
        if not isinstance(entries, list):
            return "catalog '%s' is not an array" % cat
        for entry in entries:
            if not isinstance(entry, dict):
                return "catalog '%s' contains a non-object entry" % cat
            if not isinstance(entry.get("id"), str):
                return "catalog '%s' contains an entry without a string id" % cat
            for field in TRACKED + ("removed",):
                hist = entry.get(field)
                if not isinstance(hist, dict):
                    return "entry '%s' has invalid '%s' history" % (entry["id"], field)
                for key in hist:
                    try:
                        parse_ts(key)
                    except ValueError:
                        return "entry '%s' has invalid '%s' history key" % (
                            entry["id"], field)
    return None


# ---------------------------------------------------------------- source

SOURCE_FIELDS = {
    "id": lambda v: isinstance(v, str),
    "published": lambda v: isinstance(v, str),
    "width": _is_int,
    "height": _is_int,
    "title": lambda v: isinstance(v, str),
    "description": lambda v: isinstance(v, str),
    "views": _is_int,
    "likes": lambda v: v is None or _is_int(v),
    "preview": lambda v: isinstance(v, str),
}


def fetch_source(url):
    try:
        req = urllib.request.Request(url, method="GET", headers={
            "Accept": "application/json", "User-Agent": "mvault/1"})
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            status = getattr(resp, "status", 200)
            if status is not None and not (200 <= status < 300):
                raise FetchError("source returned HTTP status %s" % status)
            body = resp.read()
    except FetchError:
        raise
    except Exception as exc:  # URLError, HTTPError, ValueError, socket errors...
        raise FetchError("failed to fetch source metadata from %s: %s" % (url, exc))
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise FetchError("source metadata is not valid JSON: %s" % exc)
    return validate_source(data)


def validate_source(data):
    if not isinstance(data, dict):
        raise FetchError("source metadata is not a JSON object")
    result = {}
    for cat in CATEGORIES:
        entries = data.get(cat)
        if not isinstance(entries, list):
            raise FetchError("source metadata '%s' is missing or not an array" % cat)
        seen = {}
        for idx, entry in enumerate(entries):
            if not isinstance(entry, dict):
                raise FetchError("source %s[%d] is not an object" % (cat, idx))
            for field, check in SOURCE_FIELDS.items():
                if field not in entry:
                    raise FetchError("source %s[%d] is missing field '%s'"
                                     % (cat, idx, field))
                if not check(entry[field]):
                    raise FetchError("source %s[%d] field '%s' has wrong type"
                                     % (cat, idx, field))
            try:
                published = normalize_datetime(entry["published"])
            except ValueError:
                raise FetchError("source %s[%d] field 'published' is not a valid "
                                 "ISO 8601 datetime" % (cat, idx))
            if entry["id"] in seen:
                raise FetchError("source %s contains duplicate id '%s'"
                                 % (cat, entry["id"]))
            clean = dict((f, entry[f]) for f in SOURCE_FIELDS)
            clean["published"] = published
            seen[entry["id"]] = clean
        result[cat] = seen
    return result


# ---------------------------------------------------------------- sync


def latest_catalog_ts(catalog):
    latest = None
    for cat in CATEGORIES:
        for entry in catalog[cat]:
            for field in TRACKED + ("removed",):
                for key in entry.get(field, {}):
                    dt = parse_ts(key)
                    if latest is None or dt > latest:
                        latest = dt
    return latest


def choose_sync_ts(catalog):
    now = datetime.now().replace(microsecond=0)
    latest = latest_catalog_ts(catalog)
    if latest is not None and now <= latest:
        now = latest + timedelta(seconds=1)
    return format_ts(now)


def sort_key(entry):
    try:
        pub = parse_ts(entry.get("published", ""))
    except (ValueError, TypeError):
        pub = datetime.min
    # Newest first: negate via ordinal seconds.
    stamp = (pub - datetime.min).total_seconds()
    return (-stamp, entry.get("id", ""))


def set_if_changed(history, value, ts):
    current, exists = history_current(history)
    if exists and current == value and type(current) is type(value):
        return False
    history[ts] = value
    return True


def apply_sync(catalog, source, ts):
    for cat in CATEGORIES:
        incoming = source[cat]
        existing = {}
        for entry in catalog[cat]:
            existing[entry["id"]] = entry
        for eid, src in incoming.items():
            entry = existing.get(eid)
            if entry is None:
                entry = {
                    "id": eid,
                    "published": src["published"],
                    "width": src["width"],
                    "height": src["height"],
                }
                for field in TRACKED:
                    entry[field] = {ts: src[field]}
                entry["removed"] = {ts: False}
                catalog[cat].append(entry)
                existing[eid] = entry
                continue
            for field in TRACKED:
                set_if_changed(entry[field], src[field], ts)
            removed, exists = history_current(entry["removed"])
            if not exists or removed is not False:
                entry["removed"][ts] = False
        for eid, entry in existing.items():
            if eid in incoming:
                continue
            removed, exists = history_current(entry["removed"])
            if not exists or removed is not True:
                entry["removed"][ts] = True
        catalog[cat].sort(key=sort_key)
    return catalog


# ---------------------------------------------------------------- commands


def cmd_init(args):
    if len(args) != 2:
        raise UsageError("init requires <name> <url>")
    name, url = args
    if os.path.exists(name):
        raise MvaultError("vault '%s' already exists" % name)
    catalog = {"version": 3, "source": url,
               "episodes": [], "streams": [], "clips": []}
    try:
        os.makedirs(name)
    except FileExistsError:
        raise MvaultError("vault '%s' already exists" % name)
    except OSError as exc:
        raise MvaultError("cannot create vault '%s': %s" % (name, exc))
    write_atomic(catalog_path(name), dump_catalog(catalog))
    print("Initialized vault '%s' with source %s" % (name, url))
    return 0


def cmd_sync(args):
    if len(args) != 1:
        raise UsageError("sync requires <name>")
    name = args[0]
    catalog = load_vault(name)
    source = fetch_source(catalog["source"])
    ts = choose_sync_ts(catalog)
    apply_sync(catalog, source, ts)
    write_catalog(name, catalog)
    counts = ", ".join("%d %s" % (len(source[c]), c) for c in CATEGORIES)
    print("Synced vault '%s' at %s (%s)" % (name, ts, counts))
    return 0


class UsageError(Exception):
    pass


COMMANDS = {"init": cmd_init, "sync": cmd_sync}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        sys.stderr.write(USAGE)
        return 2
    if argv[0] in ("-h", "--help", "help"):
        sys.stdout.write(USAGE)
        return 0
    cmd = COMMANDS.get(argv[0])
    if cmd is None:
        eprint("error: unknown subcommand '%s'" % argv[0])
        sys.stderr.write(USAGE)
        return 2
    if any(a in ("-h", "--help") for a in argv[1:]):
        sys.stdout.write(USAGE)
        return 0
    try:
        return cmd(argv[1:])
    except UsageError as exc:
        eprint("error: %s" % exc)
        sys.stderr.write(USAGE)
        return 2
    except FetchError as exc:
        eprint("error: source metadata fetch failed: %s" % exc)
        return 1
    except MvaultError as exc:
        eprint("error: %s" % exc)
        return 1
    except OSError as exc:
        eprint("error: %s" % exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
