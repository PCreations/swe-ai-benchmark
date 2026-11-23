"""mvault: local vaults for media-platform metadata with tracked-field history."""

import argparse
import http.client
import json
import os
import shutil
import socket
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

VERSION = 3
CATEGORIES = ("episodes", "streams", "clips")
TS_FORMAT = "%Y-%m-%dT%H:%M:%S"
SOURCE_TRACKED = ("title", "description", "views", "likes", "preview")
TRACKED = SOURCE_TRACKED + ("removed",)
FETCH_TIMEOUT = 30
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8840


def viewer_link(name, category, id_, host=DEFAULT_HOST, port=DEFAULT_PORT):
    q = urllib.parse.quote
    return f"http://{host}:{port}/catalog/{q(name, safe='')}/{category}/{q(id_, safe='')}"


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
    """Merge source metadata into catalog.

    Returns (added, removed, updated, changes) where changes is a list of
    (category, kind, id) tuples.
    """
    added = removed = updated = 0
    changes = []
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
                added += 1
                changes.append((cat, "added", item["id"]))
                continue
            changed = False
            for field in SOURCE_TRACKED:
                if current_value(entry[field]) != item[field] or (
                    type(current_value(entry[field])) is not type(item[field])
                ):
                    entry[field][ts] = item[field]
                    changed = True
            if current_value(entry["removed"]) is not False:
                entry["removed"][ts] = False
                changed = True
            if changed:
                updated += 1
                changes.append((cat, "updated", item["id"]))
        for id_, entry in existing.items():
            if id_ not in seen and current_value(entry["removed"]) is not True:
                entry["removed"][ts] = True
                removed += 1
                changes.append((cat, "removed", id_))
        sort_entries(catalog[cat])
    return added, removed, updated, changes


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
    fmt = args.format
    if fmt is not None and (not fmt or fmt.startswith(".") or "/" in fmt or "\\" in fmt):
        raise MvaultError(f"invalid --format value: {fmt!r}")
    catalog = load_vault(name)
    counts = None
    if not args.skip_metadata:
        source = fetch_source(catalog["source"])
        counts = apply_sync(catalog, source)
        save_catalog(name, catalog)
    if not args.skip_download:
        limits = {"episodes": args.episodes, "streams": args.streams, "clips": args.clips}
        run_downloads(name, catalog, limits, fmt)
    if counts is not None:
        added, removed, updated, changes = counts
        print(f"Synced vault '{name}': {added} added, {removed} removed, {updated} updated")
        by_id = {(c, e["id"]): e for c in CATEGORIES for e in catalog[c]}
        order = {"removed": 0, "added": 1, "updated": 2}
        for cat, kind, id_ in sorted(
            changes, key=lambda c: (CATEGORIES.index(c[0]), order[c[1]], c[2])
        ):
            title = current_value(by_id[(cat, id_)]["title"])
            print(f"  [{cat}] {kind.capitalize()}: {title} {viewer_link(name, cat, id_)}")
    else:
        print(f"Downloaded media for vault '{name}'")


# ---------------------------------------------------------------- digest


DIGEST_GROUPS = (("removals", "Removed"), ("additions", "Added"), ("updates", "Updated"))


def _digest_value_check(name, entry, fields):
    bad = f"vault '{name}' is invalid: malformed entry"
    if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
        raise MvaultError(bad)
    for field in fields:
        hist = entry.get(field)
        if not isinstance(hist, dict) or not hist:
            raise MvaultError(f"vault '{name}' is invalid: malformed '{field}' history")


def _epoch_sort_key(key):
    body = key[1:] if key.startswith("-") else key
    if not body.isascii() or not body.isdigit():
        raise ValueError(key)
    return int(key)


def _iso_sort_key(key):
    parse_ts(key)
    return key


def classify_entry(name, entry, fields, key_fn, has_removed):
    """Return (group, title, suffix_items) or None if not notable."""
    _digest_value_check(name, entry, fields)
    ordered = {}
    for field in fields:
        try:
            keys = sorted(entry[field], key=key_fn)
        except (TypeError, ValueError):
            raise MvaultError(f"vault '{name}' is invalid: bad history key in '{field}'")
        ordered[field] = [entry[field][k] for k in keys]
    title = ordered["title"][-1] if "title" in ordered else entry["id"]
    if not isinstance(title, str):
        title = str(title)
    if has_removed:
        rem = ordered["removed"]
        if rem[-1] is True and (len(rem) == 1 or rem[-2] is False):
            return "removals", title, []
    if all(len(vals) == 1 for vals in ordered.values()):
        return "additions", title, []
    changed = []
    reappeared = False
    for field in fields:
        vals = ordered[field]
        if len(vals) >= 2 and (vals[-1] != vals[-2] or type(vals[-1]) is not type(vals[-2])):
            if field == "removed":
                if vals[-1] is False:
                    reappeared = True
                continue
            changed.append(field)
    if reappeared or changed:
        return "updates", title, (["reappeared"] if reappeared else []) + changed
    return None


def cmd_digest(args):
    name = args.name
    _, catalog = read_catalog(name)
    version = catalog_version(name, catalog)
    malformed = f"vault '{name}' is invalid: malformed catalog"
    if version == 1:
        if not _is_str(catalog.get("source_id")) or not isinstance(catalog.get("entries"), list):
            raise MvaultError(malformed)
        source = V1_SOURCE_PREFIX + catalog["source_id"]
        groups = [("Entries", "entries", catalog["entries"])]
        fields, key_fn, has_removed = SOURCE_TRACKED, _epoch_sort_key, False
    else:
        if not _is_str(catalog.get("source")) or any(
            not isinstance(catalog.get(c), list) for c in CATEGORIES
        ):
            raise MvaultError(malformed)
        source = catalog["source"]
        groups = [(c.capitalize(), c, catalog[c]) for c in CATEGORIES]
        has_removed = version >= 3
        fields = TRACKED if has_removed else SOURCE_TRACKED
        key_fn = _iso_sort_key

    lines = []
    for label, category, entries in groups:
        buckets = {g: [] for g, _ in DIGEST_GROUPS}
        for entry in entries:
            result = classify_entry(name, entry, fields, key_fn, has_removed)
            if result is None:
                continue
            group, title, suffix = result
            text = title + (f" ({', '.join(suffix)})" if suffix else "")
            text += " " + viewer_link(name, category, entry["id"])
            buckets[group].append((entry["id"], text))
        if not any(buckets.values()):
            continue
        if lines:
            lines.append("")
        lines.append(label)
        for group, heading in DIGEST_GROUPS:
            items = sorted(buckets[group])
            if not items:
                continue
            lines.append(f"  {heading} ({len(items)}):")
            for _, text in items:
                lines.append(f"    - {text}")
    if not lines:
        lines.append("No notable changes found.")
    lines.append("")
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines.append(
        f"-- digest of vault '{name}' (catalog version {version}) generated {generated} "
        f"from source {source}"
    )
    print("\n".join(lines))


# ---------------------------------------------------------------- downloads


DOWNLOAD_TIMEOUT = 30
DOWNLOAD_ATTEMPTS = 3
RETRY_DELAYS = (0.2, 0.5)
CONTENT_TYPE_EXT = {
    "video/mp4": "mp4",
    "video/webm": "webm",
    "video/x-matroska": "mkv",
    "video/quicktime": "mov",
    "video/x-msvideo": "avi",
    "video/mpeg": "mpeg",
    "video/ogg": "ogv",
    "video/mp2t": "ts",
    "audio/mpeg": "mp3",
    "audio/mp4": "m4a",
    "audio/ogg": "ogg",
    "audio/wav": "wav",
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/gif": "gif",
    "image/webp": "webp",
    "image/svg+xml": "svg",
    "application/json": "json",
    "text/plain": "txt",
    "text/html": "html",
}


class PermanentDownloadError(Exception):
    pass


class TransientDownloadError(Exception):
    pass


def extension_for(content_type):
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    if ctype in CONTENT_TYPE_EXT:
        return CONTENT_TYPE_EXT[ctype]
    if "/" in ctype:
        sub = ctype.split("/", 1)[1]
        if sub.startswith("x-"):
            sub = sub[2:]
        sub = "".join(ch for ch in sub if ch.isalnum())
        if sub and sub != "octetstream":
            return sub
    return "bin"


def find_asset(directory, id_):
    """Return the existing complete asset filename for id_ in directory, if any."""
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return None
    if not id_:
        return None
    exact = None
    contains = None
    for fname in names:
        if fname.startswith(".") or fname.endswith(".part"):
            continue
        if not os.path.isfile(os.path.join(directory, fname)):
            continue
        stem = fname.rsplit(".", 1)[0] if "." in fname else fname
        if stem == id_:
            exact = exact or fname
        elif contains is None and _contains_id(fname, id_):
            contains = fname
    return exact or contains


def _contains_id(fname, id_):
    """True if id_ occurs in fname not glued to other alphanumeric characters."""
    start = 0
    while True:
        idx = fname.find(id_, start)
        if idx < 0:
            return False
        end = idx + len(id_)
        before_ok = idx == 0 or not fname[idx - 1].isalnum()
        after_ok = end == len(fname) or not fname[end].isalnum()
        if before_ok and after_ok:
            return True
        start = idx + 1


def _download_once(url, directory, id_, ext_override):
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "mvault"})
    try:
        resp = urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT)
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code >= 500 or exc.code in (408, 425, 429):
            raise TransientDownloadError(f"HTTP {exc.code}")
        raise PermanentDownloadError(f"HTTP {exc.code}")
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        raise TransientDownloadError(str(exc))
    except ValueError as exc:
        raise PermanentDownloadError(str(exc))
    with resp:
        ext = ext_override or extension_for(resp.headers.get("Content-Type"))
        fd, tmp = tempfile.mkstemp(prefix=f".{id_}.", suffix=".part", dir=directory)
        try:
            expected = resp.headers.get("Content-Length")
            try:
                expected = int(expected) if expected is not None else None
            except ValueError:
                expected = None
            received = 0
            with os.fdopen(fd, "wb") as fh:
                try:
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        fh.write(chunk)
                        received += len(chunk)
                except (OSError, http.client.HTTPException, socket.timeout) as exc:
                    raise TransientDownloadError(f"incomplete transfer: {exc!r}")
            if expected is not None and received != expected:
                raise TransientDownloadError(
                    f"incomplete transfer: received {received} of {expected} bytes"
                )
            os.replace(tmp, os.path.join(directory, f"{id_}.{ext}"))
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def download_asset(kind, url, directory, id_, ext_override=None):
    """Download with retries; return True on success, warn and return False otherwise."""
    for attempt in range(DOWNLOAD_ATTEMPTS):
        try:
            _download_once(url, directory, id_, ext_override)
            return True
        except PermanentDownloadError as exc:
            print(
                f"mvault: warning: {kind} for entry '{id_}' is unavailable ({exc}); skipped",
                file=sys.stderr,
            )
            return False
        except TransientDownloadError as exc:
            if attempt + 1 >= DOWNLOAD_ATTEMPTS:
                print(
                    f"mvault: warning: {kind} download for entry '{id_}' failed after "
                    f"{DOWNLOAD_ATTEMPTS} attempts ({exc}); skipped",
                    file=sys.stderr,
                )
                return False
            time.sleep(RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)])
    return False


def run_downloads(name, catalog, limits, fmt):
    base = catalog["source"].rstrip("/")
    media_dir = os.path.join(name, "media")
    preview_dir = os.path.join(name, "previews")
    for cat in CATEGORIES:
        limit = limits.get(cat)
        candidates = [e for e in catalog[cat] if find_asset(media_dir, e["id"]) is None]
        if limit is not None:
            candidates = candidates[:limit]
        if not candidates:
            continue
        os.makedirs(media_dir, exist_ok=True)
        os.makedirs(preview_dir, exist_ok=True)
        for entry in candidates:
            id_ = entry["id"]
            quoted = urllib.parse.quote(id_, safe="")
            media_url = f"{base}/media/{quoted}"
            if fmt:
                media_url += "." + urllib.parse.quote(fmt, safe="")
            download_asset("media", media_url, media_dir, id_, fmt)
            if find_asset(preview_dir, id_) is None:
                download_asset("preview", f"{base}/preview/{quoted}", preview_dir, id_)


# ---------------------------------------------------------------- viewer

RECENT_COOKIE = "mvault_recent"
NOTICE_COOKIE = "mvault_notice"
RECENT_MAX = 20
RECENT_MAX_AGE = 365 * 24 * 3600

PAGE_STYLE = """
body { font-family: sans-serif; margin: 2em; }
li.entry { margin: 0.3em 0; }
li.downloaded .state { color: #1a7f37; font-weight: bold; }
li.missing .state { color: #888; }
li.removed { text-decoration: line-through; opacity: 0.6; }
li.highlight { background: #fff3b0; }
nav a { margin-right: 1em; }
.notice { color: #b00020; font-weight: bold; }
"""


class VaultNotFound(Exception):
    pass


# ---------------------------------------------------------------- annotations


ANNOTATION_LOCK = __import__("threading").Lock()


class AnnotationError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def parse_timecode(value):
    """Parse SS, MM:SS or HH:MM:SS (non-negative integer components) to seconds."""
    if not isinstance(value, str):
        raise AnnotationError(400, "invalid timecode: must be a string in SS, MM:SS or "
                                   "HH:MM:SS format")
    parts = value.split(":")
    if not 1 <= len(parts) <= 3 or any(
        not p or not p.isascii() or not p.isdigit() for p in parts
    ):
        raise AnnotationError(400, f"invalid timecode {value!r}: expected SS, MM:SS or "
                                   "HH:MM:SS with non-negative integer components")
    seconds = 0
    for p in parts:
        seconds = seconds * 60 + int(p)
    return seconds


def format_timecode(seconds):
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def parse_annotation_request(method, raw):
    """Validate a JSON annotation request body; return the parsed payload dict."""
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise AnnotationError(400, "malformed JSON request body")
    if not isinstance(payload, dict):
        raise AnnotationError(400, "request body must be a JSON object")
    for field in ("title", "id"):
        if field in payload and not isinstance(payload[field], str):
            raise AnnotationError(400, f"field '{field}' must be a string")
    if "body" in payload and payload["body"] is not None and not isinstance(
        payload["body"], str
    ):
        raise AnnotationError(400, "field 'body' must be a string or null")
    if method == "POST":
        for field in ("title", "timecode"):
            if field not in payload:
                raise AnnotationError(400, f"missing required field '{field}'")
        payload["timecode"] = parse_timecode(payload["timecode"])
    else:
        if "id" not in payload:
            raise AnnotationError(400, "missing required field 'id'")
        if method == "PATCH" and "title" not in payload and "body" not in payload:
            raise AnnotationError(400, "at least one of fields 'title' or 'body' is required")
    return payload


def _new_annotation_id(existing):
    used = {a.get("id") for a in existing if isinstance(a, dict)}
    n = len(existing) + 1
    while f"a{n}" in used:
        n += 1
    return f"a{n}"


def apply_annotation(entry, method, payload):
    anns = entry.get("annotations")
    if not isinstance(anns, list):
        anns = []
        entry["annotations"] = anns
    if method == "POST":
        anns.append({
            "id": _new_annotation_id(anns),
            "timecode": payload["timecode"],
            "title": payload["title"],
            "body": payload.get("body"),
        })
        return
    idx = next((i for i, a in enumerate(anns)
                if isinstance(a, dict) and a.get("id") == payload["id"]), None)
    if idx is None:
        raise AnnotationError(404, f"annotation '{payload['id']}' not found")
    if method == "DELETE":
        del anns[idx]
    else:
        for field in ("title", "body"):
            if field in payload:
                anns[idx][field] = payload[field]


def mutate_annotation(name, category, id_, method, payload):
    """Load (auto-migrating legacy vaults), apply the change, persist.

    Returns the (post-migration) category in which the entry now lives.
    """
    if not name or not os.path.isdir(name) or not os.path.isfile(catalog_path(name)):
        raise AnnotationError(404, f"vault '{name}' not found")
    try:
        _, raw = read_catalog(name)
        version = catalog_version(name, raw)
    except MvaultError as exc:
        raise AnnotationError(500, str(exc))
    if category not in viewer_categories(version):
        raise AnnotationError(404, f"unknown category '{category}'")
    raw_list = raw.get(category)
    if not isinstance(raw_list, list) or not any(
        isinstance(e, dict) and e.get("id") == id_ for e in raw_list
    ):
        raise AnnotationError(404, f"no entry '{id_}' in {category}")
    try:
        if version == VERSION:
            validate_v3(name, raw)
            catalog = raw
        else:
            catalog = migrate_catalog(name, raw, version)
    except MvaultError as exc:
        raise AnnotationError(500, f"migration failed: {exc}")
    target = "episodes" if version == 1 else category
    entry = next(e for e in catalog[target] if e.get("id") == id_)
    apply_annotation(entry, method, payload)
    try:
        save_catalog(name, catalog)
    except MvaultError as exc:
        raise AnnotationError(500, str(exc))
    return target


def _esc(text):
    import html

    return html.escape(str(text), quote=True)


def _q(text):
    return urllib.parse.quote(text, safe="")


def viewer_load(name):
    """Return (version, categories) where categories maps name -> entry list."""
    if not name or not os.path.isdir(name) or not os.path.isfile(catalog_path(name)):
        raise VaultNotFound(name)
    _, catalog = read_catalog(name)
    version = catalog_version(name, catalog)
    malformed = f"vault '{name}' is invalid: malformed catalog"
    if version == 1:
        if not isinstance(catalog.get("entries"), list):
            raise MvaultError(malformed)
        return version, {"entries": catalog["entries"]}
    if any(not isinstance(catalog.get(c), list) for c in CATEGORIES):
        raise MvaultError(malformed)
    return version, {c: catalog[c] for c in CATEGORIES}


def viewer_categories(version):
    return ("entries",) if version == 1 else CATEGORIES


def viewer_default_category(version):
    return viewer_categories(version)[0]


def _latest(hist, version):
    if not isinstance(hist, dict) or not hist:
        return None
    if version == 1:
        def key(k):
            try:
                return (0, _epoch_sort_key(k), k)
            except (ValueError, AttributeError):
                return (-1, 0, str(k))
    else:
        def key(k):
            return str(k)
    return hist[max(hist, key=key)]


def _media_names(name):
    try:
        names = os.listdir(os.path.join(name, "media"))
    except OSError:
        return []
    return [n for n in names if not n.startswith(".") and not n.endswith(".part")]


def render_page(title, body):
    return (
        "<!DOCTYPE html>\n<html><head><meta charset=\"utf-8\">"
        f"<title>{_esc(title)}</title><style>{PAGE_STYLE}</style></head>"
        f"<body>{body}</body></html>\n"
    )


def render_landing(recent, notice=None):
    parts = ["<h1>mvault viewer</h1>"]
    if notice:
        parts.append(f"<p class=\"notice\">{_esc(notice)}</p>")
    parts.append(
        "<form method=\"post\" action=\"/\">"
        "<label for=\"catalog\">Vault name</label> "
        "<input type=\"text\" id=\"catalog\" name=\"catalog\" autofocus> "
        "<button type=\"submit\">Open</button></form>"
    )
    if recent:
        parts.append("<h2>Recent vaults</h2><ul class=\"recent\">")
        for name, href in recent:
            parts.append(f"<li><a href=\"{_esc(href)}\">{_esc(name)}</a></li>")
        parts.append("</ul>")
    return render_page("mvault viewer", "".join(parts))


def render_listing(name, version, categories, category, highlight=None):
    media = _media_names(name)
    base = f"/catalog/{_q(name)}"
    parts = [f"<h1>{_esc(name)}</h1>", "<p><a href=\"/\">Home</a></p><nav>"]
    for c in viewer_categories(version):
        if c == category:
            parts.append(f"<strong>{_esc(c)}</strong> ")
        else:
            parts.append(f"<a href=\"{base}/{c}\">{_esc(c)}</a> ")
    parts.append(f"</nav><h2>{_esc(category)}</h2><ul class=\"entries\">")
    for entry in categories[category]:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            continue
        id_ = entry["id"]
        title = _latest(entry.get("title"), version)
        if title is None:
            title = id_
        downloaded = bool(id_) and any(id_ in m for m in media)
        removed = version >= 3 and _latest(entry.get("removed"), version) is True
        classes = ["entry", "downloaded" if downloaded else "missing"]
        if removed:
            classes.append("removed")
        if highlight is not None and id_ == highlight:
            classes.append("highlight")
        state = "downloaded" if downloaded else "not downloaded"
        flags = f"<span class=\"state\">[{state}]</span>"
        if removed:
            flags += " <span class=\"removed-flag\">[removed]</span>"
        anchor = _esc("entry-" + id_)
        parts.append(
            f"<li id=\"{anchor}\" class=\"{' '.join(classes)}\">"
            f"<a href=\"{base}/{category}/{_q(id_)}\">{_esc(title)}</a> {flags}</li>"
        )
    parts.append("</ul>")
    return render_page(f"{name} - {category}", "".join(parts))


# ---------------------------------------------------------------- detail pages

CHART_FIELDS = ("views", "likes")
MEDIA_TYPES = {
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm",
    ".mkv": "video/x-matroska", ".mov": "video/quicktime", ".avi": "video/x-msvideo",
    ".ogv": "video/ogg", ".mp3": "audio/mpeg", ".m4a": "audio/mp4",
    ".ogg": "audio/ogg", ".opus": "audio/opus", ".wav": "audio/wav",
    ".flac": "audio/flac", ".ts": "video/mp2t",
}
IMAGE_TYPES = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    ".svg": "image/svg+xml", ".avif": "image/avif", ".ico": "image/x-icon",
}


def viewer_source_base(name):
    """Return the version-aware source URL prefix (without '/entry/<id>')."""
    try:
        _, catalog = read_catalog(name)
        version = catalog_version(name, catalog)
    except (MvaultError, OSError, ValueError):
        return None
    if version == 1:
        src = catalog.get("source_id")
        if not isinstance(src, str):
            return None
        return f"https://media.example.com/channel/{src}"
    src = catalog.get("source")
    return src.rstrip("/") if isinstance(src, str) else None


def chart_points(hist, version):
    """Chronological (oldest first) [iso_timestamp, value] pairs for a history."""
    if not isinstance(hist, dict):
        return []
    if version == 1:
        good, bad = [], []
        for k, v in hist.items():
            try:
                good.append((_epoch_sort_key(k), _epoch_key_to_iso(k), v))
            except (ValueError, AttributeError, OverflowError, OSError):
                bad.append((str(k), v))
        good.sort(key=lambda t: t[0])
        return [[ts, v] for _, ts, v in good] + [[k, v] for k, v in sorted(bad)]
    return [[k, hist[k]] for k in sorted(hist, key=str)]


def _safe_listdir(directory):
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    return [n for n in names
            if not n.startswith(".") and not n.endswith(".part")
            and os.path.isfile(os.path.join(directory, n))]


def find_saved_file(directory, id_):
    """Saved filename in directory whose name contains id_ (best match first)."""
    if not id_:
        return None
    found = find_asset(directory, id_)
    if found:
        return found
    for fname in _safe_listdir(directory):
        if id_ in fname:
            return fname
    return None


def _svg_chart(points):
    nums = [(i, v) for i, (_, v) in enumerate(points)
            if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if len(points) < 2 or not nums:
        return ""
    w, h = 400, 120
    lo = min(v for _, v in nums)
    hi = max(v for _, v in nums)
    span = (hi - lo) or 1
    step = w / (len(points) - 1)
    coords = " ".join(f"{i * step:.1f},{h - (v - lo) / span * h:.1f}" for i, v in nums)
    return (f"<svg width=\"{w}\" height=\"{h}\" viewBox=\"-5 -5 {w + 10} {h + 10}\">"
            f"<polyline fill=\"none\" stroke=\"#0366d6\" stroke-width=\"2\" "
            f"points=\"{coords}\"/></svg>")


def render_annotations(entry):
    anns = entry.get("annotations")
    if not isinstance(anns, list):
        return ""
    items = []
    for a in anns:
        if not isinstance(a, dict):
            continue
        tc = a.get("timecode")
        tc_html = ""
        if _is_int(tc) and tc >= 0:
            tc_html = (f"<a class=\"timecode\" href=\"?timecode={tc}\" "
                       f"data-seconds=\"{tc}\">{_esc(format_timecode(tc))} "
                       f"<span class=\"seconds\">({tc}s)</span></a> ")
        body = a.get("body")
        body_html = "" if body is None else f"<p class=\"annotation-body\">{_esc(body)}</p>"
        items.append(f"<li class=\"annotation\" data-id=\"{_esc(a.get('id', ''))}\">"
                     f"{tc_html}<strong>{_esc(a.get('title', ''))}</strong>{body_html}</li>")
    inner = "".join(items) if items else "<li class=\"empty\">No annotations.</li>"
    return f"<h2>Annotations</h2><ol class=\"annotations\">{inner}</ol>"


def render_detail(name, version, category, entry, timecode=None):
    id_ = entry["id"]
    title = _latest(entry.get("title"), version)
    if title is None:
        title = id_
    description = _latest(entry.get("description"), version)
    listing = f"/catalog/{_q(name)}/{category}"
    parts = [f"<p><a href=\"{_esc(listing)}\">&larr; Back to {_esc(name)} / "
             f"{_esc(category)}</a></p>", f"<h1>{_esc(title)}</h1>"]
    if version >= 3 and _latest(entry.get("removed"), version) is True:
        parts.append("<p class=\"notice\">[removed]</p>")
    if timecode is not None:
        parts.append(f"<p class=\"seek\">Timecode: <span class=\"seek-seconds\">"
                     f"{int(timecode)}</span> seconds "
                     f"({_esc(format_timecode(int(timecode)))})</p>")
    media = find_saved_file(os.path.join(name, "media"), id_)
    if media:
        src = f"/vault/{_q(name)}/media/{_q(media)}"
        if timecode is not None:
            src += f"#t={timecode}"
        parts.append(f"<video id=\"player\" controls preload=\"metadata\" "
                     f"src=\"{_esc(src)}\" "
                     f"poster=\"/vault/{_esc(_q(name))}/preview/{_esc(_q(id_))}\">"
                     f"<a href=\"{_esc(src)}\">{_esc(media)}</a></video>")
        if timecode is not None:
            parts.append("<script>(function(){var v=document.getElementById('player');"
                         f"var t={int(timecode)};function seek(){{try{{v.currentTime=t;}}"
                         "catch(e){}}if(v.readyState>0){seek();}else{"
                         "v.addEventListener('loadedmetadata',seek);}})();</script>")
    else:
        parts.append("<p class=\"state\">[not downloaded]</p>")
    parts.append("<dl>")
    parts.append(f"<dt>Description</dt><dd>{_esc('' if description is None else description)}"
                 "</dd>")
    parts.append(f"<dt>Published</dt><dd>{_esc(entry.get('published', ''))}</dd>")
    parts.append(f"<dt>Dimensions</dt><dd>{_esc(entry.get('width', '?'))} &times; "
                 f"{_esc(entry.get('height', '?'))}</dd>")
    base = viewer_source_base(name)
    if base is not None:
        link = f"{base}/entry/{_q(id_)}"
        parts.append(f"<dt>Source</dt><dd><a href=\"{_esc(link)}\">{_esc(link)}</a></dd>")
    parts.append("</dl>")
    data = {f: chart_points(entry.get(f), version) for f in CHART_FIELDS}
    payload = json.dumps(data).replace("<", "\\u003c").replace(">", "\\u003e") \
        .replace("&", "\\u0026")
    parts.append(f"<script type=\"application/json\" id=\"chart-data\">{payload}</script>")
    parts.append(render_annotations(entry))
    for f in CHART_FIELDS:
        svg = _svg_chart(data[f])
        if svg:
            parts.append(f"<h2>{_esc(f)}</h2>{svg}")
    return render_page(f"{name} - {title}", "".join(parts))


def static_content_type(fname, kind):
    ext = os.path.splitext(fname)[1].lower()
    table = MEDIA_TYPES if kind == "media" else IMAGE_TYPES
    if ext in table:
        return table[ext]
    import mimetypes

    guessed, _ = mimetypes.guess_type(fname)
    if guessed:
        return guessed
    return "application/octet-stream"


def _parse_cookies(header):
    from http.cookies import CookieError, SimpleCookie

    jar = SimpleCookie()
    try:
        jar.load(header or "")
    except CookieError:
        return {}
    return {k: m.value for k, m in jar.items()}


def _recent_from_cookie(value):
    names = []
    for part in (value or "").split("."):
        if not part:
            continue
        name = urllib.parse.unquote(part)
        if name and name not in names:
            names.append(name)
    return names[:RECENT_MAX]


def _recent_to_cookie(names):
    return ".".join(urllib.parse.quote(n, safe="").replace(".", "%2E") for n in names)


def make_handler():
    from http.server import BaseHTTPRequestHandler

    class ViewerHandler(BaseHTTPRequestHandler):
        server_version = "mvault"

        def log_message(self, *args):
            pass

        # -- response helpers
        def _send(self, status, body=b"", content_type="text/html; charset=utf-8",
                  headers=()):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _redirect(self, location, headers=()):
            self._send(302, render_page("Redirect", f"<a href=\"{_esc(location)}\">"
                                        f"{_esc(location)}</a>"),
                       headers=[("Location", location), *headers])

        def _error(self, status, message):
            body = render_page(f"Error {status}",
                               f"<h1>Error {status}</h1><p>{_esc(message)}</p>"
                               "<p><a href=\"/\">Home</a></p>")
            self._send(status, body)

        def _cookies(self):
            return _parse_cookies(self.headers.get("Cookie"))

        def _recent(self):
            return _recent_from_cookie(self._cookies().get(RECENT_COOKIE))

        def _notice_header(self, kind, name):
            value = urllib.parse.quote(f"{kind}:{name}", safe="")
            return ("Set-Cookie", f"{NOTICE_COOKIE}={value}; Path=/; SameSite=Lax")

        def _recent_header(self, name):
            names = [name] + [n for n in self._recent() if n != name]
            value = _recent_to_cookie(names[:RECENT_MAX])
            return ("Set-Cookie",
                    f"{RECENT_COOKIE}={value}; Max-Age={RECENT_MAX_AGE}; Path=/; "
                    "SameSite=Lax")

        # -- dispatch
        def do_HEAD(self):  # noqa: N802
            self.do_GET()

        def do_GET(self):  # noqa: N802
            self._guard(self._get)

        def do_POST(self):  # noqa: N802
            self._guard(self._post)

        def _guard(self, fn):
            try:
                fn()
            except Exception:  # never expose tracebacks
                try:
                    self._error(500, "Internal server error.")
                except Exception:
                    pass

        def do_PATCH(self):  # noqa: N802
            self._guard(lambda: self._annotate("PATCH"))

        def do_DELETE(self):  # noqa: N802
            self._guard(lambda: self._annotate("DELETE"))

        def _read_body(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            return self.rfile.read(max(0, min(length, 1 << 20))) if length > 0 else b""

        def _annotate(self, method):
            path = urllib.parse.urlsplit(self.path).path
            segments = [urllib.parse.unquote(s) for s in path.split("/")[1:]]
            if segments and segments[-1] == "" and len(segments) > 1:
                segments = segments[:-1]
            raw = self._read_body()
            if len(segments) != 4 or segments[0] != "catalog":
                self._error(404 if method == "POST" else 405, "Not found.")
                return
            _, name, category, id_ = segments
            try:
                payload = parse_annotation_request(method, raw)
                with ANNOTATION_LOCK:
                    target = mutate_annotation(name, category, id_, method, payload)
            except AnnotationError as exc:
                self._error(exc.status, exc.message)
                return
            location = f"/catalog/{_q(name)}/{target}/{_q(id_)}"
            if method == "POST":
                location += f"?timecode={payload['timecode']}"
            self._send(303, render_page("Redirect", f"<a href=\"{_esc(location)}\">"
                                        f"{_esc(location)}</a>"),
                       headers=[("Location", location)])

        def _post(self):
            path = urllib.parse.urlsplit(self.path).path
            if path != "/":
                self._annotate("POST")
                return
            raw = self._read_body()
            fields = urllib.parse.parse_qs(raw.decode("utf-8", "replace"),
                                           keep_blank_values=True)
            if "catalog" in fields:
                value = fields["catalog"][0].strip()
                if value:
                    self._redirect(f"/catalog/{_q(value)}")
                    return
            self._redirect("/")

        def _get(self):
            split = urllib.parse.urlsplit(self.path)
            segments = [urllib.parse.unquote(s) for s in split.path.split("/")[1:]]
            if segments and segments[-1] == "" and len(segments) > 1:
                segments = segments[:-1]
            if segments in ([], [""]):
                self._landing(split.query)
                return
            if segments[0] == "vault":
                self._static(segments[1:])
                return
            if segments[0] != "catalog" or len(segments) < 2 or len(segments) > 4:
                self._error(404, "Not found.")
                return
            self._catalog(*segments[1:])

        def _landing(self, query):
            params = urllib.parse.parse_qs(query)
            headers = []
            raw_notice = self._cookies().get(NOTICE_COOKIE)
            if raw_notice:
                kind, _, value = urllib.parse.unquote(raw_notice).partition(":")
                if kind in ("notfound", "invalid") and kind not in params:
                    params = {kind: [value]}
                headers.append(("Set-Cookie",
                                f"{NOTICE_COOKIE}=; Max-Age=0; Path=/; SameSite=Lax"))
            notice = None
            if "notfound" in params:
                notice = f"Vault '{params['notfound'][0]}' not found."
            elif "invalid" in params:
                notice = f"Vault '{params['invalid'][0]}' could not be read."
            recent = []
            for name in self._recent():
                href = f"/catalog/{_q(name)}"
                try:
                    version, _ = viewer_load(name)
                    href += "/" + viewer_default_category(version)
                except (VaultNotFound, MvaultError):
                    pass
                recent.append((name, href))
            self._send(200, render_landing(recent, notice), headers=headers)

        def _catalog(self, name, category=None, id_=None):
            try:
                version, categories = viewer_load(name)
            except VaultNotFound:
                self._redirect("/", headers=[self._notice_header("notfound", name)])
                return
            except MvaultError:
                self._redirect("/", headers=[self._notice_header("invalid", name)])
                return
            default = f"/catalog/{_q(name)}/{viewer_default_category(version)}"
            cookie = self._recent_header(name)
            if category is None or category not in viewer_categories(version):
                self._redirect(default, headers=[cookie])
                return
            if id_ is None:
                page = render_listing(name, version, categories, category)
                self._send(200, page, headers=[cookie])
                return
            entry = next((e for e in categories[category]
                          if isinstance(e, dict) and e.get("id") == id_), None)
            if entry is None:
                listing = f"/catalog/{_q(name)}/{category}"
                self._send(404, render_page(
                    "Entry not found",
                    f"<h1>Entry not found</h1><p>No entry '{_esc(id_)}' in "
                    f"{_esc(category)}.</p><p><a href=\"{_esc(listing)}\">Back</a></p>"),
                    headers=[cookie])
                return
            timecode = None
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            raw_tc = (query.get("timecode") or [None])[0]
            if raw_tc is not None and raw_tc.isascii() and raw_tc.isdigit():
                timecode = int(raw_tc)
            self._send(200, render_detail(name, version, category, entry, timecode),
                       headers=[cookie])

        def _static(self, parts):
            if len(parts) != 3 or parts[1] not in ("media", "preview"):
                self._error(404, "Not found.")
                return
            name, kind, item = parts
            bad = ("/" in name or "\\" in name or name in ("", ".", "..")
                   or "\x00" in name)
            if bad or not os.path.isdir(name) or not os.path.isfile(catalog_path(name)):
                self._redirect("/", headers=[self._notice_header("notfound", name)])
                return
            if (not item or "/" in item or "\\" in item or "\x00" in item
                    or item in (".", "..") or item.startswith(".")):
                self._error(404, "Not found.")
                return
            if kind == "media":
                directory = os.path.join(name, "media")
                fname = item if os.path.isfile(os.path.join(directory, item)) else None
            else:
                directory = os.path.join(name, "previews")
                fname = find_saved_file(directory, item)
            if not fname:
                self._error(404, "Not found.")
                return
            root = os.path.realpath(directory)
            path = os.path.realpath(os.path.join(directory, fname))
            if os.path.dirname(path) != root or not os.path.isfile(path):
                self._error(404, "Not found.")
                return
            try:
                with open(path, "rb") as fh:
                    data = fh.read()
            except OSError:
                self._error(404, "Not found.")
                return
            self._send(200, data, content_type=static_content_type(fname, kind))

    return ViewerHandler


def cmd_serve(args):
    import threading
    import webbrowser
    from http.server import ThreadingHTTPServer

    try:
        httpd = ThreadingHTTPServer((args.host, args.port), make_handler())
    except OSError as exc:
        raise MvaultError(f"cannot listen on {args.host}:{args.port}: {exc}")
    httpd.daemon_threads = True
    host = args.host if args.host else DEFAULT_HOST
    if ":" in host:
        host = f"[{host}]"
    url = f"http://{host}:{httpd.server_address[1]}/"
    if args.name:
        url += f"catalog/{_q(args.name)}"
        try:
            version, _ = viewer_load(args.name)
            url += "/" + viewer_default_category(version)
        except (VaultNotFound, MvaultError):
            pass
    print(f"Serving mvault viewer at {url}", flush=True)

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


def cmd_migrate(args):
    name = args.name
    catalog, migrated = load_vault_versioned(name)
    if not migrated:
        print(f"Vault '{name}' is already at version {VERSION}")
        return
    save_catalog(name, catalog)
    print(f"Migrated vault '{name}' to version {VERSION}")


def non_negative_int(text):
    if not text.isascii() or not text.isdigit():
        raise argparse.ArgumentTypeError(f"expected a non-negative integer, got {text!r}")
    return int(text)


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
    p_init.add_argument("name")
    p_init.add_argument("url")
    p_init.set_defaults(func=cmd_init)
    p_sync = sub.add_parser("sync", allow_abbrev=False, help="sync a vault with its source")
    p_sync.add_argument("name")
    p_sync.add_argument("--episodes", type=non_negative_int, metavar="N")
    p_sync.add_argument("--streams", type=non_negative_int, metavar="N")
    p_sync.add_argument("--clips", type=non_negative_int, metavar="N")
    p_sync.add_argument("--skip-metadata", action="store_true")
    p_sync.add_argument("--skip-download", action="store_true")
    p_sync.add_argument("--format", metavar="STR")
    p_sync.set_defaults(func=cmd_sync)
    p_digest = sub.add_parser("digest", help="summarize notable changes in a vault")
    p_digest.add_argument("name")
    p_digest.set_defaults(func=cmd_digest)
    p_migrate = sub.add_parser("migrate", help="migrate a vault catalog to the current version")
    p_migrate.add_argument("name")
    p_migrate.set_defaults(func=cmd_migrate)
    p_serve = sub.add_parser("serve", help="start the local browser viewer")
    p_serve.add_argument("name", nargs="?")
    p_serve.add_argument("--host", default=DEFAULT_HOST)
    p_serve.add_argument("--port", type=port_number, default=DEFAULT_PORT)
    p_serve.set_defaults(func=cmd_serve)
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
