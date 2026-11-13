#!/usr/bin/env python3
"""mvault - local vaults for media-platform metadata with tracked-field history."""

import argparse
import copy
import http.client
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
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
    """Merge source metadata into the catalog.

    Returns (changed, stats) where stats counts added/removed/updated entries.
    """
    ts = sync_timestamp(catalog)
    changed = False
    stats = {"added": 0, "removed": 0, "updated": 0, "entries": []}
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
                stats["added"] += 1
                stats["entries"].append(("added", cat, entry))
                continue
            entry_changed = False
            for f in SOURCE_TRACKED:
                hist = entry[f]
                if not hist or history_current(hist) != item[f] or \
                        type(history_current(hist)) is not type(item[f]):
                    hist[ts] = item[f]
                    entry_changed = True
            if history_current(entry["removed"]) is not False:
                entry["removed"][ts] = False
                entry_changed = True
            if entry_changed:
                changed = True
                stats["updated"] += 1
                stats["entries"].append(("updated", cat, entry))
        for entry in existing:
            if entry["id"] not in seen and history_current(entry["removed"]) is not True:
                entry["removed"][ts] = True
                changed = True
                stats["removed"] += 1
                stats["entries"].append(("removed", cat, entry))
        sort_entries(existing)
    return changed, stats


# ------------------------------------------------------------------ download


DOWNLOAD_TIMEOUT = 30
DOWNLOAD_ATTEMPTS = 3
RETRY_DELAY = 0.3
PART_SUFFIX = ".part"
TRANSIENT_STATUS = {408, 425, 429, 500, 502, 503, 504}

MIME_EXTENSIONS = {
    "video/mp4": "mp4",
    "video/webm": "webm",
    "video/x-matroska": "mkv",
    "video/matroska": "mkv",
    "video/quicktime": "mov",
    "video/x-msvideo": "avi",
    "video/mpeg": "mpg",
    "video/ogg": "ogv",
    "video/mp2t": "ts",
    "video/3gpp": "3gp",
    "audio/mpeg": "mp3",
    "audio/mp4": "m4a",
    "audio/ogg": "ogg",
    "audio/webm": "weba",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/flac": "flac",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/gif": "gif",
    "image/webp": "webp",
    "image/avif": "avif",
    "image/bmp": "bmp",
    "image/svg+xml": "svg",
    "application/json": "json",
    "text/plain": "txt",
    "text/html": "html",
    "application/octet-stream": "bin",
}


class DownloadError(Exception):
    def __init__(self, message, transient):
        Exception.__init__(self, message)
        self.transient = transient


def extension_for(content_type):
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    if mime in MIME_EXTENSIONS:
        return MIME_EXTENSIONS[mime]
    if "/" in mime:
        sub = mime.split("/", 1)[1]
        if sub.startswith("x-"):
            sub = sub[2:]
        sub = re.sub(r"[^a-z0-9]+", "", sub.split("+", 1)[0])
        if sub:
            return sub
    return "bin"


def safe_name(ident):
    name = re.sub(r"[/\\\x00]", "_", ident)
    if name in ("", ".", ".."):
        name = "_" + name
    return name


def has_asset(directory, ident):
    name = safe_name(ident)
    try:
        files = os.listdir(directory)
    except OSError:
        return False
    for f in files:
        if f.endswith(PART_SUFFIX):
            continue
        if f == name or f.rsplit(".", 1)[0] == name:
            if os.path.isfile(os.path.join(directory, f)):
                return True
    return False


def asset_url(source, kind, ident, fmt=None):
    path = urllib.parse.quote(ident, safe="")
    if fmt is not None:
        path += "." + urllib.parse.quote(fmt, safe="")
    return source.rstrip("/") + "/" + kind + "/" + path


def _fetch_once(url, directory, ident, fmt):
    os.makedirs(directory, exist_ok=True)
    part = os.path.join(directory, "." + safe_name(ident) + PART_SUFFIX)
    try:
        req = urllib.request.Request(url, method="GET", headers={"User-Agent": "mvault"})
        with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT) as resp:
            ext = fmt if fmt is not None else extension_for(resp.headers.get("Content-Type"))
            expected = None
            length_header = resp.headers.get("Content-Length")
            if length_header is not None and not resp.headers.get("Transfer-Encoding"):
                try:
                    expected = int(length_header.strip())
                except ValueError:
                    expected = None
            received = 0
            with open(part, "wb") as f:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    received += len(chunk)
                    f.write(chunk)
                f.flush()
                os.fsync(f.fileno())
            if expected is not None and received < expected:
                raise DownloadError("incomplete download: received %d of %d bytes"
                                    % (received, expected), True)
        target = os.path.join(directory, safe_name(ident) + "." + ext)
        os.replace(part, target)
        return target
    except urllib.error.HTTPError as exc:
        raise DownloadError("HTTP %d" % exc.code,
                            exc.code in TRANSIENT_STATUS or exc.code >= 500)
    except (http.client.HTTPException, urllib.error.URLError, OSError, ValueError) as exc:
        raise DownloadError(str(exc) or exc.__class__.__name__, True)
    finally:
        try:
            os.remove(part)
        except OSError:
            pass


def download_asset(url, directory, ident, fmt=None):
    """Download with retries; returns path or raises DownloadError."""
    attempt = 0
    while True:
        attempt += 1
        try:
            return _fetch_once(url, directory, ident, fmt)
        except DownloadError as exc:
            if not exc.transient or attempt >= DOWNLOAD_ATTEMPTS:
                if exc.transient:
                    exc.args = ("%s (after %d attempts)" % (exc, attempt),)
                raise
            time.sleep(RETRY_DELAY * attempt)


def _warn(msg):
    sys.stderr.write("mvault: warning: %s\n" % msg)


def run_downloads(name, catalog, limits, fmt=None):
    source = catalog["source"]
    media_dir = os.path.join(name, "media")
    preview_dir = os.path.join(name, "previews")
    for cat in CATEGORIES:
        limit = limits.get(cat)
        candidates = [e for e in catalog[cat] if not has_asset(media_dir, e["id"])]
        if limit is not None:
            candidates = candidates[:limit]
        for e in candidates:
            ident = e["id"]
            url = asset_url(source, "media", ident, fmt)
            try:
                download_asset(url, media_dir, ident, fmt)
            except DownloadError as exc:
                _warn("could not download media for %s entry '%s' from %s: %s"
                      % (cat[:-1], ident, url, exc))
        for e in catalog[cat]:
            ident = e["id"]
            if has_asset(preview_dir, ident):
                continue
            url = asset_url(source, "preview", ident)
            try:
                download_asset(url, preview_dir, ident)
            except DownloadError as exc:
                _warn("could not download preview for %s entry '%s' from %s: %s"
                      % (cat[:-1], ident, url, exc))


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
    if not args.skip_metadata:
        source = fetch_source(catalog["source"])
        changed, stats = apply_sync(catalog, source)
        if changed or migrated:
            write_catalog(name, catalog)
        sys.stdout.write("Sync summary: %d added, %d removed, %d updated\n"
                         % (stats["added"], stats["removed"], stats["updated"]))
        for kind, cat, entry in stats["entries"]:
            title = history_current(entry["title"])
            if title is None:
                title = entry["id"]
            sys.stdout.write("  %s %s: %s %s\n" % (kind, cat[:-1], title,
                                                   viewer_link(name, cat, entry["id"])))
        sys.stdout.flush()
    if not args.skip_download:
        limits = {"episodes": args.episodes, "streams": args.streams, "clips": args.clips}
        run_downloads(name, catalog, limits, args.format)
    return 0


def _ordered_values(history, version):
    """History values ordered oldest -> newest using the version's key ordering."""
    if version == 1:
        keys = sorted(history, key=lambda k: int(k))
    else:
        keys = sorted(history)
    return [history[k] for k in keys]


def _differs(a, b):
    return a != b or type(a) is not type(b)


def classify_entry(entry, version):
    """Return (kind, changed_fields, reappeared) or None when not notable."""
    fields = TRACKED if version == 3 else SOURCE_TRACKED
    if version == 3:
        removed = _ordered_values(entry["removed"], version)
        if removed and removed[-1] is True and (len(removed) < 2 or removed[-2] is False):
            return "removed", [], False
    if all(len(entry[f]) < 2 for f in fields):
        return "added", [], False
    changed = []
    reappeared = False
    for f in fields:
        vals = _ordered_values(entry[f], version)
        if len(vals) >= 2 and _differs(vals[-1], vals[-2]):
            if f == "removed":
                reappeared = vals[-1] is False
                if not reappeared:
                    changed.append(f)
            else:
                changed.append(f)
    if changed or reappeared:
        return "updated", changed, reappeared
    return None


def load_raw_vault(name):
    """Load and validate a vault of any version without migration."""
    catalog, _ = _read_catalog(name)
    version = catalog["version"]
    if version == 1:
        _validate_v1(name, catalog)
        groups = [("Entries", catalog["entries"], "entries")]
        source = V1_SOURCE_PREFIX + catalog["source_id"]
    else:
        _validate_categorized(name, catalog, TRACKED if version == 3 else SOURCE_TRACKED)
        groups = [(cat.capitalize(), catalog[cat], cat) for cat in CATEGORIES]
        source = catalog["source"]
    return version, groups, source


GROUP_LABELS = (("removed", "Removed"), ("added", "Added"), ("updated", "Updated"))


def build_digest(version, groups, name=None):
    lines = []
    for heading, entries, category in groups:
        buckets = {"removed": [], "added": [], "updated": []}
        for e in entries:
            result = classify_entry(e, version)
            if result is None:
                continue
            kind, changed, reappeared = result
            titles = _ordered_values(e["title"], version)
            title = titles[-1] if titles else e["id"]
            text = "%s" % (title,)
            notes = list(changed)
            if reappeared:
                notes.append("reappeared")
            if kind == "updated" and notes:
                text += " (%s)" % ", ".join(notes)
            if name is not None:
                text += " " + viewer_link(name, category, e["id"])
            buckets[kind].append(text)
        if not any(buckets.values()):
            continue
        if lines:
            lines.append("")
        lines.append("%s:" % heading)
        for kind, label in GROUP_LABELS:
            if buckets[kind]:
                lines.append("  %s:" % label)
                lines.extend("    - %s" % t for t in buckets[kind])
    if not lines:
        lines.append("No notable changes found.")
    return lines


def cmd_digest(args):
    version, groups, source = load_raw_vault(args.name)
    lines = build_digest(version, groups, args.name)
    now = datetime.now(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines.append("")
    lines.append("Digest of vault '%s' (catalog v%d) from %s, generated %s"
                 % (args.name, version, source, now))
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


def cmd_migrate(args):
    catalog, raw, migrated = load_vault(args.name)
    if migrated:
        write_catalog(args.name, catalog)
    return 0


# ------------------------------------------------------------------ annotations


class AnnotationError(Exception):
    def __init__(self, status, message):
        Exception.__init__(self, message)
        self.status = status


_TIMECODE_RE = re.compile(r"[0-9]+(?::[0-9]+){0,2}", re.ASCII)


def parse_timecode(text):
    """Parse SS, MM:SS or HH:MM:SS (non-negative integer components) into seconds."""
    if not isinstance(text, str) or not _TIMECODE_RE.fullmatch(text):
        raise AnnotationError(400, "invalid timecode format %s: expected SS, MM:SS or HH:MM:SS"
                              % json.dumps(text))
    seconds = 0
    for part in text.split(":"):
        seconds = seconds * 60 + int(part)
    return seconds


def format_timecode(seconds):
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return "%d:%02d:%02d" % (h, m, s) if h else "%d:%02d" % (m, s)


def _require_str(payload, field, nullable=False):
    value = payload[field]
    if isinstance(value, str) or (nullable and value is None):
        return value
    raise AnnotationError(400, "field '%s' must be a string" % field)


def parse_annotation_request(method, payload):
    """Validate an annotation request body; returns a normalized change dict."""
    if method == "POST":
        for field in ("title", "timecode"):
            if field not in payload:
                raise AnnotationError(400, "missing required field '%s'" % field)
        title = _require_str(payload, "title")
        seconds = parse_timecode(payload["timecode"])
        body = _require_str(payload, "body", nullable=True) if "body" in payload else None
        return {"title": title, "timecode": seconds, "body": body}
    if "id" not in payload:
        raise AnnotationError(400, "missing required field 'id'")
    change = {"id": _require_str(payload, "id")}
    if method == "PATCH":
        if "title" in payload:
            change["title"] = _require_str(payload, "title")
        if "body" in payload:
            change["body"] = _require_str(payload, "body", nullable=True)
        if "title" not in change and "body" not in change:
            raise AnnotationError(400, "PATCH requires at least one of 'title' or 'body'")
    return change


def _new_annotation_id(existing):
    import uuid
    used = {a.get("id") for a in existing if isinstance(a, dict)}
    while True:
        ident = uuid.uuid4().hex[:12]
        if ident not in used:
            return ident


def apply_annotation(entry, method, change):
    """Apply a validated change to entry; returns redirect seconds for creates."""
    anns = entry.get("annotations")
    if not isinstance(anns, list):
        anns = entry["annotations"] = []
    if method == "POST":
        anns.append({"id": _new_annotation_id(anns), "timecode": change["timecode"],
                     "title": change["title"], "body": change["body"]})
        return change["timecode"]
    idx = next((i for i, a in enumerate(anns)
                if isinstance(a, dict) and a.get("id") == change["id"]), None)
    if idx is None:
        raise AnnotationError(404, "annotation '%s' not found" % change["id"])
    if method == "DELETE":
        del anns[idx]
    else:
        for field in ("title", "body"):
            if field in change:
                anns[idx][field] = change[field]
    return None


# ------------------------------------------------------------------ viewer


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8840
RECENT_COOKIE = "mvault_recent"
RECENT_LIMIT = 20
RECENT_MAX_AGE = 365 * 24 * 3600


def viewer_link(name, category, ident, host=DEFAULT_HOST, port=DEFAULT_PORT):
    return "http://%s:%d/catalog/%s/%s/%s" % (
        host, port, urllib.parse.quote(name, safe=""), urllib.parse.quote(category, safe=""),
        urllib.parse.quote(ident, safe=""))


def viewer_categories(version):
    return ("entries",) if version == 1 else CATEGORIES


def _valid_vault_name(name):
    return bool(name) and name not in (".", "..") and "/" not in name \
        and "\\" not in name and "\x00" not in name


def viewer_load(name):
    """Load a vault for display without migrating; returns (version, {category: entries})."""
    if not _valid_vault_name(name):
        raise MvaultError("vault '%s' does not exist" % name)
    version, groups, _ = load_raw_vault(name)
    return version, {category: entries for _, entries, category in groups}


def viewer_source_link(catalog_source, ident):
    return "%s/entry/%s" % (catalog_source, urllib.parse.quote(ident, safe=""))


def chart_points(history, version):
    """[(iso_timestamp, value), ...] oldest first, normalized across versions."""
    if not isinstance(history, dict):
        return []
    if version == 1:
        keys = sorted(history, key=lambda k: int(k))
        return [(_epoch_to_iso(k), history[k]) for k in keys]
    return [(k, history[k]) for k in sorted(history)]


MIME_TYPES = {
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm",
    ".mkv": "video/x-matroska", ".mov": "video/quicktime", ".avi": "video/x-msvideo",
    ".flv": "video/x-flv", ".ts": "video/mp2t", ".3gp": "video/3gpp",
    ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".ogg": "audio/ogg",
    ".oga": "audio/ogg", ".opus": "audio/opus", ".wav": "audio/wav", ".flac": "audio/flac",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif",
    ".webp": "image/webp", ".bmp": "image/bmp", ".svg": "image/svg+xml",
    ".avif": "image/avif",
}


def guess_mime(filename, default):
    ext = os.path.splitext(filename)[1].lower()
    if ext in MIME_TYPES:
        return MIME_TYPES[ext]
    import mimetypes
    guessed, _ = mimetypes.guess_type(filename)
    return guessed or default


def _safe_component(text):
    return bool(text) and text not in (".", "..") and not any(
        c in text for c in ("/", "\\", "\x00")) and ".." not in text


def _contained_file(directory, filename):
    """Return the real path of directory/filename if it is a regular file inside it."""
    if not _safe_component(filename):
        return None
    base = os.path.realpath(directory)
    path = os.path.realpath(os.path.join(base, filename))
    if os.path.dirname(path) != base or not os.path.isfile(path):
        return None
    return path


def _matching_asset(directory, ident):
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return None
    for f in names:
        if ident in f and not f.endswith(PART_SUFFIX) and not f.startswith("."):
            if _contained_file(directory, f):
                return f
    return None


def _svg_chart(points):
    pts = [(i, v) for i, (_, v) in enumerate(points) if _is_int(v)]
    if len(points) < 2 or not pts:
        return ""
    w, h, pad = 400, 120, 10
    lo = min(v for _, v in pts)
    hi = max(v for _, v in pts)
    span = (hi - lo) or 1
    n = len(points) - 1
    coords = ["%.1f,%.1f" % (pad + (w - 2 * pad) * i / n,
                             h - pad - (h - 2 * pad) * (v - lo) / span) for i, v in pts]
    return ('<svg class="chart" width="%d" height="%d" viewBox="0 0 %d %d">'
            '<polyline fill="none" stroke="#36c" stroke-width="2" points="%s"/></svg>'
            % (w, h, w, h, " ".join(coords)))


def _latest(history, version):
    vals = _ordered_values(history, version) if isinstance(history, dict) else []
    return vals[-1] if vals else None


def _media_files(name):
    try:
        return [f for f in os.listdir(os.path.join(name, "media"))
                if not f.endswith(PART_SUFFIX)]
    except OSError:
        return []


def _esc(text):
    import html
    return html.escape("" if text is None else str(text), quote=True)


def _qname(name):
    return urllib.parse.quote(name, safe="")


def _page(title, body):
    return ("<!DOCTYPE html>\n<html><head><meta charset=\"utf-8\"><title>%s</title>\n"
            "<style>body{font-family:sans-serif;margin:2em}"
            "li.removed{color:#999;text-decoration:line-through}"
            "li.highlight{background:#ffd}"
            ".dl{color:#080;font-weight:bold}.nodl{color:#a00}"
            ".msg{color:#a00}</style></head>\n<body>\n%s\n</body></html>\n"
            % (_esc(title), body))


def _read_recent(cookie_header):
    import http.cookies
    if not cookie_header:
        return []
    try:
        jar = http.cookies.SimpleCookie()
        jar.load(cookie_header)
        morsel = jar.get(RECENT_COOKIE)
        if morsel is None:
            return []
        data = json.loads(urllib.parse.unquote(morsel.value))
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    return [n for n in data if isinstance(n, str) and _valid_vault_name(n)]


def _recent_cookie(names):
    value = urllib.parse.quote(json.dumps(names[:RECENT_LIMIT]), safe="")
    return "%s=%s; Max-Age=%d; Path=/; SameSite=Lax" % (RECENT_COOKIE, value, RECENT_MAX_AGE)


def make_handler():
    from http.server import BaseHTTPRequestHandler

    class Handler(BaseHTTPRequestHandler):
        server_version = "mvault"

        def log_message(self, *a):
            pass

        # -- response helpers
        def _send(self, status, body, cookie=None, location=None):
            data = body.encode("utf-8")
            self.send_response(status)
            if location is not None:
                self.send_header("Location", location)
            if cookie is not None:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _redirect(self, location, cookie=None):
            self._send(303, _page("Redirect", '<a href="%s">%s</a>'
                                  % (_esc(location), _esc(location))),
                       cookie=cookie, location=location)

        def _error(self, status, message):
            self._send(status, _page("Error", '<p class="msg">%s</p><p><a href="/">Home</a></p>'
                                     % _esc(message)))

        def _visit_cookie(self, name):
            recent = [n for n in _read_recent(self.headers.get("Cookie")) if n != name]
            return _recent_cookie([name] + recent)

        # -- dispatch
        def _guard(self, fn):
            try:
                fn()
            except Exception:
                try:
                    self._error(500, "Internal error")
                except Exception:
                    pass

        def do_GET(self):
            self._guard(self._get)

        def do_HEAD(self):
            self._guard(self._get)

        def do_POST(self):
            self._guard(self._post)

        def do_PATCH(self):
            self._guard(self._mutate)

        def do_DELETE(self):
            self._guard(self._mutate)

        def _read_body(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            return self.rfile.read(length) if length > 0 else b""

        def _post(self):
            path = urllib.parse.urlsplit(self.path).path
            if path.startswith("/catalog/"):
                return self._mutate()
            raw = self._read_body()
            if path != "/":
                return self._error(404, "Not found")
            form = urllib.parse.parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True)
            values = form.get("catalog")
            if not values:
                return self._redirect("/")
            return self._redirect("/catalog/" + _qname(values[0].strip()))

        def _mutate(self):
            raw = self._read_body()
            split = urllib.parse.urlsplit(self.path)
            parts = [urllib.parse.unquote(p) for p in split.path.split("/") if p != ""]
            if len(parts) != 4 or parts[0] != "catalog":
                return self._error(404, "Not found")
            _, name, category, ident = parts
            try:
                version, cats = viewer_load(name)
            except MvaultError as exc:
                return self._error(404, str(exc))
            if category not in cats:
                return self._error(404, "Category '%s' not found" % category)
            if not any(e["id"] == ident for e in cats[category]):
                return self._error(404, "Entry '%s' not found in %s" % (ident, category))
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return self._error(400, "Malformed JSON request body")
            if not isinstance(payload, dict):
                return self._error(400, "Request body must be a JSON object")
            try:
                change = parse_annotation_request(self.command, payload)
            except AnnotationError as exc:
                return self._error(exc.status, str(exc))
            # Check the target annotation exists before migrating anything.
            if self.command != "POST":
                entry = next(e for e in cats[category] if e["id"] == ident)
                existing = entry.get("annotations") if version == 3 else None
                if not isinstance(existing, list) or not any(
                        isinstance(a, dict) and a.get("id") == change["id"] for a in existing):
                    return self._error(404, "Annotation '%s' not found" % change["id"])
            try:
                catalog, _, _ = load_vault(name)
            except Exception as exc:
                return self._error(500, "Cannot migrate vault '%s': %s" % (name, exc))
            target_cat = "episodes" if version == 1 else category
            entry = next((e for e in catalog[target_cat] if e["id"] == ident), None)
            if entry is None:
                return self._error(500, "Entry '%s' missing after migration" % ident)
            try:
                seconds = apply_annotation(entry, self.command, change)
            except AnnotationError as exc:
                return self._error(exc.status, str(exc))
            try:
                write_catalog(name, catalog)
            except MvaultError as exc:
                return self._error(500, str(exc))
            location = "/catalog/%s/%s/%s" % (_qname(name), target_cat, _qname(ident))
            if seconds is not None:
                location += "?timecode=%d" % seconds
            return self._redirect(location)

        def _get(self):
            split = urllib.parse.urlsplit(self.path)
            parts = [urllib.parse.unquote(p) for p in split.path.split("/") if p != ""]
            if not parts:
                return self._landing(urllib.parse.parse_qs(split.query))
            if split.path.startswith("/vault/"):
                raw = [p for p in split.path.split("/") if p != ""]
                return self._static(raw[1:])
            if parts[0] != "catalog" or len(parts) < 2 or len(parts) > 4:
                return self._error(404, "Not found")
            name = parts[1]
            try:
                version, cats = viewer_load(name)
            except MvaultError:
                kind = "missing" if not (_valid_vault_name(name) and os.path.isdir(name)) \
                    else "invalid"
                return self._redirect("/?%s=%s" % (kind, _qname(name)))
            default = viewer_categories(version)[0]
            cookie = self._visit_cookie(name)
            if len(parts) == 2:
                return self._redirect("/catalog/%s/%s" % (_qname(name), default), cookie)
            category = parts[2]
            if category not in cats:
                return self._redirect("/catalog/%s/%s" % (_qname(name), default), cookie)
            if len(parts) == 3:
                return self._send(200, self._listing(name, version, cats, category, None),
                                  cookie=cookie)
            ident = parts[3]
            entry = next((e for e in cats[category] if e["id"] == ident), None)
            if entry is None:
                body = self._listing(name, version, cats, category, None,
                                     "Entry '%s' not found in %s." % (ident, category))
                return self._send(404, body, cookie=cookie)
            tc = urllib.parse.parse_qs(split.query).get("timecode", [None])[0]
            seek = int(tc) if tc is not None and re.fullmatch(r"[0-9]+", tc, re.ASCII) else None
            self._send(200, self._detail(name, version, category, entry, seek), cookie=cookie)

        def _send_file(self, path, mime):
            size = os.path.getsize(path)
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(size))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command == "HEAD":
                return
            with open(path, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)

        def _static(self, raw_parts):
            # raw_parts are still percent-encoded path segments after "vault"
            if len(raw_parts) != 3:
                return self._error(404, "Not found")
            name, kind, target = [urllib.parse.unquote(p) for p in raw_parts]
            if not (_valid_vault_name(name) and os.path.isdir(name)):
                return self._redirect("/?missing=%s" % _qname(name))
            if kind not in ("media", "preview"):
                return self._error(404, "Not found")
            if not _safe_component(target):
                return self._error(403, "Forbidden")
            if kind == "media":
                path = _contained_file(os.path.join(name, "media"), target)
                if path is None or target.endswith(PART_SUFFIX):
                    return self._error(404, "Media file not found")
                return self._send_file(path, guess_mime(path, "application/octet-stream"))
            directory = os.path.join(name, "previews")
            found = _matching_asset(directory, target)
            if found is None:
                return self._error(404, "Preview image not found")
            path = _contained_file(directory, found)
            return self._send_file(path, guess_mime(path, "image/jpeg"))

        # -- pages
        def _landing(self, query):
            msgs = []
            for n in query.get("missing", []):
                msgs.append("Vault '%s' not found." % n)
            for n in query.get("invalid", []):
                msgs.append("Vault '%s' is invalid or unreadable." % n)
            body = ["<h1>mvault viewer</h1>"]
            for m in msgs:
                body.append('<p class="msg">%s</p>' % _esc(m))
            body.append('<form method="post" action="/">'
                        '<label>Vault name <input type="text" name="catalog"></label> '
                        '<button type="submit">Open</button></form>')
            recent = _read_recent(self.headers.get("Cookie"))
            items = []
            for n in recent:
                try:
                    version, _ = viewer_load(n)
                except MvaultError:
                    continue
                href = "/catalog/%s/%s" % (_qname(n), viewer_categories(version)[0])
                items.append('<li><a href="%s">%s</a></li>' % (_esc(href), _esc(n)))
            if items:
                body.append("<h2>Recent vaults</h2>\n<ul>\n%s\n</ul>" % "\n".join(items))
            self._send(200, _page("mvault", "\n".join(body)))

        def _detail(self, name, version, category, entry, seek=None):
            qn = _qname(name)
            ident = entry["id"]
            catalog, _ = _read_catalog(name)
            if version == 1:
                src = V1_SOURCE_PREFIX + catalog["source_id"]
            else:
                src = catalog["source"]
            link = viewer_source_link(src, ident)
            title = _latest(entry.get("title"), version)
            if title is None:
                title = ident
            desc = _latest(entry.get("description"), version)
            removed = version == 3 and _latest(entry.get("removed"), version) is True
            back = "/catalog/%s/%s" % (qn, category)
            body = ['<p><a href="/">Home</a> | <a href="%s">Back to %s / %s</a></p>'
                    % (_esc(back), _esc(name), _esc(category)),
                    '<h1 class="title">%s</h1>' % _esc(title)]
            if removed:
                body.append('<p class="msg">[removed from source]</p>')
            body.append('<p class="description">%s</p>' % _esc(desc))
            body.append("<dl>")
            body.append("<dt>ID</dt><dd>%s</dd>" % _esc(ident))
            body.append("<dt>Published</dt><dd>%s</dd>" % _esc(entry.get("published")))
            body.append("<dt>Dimensions</dt><dd>%s &times; %s</dd>"
                        % (_esc(entry.get("width")), _esc(entry.get("height"))))
            body.append('<dt>Source</dt><dd><a href="%s">%s</a></dd>'
                        % (_esc(link), _esc(link)))
            body.append("</dl>")
            media = _matching_asset(os.path.join(name, "media"), ident)
            if media is not None:
                murl = "/vault/%s/media/%s" % (qn, urllib.parse.quote(media, safe=""))
                mime = guess_mime(media, "video/mp4")
                tag = "audio" if mime.startswith("audio/") else "video"
                src = murl if seek is None else "%s#t=%d" % (murl, seek)
                start = "" if seek is None else ' data-timecode="%d"' % seek
                body.append('<%s id="player" controls preload="metadata" src="%s"%s></%s>'
                            % (tag, _esc(src), start, tag))
                if seek is not None:
                    body.append('<script>(function(){var p=document.getElementById("player");'
                                'var t=%d;function go(){try{p.currentTime=t;}catch(e){}}'
                                'if(p.readyState>=1){go();}else{'
                                'p.addEventListener("loadedmetadata",go);}})();</script>' % seek)
                body.append('<p><a href="%s">Download media</a></p>' % _esc(murl))
            else:
                body.append('<p class="nodl">Media not downloaded.</p>')
                if _matching_asset(os.path.join(name, "previews"), ident) is not None:
                    purl = "/vault/%s/preview/%s" % (qn, urllib.parse.quote(ident, safe=""))
                    body.append('<img alt="preview" src="%s">' % _esc(purl))
            if seek is not None:
                body.append('<p class="seek">Starting at %s (%d s)</p>'
                            % (_esc(format_timecode(seek)), seek))
            anns = entry.get("annotations") if version == 3 else None
            body.append("<h2>Annotations</h2>")
            items = []
            for a in anns if isinstance(anns, list) else []:
                if not isinstance(a, dict):
                    continue
                tcv = a.get("timecode")
                tcs = tcv if _is_int(tcv) else 0
                href = "/catalog/%s/%s/%s?timecode=%d" % (qn, _qname(category), _qname(ident),
                                                          tcs)
                item = ('<li class="annotation" id="annotation-%s" data-id="%s">'
                        '<a class="timecode" href="%s">%s</a> '
                        '<strong class="annotation-title">%s</strong>'
                        % (_esc(a.get("id")), _esc(a.get("id")), _esc(href),
                           _esc(format_timecode(tcs)), _esc(a.get("title"))))
                if a.get("body") is not None:
                    item += '<div class="annotation-body">%s</div>' % _esc(a.get("body"))
                items.append(item + "</li>")
            if items:
                body.append('<ul class="annotations">\n%s\n</ul>' % "\n".join(items))
            else:
                body.append('<p class="no-annotations">No annotations.</p>')
            charts = {}
            for field in ("views", "likes"):
                points = chart_points(entry.get(field), version)
                charts[field] = [[ts, v] for ts, v in points]
                body.append("<h2>%s</h2>%s" % (field.capitalize(), _svg_chart(points)))
            data = json.dumps(charts, ensure_ascii=False).replace("<", "\\u003c") \
                .replace(">", "\\u003e").replace("&", "\\u0026")
            body.append('<script type="application/json" id="chart-data">%s</script>' % data)
            return _page("%s / %s / %s" % (name, category, title), "\n".join(body))

        def _listing(self, name, version, cats, category, highlight, message=None):
            qn = _qname(name)
            body = ['<p><a href="/">Home</a></p>',
                    "<h1>%s &mdash; %s</h1>" % (_esc(name), _esc(category))]
            nav = []
            for c in viewer_categories(version):
                if c == category:
                    nav.append("<strong>%s</strong>" % _esc(c))
                else:
                    nav.append('<a href="/catalog/%s/%s">%s</a>' % (qn, c, _esc(c)))
            body.append("<p>%s</p>" % " | ".join(nav))
            if message:
                body.append('<p class="msg">%s</p>' % _esc(message))
            media = _media_files(name)
            rows = []
            for e in cats[category]:
                ident = e["id"]
                title = _latest(e.get("title"), version)
                if title is None:
                    title = ident
                downloaded = any(ident in f for f in media)
                removed = version == 3 and _latest(e.get("removed"), version) is True
                classes = ["entry", "downloaded" if downloaded else "not-downloaded"]
                if removed:
                    classes.append("removed")
                if highlight == ident:
                    classes.append("highlight")
                state = ('<span class="dl">[downloaded]</span>' if downloaded
                         else '<span class="nodl">[not downloaded]</span>')
                if removed:
                    state += ' <span class="rm">[removed]</span>'
                href = "/catalog/%s/%s/%s" % (qn, category, _qname(ident))
                rows.append('<li class="%s" id="entry-%s"><a href="%s">%s</a> %s</li>'
                            % (" ".join(classes), _esc(ident), _esc(href), _esc(title), state))
            if rows:
                body.append("<ul>\n%s\n</ul>" % "\n".join(rows))
            else:
                body.append("<p>No entries.</p>")
            return _page("%s / %s" % (name, category), "\n".join(body))

    return Handler


def _open_browser(url):
    import shlex
    import subprocess
    import webbrowser
    cmdline = os.environ.get("BROWSER")
    if cmdline:
        for cmd in cmdline.split(os.pathsep):
            cmd = cmd.strip()
            if not cmd:
                continue
            try:
                args = shlex.split(cmd)
                if any("%s" in a for a in args):
                    args = [a.replace("%s", url) for a in args]
                else:
                    args.append(url)
                subprocess.Popen(args, stdin=subprocess.DEVNULL)
                return
            except (OSError, ValueError):
                continue
    try:
        webbrowser.open(url)
    except Exception:
        pass


def cmd_serve(args):
    import threading
    from http.server import ThreadingHTTPServer
    try:
        server = ThreadingHTTPServer((args.host, args.port), make_handler())
    except OSError as exc:
        raise MvaultError("cannot listen on %s:%d: %s" % (args.host, args.port, exc))
    server.daemon_threads = True
    host = args.host
    if host in ("", "0.0.0.0", "::"):
        host = "127.0.0.1"
    if ":" in host:
        host = "[%s]" % host
    base = "http://%s:%d" % (host, server.server_address[1])
    path = "/"
    if args.name is not None:
        try:
            version, _ = viewer_load(args.name)
            path = "/catalog/%s/%s" % (_qname(args.name), viewer_categories(version)[0])
        except MvaultError:
            path = "/catalog/%s" % _qname(args.name)
    sys.stdout.write("Serving mvault viewer at %s/ (Ctrl+C to stop)\n" % base)
    sys.stdout.flush()
    threading.Thread(target=_open_browser, args=(base + path,), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _port(text):
    if not re.fullmatch(r"[0-9]+", text or "") or not 0 <= int(text) <= 65535:
        raise argparse.ArgumentTypeError("invalid port %r" % text)
    return int(text)


def _limit(text):
    if not re.fullmatch(r"[0-9]+", text or ""):
        raise argparse.ArgumentTypeError("invalid limit %r: expected a non-negative integer"
                                          % text)
    return int(text)


def _format(text):
    if not text or "/" in text or "\\" in text or text.startswith(".") \
            or any(c.isspace() for c in text):
        raise argparse.ArgumentTypeError("invalid format %r" % text)
    return text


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
    for cat in CATEGORIES:
        p_sync.add_argument("--" + cat, type=_limit, default=None, metavar="<n>",
                            help="maximum number of %s media downloads" % cat[:-1])
    p_sync.add_argument("--skip-metadata", action="store_true",
                        help="skip source fetch and metadata update")
    p_sync.add_argument("--skip-download", action="store_true",
                        help="skip media and preview downloads")
    p_sync.add_argument("--format", type=_format, default=None, metavar="<str>",
                        help="override media download format and extension")
    p_sync.set_defaults(func=cmd_sync)
    p_mig = sub.add_parser("migrate", help="convert a legacy vault catalog to the current version")
    p_mig.add_argument("name", help="vault directory name")
    p_mig.set_defaults(func=cmd_migrate)
    p_dig = sub.add_parser("digest", help="summarize notable changes from tracked-field history")
    p_dig.add_argument("name", help="vault directory name")
    p_dig.set_defaults(func=cmd_digest)
    p_srv = sub.add_parser("serve", help="start the local browser viewer")
    p_srv.add_argument("name", nargs="?", default=None, help="vault directory name to open")
    p_srv.add_argument("--host", default=DEFAULT_HOST, metavar="<host>",
                       help="bind host (default %s)" % DEFAULT_HOST)
    p_srv.add_argument("--port", type=_port, default=DEFAULT_PORT, metavar="<port>",
                       help="bind port (default %d)" % DEFAULT_PORT)
    p_srv.set_defaults(func=cmd_serve)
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
