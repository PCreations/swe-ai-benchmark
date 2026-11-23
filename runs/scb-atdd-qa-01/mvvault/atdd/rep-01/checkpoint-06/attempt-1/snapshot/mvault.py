#!/usr/bin/env python3
"""mvault: local vaults for media-platform metadata with tracked-field history."""

import argparse
import html
import http.client
import http.cookies
import http.server
import json
import mimetypes
import os
import re
import socket
import time
import urllib.parse
import shutil
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import webbrowser
from datetime import date, datetime, timedelta, timezone

CATALOG_VERSION = 3
CATEGORIES = ("episodes", "streams", "clips")
STATIC_FIELDS = ("id", "published", "width", "height")
SOURCE_TRACKED = ("title", "description", "views", "likes", "preview")
TRACKED_FIELDS = SOURCE_TRACKED + ("removed",)
TS_FORMAT = "%Y-%m-%dT%H:%M:%S"
FETCH_TIMEOUT = 30
VIEWER_HOST = "127.0.0.1"
VIEWER_PORT = 8840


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


def apply_sync(catalog, source, ts, stats=None):
    if stats is None:
        stats = {}
    stats.setdefault("added", 0)
    stats.setdefault("removed", 0)
    stats.setdefault("updated", 0)
    stats.setdefault("changes", [])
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
                stats["added"] += 1
                stats["changes"].append(("added", category, entry))
                continue
            changed = False
            for field in SOURCE_TRACKED:
                history = entry.setdefault(field, {})
                if not history or history_current(history) != item[field] or (
                    type(history_current(history)) is not type(item[field])
                ):
                    history[ts] = item[field]
                    changed = True
            removed = entry.setdefault("removed", {})
            if not removed or history_current(removed) is not False:
                if removed and history_current(removed) is True:
                    changed = True
                removed[ts] = False
            if changed:
                stats["updated"] += 1
                stats["changes"].append(("updated", category, entry))
        for entry in existing:
            if entry["id"] in present:
                continue
            removed = entry.setdefault("removed", {})
            if history_current(removed) is not True:
                removed[ts] = True
                stats["removed"] += 1
                stats["changes"].append(("removed", category, entry))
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
    if not args.skip_metadata:
        source = fetch_source(catalog["source"])
        ts = sync_timestamp(catalog)
        stats = {}
        apply_sync(catalog, source, ts, stats)
        write_catalog(name, catalog)
        print(
            f"Sync summary: {stats['added']} added, {stats['removed']} removed, "
            f"{stats['updated']} updated"
        )
        markers = {"added": "+", "removed": "-", "updated": "~"}
        for kind, category, entry in stats["changes"]:
            title = entry_title(entry, CATALOG_VERSION)
            link = viewer_link(name, category, entry.get("id", ""))
            print(f"  {markers[kind]} [{category}] {title}  {link}")
        sys.stdout.flush()
    if not args.skip_download:
        limits = {"episodes": args.episodes, "streams": args.streams, "clips": args.clips}
        download_phase(name, catalog, limits, args.format)
    return 0


# ---------------------------------------------------------------- downloads

DOWNLOAD_TIMEOUT = 30
DOWNLOAD_ATTEMPTS = 3
RETRY_DELAYS = (0.2, 0.5, 1.0)
PARTIAL_PREFIX = ".partial-"
KNOWN_EXTENSIONS = {
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/x-matroska": ".mkv",
    "video/quicktime": ".mov",
    "video/mp2t": ".ts",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/webm": ".weba",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "application/octet-stream": ".bin",
}


class PermanentDownloadError(Exception):
    pass


class TransientDownloadError(Exception):
    pass


def extension_for(content_type):
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    if not ctype:
        return ".bin"
    if ctype in KNOWN_EXTENSIONS:
        return KNOWN_EXTENSIONS[ctype]
    ext = mimetypes.guess_extension(ctype)
    if ext:
        return ext
    sub = ctype.rsplit("/", 1)[-1]
    sub = "".join(ch for ch in sub if ch.isalnum())
    return "." + sub if sub else ".bin"


def has_local_file(directory, entry_id):
    try:
        names = os.listdir(directory)
    except OSError:
        return False
    for fname in names:
        if entry_id not in fname or is_partial_artifact(fname, entry_id):
            continue
        path = os.path.join(directory, fname)
        try:
            if not os.path.isfile(path) or os.path.getsize(path) == 0:
                continue
        except OSError:
            continue
        return True
    return False


PARTIAL_SUFFIXES = (".part", ".partial", ".tmp", ".temp", ".download", ".crdownload",
                    ".ytdl", ".incomplete", ".!qb", ".aria2")


def is_partial_artifact(fname, entry_id=""):
    """True for names that look like an interrupted/in-progress download."""
    if fname.startswith(PARTIAL_PREFIX):
        return True
    if fname.startswith(".") and not entry_id.startswith("."):
        return True  # hidden files are never treated as finished media
    # Only inspect what follows the id so ids containing dots are not misread.
    idx = fname.rfind(entry_id) if entry_id else -1
    lower = (fname[idx + len(entry_id):] if idx >= 0 else fname).lower()
    if lower.endswith(PARTIAL_SUFFIXES):
        return True
    # e.g. "<id>.mp4.part-Frag3" or "<id>.part1"
    base = lower
    while True:
        base, ext = os.path.splitext(base)
        if not ext:
            return False
        if any(ext.startswith(s) for s in (".part", ".partial", ".tmp", ".download")):
            return True


def fetch_once(url):
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT) as resp:
            body = resp.read()
            ctype = resp.headers.get("Content-Type", "")
    except urllib.error.HTTPError as exc:
        if exc.code in (408, 425, 429) or exc.code >= 500:
            raise TransientDownloadError(f"HTTP {exc.code}")
        raise PermanentDownloadError(f"HTTP {exc.code}")
    except (urllib.error.URLError, http.client.HTTPException, socket.timeout, OSError) as exc:
        raise TransientDownloadError(str(exc) or exc.__class__.__name__)
    except ValueError as exc:
        raise PermanentDownloadError(str(exc))
    return body, ctype


def fetch_with_retries(url):
    last = None
    for attempt in range(DOWNLOAD_ATTEMPTS):
        try:
            return fetch_once(url)
        except TransientDownloadError as exc:
            last = exc
            if attempt + 1 < DOWNLOAD_ATTEMPTS:
                time.sleep(RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)])
    raise TransientDownloadError(f"{last} (gave up after {DOWNLOAD_ATTEMPTS} attempts)")


def store_file(directory, filename, body):
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=PARTIAL_PREFIX)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, os.path.join(directory, filename))
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def download_asset(url, directory, entry_id, ext_override, label):
    try:
        body, ctype = fetch_with_retries(url)
        ext = "." + ext_override if ext_override is not None else extension_for(ctype)
        store_file(directory, entry_id + ext, body)
        return True
    except PermanentDownloadError as exc:
        print(f"mvault: warning: {label} for '{entry_id}' is unavailable ({exc}); skipped", file=sys.stderr)
    except TransientDownloadError as exc:
        print(f"mvault: warning: {label} download for '{entry_id}' failed: {exc}; skipped", file=sys.stderr)
    except OSError as exc:
        print(f"mvault: warning: cannot store {label} for '{entry_id}': {exc}; skipped", file=sys.stderr)
    return False


def download_phase(name, catalog, limits, fmt):
    source = catalog["source"]
    media_dir = os.path.join(name, "media")
    preview_dir = os.path.join(name, "previews")
    for category in CATEGORIES:
        limit = limits.get(category)
        candidates = [e for e in catalog[category] if not has_local_file(media_dir, e["id"])]
        if limit is not None:
            candidates = candidates[:limit]
        for entry in candidates:
            eid = entry["id"]
            quoted = urllib.parse.quote(eid, safe="")
            media_url = f"{source}/media/{quoted}"
            if fmt is not None:
                media_url += "." + urllib.parse.quote(fmt, safe="")
            download_asset(media_url, media_dir, eid, fmt, "media")
            if not has_local_file(preview_dir, eid):
                download_asset(f"{source}/preview/{quoted}", preview_dir, eid, None, "preview")


# ---------------------------------------------------------------- digest

DIGEST_CATEGORY_LABELS = {"episodes": "Episodes", "streams": "Streams", "clips": "Clips"}


def load_raw_catalog(name):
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
    if not _is_int(version) or version < 1 or version > CATALOG_VERSION:
        raise MvaultError(
            f"vault '{name}' has unsupported catalog version {version} "
            f"(supported versions: 1 to {CATALOG_VERSION})"
        )
    return data, version


def _numeric_key(key):
    try:
        return (0, int(str(key).strip()))
    except ValueError:
        return (-1, 0)


def ordered_values(history, version):
    if not isinstance(history, dict) or not history:
        return []
    if version == 1:
        keys = sorted(history, key=_numeric_key)
    else:
        keys = sorted(history)
    return [history[k] for k in keys]


def _differs(a, b):
    return a != b or type(a) is not type(b)


def classify_entry(entry, version):
    fields = TRACKED_FIELDS if version == CATALOG_VERSION else SOURCE_TRACKED
    values = {f: ordered_values(entry.get(f), version) for f in fields}
    if version == CATALOG_VERSION:
        removed = values["removed"]
        if removed and removed[-1] is True and (len(removed) < 2 or removed[-2] is False):
            return "removed", []
    if all(len(v) <= 1 for v in values.values()):
        return "added", []
    changed = [f for f in fields if len(values[f]) >= 2 and _differs(values[f][-1], values[f][-2])]
    if changed:
        return "updated", changed
    return None, []


def entry_title(entry, version):
    vals = ordered_values(entry.get("title"), version)
    if vals and vals[-1] is not None:
        return str(vals[-1])
    return str(entry.get("id", "?"))


def digest_groups(data, version):
    if version == 1:
        sections = [("Entries", "entries", data.get("entries"))]
    else:
        sections = [(DIGEST_CATEGORY_LABELS[c], c, data.get(c)) for c in CATEGORIES]
    out = []
    for label, category, items in sections:
        if not isinstance(items, list):
            raise MvaultError(f"catalog section for {label} is missing or not an array")
        groups = {"removed": [], "added": [], "updated": []}
        for item in items:
            if not isinstance(item, dict):
                raise MvaultError(f"catalog section for {label} contains an invalid entry")
            kind, changed = classify_entry(item, version)
            if kind is None:
                continue
            title = entry_title(item, version)
            if kind == "updated":
                parts = []
                rest = [f for f in changed if f != "removed"]
                if "removed" in changed:
                    parts.append("reappeared")
                parts.extend(rest)
                title = f"{title} ({', '.join(parts)})"
            groups[kind].append((title, category, str(item.get("id", ""))))
        if any(groups.values()):
            out.append((label, groups))
    return out


def viewer_link(name, category, entry_id, host=VIEWER_HOST, port=VIEWER_PORT):
    q = lambda v: urllib.parse.quote(str(v), safe="")
    return f"http://{host}:{port}/catalog/{q(name)}/{q(category)}/{q(entry_id)}"


def cmd_digest(args):
    name = args.name
    data, version = load_raw_catalog(name)
    if version == 1:
        source_id = data.get("source_id")
        source = V1_SOURCE_BASE + (source_id if isinstance(source_id, str) else "")
    else:
        source = data.get("source") if isinstance(data.get("source"), str) else ""
    try:
        sections = digest_groups(data, version)
    except MvaultError as exc:
        raise MvaultError(f"vault '{name}' is invalid: {exc}")
    lines = []
    group_titles = (("removed", "Removed", "-"), ("added", "Added", "+"), ("updated", "Updated", "~"))
    if not sections:
        lines.append("No notable changes found.")
    for label, groups in sections:
        lines.append(label)
        for key, heading, marker in group_titles:
            if not groups[key]:
                continue
            lines.append(f"  {heading}:")
            for text, category, eid in groups[key]:
                lines.append(f"    {marker} {text}  {viewer_link(name, category, eid)}")
        lines.append("")
    if lines[-1] != "":
        lines.append("")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines.append(f"Digest generated {now} for catalog version {version}, source {source}")
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


def cmd_migrate(args):
    name = args.name
    catalog, migrated = load_catalog(name)
    if migrated:
        write_catalog(name, catalog)
    return 0


# ---------------------------------------------------------------- viewer

V1_CATEGORIES = ("entries",)
RECENT_COOKIE = "mvault_recent"
RECENT_MAX = 20
NOTICE_COOKIE = "mvault_notice"
RECENT_MAX_AGE = 10 * 365 * 24 * 3600

VIEWER_CSS = """
body { font-family: sans-serif; margin: 2em; color: #222; }
nav a { margin-right: 1em; }
nav a.current { font-weight: bold; }
table { border-collapse: collapse; }
td, th { padding: 0.3em 0.8em; border-bottom: 1px solid #ddd; text-align: left; }
li.removed { color: #999; text-decoration: line-through; }
li.removed a { color: #999; }
li.highlight { background: #ffd; }
ul.entries li { padding: 0.2em 0; }
.state-downloaded { color: #070; }
.state-missing { color: #a00; }
.notice { color: #a00; font-weight: bold; }
"""


def _q(value):
    return urllib.parse.quote(str(value), safe="")


def _h(value):
    return html.escape(str(value), quote=True)


def valid_vault_name(name):
    return bool(name) and name not in (".", "..") and "/" not in name and "\\" not in name \
        and "\x00" not in name


def viewer_categories(version):
    return V1_CATEGORIES if version == 1 else CATEGORIES


def default_category(version):
    return viewer_categories(version)[0]


def resolve_default_route(name):
    """Default category route for a vault, or None when it cannot be loaded."""
    try:
        _data, version = load_raw_catalog(name)
    except MvaultError:
        return None
    return f"/catalog/{_q(name)}/{default_category(version)}"


def media_names(name):
    try:
        return [n for n in os.listdir(os.path.join(name, "media"))
                if os.path.isfile(os.path.join(name, "media", n))]
    except OSError:
        return []


def _latest(history, version):
    vals = ordered_values(history, version)
    return vals[-1] if vals else None


def find_entry(data, category, entry_id):
    """Entry with `entry_id` inside the named category array only."""
    items = data.get(category) if isinstance(data, dict) else None
    if not isinstance(items, list):
        return None
    for item in items:
        if isinstance(item, dict) and str(item.get("id", "")) == entry_id:
            return item
    return None


def safe_file_name(name):
    return bool(name) and name not in (".", "..") and "/" not in name \
        and "\\" not in name and "\x00" not in name and ".." not in name


def _matching_files(directory, entry_id):
    if not entry_id:
        return []
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    out = []
    for fname in names:
        if entry_id not in fname or is_partial_artifact(fname, entry_id):
            continue
        if os.path.isfile(os.path.join(directory, fname)):
            out.append(fname)
    return out


def find_media(name, entry_id):
    """Saved media filename in <vault>/media/ containing the entry id, or None."""
    names = _matching_files(os.path.join(name, "media"), entry_id)
    if not names:
        return None
    preferred = [n for n in names
                 if (mimetypes.guess_type(n)[0] or "").startswith(("video/", "audio/"))]
    return (preferred or names)[0]


def find_preview(directory, entry_id):
    """Path of the saved preview whose filename contains the entry id, or None."""
    names = _matching_files(directory, entry_id)
    if not names:
        return None
    preferred = [n for n in names if (mimetypes.guess_type(n)[0] or "").startswith("image/")]
    return os.path.join(directory, (preferred or names)[0])


def source_link(data, version, entry_id):
    if version == 1:
        source_id = data.get("source_id")
        if source_id is None:
            return None
        return (f"https://media.example.com/channel/{_q(source_id)}"
                f"/entry/{_q(entry_id)}")
    source = data.get("source")
    if not isinstance(source, str) or not source:
        return None
    return f"{source}/entry/{_q(entry_id)}"


def _chart_ts(key, version):
    if version == 1:
        try:
            return _epoch_to_iso(str(key))
        except ValueError:
            return str(key)
    return str(key)


def chart_points(history, version):
    """[[iso_timestamp, value], ...] oldest first, values untouched."""
    if not isinstance(history, dict):
        return []
    if version == 1:
        keys = sorted(history, key=_numeric_key)
    else:
        keys = sorted(history)
    return [[_chart_ts(k, version), history[k]] for k in keys]


def chart_svg(points, width=480, height=140):
    nums = [(i, v) for i, (_t, v) in enumerate(points)
            if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if len(points) < 2 or not nums:
        return ""
    lo = min(v for _i, v in nums)
    hi = max(v for _i, v in nums)
    span = (hi - lo) or 1
    step = (width - 20) / (len(points) - 1)
    coords = " ".join(
        f"{10 + i * step:.1f},{height - 10 - (v - lo) / span * (height - 20):.1f}"
        for i, v in nums)
    return (f"<svg class=\"chart\" width=\"{width}\" height=\"{height}\" "
            f"viewBox=\"0 0 {width} {height}\"><polyline fill=\"none\" stroke=\"#36c\" "
            f"stroke-width=\"2\" points=\"{coords}\"/></svg>"
            f"<p class=\"range\">{_h(points[0][0])} &ndash; {_h(points[-1][0])}</p>")


def _page(title, body):
    return (
        "<!DOCTYPE html>\n<html><head><meta charset=\"utf-8\">"
        f"<title>{_h(title)}</title><style>{VIEWER_CSS}</style></head>"
        f"<body>{body}</body></html>\n"
    ).encode("utf-8")


def parse_recent(cookie_header):
    if not cookie_header:
        return []
    jar = http.cookies.SimpleCookie()
    try:
        jar.load(cookie_header)
    except http.cookies.CookieError:
        return []
    morsel = jar.get(RECENT_COOKIE)
    if morsel is None or not morsel.value:
        return []
    out = []
    for part in morsel.value.split("."):
        name = urllib.parse.unquote(part)
        if valid_vault_name(name) and name not in out:
            out.append(name)
    return out[:RECENT_MAX]


def format_recent(names):
    # quote() leaves "." alone, so escape it to keep "." usable as separator
    return ".".join(_q(n).replace(".", "%2E") for n in names[:RECENT_MAX])


_TIMECODE_RE = re.compile(r"[0-9]+(?::[0-9]+){0,2}")
_CATALOG_WRITE_LOCK = threading.Lock()


class AnnotationError(Exception):
    """Client-visible annotation request failure (HTTP status + message)."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def parse_timecode(value):
    """Parse SS, MM:SS or HH:MM:SS into whole seconds."""
    if not isinstance(value, str) or not _TIMECODE_RE.fullmatch(value):
        raise ValueError(
            f"invalid timecode {value!r}: expected SS, MM:SS or HH:MM:SS "
            "with non-negative integer components")
    seconds = 0
    for part in value.split(":"):
        seconds = seconds * 60 + int(part)
    return seconds


def format_timecode(seconds):
    try:
        seconds = int(seconds)
    except (TypeError, ValueError):
        return str(seconds)
    h, rest = divmod(max(seconds, 0), 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _next_annotation_id(annotations):
    used = {str(a.get("id")) for a in annotations if isinstance(a, dict)}
    n = len(annotations) + 1
    while f"a{n}" in used:
        n += 1
    return f"a{n}"


def _require_string(payload, field, required):
    if field not in payload:
        if required:
            raise AnnotationError(400, f"missing required field '{field}'")
        return None
    value = payload[field]
    if not isinstance(value, str):
        raise AnnotationError(400, f"field '{field}' must be a string")
    return value


def validate_annotation_request(method, payload):
    """Validate the JSON body; return normalized changes."""
    if not isinstance(payload, dict):
        raise AnnotationError(400, "request body must be a JSON object")
    if method == "POST":
        title = _require_string(payload, "title", True)
        timecode = _require_string(payload, "timecode", True)
        body = payload.get("body")
        if body is not None and not isinstance(body, str):
            raise AnnotationError(400, "field 'body' must be a string or null")
        try:
            seconds = parse_timecode(timecode)
        except ValueError as exc:
            raise AnnotationError(400, str(exc))
        return {"title": title, "timecode": seconds, "body": body}
    ann_id = _require_string(payload, "id", True)
    if method == "DELETE":
        return {"id": ann_id}
    changes = {"id": ann_id}
    if "title" in payload:
        changes["title"] = _require_string(payload, "title", True)
    if "body" in payload:
        body = payload["body"]
        if body is not None and not isinstance(body, str):
            raise AnnotationError(400, "field 'body' must be a string or null")
        changes["body"] = body
    if len(changes) == 1:
        raise AnnotationError(400, "at least one of 'title' or 'body' is required")
    return changes


def apply_annotation(entry, method, changes):
    annotations = entry.get("annotations")
    if not isinstance(annotations, list):
        annotations = []
        entry["annotations"] = annotations
    if method == "POST":
        annotation = {"id": _next_annotation_id(annotations),
                      "timecode": changes["timecode"],
                      "title": changes["title"],
                      "body": changes["body"]}
        annotations.append(annotation)
        return annotation
    for i, annotation in enumerate(annotations):
        if isinstance(annotation, dict) and str(annotation.get("id")) == changes["id"]:
            if method == "DELETE":
                del annotations[i]
            else:
                for field in ("title", "body"):
                    if field in changes:
                        annotation[field] = changes[field]
            return annotation
    raise AnnotationError(404, f"annotation '{changes['id']}' not found")


def annotate_entry(name, category, entry_id, method, raw_body):
    """Apply an annotation mutation; returns the redirect location."""
    if not valid_vault_name(name) or not os.path.isdir(name):
        raise AnnotationError(404, f"vault '{name}' not found")
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise AnnotationError(400, "malformed JSON request body")
    with _CATALOG_WRITE_LOCK:
        try:
            data, version = load_raw_catalog(name)
        except MvaultError as exc:
            raise AnnotationError(500, str(exc))
        if category not in viewer_categories(version) \
                or find_entry(data, category, entry_id) is None:
            raise AnnotationError(404, f"entry '{entry_id}' not found in {name} / {category}")
        changes = validate_annotation_request(method, payload)
        if version == CATALOG_VERSION:
            catalog = data
        else:
            try:
                catalog = migrate_v1(data) if version == 1 else migrate_v2(data)
            except ValueError as exc:
                raise AnnotationError(
                    500, f"cannot migrate vault '{name}' to version {CATALOG_VERSION}: {exc}")
            if version == 1:
                category = "episodes"
        entry = find_entry(catalog, category, entry_id)
        if entry is None:
            raise AnnotationError(404, f"entry '{entry_id}' not found in {name} / {category}")
        apply_annotation(entry, method, changes)
        try:
            write_catalog(name, catalog)
        except (MvaultError, OSError) as exc:
            raise AnnotationError(500, f"cannot save vault '{name}': {exc}")
    location = f"/catalog/{_q(name)}/{_q(category)}/{_q(entry_id)}"
    if method == "POST":
        location += f"?timecode={changes['timecode']}"
    return location


_PENDING_NOTICES = {}
_PENDING_LOCK = threading.Lock()


class ViewerHandler(http.server.BaseHTTPRequestHandler):
    server_version = "mvault"

    def log_message(self, *args, **kwargs):
        pass

    # -- responses

    def _send(self, status, body=b"", ctype="text/html; charset=utf-8", headers=()):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _redirect(self, location, headers=()):
        self._send(302, b"", headers=[("Location", location), *headers])

    def _recent_cookie(self, name):
        recent = [n for n in parse_recent(self.headers.get("Cookie")) if n != name]
        value = format_recent([name] + recent)
        return ("Set-Cookie",
                f"{RECENT_COOKIE}={value}; Path=/; Max-Age={RECENT_MAX_AGE}; SameSite=Lax")

    def _notice_cookie(self, kind, name):
        with _PENDING_LOCK:
            _PENDING_NOTICES[self.client_address[0]] = (kind, name)
        return ("Set-Cookie",
                f"{NOTICE_COOKIE}={kind}-{_q(name).replace('.', '%2E')}; Path=/; SameSite=Lax")

    def _pop_notice(self):
        with _PENDING_LOCK:
            pending = _PENDING_NOTICES.pop(self.client_address[0], None)
        from_cookie = self._cookie_notice()
        return from_cookie if from_cookie is not None else pending

    def _cookie_notice(self):
        header = self.headers.get("Cookie")
        if not header:
            return None
        jar = http.cookies.SimpleCookie()
        try:
            jar.load(header)
        except http.cookies.CookieError:
            return None
        morsel = jar.get(NOTICE_COOKIE)
        if morsel is None or "-" not in morsel.value:
            return None
        kind, _, raw = morsel.value.partition("-")
        return kind, urllib.parse.unquote(raw)

    def _guard(self, fn):
        try:
            fn()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:  # never expose tracebacks
            try:
                self._send(500, _page("Error", "<h1>Internal error</h1>"
                                      "<p><a href=\"/\">Back to start</a></p>"))
            except Exception:
                pass

    def do_GET(self):  # noqa: N802
        self._guard(self._get)

    def do_HEAD(self):  # noqa: N802
        self._guard(self._get)

    def do_POST(self):  # noqa: N802
        self._guard(self._post)

    def do_PATCH(self):  # noqa: N802
        self._guard(self._mutate)

    def do_DELETE(self):  # noqa: N802
        self._guard(self._mutate)

    def _read_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        return self.rfile.read(length) if length > 0 else b""

    def _mutate(self, raw=None):
        parts, _query = self._split()
        if raw is None:
            raw = self._read_body()
        if len(parts) != 4 or parts[0] != "catalog":
            return self._not_found()
        try:
            location = annotate_entry(parts[1], parts[2], parts[3], self.command, raw)
        except AnnotationError as exc:
            titles = {400: "Bad request", 404: "Not found", 500: "Error"}
            heading = titles.get(exc.status, "Error")
            body = _page(heading, f"<h1>{_h(heading)}</h1>"
                                  f"<p class=\"notice\">{_h(exc.message)}</p>"
                                  "<p><a href=\"/\">Back to start</a></p>")
            return self._send(exc.status, body)
        self._redirect(location)

    # -- routing

    def _split(self):
        parsed = urllib.parse.urlsplit(self.path)
        parts = [urllib.parse.unquote(p) for p in parsed.path.split("/") if p != ""]
        return parts, urllib.parse.parse_qs(parsed.query)

    def _post(self):
        parts, _query = self._split()
        raw = self._read_body()
        if len(parts) == 4 and parts[0] == "catalog":
            return self._mutate(raw)
        if parts:
            return self._send(404, _page("Not found", "<h1>Not found</h1>"))
        form = urllib.parse.parse_qs(raw.decode("utf-8", "replace"))
        values = [v.strip() for v in form.get("catalog", []) if v.strip()]
        if values:
            return self._redirect(f"/catalog/{_q(values[0])}")
        return self._redirect("/")

    def _get(self):
        parts, query = self._split()
        if not parts:
            return self._landing(query)
        if parts[0] == "vault":
            return self._static(parts)
        if parts[0] != "catalog":
            return self._send(404, _page("Not found", "<h1>Not found</h1>"
                                         "<p><a href=\"/\">Back to start</a></p>"))
        if len(parts) < 2 or len(parts) > 4:
            return self._redirect("/")
        name = parts[1]
        if not valid_vault_name(name) or not os.path.isdir(name):
            return self._redirect("/", [self._notice_cookie("missing", name)])
        try:
            data, version = load_raw_catalog(name)
        except MvaultError:
            return self._redirect("/", [self._notice_cookie("invalid", name)])
        cookie = self._recent_cookie(name)
        default = f"/catalog/{_q(name)}/{default_category(version)}"
        if len(parts) == 2:
            return self._redirect(default, [cookie])
        category = parts[2]
        if category not in viewer_categories(version):
            return self._redirect(default, [cookie])
        if len(parts) == 4:
            entry = find_entry(data, category, parts[3])
            if entry is None:
                listing = f"/catalog/{_q(name)}/{_q(category)}"
                body = _page("Entry not found", (
                    f"<h1>Entry not found</h1><p class=\"notice\">Entry "
                    f"'{_h(parts[3])}' not found in {_h(name)} / {_h(category)}.</p>"
                    f"<p><a href=\"{_h(listing)}\">Back to {_h(category)}</a></p>"))
                return self._send(404, body, headers=[cookie])
            body = self._detail(name, data, version, category, entry, query)
            return self._send(200, body, headers=[cookie])
        body = self._listing(name, data, version, category, None)
        self._send(200, body, headers=[cookie])

    def _not_found(self):
        self._send(404, _page("Not found", "<h1>Not found</h1>"
                              "<p><a href=\"/\">Back to start</a></p>"))

    def _static(self, parts):
        # Only well-formed static routes (/vault/<name>/media|preview/<file>)
        # are considered; anything else (e.g. client-normalized traversal such
        # as /vault/secret.txt) is a plain 404, never a vault-not-found redirect.
        if len(parts) != 4 or parts[2] not in ("media", "preview"):
            return self._not_found()
        name = parts[1]
        if not valid_vault_name(name) or not os.path.isdir(name):
            return self._redirect("/", [self._notice_cookie("missing", name)])
        target = parts[3]
        if not safe_file_name(target):
            return self._not_found()
        if parts[2] == "media":
            directory = os.path.join(name, "media")
            path = os.path.join(directory, target)
        else:
            directory = os.path.join(name, "previews")
            path = find_preview(directory, target)
            if path is None:
                return self._not_found()
        base = os.path.realpath(directory)
        real = os.path.realpath(path)
        if os.path.dirname(real) != base:
            return self._send(403, _page("Forbidden", "<h1>Forbidden</h1>"))
        if not os.path.isfile(real):
            return self._not_found()
        try:
            with open(real, "rb") as f:
                content = f.read()
        except OSError:
            return self._not_found()
        ctype = mimetypes.guess_type(real)[0]
        if not ctype:
            ctype = "image/jpeg" if parts[2] == "preview" else "application/octet-stream"
        self._send(200, content, ctype=ctype)

    def _detail(self, name, data, version, category, entry, query=None):
        eid = str(entry.get("id", ""))
        title = _latest(entry.get("title"), version)
        title = eid if title is None else str(title)
        desc = _latest(entry.get("description"), version)
        desc = "" if desc is None else str(desc)
        listing = f"/catalog/{_q(name)}/{_q(category)}"
        link = source_link(data, version, eid)
        meta = (f"<tr><th>Published</th><td class=\"published\">{_h(entry.get('published'))}</td></tr>"
                f"<tr><th>Dimensions</th><td class=\"dimensions\">"
                f"<span class=\"width\">{_h(entry.get('width'))}</span> &times; "
                f"<span class=\"height\">{_h(entry.get('height'))}</span></td></tr>")
        if link:
            meta += (f"<tr><th>Source</th><td><a class=\"source\" href=\"{_h(link)}\">"
                     f"{_h(link)}</a></td></tr>")
        if version == CATALOG_VERSION and _latest(entry.get("removed"), version) is True:
            meta += "<tr><th>Status</th><td class=\"status\">removed</td></tr>"
        media = ""
        fname = find_media(name, eid)
        if fname is not None:
            src = f"/vault/{_q(name)}/media/{_q(fname)}"
            ctype = mimetypes.guess_type(fname)[0] or ""
            tag = "audio" if ctype.startswith("audio/") else "video"
            media = (f"<{tag} id=\"player\" controls preload=\"metadata\" "
                     f"src=\"{_h(src)}\"></{tag}>"
                     f"<p><a href=\"{_h(src)}\">{_h(fname)}</a></p>")
        else:
            media = "<p class=\"state-missing\">Media not downloaded.</p>"
        charts = {f: chart_points(entry.get(f), version) for f in ("views", "likes")}
        payload = json.dumps(charts, ensure_ascii=True).replace("<", "\\u003c") \
            .replace(">", "\\u003e").replace("&", "\\u0026")
        svgs = "".join(
            f"<h2>{_h(f)}</h2>{chart_svg(points)}" for f, points in charts.items()
            if len(points) > 1)
        body = (
            f"<p><a href=\"/\">mvault</a> / <a class=\"back\" href=\"{_h(listing)}\">"
            f"Back to {_h(name)} &mdash; {_h(category)}</a></p>"
            f"<h1>{_h(title)}</h1><p class=\"description\">{_h(desc)}</p>"
            f"<p><code>{_h(eid)}</code></p><table class=\"meta\">{meta}</table>{media}"
            f"<script type=\"application/json\" id=\"chart-data\">{payload}</script>{svgs}"
            f"{self._annotations_html(entry, listing, eid, query or {})}"
        )
        return _page(f"{title} - {name}", body)

    def _annotations_html(self, entry, listing, eid, query):
        detail = f"{listing}/{_q(eid)}"
        seek = None
        for value in query.get("timecode", []):
            try:
                seek = parse_timecode(value.strip())
                break
            except ValueError:
                continue
        items = []
        annotations = entry.get("annotations")
        for ann in annotations if isinstance(annotations, list) else []:
            if not isinstance(ann, dict):
                continue
            tc = ann.get("timecode")
            href = f"{detail}?timecode={_q(tc)}"
            text = ann.get("body")
            body_html = (f"<div class=\"annotation-body\">{_h(text)}</div>"
                         if text is not None else "")
            items.append(
                f"<li class=\"annotation\" data-id=\"{_h(ann.get('id'))}\" "
                f"data-timecode=\"{_h(tc)}\"><a class=\"timecode\" href=\"{_h(href)}\">"
                f"{_h(format_timecode(tc))}</a> "
                f"<strong class=\"annotation-title\">{_h(ann.get('title'))}</strong>"
                f"{body_html}</li>")
        listing_html = (f"<ol class=\"annotations\">{''.join(items)}</ol>" if items
                        else "<p class=\"annotations-empty\">No annotations.</p>")
        out = f"<h2>Annotations</h2>{listing_html}"
        if seek is not None:
            out += (f"<p class=\"seek\" data-timecode=\"{seek}\">Starting playback at "
                    f"{_h(format_timecode(seek))} ({seek} s).</p>"
                    "<script>(function(){var p=document.getElementById('player');"
                    f"if(!p)return;var t={seek};"
                    "function go(){try{p.currentTime=t;}catch(e){}}"
                    "if(p.readyState>=1){go();}else{p.addEventListener('loadedmetadata',go);}"
                    "})();</script>")
        return out

    # -- pages

    def _landing(self, query):
        notices = []
        texts = {"missing": "Vault '{}' not found.",
                 "invalid": "Vault '{}' could not be read (invalid catalog)."}
        for key, text in texts.items():
            for value in query.get(key, []):
                notices.append(f"<p class=\"notice\">{_h(text.format(value))}</p>")
        extra = []
        notice = self._pop_notice()
        if notice is not None:
            kind, value = notice
            if kind in texts:
                notices.append(f"<p class=\"notice\">{_h(texts[kind].format(value))}</p>")
            if self._cookie_notice() is not None:
                extra.append(("Set-Cookie",
                              f"{NOTICE_COOKIE}=; Path=/; Max-Age=0; SameSite=Lax"))
        recent_items = []
        for name in parse_recent(self.headers.get("Cookie")):
            route = resolve_default_route(name)
            if route is None:
                continue
            recent_items.append(f"<li><a href=\"{_h(route)}\">{_h(name)}</a></li>")
        recent = ""
        if recent_items:
            recent = "<h2>Recent vaults</h2><ul class=\"recent\">" + "".join(recent_items) + "</ul>"
        body = (
            "<h1>mvault viewer</h1>" + "".join(notices) +
            "<form method=\"post\" action=\"/\">"
            "<label for=\"catalog\">Vault name</label> "
            "<input type=\"text\" id=\"catalog\" name=\"catalog\" required> "
            "<button type=\"submit\">Open</button></form>" + recent
        )
        self._send(200, _page("mvault viewer", body), headers=extra)

    def _listing(self, name, data, version, category, highlight):
        nav = "".join(
            f"<a class=\"{'current' if c == category else ''}\" "
            f"href=\"/catalog/{_q(name)}/{c}\">{_h(c)}</a>"
            for c in viewer_categories(version)
        )
        files = media_names(name)
        items = data.get(category)
        if not isinstance(items, list):
            items = []
        rows = []
        for item in items:
            if not isinstance(item, dict):
                continue
            eid = str(item.get("id", ""))
            title = _latest(item.get("title"), version)
            title = eid if title is None else str(title)
            downloaded = bool(eid) and any(eid in f for f in files)
            removed = version == CATALOG_VERSION and _latest(item.get("removed"), version) is True
            classes = ["entry", "removed" if removed else "active",
                       "downloaded" if downloaded else "not-downloaded"]
            if highlight is not None and eid == highlight:
                classes.append("highlight")
            state = ("<span class=\"state-downloaded\">downloaded</span>" if downloaded
                     else "<span class=\"state-missing\">not downloaded</span>")
            status = "removed" if removed else ("active" if version == CATALOG_VERSION else "")
            href = f"/catalog/{_q(name)}/{_q(category)}/{_q(eid)}"
            status_html = f" <span class=\"status\">{status}</span>" if status else ""
            rows.append(
                f"<li class=\"{' '.join(classes)}\" id=\"entry-{_h(eid)}\">"
                f"<a href=\"{_h(href)}\">{_h(title)}</a> "
                f"<code>{_h(eid)}</code> {state}{status_html}</li>"
            )
        table = ("<ul class=\"entries\">" + "".join(rows) + "</ul>") if rows \
            else "<p>No entries.</p>"
        body = (
            f"<p><a href=\"/\">mvault</a></p><h1>{_h(name)} &mdash; {_h(category)}</h1>"
            f"<p>Catalog version {_h(version)}</p><nav>{nav}</nav>{table}"
        )
        return _page(f"{name} - {category}", body)


def cmd_serve(args):
    host = args.host
    port = args.port
    try:
        httpd = http.server.ThreadingHTTPServer((host, port), ViewerHandler)
    except (OSError, OverflowError) as exc:
        raise MvaultError(f"cannot start viewer on {host}:{port}: {exc}")
    httpd.daemon_threads = True
    url_host = host if host else "127.0.0.1"
    if ":" in url_host:
        url_host = f"[{url_host}]"
    base = f"http://{url_host}:{httpd.server_address[1]}"
    path = "/"
    if args.name is not None:
        path = resolve_default_route(args.name) or f"/catalog/{_q(args.name)}"
    url = base + path
    print(f"Serving mvault viewer at {base}/ (press Ctrl+C to stop)")
    sys.stdout.flush()

    def _open():
        try:
            webbrowser.open(url)
        except Exception:
            pass

    threading.Thread(target=_open, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


def non_negative_int(text):
    t = text.strip()
    if not t.isdigit():
        raise argparse.ArgumentTypeError(f"invalid non-negative integer: {text!r}")
    return int(t)


def port_number(text):
    value = non_negative_int(text)
    if value > 65535:
        raise argparse.ArgumentTypeError(f"invalid port: {text!r}")
    return value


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
    for cat in CATEGORIES:
        p_sync.add_argument(f"--{cat}", type=non_negative_int, default=None, metavar="N",
                            help=f"maximum number of {cat[:-1]} media downloads")
    p_sync.add_argument("--skip-metadata", action="store_true", help="skip source fetch and metadata update")
    p_sync.add_argument("--skip-download", action="store_true", help="skip the download phase")
    p_sync.add_argument("--format", default=None, help="override media download format/extension")
    p_sync.set_defaults(func=cmd_sync)
    p_migrate = sub.add_parser("migrate", help="convert a legacy vault catalog to the current version")
    p_migrate.add_argument("name", help="vault directory name")
    p_migrate.set_defaults(func=cmd_migrate)
    p_digest = sub.add_parser("digest", help="summarize notable changes in a vault")
    p_digest.add_argument("name", help="vault directory name")
    p_digest.set_defaults(func=cmd_digest)
    p_serve = sub.add_parser("serve", help="start the local browser viewer")
    p_serve.add_argument("name", nargs="?", default=None, help="vault to open")
    p_serve.add_argument("--host", default=VIEWER_HOST, help="bind host")
    p_serve.add_argument("--port", type=port_number, default=VIEWER_PORT, help="bind port")
    p_serve.set_defaults(func=cmd_serve)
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
