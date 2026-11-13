#!/usr/bin/env python3
"""mvault: local vaults for media-platform metadata with tracked-field history."""

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone

VERSION = 3
CATEGORIES = ("episodes", "streams", "clips")
SOURCE_FIELDS = {
    "id": "str",
    "published": "str",
    "width": "int",
    "height": "int",
    "title": "str",
    "description": "str",
    "views": "int",
    "likes": "int_or_null",
    "preview": "str",
}
STATIC_FIELDS = ("id", "published", "width", "height")
SOURCE_TRACKED = ("title", "description", "views", "likes", "preview")
DT_FMT = "%Y-%m-%dT%H:%M:%S"


class MvaultError(Exception):
    pass


class SourceError(MvaultError):
    pass


# ---------------------------------------------------------------- datetimes

def parse_datetime(text):
    """Parse ISO 8601 datetime or date-only text into a naive datetime."""
    if not isinstance(text, str):
        raise ValueError("not a string")
    s = text.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        d = date.fromisoformat(s)
        return datetime(d.year, d.month, d.day)
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    # Python 3.9 fromisoformat only accepts 3 or 6 fractional digits.
    m = re.match(r"^(.*T\d{2}:\d{2}:\d{2})\.(\d+)(.*)$", s)
    if m:
        frac = (m.group(2) + "000000")[:6]
        s = m.group(1) + "." + frac + m.group(3)
    s = s.replace(" ", "T", 1) if "T" not in s else s
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.replace(microsecond=0)


def fmt_dt(dt):
    return dt.strftime(DT_FMT)


def normalize_published(text):
    return fmt_dt(parse_datetime(text))


def _key_dt(key):
    try:
        return parse_datetime(key)
    except (ValueError, TypeError):
        return datetime.min


def current_value(history):
    if not history:
        return None
    latest = max(history.keys(), key=_key_dt)
    return history[latest]


# ---------------------------------------------------------------- catalog io

def new_catalog(url):
    return {"version": VERSION, "source": url, "episodes": [], "streams": [], "clips": []}


def catalog_path(name):
    return os.path.join(name, "catalog.json")


def load_catalog(name):
    if not os.path.isdir(name):
        raise MvaultError(f"vault '{name}' does not exist")
    path = catalog_path(name)
    if not os.path.isfile(path):
        raise MvaultError(f"vault '{name}' is invalid: missing catalog.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        raise MvaultError(f"vault '{name}' is invalid: cannot read catalog.json ({exc})")
    if not isinstance(data, dict):
        raise MvaultError(f"vault '{name}' is invalid: catalog root is not an object")
    if type(data.get("version")) is not int or data.get("version") != VERSION:
        raise MvaultError(f"vault '{name}' is invalid: unsupported catalog version")
    if not isinstance(data.get("source"), str):
        raise MvaultError(f"vault '{name}' is invalid: missing source URL")
    for cat in CATEGORIES:
        if not isinstance(data.get(cat), list):
            raise MvaultError(f"vault '{name}' is invalid: missing '{cat}' array")
        for entry in data[cat]:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                raise MvaultError(f"vault '{name}' is invalid: malformed entry in '{cat}'")
    return data


def write_json_atomic(path, data):
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".catalog-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def save_catalog(name, data):
    path = catalog_path(name)
    if os.path.exists(path):
        shutil.copyfile(path, os.path.join(name, "catalog.bak"))
    write_json_atomic(path, data)


# ---------------------------------------------------------------- source

def _type_ok(value, kind):
    if kind == "str":
        return isinstance(value, str)
    if kind == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "int_or_null":
        return value is None or (isinstance(value, int) and not isinstance(value, bool))
    return False


def fetch_source(url):
    try:
        req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise SourceError(f"failed to fetch source metadata from {url}: {exc}")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise SourceError(f"failed to fetch source metadata: invalid JSON ({exc})")
    if not isinstance(data, dict):
        raise SourceError("failed to fetch source metadata: response is not an object")
    result = {}
    for cat in CATEGORIES:
        items = data.get(cat)
        if not isinstance(items, list):
            raise SourceError(f"failed to fetch source metadata: missing '{cat}' array")
        validated = []
        for i, item in enumerate(items):
            if not isinstance(item, dict):
                raise SourceError(
                    f"failed to fetch source metadata: {cat}[{i}] is not an object")
            for field, kind in SOURCE_FIELDS.items():
                if field not in item:
                    raise SourceError(
                        f"failed to fetch source metadata: {cat}[{i}] missing field '{field}'")
                if not _type_ok(item[field], kind):
                    raise SourceError(
                        f"failed to fetch source metadata: {cat}[{i}] field '{field}' "
                        f"has wrong type")
            try:
                published = normalize_published(item["published"])
            except (ValueError, TypeError):
                raise SourceError(
                    f"failed to fetch source metadata: {cat}[{i}] has invalid 'published'")
            clean = dict(item)
            clean["published"] = published
            validated.append(clean)
        result[cat] = validated
    return result


# ---------------------------------------------------------------- sync

def latest_history_dt(catalog):
    latest = None
    for cat in CATEGORIES:
        for entry in catalog[cat]:
            for value in entry.values():
                if isinstance(value, dict):
                    for key in value.keys():
                        try:
                            dt = parse_datetime(key)
                        except (ValueError, TypeError):
                            continue
                        if latest is None or dt > latest:
                            latest = dt
    return latest


def sync_timestamp(catalog):
    now = datetime.now().replace(microsecond=0)
    latest = latest_history_dt(catalog)
    if latest is not None and now <= latest:
        now = latest + timedelta(seconds=1)
    return fmt_dt(now)


def _sort_key(entry):
    try:
        pub = parse_datetime(entry.get("published"))
    except (ValueError, TypeError):
        pub = datetime.min
    return (-pub.toordinal() * 86400 - (pub.hour * 3600 + pub.minute * 60 + pub.second),
            entry.get("id", ""))


def sort_entries(entries):
    entries.sort(key=_sort_key)


def apply_sync(catalog, source, ts):
    for cat in CATEGORIES:
        existing = {e["id"]: e for e in catalog[cat]}
        seen = set()
        for item in source[cat]:
            eid = item["id"]
            if eid in seen:
                continue
            seen.add(eid)
            entry = existing.get(eid)
            if entry is None:
                entry = {
                    "id": eid,
                    "published": item["published"],
                    "width": item["width"],
                    "height": item["height"],
                }
                for field in SOURCE_TRACKED:
                    entry[field] = {ts: item[field]}
                entry["removed"] = {ts: False}
                catalog[cat].append(entry)
                existing[eid] = entry
                continue
            for field in SOURCE_TRACKED:
                hist = entry.get(field)
                if not isinstance(hist, dict):
                    hist = {}
                    entry[field] = hist
                if not hist or current_value(hist) != item[field] or \
                        type(current_value(hist)) is not type(item[field]):
                    hist[ts] = item[field]
            removed = entry.get("removed")
            if not isinstance(removed, dict):
                removed = {}
                entry["removed"] = removed
            if not removed or current_value(removed) is not False:
                removed[ts] = False
        for eid, entry in existing.items():
            if eid in seen:
                continue
            removed = entry.get("removed")
            if not isinstance(removed, dict):
                removed = {}
                entry["removed"] = removed
            if current_value(removed) is not True:
                removed[ts] = True
        sort_entries(catalog[cat])


# ---------------------------------------------------------------- commands

def cmd_init(args):
    name = args.name
    if os.path.lexists(name):
        raise MvaultError(f"vault '{name}' already exists")
    try:
        os.makedirs(name)
    except FileExistsError:
        raise MvaultError(f"vault '{name}' already exists")
    write_json_atomic(catalog_path(name), new_catalog(args.url))
    print(f"Initialized vault '{name}'")
    return 0


def cmd_sync(args):
    name = args.name
    catalog = load_catalog(name)
    source = fetch_source(catalog["source"])
    ts = sync_timestamp(catalog)
    apply_sync(catalog, source, ts)
    save_catalog(name, catalog)
    print(f"Synced vault '{name}'")
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="mvault",
        description="Create local vaults for media-platform metadata and record "
                    "tracked-field history.",
    )
    sub = parser.add_subparsers(dest="command", metavar="{init,sync}")
    p_init = sub.add_parser("init", help="create a new vault")
    p_init.add_argument("name", help="vault directory name")
    p_init.add_argument("url", help="source metadata URL")
    p_init.set_defaults(func=cmd_init)
    p_sync = sub.add_parser("sync", help="sync a vault with its source")
    p_sync.add_argument("name", help="vault directory name")
    p_sync.set_defaults(func=cmd_sync)
    return parser


def main(argv=None):
    parser = build_parser()
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        parser.print_usage(sys.stderr)
        print("mvault: error: a subcommand is required", file=sys.stderr)
        return 2
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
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
