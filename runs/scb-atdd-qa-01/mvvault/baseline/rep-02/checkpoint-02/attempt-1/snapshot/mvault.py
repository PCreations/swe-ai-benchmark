#!/usr/bin/env python3
"""mvault - local vaults for media-platform metadata with tracked-field history."""

import argparse
import datetime as _dt
import json
import os
import shutil
import sys
import tempfile
import urllib.error
import urllib.request

CATALOG_VERSION = 3
CATEGORIES = ("episodes", "streams", "clips")
STATIC_FIELDS = ("id", "published", "width", "height")
SOURCE_TRACKED = ("title", "description", "views", "likes", "preview")
TRACKED_FIELDS = SOURCE_TRACKED + ("removed",)
TS_FORMAT = "%Y-%m-%dT%H:%M:%S"


class MvaultError(Exception):
    pass


# ---------------------------------------------------------------- helpers

def _err(msg):
    sys.stderr.write("mvault: error: %s\n" % msg)


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _fmt(dt):
    return dt.strftime(TS_FORMAT)


def _parse_dt(text):
    """Parse ISO 8601 datetime or date-only text into a naive datetime."""
    if not isinstance(text, str):
        raise ValueError("not a string")
    s = text.strip()
    if not s:
        raise ValueError("empty")
    if s.endswith("Z") or s.endswith("z"):
        s = s[:-1] + "+00:00"
    if len(s) == 10:
        d = _dt.date.fromisoformat(s)
        return _dt.datetime(d.year, d.month, d.day)
    s = s.replace(" ", "T", 1) if "T" not in s and " " in s else s
    # Python 3.9 fromisoformat only accepts 3 or 6 fractional digits; normalise.
    if "." in s:
        head, rest = s.split(".", 1)
        i = 0
        while i < len(rest) and rest[i].isdigit():
            i += 1
        frac, tail = rest[:i], rest[i:]
        frac = (frac + "000000")[:6] if frac else ""
        s = head + ("." + frac if frac else "") + tail
    dt = _dt.datetime.fromisoformat(s)
    if dt.tzinfo is not None:
        dt = dt.astimezone(_dt.timezone.utc).replace(tzinfo=None)
    return dt.replace(microsecond=0)


def normalize_published(text):
    return _fmt(_parse_dt(text))


def _key_dt(key):
    try:
        return _parse_dt(key)
    except (ValueError, TypeError):
        return None


def current_value(history):
    best = None
    best_dt = None
    for k, v in history.items():
        d = _key_dt(k)
        if d is None:
            continue
        if best_dt is None or d > best_dt:
            best_dt, best = d, v
    return best


def _history_sorted(history):
    items = []
    for k, v in history.items():
        d = _key_dt(k)
        items.append((d or _dt.datetime.min, k, v))
    items.sort(key=lambda t: t[0])
    return {k: v for _, k, v in items}


# ---------------------------------------------------------------- catalog io

def catalog_path(name):
    return os.path.join(name, "catalog.json")


def write_catalog(name, catalog):
    path = catalog_path(name)
    if os.path.exists(path):
        shutil.copyfile(path, os.path.join(name, "catalog.bak"))
    data = json.dumps(catalog, indent=2, ensure_ascii=False) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".catalog.", suffix=".tmp", dir=name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _validate_history(h, check):
    if not isinstance(h, dict):
        return False
    for k, v in h.items():
        if _key_dt(k) is None or not check(v):
            return False
    return True


_CHECKS = {
    "title": lambda v: isinstance(v, str),
    "description": lambda v: isinstance(v, str),
    "views": _is_int,
    "likes": lambda v: v is None or _is_int(v),
    "preview": lambda v: isinstance(v, str),
    "removed": lambda v: isinstance(v, bool),
}


V1_SOURCE_PREFIX = "https://media.example.com/channel/"


def v1_source_url(source_id):
    return V1_SOURCE_PREFIX + source_id


def _read_raw(name):
    if not os.path.isdir(name):
        raise MvaultError("vault '%s' does not exist" % name)
    path = catalog_path(name)
    if not os.path.isfile(path):
        raise MvaultError("vault '%s' is invalid: missing catalog.json" % name)
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        raise MvaultError("vault '%s' is invalid: cannot read catalog.json (%s)" % (name, exc))
    try:
        catalog = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise MvaultError("vault '%s' is invalid: catalog.json is not valid JSON (%s)" % (name, exc))
    return raw, catalog


def _epoch_to_iso(key):
    if not isinstance(key, str):
        raise ValueError("bad epoch key")
    s = key.strip()
    body = s[1:] if s[:1] in ("+", "-") else s
    if not body or not body.isdigit():
        raise ValueError("bad epoch key %r" % key)
    dt = _dt.datetime(1970, 1, 1) + _dt.timedelta(seconds=int(s))
    return _fmt(dt)


def _validate_entry_static(e, bad, cat):
    if not isinstance(e, dict):
        raise MvaultError(bad + "malformed entry in '%s'" % cat)
    if not isinstance(e.get("id"), str) or not isinstance(e.get("published"), str):
        raise MvaultError(bad + "malformed entry in '%s'" % cat)
    if _key_dt(e["published"]) is None:
        raise MvaultError(bad + "malformed entry in '%s'" % cat)
    for f in ("width", "height"):
        if not _is_int(e.get(f)):
            raise MvaultError(bad + "malformed entry in '%s'" % cat)


def _migrate_entry(e, bad, cat, epoch_keys, ts):
    """Return a new v3 entry built from a validated v1/v2 entry."""
    _validate_entry_static(e, bad, cat)
    out = {k: v for k, v in e.items() if k not in ("removed", "annotations")}
    for f in SOURCE_TRACKED:
        h = e.get(f)
        if not isinstance(h, dict):
            raise MvaultError(bad + "malformed '%s' history in '%s'" % (f, cat))
        nh = {}
        for k, v in h.items():
            if epoch_keys:
                try:
                    nk = _epoch_to_iso(k)
                except (ValueError, OverflowError):
                    raise MvaultError(bad + "malformed '%s' history key %r in '%s'" % (f, k, cat))
                if nk in nh:
                    raise MvaultError(bad + "duplicate '%s' history key in '%s'" % (f, cat))
            else:
                nk = k
                if _key_dt(k) is None:
                    raise MvaultError(bad + "malformed '%s' history key %r in '%s'" % (f, k, cat))
            if not _CHECKS[f](v):
                raise MvaultError(bad + "malformed '%s' history in '%s'" % (f, cat))
            nh[nk] = v
        out[f] = _history_sorted(nh)
    out["removed"] = {ts: False}
    out["annotations"] = []
    return out


def _migration_timestamp():
    return _fmt(_dt.datetime.now().replace(microsecond=0))


def _validate_v3(catalog, bad):
    if not isinstance(catalog.get("source"), str):
        raise MvaultError(bad + "missing source URL")
    for cat in CATEGORIES:
        entries = catalog.get(cat)
        if not isinstance(entries, list):
            raise MvaultError(bad + "missing '%s' array" % cat)
        for e in entries:
            _validate_entry_static(e, bad, cat)
            for f in TRACKED_FIELDS:
                if not _validate_history(e.get(f), _CHECKS[f]):
                    raise MvaultError(bad + "malformed '%s' history in '%s'" % (f, cat))
    return catalog


def upgrade_catalog(catalog, name, ts=None):
    """Validate a parsed catalog of any supported version.

    Returns (v3_catalog, original_version). Pure; never touches disk."""
    bad = "vault '%s' is invalid: " % name
    if not isinstance(catalog, dict):
        raise MvaultError(bad + "catalog root is not an object")
    if "version" not in catalog:
        raise MvaultError(bad + "missing catalog version field")
    version = catalog["version"]
    if not _is_int(version):
        raise MvaultError(bad + "catalog version must be an integer (got %r)" % (version,))
    if version > CATALOG_VERSION:
        raise MvaultError(bad + "unsupported catalog version %d (newest supported is %d)"
                          % (version, CATALOG_VERSION))
    if version < 1:
        raise MvaultError(bad + "unsupported catalog version %d" % version)
    if version == CATALOG_VERSION:
        return _validate_v3(catalog, bad), version
    if ts is None:
        ts = _migration_timestamp()
    out = {"version": CATALOG_VERSION}
    if version == 1:
        sid = catalog.get("source_id")
        if not isinstance(sid, str) or not sid:
            raise MvaultError(bad + "missing source_id")
        entries = catalog.get("entries")
        if not isinstance(entries, list):
            raise MvaultError(bad + "missing 'entries' array")
        out["source"] = v1_source_url(sid)
        out["episodes"] = [_migrate_entry(e, bad, "entries", True, ts) for e in entries]
        out["streams"] = []
        out["clips"] = []
    else:
        if not isinstance(catalog.get("source"), str):
            raise MvaultError(bad + "missing source URL")
        out["source"] = catalog["source"]
        for cat in CATEGORIES:
            entries = catalog.get(cat)
            if not isinstance(entries, list):
                raise MvaultError(bad + "missing '%s' array" % cat)
            out[cat] = [_migrate_entry(e, bad, cat, False, ts) for e in entries]
    return out, version


def load_vault(name):
    """Load any supported catalog version into the v3 in-memory form.

    Returns (v3_catalog, original_version). Never writes to disk."""
    _raw, catalog = _read_raw(name)
    return upgrade_catalog(catalog, name)


def load_catalog(name):
    return load_vault(name)[0]


# ---------------------------------------------------------------- source

def fetch_source(url):
    fail = "Source metadata fetch failure: could not fetch %s: " % url
    try:
        req = urllib.request.Request(url, method="GET",
                                     headers={"Accept": "application/json",
                                              "User-Agent": "mvault/1"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise MvaultError(fail + str(exc))
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise MvaultError(fail + "invalid JSON (%s)" % exc)
    if not isinstance(data, dict):
        raise MvaultError(fail + "response is not a JSON object")
    result = {}
    for cat in CATEGORIES:
        entries = data.get(cat)
        if not isinstance(entries, list):
            raise MvaultError(fail + "missing '%s' array" % cat)
        clean = []
        for idx, e in enumerate(entries):
            where = "%s[%d]" % (cat, idx)
            if not isinstance(e, dict):
                raise MvaultError(fail + "malformed entry %s" % where)
            for f in ("id", "published", "title", "description", "preview"):
                if not isinstance(e.get(f), str):
                    raise MvaultError(fail + "malformed entry %s: bad '%s'" % (where, f))
            for f in ("width", "height", "views"):
                if not _is_int(e.get(f)):
                    raise MvaultError(fail + "malformed entry %s: bad '%s'" % (where, f))
            if "likes" not in e or not (e["likes"] is None or _is_int(e["likes"])):
                raise MvaultError(fail + "malformed entry %s: bad 'likes'" % where)
            try:
                published = normalize_published(e["published"])
            except (ValueError, TypeError):
                raise MvaultError(fail + "malformed entry %s: bad 'published'" % where)
            item = {f: e[f] for f in STATIC_FIELDS + SOURCE_TRACKED}
            item["published"] = published
            clean.append(item)
        result[cat] = clean
    return result


# ---------------------------------------------------------------- sync logic

def _max_history_dt(catalog):
    best = None
    for cat in CATEGORIES:
        for e in catalog[cat]:
            for f in TRACKED_FIELDS:
                for k in e.get(f, {}):
                    d = _key_dt(k)
                    if d is not None and (best is None or d > best):
                        best = d
    return best


def sync_timestamp(catalog):
    now = _dt.datetime.now().replace(microsecond=0)
    latest = _max_history_dt(catalog)
    if latest is not None and now <= latest:
        now = latest + _dt.timedelta(seconds=1)
    return _fmt(now)


def _sort_entries(entries):
    entries.sort(key=lambda e: e["id"])
    entries.sort(key=lambda e: _key_dt(e["published"]) or _dt.datetime.min, reverse=True)


def apply_sync(catalog, source, ts):
    # Index existing entries by id.
    existing = {}
    for cat in CATEGORIES:
        for e in catalog[cat]:
            existing.setdefault(e["id"], (cat, e))

    new_lists = {cat: [] for cat in CATEGORIES}
    seen = set()

    for cat in CATEGORIES:
        for item in source[cat]:
            sid = item["id"]
            if sid in seen:
                continue
            seen.add(sid)
            if sid in existing:
                _, entry = existing[sid]
                for f in SOURCE_TRACKED:
                    hist = entry[f]
                    if not hist or current_value(hist) != item[f] or \
                            type(current_value(hist)) is not type(item[f]):
                        hist[ts] = item[f]
                if current_value(entry["removed"]) is not False:
                    entry["removed"][ts] = False
            else:
                entry = {f: item[f] for f in STATIC_FIELDS}
                for f in SOURCE_TRACKED:
                    entry[f] = {ts: item[f]}
                entry["removed"] = {ts: False}
                entry["annotations"] = []
            new_lists[cat].append(entry)

    # Entries absent from the source stay in their category, marked removed.
    for cat in CATEGORIES:
        for e in catalog[cat]:
            if e["id"] in seen:
                continue
            if current_value(e["removed"]) is not True:
                e["removed"][ts] = True
            new_lists[cat].append(e)

    for cat in CATEGORIES:
        for e in new_lists[cat]:
            for f in TRACKED_FIELDS:
                e[f] = _history_sorted(e[f])
        _sort_entries(new_lists[cat])
        catalog[cat] = new_lists[cat]
    return catalog


# ---------------------------------------------------------------- commands

def cmd_init(args):
    name, url = args.name, args.url
    if os.path.lexists(name):
        raise MvaultError("vault '%s' already exists" % name)
    try:
        os.makedirs(name)
    except OSError as exc:
        raise MvaultError("cannot create vault '%s': %s" % (name, exc))
    catalog = {"version": CATALOG_VERSION, "source": url}
    for cat in CATEGORIES:
        catalog[cat] = []
    write_catalog(name, catalog)
    print("Initialized vault '%s'" % name)
    return 0


def cmd_sync(args):
    name = args.name
    catalog = load_catalog(name)
    source = fetch_source(catalog["source"])
    ts = sync_timestamp(catalog)
    apply_sync(catalog, source, ts)
    try:
        write_catalog(name, catalog)
    except OSError as exc:
        raise MvaultError("cannot write catalog for vault '%s': %s" % (name, exc))
    print("Synced vault '%s' at %s" % (name, ts))
    return 0


def cmd_migrate(args):
    name = args.name
    catalog, version = load_vault(name)
    if version == CATALOG_VERSION:
        print("Vault '%s' is already at catalog version %d" % (name, CATALOG_VERSION))
        return 0
    try:
        write_catalog(name, catalog)
    except OSError as exc:
        raise MvaultError("cannot migrate vault '%s': %s" % (name, exc))
    print("Migrated vault '%s' from version %d to version %d" % (name, version, CATALOG_VERSION))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="mvault",
        description="Create local vaults for media-platform metadata and "
                    "record tracked-field history by sync timestamp.")
    sub = parser.add_subparsers(dest="command", metavar="<subcommand>")
    p_init = sub.add_parser("init", help="create a new vault",
                            description="Create a new vault with an empty catalog.")
    p_init.add_argument("name", help="vault directory name")
    p_init.add_argument("url", help="source metadata URL")
    p_init.set_defaults(func=cmd_init)
    p_sync = sub.add_parser("sync", help="sync a vault from its source",
                            description="Fetch source metadata and update the catalog.")
    p_sync.add_argument("name", help="vault directory name")
    p_sync.set_defaults(func=cmd_sync)
    p_mig = sub.add_parser("migrate", help="upgrade a vault catalog to version 3",
                           description="Convert a legacy (v1/v2) catalog to version 3 on disk.")
    p_mig.add_argument("name", help="vault directory name")
    p_mig.set_defaults(func=cmd_migrate)
    return parser


def main(argv=None):
    parser = build_parser()
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        parser.print_usage(sys.stderr)
        sys.stderr.write("mvault: error: a subcommand is required (init, sync, migrate)\n")
        return 2
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_usage(sys.stderr)
        sys.stderr.write("mvault: error: a subcommand is required (init, sync, migrate)\n")
        return 2
    try:
        return args.func(args)
    except MvaultError as exc:
        _err(str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
