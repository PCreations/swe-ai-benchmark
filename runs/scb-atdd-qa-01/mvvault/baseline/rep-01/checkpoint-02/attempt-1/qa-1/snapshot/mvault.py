#!/usr/bin/env python3
"""mvault - local vaults for media-platform metadata with tracked-field history."""

import argparse
import json
import os
import shutil
import sys
import copy
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

VERSION = 3
CATEGORIES = ("episodes", "streams", "clips")
TRACKED = ("title", "description", "views", "likes", "preview")
DT_FMT = "%Y-%m-%dT%H:%M:%S"
CATALOG = "catalog.json"
BACKUP = "catalog.bak"
V1_SOURCE_PREFIX = "https://media.example.com/channel/"


class MVaultError(Exception):
    pass


# ---------------------------------------------------------------- helpers

def parse_dt(text):
    """Parse ISO 8601 datetime or date-only text into a naive datetime."""
    if not isinstance(text, str):
        raise ValueError("not a string")
    s = text.strip()
    if s.endswith("Z") or s.endswith("z"):
        s = s[:-1] + "+00:00"
    if len(s) == 10:
        d = datetime.strptime(s, "%Y-%m-%d")
        return d
    s = s.replace(" ", "T", 1) if "T" not in s and " " in s else s
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        # Handle fractional seconds of non-standard length
        base, sep, rest = s.partition(".")
        if not sep:
            raise
        tz = ""
        for i, ch in enumerate(rest):
            if ch in "+-":
                tz = rest[i:]
                break
        d = datetime.fromisoformat(base + tz)
    return d.replace(tzinfo=None, microsecond=0)


def fmt_dt(d):
    return d.strftime(DT_FMT)


def normalize_published(text):
    return fmt_dt(parse_dt(text))


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def history_current(hist):
    if not hist:
        return None
    key = max(hist, key=lambda k: parse_dt(k))
    return hist[key]


def write_json_atomic(path, data):
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".catalog.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- vault

def read_catalog(name):
    """Read and version-check catalog.json. Returns (data, version)."""
    if not os.path.isdir(name):
        raise MVaultError("vault '%s' does not exist" % name)
    path = os.path.join(name, CATALOG)
    if not os.path.isfile(path):
        raise MVaultError("vault '%s' is invalid: missing %s" % (name, CATALOG))
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise MVaultError("vault '%s' is invalid: cannot read %s (%s)" % (name, CATALOG, e))
    if not isinstance(data, dict):
        raise MVaultError("vault '%s' is invalid: catalog root is not an object" % name)
    if "version" not in data:
        raise MVaultError("vault '%s' is invalid: missing catalog version field" % name)
    version = data["version"]
    if not is_int(version):
        raise MVaultError("vault '%s' is invalid: catalog version %s is not an integer"
                          % (name, json.dumps(version)))
    if version > VERSION:
        raise MVaultError("vault '%s' has unsupported catalog version %d (newer than %d)"
                          % (name, version, VERSION))
    if version < 1:
        raise MVaultError("vault '%s' has unsupported catalog version %d" % (name, version))
    return data, version


def epoch_to_iso(key):
    if not isinstance(key, str):
        raise ValueError("epoch key is not a string")
    s = key.strip()
    try:
        secs = int(s)
    except ValueError:
        secs = float(s)
        if secs != secs or secs in (float("inf"), float("-inf")):
            raise ValueError("invalid epoch key")
    d = datetime.fromtimestamp(secs, tz=timezone.utc)
    return fmt_dt(d.replace(tzinfo=None, microsecond=0))


LEGACY_VALUE_CHECKS = {
    "title": lambda v: isinstance(v, str),
    "description": lambda v: isinstance(v, str),
    "views": is_int,
    "likes": lambda v: v is None or is_int(v),
    "preview": lambda v: isinstance(v, str),
}


def convert_legacy_entry(name, version, entry, where, stamp):
    """Validate a v1/v2 entry and return its v3 form (new dict)."""
    def bad(msg):
        return MVaultError("vault '%s' is invalid: malformed v%d entry %s: %s"
                           % (name, version, where, msg))
    if not isinstance(entry, dict):
        raise bad("not an object")
    if not isinstance(entry.get("id"), str):
        raise bad("missing or invalid 'id'")
    if not isinstance(entry.get("published"), str):
        raise bad("missing or invalid 'published'")
    try:
        parse_dt(entry["published"])
    except ValueError:
        raise bad("invalid 'published' datetime")
    for f in ("width", "height"):
        if not is_int(entry.get(f)):
            raise bad("missing or invalid '%s'" % f)
    out = {}
    for k in ("id", "published", "width", "height"):
        out[k] = entry[k]
    for field in TRACKED:
        hist = entry.get(field)
        if not isinstance(hist, dict):
            raise bad("missing or invalid '%s' history" % field)
        new_hist = {}
        for k, v in hist.items():
            if not LEGACY_VALUE_CHECKS[field](v):
                raise bad("'%s' history has value of wrong type" % field)
            try:
                if version == 1:
                    nk = epoch_to_iso(k)
                else:
                    parse_dt(k)
                    nk = k
            except (ValueError, OverflowError, OSError):
                raise bad("'%s' history has invalid timestamp key %r" % (field, k))
            if nk in new_hist:
                raise bad("'%s' history has duplicate timestamp %r" % (field, nk))
            new_hist[nk] = v
        out[field] = new_hist
    for k, v in entry.items():
        if k not in out and k not in ("removed", "annotations"):
            out[k] = copy.deepcopy(v)
    out["removed"] = {stamp: False}
    out["annotations"] = []
    return out


def migrate_catalog(name, data, version):
    """Return a new v3 catalog built from a v1 or v2 catalog."""
    stamp = fmt_dt(datetime.now().replace(microsecond=0))
    if version == 1:
        source_id = data.get("source_id")
        if not isinstance(source_id, str) or not source_id:
            raise MVaultError("vault '%s' is invalid: missing or invalid 'source_id'" % name)
        entries = data.get("entries")
        if not isinstance(entries, list):
            raise MVaultError("vault '%s' is invalid: missing 'entries' array" % name)
        result = {"version": VERSION, "source": V1_SOURCE_PREFIX + source_id,
                  "episodes": [], "streams": [], "clips": []}
        for i, entry in enumerate(entries):
            result["episodes"].append(
                convert_legacy_entry(name, 1, entry, "entries[%d]" % i, stamp))
        return result
    if version == 2:
        if not isinstance(data.get("source"), str):
            raise MVaultError("vault '%s' is invalid: missing source" % name)
        result = {"version": VERSION, "source": data["source"]}
        for cat in CATEGORIES:
            items = data.get(cat)
            if not isinstance(items, list):
                raise MVaultError("vault '%s' is invalid: missing '%s' array" % (name, cat))
            result[cat] = [convert_legacy_entry(name, 2, e, "%s[%d]" % (cat, i), stamp)
                           for i, e in enumerate(items)]
        return result
    raise MVaultError("vault '%s' has unsupported catalog version %d" % (name, version))


def load_vault_versioned(name):
    """Load any supported catalog version; returns (v3 catalog, original version)."""
    data, version = read_catalog(name)
    if version == VERSION:
        validate_v3(name, data)
        return data, version
    return migrate_catalog(name, data, version), version


def load_vault(name):
    return load_vault_versioned(name)[0]


def write_backup(name):
    path = os.path.join(name, CATALOG)
    try:
        shutil.copyfile(path, os.path.join(name, BACKUP))
    except OSError as e:
        raise MVaultError("cannot write backup %s for vault '%s': %s" % (BACKUP, name, e))


def validate_v3(name, data):
    if not isinstance(data.get("source"), str):
        raise MVaultError("vault '%s' is invalid: missing source" % name)
    for cat in CATEGORIES:
        if not isinstance(data.get(cat), list):
            raise MVaultError("vault '%s' is invalid: missing '%s' array" % (name, cat))
        for entry in data[cat]:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                raise MVaultError("vault '%s' is invalid: malformed entry in '%s'" % (name, cat))
            for field in TRACKED + ("removed",):
                hist = entry.get(field)
                if not isinstance(hist, dict):
                    raise MVaultError("vault '%s' is invalid: malformed history in '%s'" % (name, cat))
                try:
                    for k in hist:
                        parse_dt(k)
                except ValueError:
                    raise MVaultError("vault '%s' is invalid: bad history timestamp" % name)


# ---------------------------------------------------------------- source

def validate_source_entry(entry, cat, idx):
    where = "%s[%d]" % (cat, idx)
    if not isinstance(entry, dict):
        raise MVaultError("malformed source entry %s: not an object" % where)
    checks = {
        "id": lambda v: isinstance(v, str),
        "published": lambda v: isinstance(v, str),
        "width": is_int,
        "height": is_int,
        "title": lambda v: isinstance(v, str),
        "description": lambda v: isinstance(v, str),
        "views": is_int,
        "likes": lambda v: v is None or is_int(v),
        "preview": lambda v: isinstance(v, str),
    }
    for field, ok in checks.items():
        if field not in entry:
            raise MVaultError("malformed source entry %s: missing field '%s'" % (where, field))
        if not ok(entry[field]):
            raise MVaultError("malformed source entry %s: field '%s' has wrong type" % (where, field))
    try:
        parse_dt(entry["published"])
    except ValueError:
        raise MVaultError("malformed source entry %s: invalid 'published' datetime" % where)


def fetch_source(url):
    try:
        req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json",
                                                                   "User-Agent": "mvault"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            status = getattr(resp, "status", None)
            if status is not None and status != 200 and not (200 <= status < 300):
                raise MVaultError("Source metadata fetch failure: HTTP %s" % status)
            body = resp.read()
    except MVaultError:
        raise
    except urllib.error.HTTPError as e:
        raise MVaultError("Source metadata fetch failure: HTTP %s" % e.code)
    except Exception as e:
        raise MVaultError("Source metadata fetch failure: %s" % e)
    try:
        data = json.loads(body.decode("utf-8"))
    except Exception as e:
        raise MVaultError("Source metadata fetch failure: invalid JSON (%s)" % e)
    if not isinstance(data, dict):
        raise MVaultError("Source metadata fetch failure: response is not an object")
    for cat in CATEGORIES:
        if not isinstance(data.get(cat), list):
            raise MVaultError("Source metadata fetch failure: missing '%s' array" % cat)
        seen = set()
        for i, entry in enumerate(data[cat]):
            try:
                validate_source_entry(entry, cat, i)
            except MVaultError as e:
                raise MVaultError("Source metadata fetch failure: %s" % e)
            if entry["id"] in seen:
                raise MVaultError("Source metadata fetch failure: duplicate id '%s' in %s"
                                  % (entry["id"], cat))
            seen.add(entry["id"])
    return data


# ---------------------------------------------------------------- sync

class Clock:
    """Produces sync timestamps strictly later than any existing history key."""

    def __init__(self, catalog):
        latest = None
        for cat in CATEGORIES:
            for entry in catalog[cat]:
                for field in TRACKED + ("removed",):
                    for k in entry.get(field, {}):
                        d = parse_dt(k)
                        if latest is None or d > latest:
                            latest = d
        now = datetime.now().replace(microsecond=0)
        if latest is not None and now <= latest:
            now = latest + timedelta(seconds=1)
        self.ts = fmt_dt(now)

    def stamp(self, hist):
        """Return timestamp to use for a new entry in hist (strictly newer than all keys)."""
        ts = parse_dt(self.ts)
        for k in hist:
            d = parse_dt(k)
            if d >= ts:
                ts = d + timedelta(seconds=1)
        return fmt_dt(ts)


def append(hist, clock, value):
    hist[clock.stamp(hist)] = value


def sort_entries(entries):
    entries.sort(key=lambda e: e["id"])
    entries.sort(key=lambda e: parse_dt(e["published"]), reverse=True)


def do_sync(catalog, source):
    clock = Clock(catalog)
    for cat in CATEGORIES:
        existing = {e["id"]: e for e in catalog[cat]}
        present = set()
        for src in source[cat]:
            eid = src["id"]
            present.add(eid)
            entry = existing.get(eid)
            if entry is None:
                entry = {
                    "id": eid,
                    "published": normalize_published(src["published"]),
                    "width": src["width"],
                    "height": src["height"],
                }
                for field in TRACKED:
                    entry[field] = {clock.ts: src[field]}
                entry["removed"] = {clock.ts: False}
                entry["annotations"] = []
                catalog[cat].append(entry)
                existing[eid] = entry
                continue
            for field in TRACKED:
                hist = entry[field]
                if not hist or history_current(hist) != src[field] or \
                        type(history_current(hist)) is not type(src[field]):
                    append(hist, clock, src[field])
            if history_current(entry["removed"]) is not False:
                append(entry["removed"], clock, False)
        for eid, entry in existing.items():
            if eid not in present and history_current(entry["removed"]) is not True:
                append(entry["removed"], clock, True)
        sort_entries(catalog[cat])


# ---------------------------------------------------------------- commands

def cmd_init(args):
    name, url = args.name, args.url
    if os.path.lexists(name):
        raise MVaultError("vault '%s' already exists" % name)
    try:
        os.makedirs(name)
    except OSError as e:
        raise MVaultError("cannot create vault '%s': %s" % (name, e))
    catalog = {"version": VERSION, "source": url, "episodes": [], "streams": [], "clips": []}
    write_json_atomic(os.path.join(name, CATALOG), catalog)
    return 0


def cmd_sync(args):
    name = args.name
    catalog = load_vault(name)
    source = fetch_source(catalog["source"])
    do_sync(catalog, source)
    path = os.path.join(name, CATALOG)
    write_backup(name)
    write_json_atomic(path, catalog)
    return 0


def cmd_migrate(args):
    name = args.name
    catalog, version = load_vault_versioned(name)
    if version == VERSION:
        return 0
    write_backup(name)
    write_json_atomic(os.path.join(name, CATALOG), catalog)
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="mvault",
        description="Create local vaults for media-platform metadata and record "
                    "tracked-field history by sync timestamp.")
    sub = parser.add_subparsers(dest="command", metavar="<subcommand>")
    p = sub.add_parser("init", help="create a new vault with an empty catalog")
    p.add_argument("name", help="vault directory name")
    p.add_argument("url", help="source metadata URL")
    p.set_defaults(func=cmd_init)
    p = sub.add_parser("sync", help="fetch source metadata and update the vault catalog")
    p.add_argument("name", help="vault directory name")
    p.set_defaults(func=cmd_sync)
    p = sub.add_parser("migrate", help="convert a legacy vault catalog to the current version")
    p.add_argument("name", help="vault directory name")
    p.set_defaults(func=cmd_migrate)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_usage(sys.stderr)
        sys.stderr.write("mvault: error: a subcommand is required (init, sync, migrate)\n")
        return 2
    try:
        return args.func(args)
    except MVaultError as e:
        sys.stderr.write("mvault: error: %s\n" % e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
