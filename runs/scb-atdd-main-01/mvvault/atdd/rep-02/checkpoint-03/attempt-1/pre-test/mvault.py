#!/usr/bin/env python3
"""mvault - local vaults for media-platform metadata with tracked-field history."""

import argparse
import copy
import json
import os
import re
import shutil
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

CATALOG_VERSION = 3
CATEGORIES = ("episodes", "streams", "clips")
STATIC_FIELDS = ("id", "published", "width", "height")
SOURCE_TRACKED = ("title", "description", "views", "likes", "preview")
TRACKED = SOURCE_TRACKED + ("removed",)
TS_FORMAT = "%Y-%m-%dT%H:%M:%S"
FETCH_TIMEOUT = 30


class MvaultError(Exception):
    pass


# ------------------------------------------------------------------ helpers


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_str(v):
    return isinstance(v, str)


FIELD_CHECKS = {
    "id": _is_str,
    "published": _is_str,
    "width": _is_int,
    "height": _is_int,
    "title": _is_str,
    "description": _is_str,
    "views": _is_int,
    "likes": lambda v: v is None or _is_int(v),
    "preview": _is_str,
}


def parse_ts(text):
    return datetime.strptime(text, TS_FORMAT)


def format_ts(dt):
    return dt.strftime(TS_FORMAT)


def normalize_published(text):
    """Normalize an ISO 8601 datetime or date-only string to YYYY-MM-DDTHH:MM:SS."""
    s = text.strip()
    if s.endswith("Z") or s.endswith("z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        raise MvaultError("invalid published value: %r" % text)
    if dt.tzinfo is not None:
        dt = dt.replace(tzinfo=None)  # keep wall-clock text, drop suffix
    return format_ts(dt.replace(microsecond=0))


def history_current(history):
    if not history:
        return None
    latest = max(history, key=_history_key)
    return history[latest]


def _history_key(k):
    try:
        return (0, parse_ts(k))
    except (ValueError, TypeError):
        return (1, k)


def sort_entries(entries):
    def key(e):
        try:
            pub = parse_ts(e.get("published", ""))
        except (ValueError, TypeError):
            pub = datetime.min
        return pub, e.get("id", "")

    # newest published first; ties: smaller id first
    entries.sort(key=lambda e: key(e)[1])
    entries.sort(key=lambda e: key(e)[0], reverse=True)
    return entries


# ------------------------------------------------------------------ vault io


def vault_paths(name):
    return name, os.path.join(name, "catalog.json"), os.path.join(name, "catalog.bak")


V1_SOURCE_PREFIX = "https://media.example.com/channel/"
_EPOCH_RE = re.compile(r"^-?[0-9]+$")


def _read_catalog(name):
    directory, cat_path, _ = vault_paths(name)
    if not os.path.isdir(directory):
        raise MvaultError("vault '%s' does not exist" % name)
    if not os.path.isfile(cat_path):
        raise MvaultError("vault '%s' is invalid: missing catalog.json" % name)
    try:
        with open(cat_path, "rb") as f:
            raw = f.read()
        catalog = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise MvaultError("vault '%s' is invalid: cannot read catalog.json (%s)" % (name, exc))
    if not isinstance(catalog, dict):
        raise MvaultError("vault '%s' is invalid: catalog root is not an object" % name)
    if "version" not in catalog:
        raise MvaultError("vault '%s' is invalid: catalog has no 'version' field" % name)
    version = catalog["version"]
    if not _is_int(version):
        raise MvaultError("vault '%s' is invalid: catalog version %s is not an integer"
                          % (name, json.dumps(version)))
    if version < 1 or version > CATALOG_VERSION:
        raise MvaultError("vault '%s' has unsupported catalog version %d" % (name, version))
    return catalog, raw


def _check_entries(name, entries, label, fields):
    if not isinstance(entries, list):
        raise MvaultError("vault '%s' is invalid: '%s' is not an array" % (name, label))
    for e in entries:
        if not isinstance(e, dict) or not isinstance(e.get("id"), str):
            raise MvaultError("vault '%s' is invalid: malformed entry in '%s'" % (name, label))
        for f in fields:
            if not isinstance(e.get(f), dict):
                raise MvaultError(
                    "vault '%s' is invalid: entry %r has bad '%s' history" % (name, e["id"], f))


def _epoch_to_iso(key):
    return format_ts(datetime.fromtimestamp(int(key), tz=timezone.utc).replace(tzinfo=None))


def _validate_v1(name, catalog):
    if not isinstance(catalog.get("source_id"), str):
        raise MvaultError("vault '%s' is invalid: missing source_id" % name)
    _check_entries(name, catalog.get("entries"), "entries", SOURCE_TRACKED)
    for e in catalog["entries"]:
        for f in SOURCE_TRACKED:
            for k in e[f]:
                if not _EPOCH_RE.match(k):
                    raise MvaultError(
                        "vault '%s' is invalid: entry %r has bad epoch key %r in '%s'"
                        % (name, e["id"], k, f))
                try:
                    _epoch_to_iso(k)
                except (ValueError, OverflowError, OSError):
                    raise MvaultError(
                        "vault '%s' is invalid: entry %r has out-of-range epoch key %r"
                        % (name, e["id"], k))


def _validate_categorized(name, catalog, fields):
    if not isinstance(catalog.get("source"), str):
        raise MvaultError("vault '%s' is invalid: missing source URL" % name)
    for cat in CATEGORIES:
        _check_entries(name, catalog.get(cat), cat, fields)


def migrate_catalog(catalog):
    """Return a v3 catalog built from a validated v1/v2 catalog (input untouched)."""
    catalog = copy.deepcopy(catalog)
    if catalog["version"] == CATALOG_VERSION:
        return catalog
    if catalog["version"] == 1:
        entries = []
        for e in catalog["entries"]:
            item = dict(e)
            for f in SOURCE_TRACKED:
                item[f] = {_epoch_to_iso(k): v for k, v in
                           sorted(e[f].items(), key=lambda kv: int(kv[0]))}
            entries.append(item)
        out = {"version": CATALOG_VERSION,
               "source": V1_SOURCE_PREFIX + catalog["source_id"]}
        for k, v in catalog.items():
            if k not in ("version", "source_id", "entries") and k not in CATEGORIES:
                out[k] = v
        out["episodes"] = entries
        out["streams"] = []
        out["clips"] = []
    else:
        out = catalog
        out["version"] = CATALOG_VERSION
    ts = sync_timestamp(out)
    for cat in CATEGORIES:
        for e in out[cat]:
            e["removed"] = {ts: False}
            e["annotations"] = []
    return out


def load_vault(name):
    """Load a vault of any supported version without writing to disk.

    Returns (catalog_v3, raw_bytes, migrated); migrated is True when the
    on-disk catalog is a legacy version converted in memory.
    """
    catalog, raw = _read_catalog(name)
    version = catalog["version"]
    if version == 1:
        _validate_v1(name, catalog)
    elif version == 2:
        _validate_categorized(name, catalog, SOURCE_TRACKED)
    else:
        _validate_categorized(name, catalog, TRACKED)
        return catalog, raw, False
    return migrate_catalog(catalog), raw, True


def write_catalog(name, catalog):
    directory, cat_path, bak_path = vault_paths(name)
    data = (json.dumps(catalog, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    tmp_path = cat_path + ".tmp"
    try:
        if os.path.exists(cat_path):
            shutil.copyfile(cat_path, bak_path)
    except OSError as exc:
        raise MvaultError("cannot write backup for vault '%s': %s" % (name, exc))
    try:
        with open(tmp_path, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, cat_path)
    except OSError as exc:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise MvaultError("cannot write catalog for vault '%s': %s" % (name, exc))
    return data


# ------------------------------------------------------------------ source


def fetch_source(url):
    try:
        req = urllib.request.Request(url, method="GET", headers={"User-Agent": "mvault"})
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            body = resp.read()
    except urllib.error.HTTPError as exc:
        raise MvaultError("failed to fetch source metadata: HTTP %d from %s" % (exc.code, url))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise MvaultError("failed to fetch source metadata from %s: %s" % (url, exc))
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise MvaultError("failed to fetch source metadata: invalid JSON (%s)" % exc)
    return validate_source(data)


def validate_source(data):
    if not isinstance(data, dict):
        raise MvaultError("failed to fetch source metadata: response is not a JSON object")
    result = {}
    for cat in CATEGORIES:
        entries = data.get(cat)
        if not isinstance(entries, list):
            raise MvaultError("failed to fetch source metadata: '%s' is not an array" % cat)
        cleaned = []
        for i, e in enumerate(entries):
            if not isinstance(e, dict):
                raise MvaultError(
                    "failed to fetch source metadata: %s[%d] is not an object" % (cat, i))
            for field, check in FIELD_CHECKS.items():
                if field not in e:
                    raise MvaultError(
                        "failed to fetch source metadata: %s[%d] missing field '%s'"
                        % (cat, i, field))
                if not check(e[field]):
                    raise MvaultError(
                        "failed to fetch source metadata: %s[%d] field '%s' has wrong type"
                        % (cat, i, field))
            try:
                published = normalize_published(e["published"])
            except MvaultError as exc:
                raise MvaultError(
                    "failed to fetch source metadata: %s[%d] %s" % (cat, i, exc))
            item = {f: e[f] for f in FIELD_CHECKS}
            item["published"] = published
            cleaned.append(item)
        result[cat] = cleaned
    return result


# ------------------------------------------------------------------ sync


def sync_timestamp(catalog):
    now = datetime.now().replace(microsecond=0)
    latest = None
    for cat in CATEGORIES:
        for e in catalog[cat]:
            for f in TRACKED:
                for k in e.get(f, {}):
                    try:
                        dt = parse_ts(k)
                    except (ValueError, TypeError):
                        continue
                    if latest is None or dt > latest:
                        latest = dt
    if latest is not None and now <= latest:
        now = latest + timedelta(seconds=1)
    return format_ts(now)


def apply_sync(catalog, source):
    ts = sync_timestamp(catalog)
    changed = False
    for cat in CATEGORIES:
        existing = catalog[cat]
        by_id = {e["id"]: e for e in existing}
        seen = set()
        for item in source[cat]:
            if item["id"] in seen:
                continue
            seen.add(item["id"])
            entry = by_id.get(item["id"])
            if entry is None:
                entry = {f: item[f] for f in STATIC_FIELDS}
                for f in SOURCE_TRACKED:
                    entry[f] = {ts: item[f]}
                entry["removed"] = {ts: False}
                entry["annotations"] = []
                existing.append(entry)
                by_id[item["id"]] = entry
                changed = True
                continue
            for f in SOURCE_TRACKED:
                hist = entry[f]
                if not hist or history_current(hist) != item[f] or \
                        type(history_current(hist)) is not type(item[f]):
                    hist[ts] = item[f]
                    changed = True
            if history_current(entry["removed"]) is not False:
                entry["removed"][ts] = False
                changed = True
        for entry in existing:
            if entry["id"] not in seen and history_current(entry["removed"]) is not True:
                entry["removed"][ts] = True
                changed = True
        sort_entries(existing)
    return changed


# ------------------------------------------------------------------ commands


def cmd_init(args):
    name, url = args.name, args.url
    if os.path.lexists(name):
        raise MvaultError("cannot create vault '%s': directory already exists" % name)
    try:
        os.makedirs(name)
    except FileExistsError:
        raise MvaultError("cannot create vault '%s': directory already exists" % name)
    except OSError as exc:
        raise MvaultError("cannot create vault '%s': %s" % (name, exc))
    catalog = {"version": CATALOG_VERSION, "source": url}
    for cat in CATEGORIES:
        catalog[cat] = []
    write_catalog(name, catalog)
    return 0


def cmd_sync(args):
    name = args.name
    catalog, raw, migrated = load_vault(name)
    source = fetch_source(catalog["source"])
    changed = apply_sync(catalog, source)
    if changed or migrated:
        write_catalog(name, catalog)
    return 0


def cmd_migrate(args):
    catalog, raw, migrated = load_vault(args.name)
    if migrated:
        write_catalog(args.name, catalog)
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="mvault",
        description="Create local vaults for media-platform metadata and record "
                    "tracked-field history by sync timestamp.")
    sub = parser.add_subparsers(dest="command", metavar="<subcommand>")
    p_init = sub.add_parser("init", help="create a new vault with an empty catalog")
    p_init.add_argument("name", help="vault directory name")
    p_init.add_argument("url", help="source metadata URL")
    p_init.set_defaults(func=cmd_init)
    p_sync = sub.add_parser("sync", help="fetch source metadata and update the catalog")
    p_sync.add_argument("name", help="vault directory name")
    p_sync.set_defaults(func=cmd_sync)
    p_mig = sub.add_parser("migrate", help="convert a legacy vault catalog to the current version")
    p_mig.add_argument("name", help="vault directory name")
    p_mig.set_defaults(func=cmd_migrate)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_usage(sys.stderr)
        sys.stderr.write("mvault: error: a subcommand is required\n")
        return 2
    try:
        return args.func(args)
    except MvaultError as exc:
        sys.stderr.write("mvault: error: %s\n" % exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
