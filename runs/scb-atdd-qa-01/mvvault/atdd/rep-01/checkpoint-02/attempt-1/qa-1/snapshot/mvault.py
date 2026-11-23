#!/usr/bin/env python3
"""mvault: local vaults for media-platform metadata with tracked-field history."""

import argparse
import json
import os
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone

CATALOG_VERSION = 3
CATEGORIES = ("episodes", "streams", "clips")
STATIC_FIELDS = ("id", "published", "width", "height")
SOURCE_TRACKED = ("title", "description", "views", "likes", "preview")
TRACKED_FIELDS = SOURCE_TRACKED + ("removed",)
TS_FORMAT = "%Y-%m-%dT%H:%M:%S"
FETCH_TIMEOUT = 30


class MvaultError(Exception):
    pass


class FetchError(MvaultError):
    """Source metadata fetch failure (network, HTTP, JSON or schema problem)."""

    def __init__(self, detail):
        super().__init__(f"Source metadata fetch failure: {detail}")


# ---------------------------------------------------------------- datetimes


def format_ts(dt):
    return dt.strftime(TS_FORMAT)


def parse_datetime(text):
    """Parse ISO 8601 datetime or date-only text into a naive datetime (seconds precision)."""
    if not isinstance(text, str):
        raise ValueError("not a string")
    s = text.strip()
    if len(s) == 10:
        d = date.fromisoformat(s)
        return datetime(d.year, d.month, d.day)
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.replace(microsecond=0)


def normalize_datetime(text):
    return format_ts(parse_datetime(text))


def history_current(history):
    if not history:
        return None
    key = max(history, key=_key_sort)
    return history[key]


def _key_sort(key):
    try:
        return parse_datetime(key)
    except (ValueError, TypeError):
        return datetime.min


# ---------------------------------------------------------------- source


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_str(v):
    return isinstance(v, str)


SOURCE_SCHEMA = {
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


def fetch_source(url):
    try:
        req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            body = resp.read()
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise FetchError(f"failed to fetch source metadata from {url}: {exc}")
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise FetchError(f"source metadata from {url} is not valid JSON: {exc}")
    return validate_source(data, url)


def validate_source(data, url):
    if not isinstance(data, dict):
        raise FetchError(f"source metadata from {url} is not a JSON object")
    result = {}
    for category in CATEGORIES:
        items = data.get(category)
        if not isinstance(items, list):
            raise FetchError(f"source metadata from {url} lacks a '{category}' array")
        seen = set()
        entries = []
        for i, item in enumerate(items):
            where = f"{category}[{i}]"
            if not isinstance(item, dict):
                raise FetchError(f"malformed source entry {where}: not an object")
            for field, check in SOURCE_SCHEMA.items():
                if field not in item:
                    raise FetchError(f"malformed source entry {where}: missing field '{field}'")
                if not check(item[field]):
                    raise FetchError(f"malformed source entry {where}: field '{field}' has wrong type")
            try:
                published = normalize_datetime(item["published"])
            except ValueError:
                raise FetchError(f"malformed source entry {where}: invalid 'published' value")
            if item["id"] in seen:
                raise FetchError(f"malformed source entry {where}: duplicate id '{item['id']}'")
            seen.add(item["id"])
            entry = {field: item[field] for field in SOURCE_SCHEMA}
            entry["published"] = published
            entries.append(entry)
        result[category] = entries
    return result


# ---------------------------------------------------------------- catalog


def catalog_path(name):
    return os.path.join(name, "catalog.json")


def backup_path(name):
    return os.path.join(name, "catalog.bak")


V1_SOURCE_BASE = "https://media.example.com/channel/"


def load_catalog(name):
    """Load a vault catalog of any supported version.

    Returns (catalog, migrated) where catalog is always in v3 shape (in memory)
    and migrated tells whether a legacy catalog was converted.
    """
    if not os.path.isdir(name):
        raise MvaultError(f"vault '{name}' does not exist")
    path = catalog_path(name)
    if not os.path.isfile(path):
        raise MvaultError(f"vault '{name}' is invalid: missing catalog.json")
    try:
        with open(path, "rb") as f:
            data = json.loads(f.read().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise MvaultError(f"vault '{name}' is invalid: cannot read catalog.json ({exc})")
    if not isinstance(data, dict):
        raise MvaultError(f"vault '{name}' is invalid: catalog is not a JSON object")
    if "version" not in data:
        raise MvaultError(f"vault '{name}' is invalid: catalog version field is missing")
    version = data["version"]
    if not _is_int(version):
        raise MvaultError(f"vault '{name}' is invalid: catalog version {version!r} is not an integer")
    if version < 1 or version > CATALOG_VERSION:
        raise MvaultError(
            f"vault '{name}' has unsupported catalog version {version} "
            f"(supported versions: 1 to {CATALOG_VERSION})"
        )
    if version == CATALOG_VERSION:
        problem = _catalog_problem(data)
        if problem:
            raise MvaultError(f"vault '{name}' is invalid: {problem}")
        return data, False
    try:
        if version == 1:
            catalog = migrate_v1(data)
        else:
            catalog = migrate_v2(data)
    except ValueError as exc:
        raise MvaultError(f"vault '{name}' has malformed version {version} catalog: {exc}")
    return catalog, True


def _now_ts():
    return format_ts(datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0))


def _epoch_to_iso(key):
    if not isinstance(key, str) or not key.strip().lstrip("-").isdigit():
        raise ValueError(f"invalid UNIX-epoch history key {key!r}")
    try:
        dt = datetime(1970, 1, 1) + timedelta(seconds=int(key.strip()))
    except (OverflowError, ValueError):
        raise ValueError(f"UNIX-epoch history key {key!r} is out of range")
    return format_ts(dt)


def _iso_key(key):
    try:
        parse_datetime(key)
    except (ValueError, TypeError):
        raise ValueError(f"invalid ISO 8601 history key {key!r}")
    return key


def _convert_legacy_entry(item, where, convert_key, migration_ts):
    if not isinstance(item, dict):
        raise ValueError(f"{where} is not an object")
    for field in STATIC_FIELDS:
        if field not in item:
            raise ValueError(f"{where} lacks field '{field}'")
        if not SOURCE_SCHEMA[field](item[field]):
            raise ValueError(f"{where} field '{field}' has wrong type")
    try:
        parse_datetime(item["published"])
    except ValueError:
        raise ValueError(f"{where} has invalid 'published' value")
    entry = dict(item)
    for field in SOURCE_TRACKED:
        history = item.get(field)
        if not isinstance(history, dict):
            raise ValueError(f"{where} field '{field}' is not a history object")
        converted = {}
        for key, value in history.items():
            if not SOURCE_SCHEMA[field](value):
                raise ValueError(f"{where} field '{field}' has a value of wrong type")
            converted[convert_key(key)] = value
        entry[field] = converted
    entry["removed"] = {migration_ts: False}
    entry["annotations"] = []
    return entry


def _convert_entries(items, label, convert_key, migration_ts):
    if not isinstance(items, list):
        raise ValueError(f"'{label}' is missing or not an array")
    out = []
    seen = set()
    for i, item in enumerate(items):
        entry = _convert_legacy_entry(item, f"{label}[{i}]", convert_key, migration_ts)
        if entry["id"] in seen:
            raise ValueError(f"{label}[{i}] has duplicate id '{entry['id']}'")
        seen.add(entry["id"])
        out.append(entry)
    return out


def migrate_v1(data):
    source_id = data.get("source_id")
    if not isinstance(source_id, str) or not source_id:
        raise ValueError("'source_id' is missing or not a string")
    ts = _now_ts()
    return {
        "version": CATALOG_VERSION,
        "source": V1_SOURCE_BASE + source_id,
        "episodes": _convert_entries(data.get("entries"), "entries", _epoch_to_iso, ts),
        "streams": [],
        "clips": [],
    }


def migrate_v2(data):
    source = data.get("source")
    if not isinstance(source, str):
        raise ValueError("'source' is missing or not a string")
    ts = _now_ts()
    catalog = {"version": CATALOG_VERSION, "source": source}
    for category in CATEGORIES:
        catalog[category] = _convert_entries(data.get(category), category, _iso_key, ts)
    return catalog


def _catalog_problem(data):
    if not isinstance(data, dict):
        return "catalog is not a JSON object"
    if not _is_int(data.get("version")) or data["version"] != CATALOG_VERSION:
        return f"unsupported catalog version (expected {CATALOG_VERSION})"
    if not isinstance(data.get("source"), str):
        return "catalog source is missing or not a string"
    for category in CATEGORIES:
        items = data.get(category)
        if not isinstance(items, list):
            return f"catalog '{category}' is missing or not an array"
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                return f"catalog '{category}' contains an invalid entry"
            if not isinstance(item.get("published"), str):
                return f"catalog entry '{item['id']}' has no valid published value"
            for field in TRACKED_FIELDS:
                if field in item and not isinstance(item[field], dict):
                    return f"catalog entry '{item['id']}' has invalid '{field}' history"
    return None


def dump_catalog(data):
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def write_catalog(name, data):
    path = catalog_path(name)
    if os.path.exists(path):
        try:
            shutil.copyfile(path, backup_path(name))
        except OSError as exc:
            raise MvaultError(f"cannot write backup for vault '{name}': {exc}")
    payload = dump_catalog(data)
    fd, tmp = tempfile.mkstemp(dir=name, prefix=".catalog.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def sort_entries(entries):
    def published_key(e):
        try:
            return parse_datetime(e.get("published"))
        except (ValueError, TypeError):
            return datetime.min

    entries.sort(key=lambda e: e["id"])
    entries.sort(key=published_key, reverse=True)
    return entries


def latest_history_time(catalog):
    latest = None
    for category in CATEGORIES:
        for entry in catalog[category]:
            for field in TRACKED_FIELDS:
                for key in entry.get(field) or {}:
                    try:
                        dt = parse_datetime(key)
                    except (ValueError, TypeError):
                        continue
                    if latest is None or dt > latest:
                        latest = dt
    return latest


def sync_timestamp(catalog):
    now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    latest = latest_history_time(catalog)
    if latest is not None and now <= latest:
        now = latest + timedelta(seconds=1)
    return format_ts(now)


def apply_sync(catalog, source, ts):
    for category in CATEGORIES:
        existing = catalog[category]
        by_id = {e["id"]: e for e in existing}
        present = set()
        for item in source[category]:
            present.add(item["id"])
            entry = by_id.get(item["id"])
            if entry is None:
                entry = {
                    "id": item["id"],
                    "published": item["published"],
                    "width": item["width"],
                    "height": item["height"],
                }
                for field in SOURCE_TRACKED:
                    entry[field] = {ts: item[field]}
                entry["removed"] = {ts: False}
                entry["annotations"] = []
                existing.append(entry)
                by_id[item["id"]] = entry
                continue
            for field in SOURCE_TRACKED:
                history = entry.setdefault(field, {})
                if not history or history_current(history) != item[field] or (
                    type(history_current(history)) is not type(item[field])
                ):
                    history[ts] = item[field]
            removed = entry.setdefault("removed", {})
            if not removed or history_current(removed) is not False:
                removed[ts] = False
        for entry in existing:
            if entry["id"] in present:
                continue
            removed = entry.setdefault("removed", {})
            if history_current(removed) is not True:
                removed[ts] = True
        sort_entries(existing)
    return catalog


# ---------------------------------------------------------------- commands


def cmd_init(args):
    name = args.name
    if os.path.lexists(name):
        raise MvaultError(f"vault '{name}' already exists")
    try:
        os.makedirs(name)
    except OSError as exc:
        raise MvaultError(f"cannot create vault '{name}': {exc}")
    catalog = {
        "version": CATALOG_VERSION,
        "source": args.url,
        "episodes": [],
        "streams": [],
        "clips": [],
    }
    write_catalog(name, catalog)
    return 0


def cmd_sync(args):
    name = args.name
    catalog, _migrated = load_catalog(name)
    source = fetch_source(catalog["source"])
    ts = sync_timestamp(catalog)
    apply_sync(catalog, source, ts)
    write_catalog(name, catalog)
    return 0


def cmd_migrate(args):
    name = args.name
    catalog, migrated = load_catalog(name)
    if migrated:
        write_catalog(name, catalog)
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="mvault",
        description="Local vaults for media-platform metadata with tracked-field history.",
    )
    sub = parser.add_subparsers(dest="command", metavar="<subcommand>")
    p_init = sub.add_parser("init", help="create a new vault")
    p_init.add_argument("name", help="vault directory name")
    p_init.add_argument("url", help="source metadata URL")
    p_init.set_defaults(func=cmd_init)
    p_sync = sub.add_parser("sync", help="sync a vault with its source")
    p_sync.add_argument("name", help="vault directory name")
    p_sync.set_defaults(func=cmd_sync)
    p_migrate = sub.add_parser("migrate", help="convert a legacy vault catalog to the current version")
    p_migrate.add_argument("name", help="vault directory name")
    p_migrate.set_defaults(func=cmd_migrate)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_usage(sys.stderr)
        print("mvault: error: a subcommand is required", file=sys.stderr)
        return 2
    try:
        return args.func(args)
    except MvaultError as exc:
        print(f"mvault: error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
