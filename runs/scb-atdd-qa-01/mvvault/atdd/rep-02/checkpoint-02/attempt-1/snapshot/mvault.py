"""mvault: local vaults for media-platform metadata with tracked-field history."""

import argparse
import json
import os
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

VERSION = 3
CATEGORIES = ("episodes", "streams", "clips")
TS_FORMAT = "%Y-%m-%dT%H:%M:%S"
SOURCE_TRACKED = ("title", "description", "views", "likes", "preview")
TRACKED = SOURCE_TRACKED + ("removed",)
FETCH_TIMEOUT = 30


class MvaultError(Exception):
    pass


# ---------------------------------------------------------------- helpers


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


def parse_ts(text):
    return datetime.strptime(text, TS_FORMAT)


def format_ts(dt):
    return dt.strftime(TS_FORMAT)


def normalize_published(text):
    """Normalize ISO 8601 datetime or date-only text to YYYY-MM-DDTHH:MM:SS."""
    s = text.strip()
    if s.endswith("Z") or s.endswith("z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        raise MvaultError(f"invalid published value: {text!r}")
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return format_ts(dt.replace(microsecond=0))


def current_value(history):
    return history[max(history, key=parse_ts)]


def write_json_atomic(path, data):
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".catalog-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def serialize(catalog):
    return (json.dumps(catalog, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


# ---------------------------------------------------------------- vault


def catalog_path(name):
    return os.path.join(name, "catalog.json")


LEGACY_VALUE_CHECKS = {
    "title": _is_str,
    "description": _is_str,
    "views": _is_int,
    "likes": lambda v: v is None or _is_int(v),
    "preview": _is_str,
}
V1_SOURCE_PREFIX = "https://media.example.com/channel/"


def read_catalog(name):
    """Read and decode catalog.json; return (raw_bytes, parsed_json)."""
    if not os.path.isdir(name):
        raise MvaultError(f"vault '{name}' does not exist")
    path = catalog_path(name)
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
        catalog = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise MvaultError(f"vault '{name}' is invalid: {exc}")
    if not isinstance(catalog, dict):
        raise MvaultError(f"vault '{name}' is invalid: malformed catalog")
    return raw, catalog


def catalog_version(name, catalog):
    if "version" not in catalog:
        raise MvaultError(f"vault '{name}' is invalid: missing catalog version field")
    version = catalog["version"]
    if not _is_int(version):
        raise MvaultError(
            f"vault '{name}' is invalid: catalog version {version!r} is not an integer"
        )
    if version > VERSION:
        raise MvaultError(
            f"vault '{name}' has unsupported catalog version {version} "
            f"(newest supported version is {VERSION})"
        )
    if version < 1:
        raise MvaultError(f"vault '{name}' has unsupported catalog version {version}")
    return version


def _epoch_key_to_iso(key):
    if not isinstance(key, str):
        raise ValueError(key)
    body = key[1:] if key.startswith("-") else key
    if not body.isdigit() or not body.isascii():
        raise ValueError(key)
    dt = datetime.fromtimestamp(int(key), timezone.utc).replace(tzinfo=None)
    return format_ts(dt)


def _iso_key(key):
    parse_ts(key)
    return key


def _convert_legacy_entry(name, entry, key_conv):
    bad = f"vault '{name}' is invalid: malformed entry"
    if not isinstance(entry, dict):
        raise MvaultError(bad)
    if not _is_str(entry.get("id")) or not _is_str(entry.get("published")):
        raise MvaultError(bad)
    if not _is_int(entry.get("width")) or not _is_int(entry.get("height")):
        raise MvaultError(bad)
    out = dict(entry)
    for field, check in LEGACY_VALUE_CHECKS.items():
        hist = entry.get(field)
        if not isinstance(hist, dict) or not hist:
            raise MvaultError(f"vault '{name}' is invalid: malformed '{field}' history")
        new_hist = {}
        for key, value in hist.items():
            try:
                new_key = key_conv(key)
            except (TypeError, ValueError, OverflowError, OSError):
                raise MvaultError(f"vault '{name}' is invalid: bad history key {key!r}")
            if not check(value):
                raise MvaultError(
                    f"vault '{name}' is invalid: bad '{field}' history value {value!r}"
                )
            if new_key in new_hist:
                raise MvaultError(f"vault '{name}' is invalid: duplicate history key {key!r}")
            new_hist[new_key] = value
        out[field] = new_hist
    return out


def migrate_catalog(name, catalog, version):
    """Convert a validated-version v1/v2 catalog to an in-memory v3 catalog."""
    ts = format_ts(datetime.now().replace(microsecond=0))
    if version == 1:
        if not _is_str(catalog.get("source_id")) or not isinstance(
            catalog.get("entries"), list
        ):
            raise MvaultError(f"vault '{name}' is invalid: malformed catalog")
        source = V1_SOURCE_PREFIX + catalog["source_id"]
        groups = {
            "episodes": [
                _convert_legacy_entry(name, e, _epoch_key_to_iso) for e in catalog["entries"]
            ],
            "streams": [],
            "clips": [],
        }
    else:
        if not _is_str(catalog.get("source")) or any(
            not isinstance(catalog.get(c), list) for c in CATEGORIES
        ):
            raise MvaultError(f"vault '{name}' is invalid: malformed catalog")
        source = catalog["source"]
        groups = {
            c: [_convert_legacy_entry(name, e, _iso_key) for e in catalog[c]]
            for c in CATEGORIES
        }
    for entries in groups.values():
        for entry in entries:
            entry["removed"] = {ts: False}
            entry["annotations"] = []
    result = {"version": VERSION, "source": source}
    result.update(groups)
    return result


def validate_v3(name, catalog):
    if not isinstance(catalog.get("source"), str) or any(
        not isinstance(catalog.get(c), list) for c in CATEGORIES
    ):
        raise MvaultError(f"vault '{name}' is invalid: malformed catalog")
    for cat in CATEGORIES:
        for entry in catalog[cat]:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                raise MvaultError(f"vault '{name}' is invalid: malformed entry")
            if not isinstance(entry.get("published"), str):
                raise MvaultError(f"vault '{name}' is invalid: malformed entry")
            for field in TRACKED:
                hist = entry.get(field)
                if not isinstance(hist, dict) or not hist:
                    raise MvaultError(f"vault '{name}' is invalid: malformed history")
                for key in hist:
                    try:
                        parse_ts(key)
                    except (TypeError, ValueError):
                        raise MvaultError(
                            f"vault '{name}' is invalid: bad history key {key!r}"
                        )


def load_vault_versioned(name):
    """Load any supported catalog version.

    Returns (catalog_v3, migrated) where migrated is True if the on-disk
    catalog was v1/v2 and was converted in memory (nothing is written).
    """
    _, catalog = read_catalog(name)
    version = catalog_version(name, catalog)
    if version == VERSION:
        validate_v3(name, catalog)
        return catalog, False
    return migrate_catalog(name, catalog, version), True


def load_vault(name):
    return load_vault_versioned(name)[0]


def save_catalog(name, catalog):
    path = catalog_path(name)
    data = serialize(catalog)
    if os.path.exists(path):
        with open(path, "rb") as fh:
            if fh.read() == data:
                return
        try:
            shutil.copyfile(path, os.path.join(name, "catalog.bak"))
        except OSError as exc:
            raise MvaultError(f"cannot write backup for vault '{name}': {exc}")
    try:
        write_json_atomic(path, data)
    except OSError as exc:
        raise MvaultError(f"cannot write catalog for vault '{name}': {exc}")


# ---------------------------------------------------------------- source


def fetch_source(url):
    try:
        req = urllib.request.Request(url, method="GET", headers={"User-Agent": "mvault"})
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            body = resp.read()
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise MvaultError(f"Source metadata fetch failure from {url}: {exc}")
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise MvaultError(f"Source metadata fetch failure: invalid JSON ({exc})")
    if not isinstance(data, dict):
        raise MvaultError("Source metadata fetch failure: response is not an object")
    result = {}
    for cat in CATEGORIES:
        items = data.get(cat)
        if not isinstance(items, list):
            raise MvaultError(f"Source metadata fetch failure: missing '{cat}' array")
        entries = []
        for item in items:
            if not isinstance(item, dict):
                raise MvaultError(f"Source metadata fetch failure: malformed {cat} entry")
            for field, check in SOURCE_SCHEMA.items():
                if field not in item:
                    raise MvaultError(
                        f"Source metadata fetch failure: {cat} entry missing '{field}'"
                    )
                if not check(item[field]):
                    raise MvaultError(
                        f"Source metadata fetch failure: {cat} entry has invalid '{field}'"
                    )
            try:
                published = normalize_published(item["published"])
            except MvaultError as exc:
                raise MvaultError(f"Source metadata fetch failure: {exc}")
            clean = {f: item[f] for f in SOURCE_SCHEMA}
            clean["published"] = published
            entries.append(clean)
        result[cat] = entries
    return result


# ---------------------------------------------------------------- sync


def sync_timestamp(catalog):
    now = datetime.now().replace(microsecond=0)
    latest = None
    for cat in CATEGORIES:
        for entry in catalog[cat]:
            for field in TRACKED:
                for key in entry[field]:
                    dt = parse_ts(key)
                    if latest is None or dt > latest:
                        latest = dt
    if latest is not None and now <= latest:
        now = latest + timedelta(seconds=1)
    return format_ts(now)


def sort_entries(entries):
    entries.sort(key=lambda e: e["id"])
    entries.sort(key=lambda e: parse_ts(normalize_published(e["published"])), reverse=True)


def apply_sync(catalog, source):
    ts = sync_timestamp(catalog)
    for cat in CATEGORIES:
        existing = {e["id"]: e for e in catalog[cat]}
        seen = set()
        for item in source[cat]:
            seen.add(item["id"])
            entry = existing.get(item["id"])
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
                catalog[cat].append(entry)
                existing[item["id"]] = entry
                continue
            for field in SOURCE_TRACKED:
                if current_value(entry[field]) != item[field] or (
                    type(current_value(entry[field])) is not type(item[field])
                ):
                    entry[field][ts] = item[field]
            if current_value(entry["removed"]) is not False:
                entry["removed"][ts] = False
        for id_, entry in existing.items():
            if id_ not in seen and current_value(entry["removed"]) is not True:
                entry["removed"][ts] = True
        sort_entries(catalog[cat])


# ---------------------------------------------------------------- commands


def cmd_init(args):
    name = args.name
    if os.path.exists(name):
        raise MvaultError(f"vault '{name}' already exists")
    os.makedirs(name)
    catalog = {"version": VERSION, "source": args.url}
    for cat in CATEGORIES:
        catalog[cat] = []
    write_json_atomic(catalog_path(name), serialize(catalog))
    print(f"Initialized vault '{name}'")


def cmd_sync(args):
    name = args.name
    catalog = load_vault(name)
    source = fetch_source(catalog["source"])
    apply_sync(catalog, source)
    save_catalog(name, catalog)
    print(f"Synced vault '{name}'")


def cmd_migrate(args):
    name = args.name
    catalog, migrated = load_vault_versioned(name)
    if not migrated:
        print(f"Vault '{name}' is already at version {VERSION}")
        return
    save_catalog(name, catalog)
    print(f"Migrated vault '{name}' to version {VERSION}")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="mvault",
        description="Local vaults for media-platform metadata with tracked-field history.",
    )
    sub = parser.add_subparsers(dest="command", metavar="<subcommand>")
    p_init = sub.add_parser("init", help="create a new vault")
    p_init.add_argument("name")
    p_init.add_argument("url")
    p_init.set_defaults(func=cmd_init)
    p_sync = sub.add_parser("sync", help="sync a vault with its source")
    p_sync.add_argument("name")
    p_sync.set_defaults(func=cmd_sync)
    p_migrate = sub.add_parser("migrate", help="migrate a vault catalog to the current version")
    p_migrate.add_argument("name")
    p_migrate.set_defaults(func=cmd_migrate)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_usage(sys.stderr)
        return 2
    try:
        args.func(args)
    except MvaultError as exc:
        print(f"mvault: error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
