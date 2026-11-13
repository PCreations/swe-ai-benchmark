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
                      (legacy v1/v2 catalogs are migrated to v3 automatically)
  migrate <name>      Convert a legacy v1/v2 catalog to the v3 format on disk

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


def read_catalog_file(name):
    """Return (raw_text, parsed_json) for the vault's catalog.json."""
    if not os.path.isdir(name):
        raise MvaultError("vault '%s' does not exist" % name)
    path = catalog_path(name)
    if not os.path.isfile(path):
        raise MvaultError("vault '%s' is invalid: missing catalog.json" % name)
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
        catalog = json.loads(text)
    except (OSError, ValueError) as exc:
        raise MvaultError("vault '%s' is invalid: cannot read catalog.json (%s)"
                          % (name, exc))
    return text, catalog


def load_vault_versioned(name):
    """Load a vault of any supported version.

    Returns (catalog_v3, original_version).  Nothing is written to disk.
    """
    _text, catalog = read_catalog_file(name)
    if not isinstance(catalog, dict):
        raise MvaultError("vault '%s' is invalid: catalog root is not an object"
                          % name)
    if "version" not in catalog:
        raise MvaultError("vault '%s' is invalid: catalog has no 'version' field"
                          % name)
    version = catalog["version"]
    if not _is_int(version):
        raise MvaultError("vault '%s' is invalid: catalog version %s is not an "
                          "integer" % (name, json.dumps(version)))
    if version > CURRENT_VERSION or version < 1:
        raise MvaultError("vault '%s' has unsupported catalog version %d "
                          "(supported versions: 1-%d)"
                          % (name, version, CURRENT_VERSION))
    if version < CURRENT_VERSION:
        try:
            catalog = migrate_catalog(catalog)
        except ValueError as exc:
            raise MvaultError("vault '%s' is invalid: malformed version %d "
                              "catalog: %s" % (name, version, exc))
    problem = validate_catalog(catalog)
    if problem:
        raise MvaultError("vault '%s' is invalid: %s" % (name, problem))
    return catalog, version


def load_vault(name):
    return load_vault_versioned(name)[0]


# ---------------------------------------------------------------- migration

CURRENT_VERSION = 3
V1_SOURCE_PREFIX = "https://media.example.com/channel/"
_EPOCH_KEY = re.compile(r"^\s*-?\d+(?:\.\d+)?\s*$")


def v1_source_url(source_id):
    return V1_SOURCE_PREFIX + source_id


def epoch_key_to_iso(key):
    if not isinstance(key, str) or not _EPOCH_KEY.match(key):
        raise ValueError("history key %r is not a UNIX-epoch timestamp" % (key,))
    try:
        seconds = int(float(key)) if "." in key else int(key)
        dt = datetime.fromtimestamp(seconds, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        raise ValueError("history key %r is out of range" % (key,))
    return dt.replace(tzinfo=None).strftime(DT_FORMAT)


_HISTORY_VALUE_CHECKS = {
    "title": lambda v: isinstance(v, str),
    "description": lambda v: isinstance(v, str),
    "views": _is_int,
    "likes": lambda v: v is None or _is_int(v),
    "preview": lambda v: isinstance(v, str),
}


def _migrate_entry(entry, where, epoch_keys, mig_ts):
    if not isinstance(entry, dict):
        raise ValueError("%s is not an object" % where)
    if not isinstance(entry.get("id"), str):
        raise ValueError("%s has no string 'id'" % where)
    eid = entry["id"]
    if "published" in entry and not isinstance(entry["published"], str):
        raise ValueError("entry '%s' field 'published' is not a string" % eid)
    for f in ("width", "height"):
        if f in entry and not _is_int(entry[f]):
            raise ValueError("entry '%s' field '%s' is not an integer" % (eid, f))
    new = dict(entry)
    for field in TRACKED:
        hist = entry.get(field)
        if not isinstance(hist, dict):
            raise ValueError("entry '%s' has missing or invalid '%s' history"
                             % (eid, field))
        check = _HISTORY_VALUE_CHECKS[field]
        converted = {}
        for key, value in hist.items():
            if not check(value):
                raise ValueError("entry '%s' '%s' history has a value of wrong "
                                 "type" % (eid, field))
            if epoch_keys:
                newkey = epoch_key_to_iso(key)
            else:
                try:
                    parse_ts(key)
                except ValueError:
                    raise ValueError("entry '%s' '%s' history key %r is not ISO "
                                     "8601" % (eid, field, key))
                newkey = key
            if newkey in converted:
                raise ValueError("entry '%s' '%s' history has duplicate "
                                 "timestamps" % (eid, field))
            converted[newkey] = value
        new[field] = dict(sorted(converted.items(), key=lambda kv: parse_ts(kv[0])))
    if not isinstance(entry.get("removed"), dict):
        new["removed"] = {mig_ts: False}
    if not isinstance(entry.get("annotations"), list):
        new["annotations"] = []
    return new


def migrate_catalog(catalog):
    """Convert a v1 or v2 catalog dict into a new v3 catalog dict."""
    version = catalog["version"]
    mig_ts = format_ts(datetime.now().replace(microsecond=0))
    out = {"version": CURRENT_VERSION}
    if version == 1:
        source_id = catalog.get("source_id")
        if not isinstance(source_id, str):
            raise ValueError("'source_id' is missing or not a string")
        entries = catalog.get("entries")
        if not isinstance(entries, list):
            raise ValueError("'entries' is missing or not an array")
        out["source"] = v1_source_url(source_id)
        out["episodes"] = [
            _migrate_entry(e, "entries[%d]" % i, True, mig_ts)
            for i, e in enumerate(entries)]
        out["streams"] = []
        out["clips"] = []
    elif version == 2:
        source = catalog.get("source")
        if not isinstance(source, str):
            raise ValueError("'source' is missing or not a string")
        out["source"] = source
        for cat in CATEGORIES:
            entries = catalog.get(cat)
            if not isinstance(entries, list):
                raise ValueError("'%s' is missing or not an array" % cat)
            out[cat] = [
                _migrate_entry(e, "%s[%d]" % (cat, i), False, mig_ts)
                for i, e in enumerate(entries)]
    else:
        raise ValueError("cannot migrate version %r" % (version,))
    return out


def validate_catalog(catalog):
    if not isinstance(catalog, dict):
        return "catalog root is not an object"
    if not _is_int(catalog.get("version")) or catalog.get("version") != CURRENT_VERSION:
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
    catalog, _version = load_vault_versioned(name)
    source = fetch_source(catalog["source"])
    ts = choose_sync_ts(catalog)
    apply_sync(catalog, source, ts)
    write_catalog(name, catalog)
    counts = ", ".join("%d %s" % (len(source[c]), c) for c in CATEGORIES)
    print("Synced vault '%s' at %s (%s)" % (name, ts, counts))
    return 0


def cmd_migrate(args):
    if len(args) != 1:
        raise UsageError("migrate requires <name>")
    name = args[0]
    catalog, version = load_vault_versioned(name)
    if version == CURRENT_VERSION:
        print("Vault '%s' is already at catalog version %d; nothing to do"
              % (name, CURRENT_VERSION))
        return 0
    try:
        shutil.copyfile(catalog_path(name), backup_path(name))
    except OSError as exc:
        raise MvaultError("cannot write backup for vault '%s': %s; migration "
                          "aborted" % (name, exc))
    write_atomic(catalog_path(name), dump_catalog(catalog))
    print("Migrated vault '%s' from catalog version %d to %d"
          % (name, version, CURRENT_VERSION))
    return 0


class UsageError(Exception):
    pass


COMMANDS = {"init": cmd_init, "sync": cmd_sync, "migrate": cmd_migrate}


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
