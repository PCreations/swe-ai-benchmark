#!/usr/bin/env python3
"""mvault - local vaults for media-platform metadata with tracked-field history."""

import argparse
import json
import os
import shutil
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta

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


def load_vault(name):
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
    if not _is_int(catalog.get("version")) or catalog["version"] != CATALOG_VERSION:
        raise MvaultError("vault '%s' is invalid: unsupported catalog version" % name)
    if not isinstance(catalog.get("source"), str):
        raise MvaultError("vault '%s' is invalid: missing source URL" % name)
    for cat in CATEGORIES:
        entries = catalog.get(cat)
        if not isinstance(entries, list):
            raise MvaultError("vault '%s' is invalid: '%s' is not an array" % (name, cat))
        for e in entries:
            if not isinstance(e, dict) or not isinstance(e.get("id"), str):
                raise MvaultError("vault '%s' is invalid: malformed entry in '%s'" % (name, cat))
            for f in TRACKED:
                if not isinstance(e.get(f), dict):
                    raise MvaultError(
                        "vault '%s' is invalid: entry %r has bad '%s' history" % (name, e["id"], f))
    return catalog, raw


def write_catalog(name, catalog):
    directory, cat_path, bak_path = vault_paths(name)
    data = (json.dumps(catalog, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    tmp_path = cat_path + ".tmp"
    with open(tmp_path, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    if os.path.exists(cat_path):
        shutil.copyfile(cat_path, bak_path)
    os.replace(tmp_path, cat_path)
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
    catalog, raw = load_vault(name)
    source = fetch_source(catalog["source"])
    changed = apply_sync(catalog, source)
    if changed:
        write_catalog(name, catalog)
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
