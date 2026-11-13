#!/usr/bin/env python3
"""mvault: local vaults for media-platform metadata with tracked-field history."""

import argparse
import http.client
import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.parse
import urllib.error
import urllib.request
import mimetypes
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


V1_SOURCE_PREFIX = "https://media.example.com/channel/"
LEGACY_TRACKED = SOURCE_TRACKED


def read_catalog_raw(name):
    """Read and version-check catalog.json; return (data, version)."""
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
    if "version" not in data:
        raise MvaultError(f"vault '{name}' is invalid: catalog version is missing")
    version = data["version"]
    if type(version) is not int:
        raise MvaultError(f"vault '{name}' is invalid: catalog version is not an integer")
    if version > VERSION:
        raise MvaultError(
            f"vault '{name}' has unsupported catalog version {version} "
            f"(newest supported version is {VERSION})")
    if version < 1:
        raise MvaultError(f"vault '{name}' has unsupported catalog version {version}")
    return data, version


def _validate_v3(name, data):
    if not isinstance(data.get("source"), str):
        raise MvaultError(f"vault '{name}' is invalid: missing source URL")
    for cat in CATEGORIES:
        if not isinstance(data.get(cat), list):
            raise MvaultError(f"vault '{name}' is invalid: missing '{cat}' array")
        for entry in data[cat]:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                raise MvaultError(f"vault '{name}' is invalid: malformed entry in '{cat}'")


def _epoch_key_to_iso(key):
    if not isinstance(key, str) or not re.fullmatch(r"\s*-?\d+\s*", key):
        raise ValueError(f"invalid UNIX-epoch history key {key!r}")
    dt = datetime(1970, 1, 1) + timedelta(seconds=int(key))
    return fmt_dt(dt)


def _migrate_entry(name, where, entry, version, mig_ts):
    if not isinstance(entry, dict):
        raise MvaultError(f"vault '{name}' is invalid: {where} is not an object")
    if not isinstance(entry.get("id"), str):
        raise MvaultError(f"vault '{name}' is invalid: {where} has no string 'id'")
    new = {}
    for field, value in entry.items():
        if field in LEGACY_TRACKED:
            if not isinstance(value, dict):
                raise MvaultError(
                    f"vault '{name}' is invalid: {where} field '{field}' is not a "
                    f"history object")
            items = []
            for key, val in value.items():
                try:
                    if version == 1:
                        iso = _epoch_key_to_iso(key)
                    else:
                        parse_datetime(key)
                        iso = key
                except (ValueError, TypeError, OverflowError):
                    raise MvaultError(
                        f"vault '{name}' is invalid: {where} field '{field}' has "
                        f"invalid history key {key!r}")
                items.append((iso, val))
            if version == 1:
                items.sort(key=lambda kv: kv[0])
            new[field] = dict(items)
        else:
            new[field] = value
    if "published" in new and not isinstance(new["published"], str):
        raise MvaultError(f"vault '{name}' is invalid: {where} has invalid 'published'")
    for field in ("width", "height"):
        if field in new and not _type_ok(new[field], "int"):
            raise MvaultError(f"vault '{name}' is invalid: {where} has invalid '{field}'")
    new["removed"] = {mig_ts: False}
    new["annotations"] = []
    return new


def migrate_catalog(name, data, version, mig_ts=None):
    """Convert a v1/v2 catalog dict into a new v3 catalog dict (in memory)."""
    if mig_ts is None:
        mig_ts = fmt_dt(datetime.now().replace(microsecond=0))
    if version == 1:
        source_id = data.get("source_id")
        if not isinstance(source_id, str):
            raise MvaultError(f"vault '{name}' is invalid: missing 'source_id'")
        entries = data.get("entries")
        if not isinstance(entries, list):
            raise MvaultError(f"vault '{name}' is invalid: missing 'entries' array")
        out = {"version": VERSION, "source": V1_SOURCE_PREFIX + source_id}
        out["episodes"] = [
            _migrate_entry(name, f"entries[{i}]", e, 1, mig_ts)
            for i, e in enumerate(entries)]
        out["streams"] = []
        out["clips"] = []
    elif version == 2:
        if not isinstance(data.get("source"), str):
            raise MvaultError(f"vault '{name}' is invalid: missing source URL")
        out = {"version": VERSION, "source": data["source"]}
        for cat in CATEGORIES:
            items = data.get(cat)
            if not isinstance(items, list):
                raise MvaultError(f"vault '{name}' is invalid: missing '{cat}' array")
            out[cat] = [
                _migrate_entry(name, f"{cat}[{i}]", e, 2, mig_ts)
                for i, e in enumerate(items)]
    else:
        raise MvaultError(f"vault '{name}' has unsupported catalog version {version}")
    for key, value in data.items():
        if key not in out and key not in ("source_id", "entries"):
            out[key] = value
    return out


def load_catalog_versioned(name):
    """Load any supported catalog version; return (v3 catalog, original version)."""
    data, version = read_catalog_raw(name)
    if version == VERSION:
        _validate_v3(name, data)
        return data, version
    return migrate_catalog(name, data, version), version


def load_catalog(name):
    """Load a vault catalog as an in-memory v3 structure (never writes)."""
    return load_catalog_versioned(name)[0]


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
        try:
            shutil.copyfile(path, os.path.join(name, "catalog.bak"))
        except OSError as exc:
            raise MvaultError(f"failed to write backup for vault '{name}': {exc}")
    try:
        write_json_atomic(path, data)
    except OSError as exc:
        raise MvaultError(f"failed to write catalog for vault '{name}': {exc}")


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


def apply_sync(catalog, source, ts, changes=None):
    """Merge source metadata into catalog; return (added, removed, updated) counts.

    If ``changes`` is a list, (kind, category, entry) tuples are appended to it."""
    if changes is None:
        changes = []
    added = removed_count = updated = 0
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
                added += 1
                changes.append(("added", cat, entry))
                continue
            changed = False
            for field in SOURCE_TRACKED:
                hist = entry.get(field)
                if not isinstance(hist, dict):
                    hist = {}
                    entry[field] = hist
                if not hist or current_value(hist) != item[field] or \
                        type(current_value(hist)) is not type(item[field]):
                    hist[ts] = item[field]
                    changed = True
            removed = entry.get("removed")
            if not isinstance(removed, dict):
                removed = {}
                entry["removed"] = removed
            if not removed or current_value(removed) is not False:
                if removed and current_value(removed) is True:
                    changed = True
                removed[ts] = False
            if changed:
                updated += 1
                changes.append(("updated", cat, entry))
        for eid, entry in existing.items():
            if eid in seen:
                continue
            removed = entry.get("removed")
            if not isinstance(removed, dict):
                removed = {}
                entry["removed"] = removed
            if current_value(removed) is not True:
                removed[ts] = True
                removed_count += 1
                changes.append(("removed", cat, entry))
        sort_entries(catalog[cat])
    return added, removed_count, updated


# ---------------------------------------------------------------- downloads

PARTIAL_SUFFIXES = (".part", ".partial", ".tmp", ".download", ".crdownload")
PARTIAL_PREFIX = ".mvault-partial-"
CONTENT_TYPE_EXT = {
    "video/mp4": "mp4",
    "video/webm": "webm",
    "video/x-matroska": "mkv",
    "video/quicktime": "mov",
    "video/x-msvideo": "avi",
    "video/mpeg": "mpeg",
    "video/mp2t": "ts",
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
    "image/svg+xml": "svg",
    "text/plain": "txt",
    "text/html": "html",
    "application/json": "json",
    "application/octet-stream": "bin",
}
DOWNLOAD_ATTEMPTS = 3
RETRY_DELAY = 0.5


class TransientDownloadError(Exception):
    pass


class PermanentDownloadError(Exception):
    pass


def non_negative_int(text):
    if not re.fullmatch(r"\+?\d+", text.strip() if isinstance(text, str) else ""):
        raise argparse.ArgumentTypeError(f"invalid non-negative integer: {text!r}")
    return int(text)


def ext_from_content_type(content_type):
    if not content_type:
        return "bin"
    mime = content_type.split(";", 1)[0].strip().lower()
    if not mime:
        return "bin"
    if mime in CONTENT_TYPE_EXT:
        return CONTENT_TYPE_EXT[mime]
    guessed = mimetypes.guess_extension(mime)
    if guessed:
        return guessed.lstrip(".")
    sub = mime.split("/", 1)[-1]
    sub = sub.split("+", 1)[0]
    if sub.startswith("x-"):
        sub = sub[2:]
    sub = re.sub(r"[^a-z0-9]", "", sub)
    return sub or "bin"


def _is_partial(fname):
    return fname.startswith(PARTIAL_PREFIX) or fname.lower().endswith(PARTIAL_SUFFIXES)


def find_local_file(directory, entry_id):
    """Return the name of a completed file for entry_id in directory, or None."""
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return None
    for fname in names:
        if _is_partial(fname):
            continue
        if fname == entry_id or fname.startswith(entry_id + "."):
            path = os.path.join(directory, fname)
            if os.path.isfile(path):
                return fname
    return None


def _cleanup_partials(directory, entry_id):
    try:
        names = os.listdir(directory)
    except OSError:
        return
    for fname in names:
        if not _is_partial(fname):
            continue
        if entry_id in fname:
            try:
                os.unlink(os.path.join(directory, fname))
            except OSError:
                pass


def _fetch_once(url, directory, entry_id):
    """Download url into a partial file; return (partial_path, content_type)."""
    try:
        req = urllib.request.Request(url, method="GET")
        resp = urllib.request.urlopen(req, timeout=60)
    except urllib.error.HTTPError as exc:
        code = exc.code
        try:
            exc.close()
        except Exception:
            pass
        if code >= 500 or code in (408, 425, 429):
            raise TransientDownloadError(f"HTTP {code}")
        raise PermanentDownloadError(f"HTTP {code}")
    except urllib.error.URLError as exc:
        raise TransientDownloadError(str(exc.reason))
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise TransientDownloadError(str(exc) or type(exc).__name__)
    fd, tmp = tempfile.mkstemp(prefix=PARTIAL_PREFIX + entry_id + "-", suffix=".part",
                               dir=directory)
    try:
        with resp, os.fdopen(fd, "wb") as out:
            content_type = resp.headers.get("Content-Type", "")
            expected = resp.headers.get("Content-Length")
            total = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                out.write(chunk)
                total += len(chunk)
            out.flush()
            os.fsync(out.fileno())
        if expected is not None and expected.strip().isdigit() and int(expected) != total:
            raise TransientDownloadError(
                f"incomplete download ({total} of {expected} bytes)")
        return tmp, content_type
    except BaseException as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        if isinstance(exc, (OSError, ValueError, http.client.HTTPException)):
            raise TransientDownloadError(str(exc) or type(exc).__name__)
        raise


def download_file(url, directory, entry_id, ext=None):
    """Download url to directory/<entry_id>.<ext>. Raise *DownloadError on failure."""
    last = None
    for attempt in range(DOWNLOAD_ATTEMPTS):
        if attempt:
            time.sleep(RETRY_DELAY * attempt)
        try:
            tmp, content_type = _fetch_once(url, directory, entry_id)
        except TransientDownloadError as exc:
            last = exc
            continue
        final_ext = ext if ext is not None else ext_from_content_type(content_type)
        final = os.path.join(directory, f"{entry_id}.{final_ext}")
        try:
            os.replace(tmp, final)
        except OSError as exc:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise PermanentDownloadError(f"cannot write {final}: {exc}")
        return final
    raise TransientDownloadError(f"{last} (gave up after {DOWNLOAD_ATTEMPTS} attempts)")


def _asset_url(source, kind, entry_id, fmt=None):
    base = source.rstrip("/")
    quoted = urllib.parse.quote(entry_id, safe="")
    url = f"{base}/{kind}/{quoted}"
    if fmt is not None:
        url += "." + urllib.parse.quote(fmt, safe="")
    return url


def _warn(msg):
    print(f"mvault: warning: {msg}", file=sys.stderr)


def _safe_id(entry_id):
    return bool(entry_id) and "/" not in entry_id and "\\" not in entry_id \
        and entry_id not in (".", "..") and "\0" not in entry_id


def run_downloads(name, catalog, limits, fmt):
    media_dir = os.path.join(name, "media")
    preview_dir = os.path.join(name, "previews")
    try:
        os.makedirs(media_dir, exist_ok=True)
        os.makedirs(preview_dir, exist_ok=True)
    except OSError as exc:
        raise MvaultError(f"cannot create download directories for vault '{name}': {exc}")
    source = catalog["source"]
    for cat in CATEGORIES:
        limit = limits.get(cat)
        selected = []
        for entry in catalog[cat]:
            eid = entry.get("id")
            if not isinstance(eid, str) or not _safe_id(eid):
                continue
            if find_local_file(media_dir, eid) is None:
                selected.append(eid)
        if limit is not None:
            selected = selected[:limit]
        for eid in selected:
            _cleanup_partials(media_dir, eid)
            url = _asset_url(source, "media", eid, fmt)
            try:
                download_file(url, media_dir, eid, fmt)
            except (TransientDownloadError, PermanentDownloadError) as exc:
                _warn(f"skipped media download for {cat[:-1]} '{eid}' from {url}: {exc}")
        for entry in catalog[cat]:
            eid = entry.get("id")
            if not isinstance(eid, str) or not _safe_id(eid):
                continue
            if find_local_file(preview_dir, eid) is not None:
                continue
            _cleanup_partials(preview_dir, eid)
            url = _asset_url(source, "preview", eid)
            try:
                download_file(url, preview_dir, eid)
            except (TransientDownloadError, PermanentDownloadError) as exc:
                _warn(f"skipped preview download for {cat[:-1]} '{eid}' from {url}: {exc}")


# ---------------------------------------------------------------- digest

DIGEST_TRACKED = SOURCE_TRACKED


def _v1_key(key):
    try:
        return (0, int(str(key).strip()), str(key))
    except ValueError:
        return (-1, 0, str(key))


def _ordered_values(history, version):
    if not isinstance(history, dict) or not history:
        return []
    if version == 1:
        keys = sorted(history.keys(), key=_v1_key)
    else:
        keys = sorted(history.keys())
    return [history[k] for k in keys]


def _values_differ(a, b):
    return a != b or type(a) is not type(b)


def classify_entry(entry, version):
    """Return (group, detail) where group in removed/added/updated or None."""
    tracked = list(DIGEST_TRACKED)
    if version >= 3:
        tracked.append("removed")
    hists = {f: _ordered_values(entry.get(f), version) for f in tracked if f in entry}
    if version >= 3:
        rem = hists.get("removed", [])
        if rem and rem[-1] is True and (len(rem) < 2 or rem[-2] is False):
            return "removed", []
    if not any(len(v) >= 2 for v in hists.values()):
        return "added", []
    changed = []
    reappeared = False
    for field in tracked:
        vals = hists.get(field, [])
        if len(vals) >= 2 and _values_differ(vals[-1], vals[-2]):
            if field == "removed":
                if vals[-1] is False and vals[-2] is True:
                    reappeared = True
            else:
                changed.append(field)
    if reappeared:
        changed.append("reappeared")
    if changed:
        return "updated", changed
    return None, []


def _entry_title(entry, version):
    vals = _ordered_values(entry.get("title"), version)
    if vals and vals[-1] is not None:
        return str(vals[-1])
    return str(entry.get("id", ""))


def cmd_digest(args):
    name = args.name
    data, version = read_catalog_raw(name)
    if version == 1:
        source_id = data.get("source_id")
        if not isinstance(source_id, str):
            raise MvaultError(f"vault '{name}' is invalid: missing 'source_id'")
        source = V1_SOURCE_PREFIX + source_id
        entries = data.get("entries")
        if not isinstance(entries, list):
            raise MvaultError(f"vault '{name}' is invalid: missing 'entries' array")
        groups = [("Entries", entries)]
    else:
        source = data.get("source")
        if not isinstance(source, str):
            raise MvaultError(f"vault '{name}' is invalid: missing source URL")
        groups = []
        for cat in CATEGORIES:
            items = data.get(cat)
            if not isinstance(items, list):
                raise MvaultError(f"vault '{name}' is invalid: missing '{cat}' array")
            groups.append((cat.capitalize(), items))
    group_order = (("removed", "Removed"), ("added", "Added"), ("updated", "Updated"))
    if version < 3:
        group_order = group_order[1:]
    lines = []
    total = 0
    for label, items in groups:
        buckets = {g: [] for g, _ in group_order}
        for entry in items:
            if not isinstance(entry, dict):
                continue
            group, detail = classify_entry(entry, version)
            if group is None or group not in buckets:
                continue
            text = _entry_title(entry, version)
            if detail:
                text += " (" + ", ".join(detail) + ")"
            cat = "entries" if version == 1 else label.lower()
            text += " " + viewer_link(name, cat, str(entry.get("id", "")))
            buckets[group].append(text)
        if not any(buckets.values()):
            continue
        if lines:
            lines.append("")
        lines.append(f"{label}:")
        for group, glabel in group_order:
            if not buckets[group]:
                continue
            lines.append(f"  {glabel} ({len(buckets[group])}):")
            for text in buckets[group]:
                lines.append(f"    - {text}")
                total += 1
    if not lines:
        lines.append("No notable changes found.")
    lines.append("")
    generated = datetime.now(timezone.utc).replace(microsecond=0).strftime(DT_FMT) + "Z"
    lines.append(f"Digest of vault '{name}' (catalog version {version}, {total} notable "
                 f"changes) from {source} generated {generated}")
    print("\n".join(lines))
    return 0

# ---------------------------------------------------------------- annotations

class AnnotationError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


TIMECODE_RE = re.compile(r"\d+(?::\d+){0,2}")


def parse_timecode(value):
    """Parse SS, MM:SS or HH:MM:SS into whole seconds; raise ValueError if invalid."""
    if isinstance(value, bool):
        raise ValueError("invalid timecode")
    if isinstance(value, int):
        if value < 0:
            raise ValueError("invalid timecode")
        return value
    if not isinstance(value, str) or not TIMECODE_RE.fullmatch(value):
        raise ValueError("invalid timecode")
    total = 0
    for part in value.split(":"):
        total = total * 60 + int(part)
    return total


def format_timecode(seconds):
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _next_annotation_id(annotations):
    used = {str(a.get("id")) for a in annotations if isinstance(a, dict)}
    n = 1
    for a in annotations:
        if isinstance(a, dict):
            m = re.fullmatch(r"(\d+)", str(a.get("id", "")))
            if m:
                n = max(n, int(m.group(1)) + 1)
    while str(n) in used:
        n += 1
    return str(n)


def _find_annotation(annotations, ann_id):
    for i, a in enumerate(annotations):
        if isinstance(a, dict) and str(a.get("id")) == ann_id:
            return i
    return None


def _validate_annotation_body(method, raw):
    try:
        payload = json.loads(raw.decode("utf-8")) if raw.strip() else None
    except (UnicodeDecodeError, ValueError):
        raise AnnotationError(400, "malformed JSON request body")
    if not isinstance(payload, dict):
        raise AnnotationError(400, "malformed JSON request body: expected a JSON object")
    if method == "POST":
        for field in ("title", "timecode"):
            if field not in payload or payload[field] is None:
                raise AnnotationError(400, f"missing required field: {field}")
        if not isinstance(payload["title"], str):
            raise AnnotationError(400, "invalid field: title must be a string")
        body = payload.get("body")
        if body is not None and not isinstance(body, str):
            raise AnnotationError(400, "invalid field: body must be a string or null")
        try:
            seconds = parse_timecode(payload["timecode"])
        except ValueError:
            raise AnnotationError(
                400, f"invalid timecode format {payload['timecode']!r}: expected SS, "
                     f"MM:SS or HH:MM:SS with non-negative integer components")
        return {"title": payload["title"], "timecode": seconds, "body": body}
    if "id" not in payload or payload["id"] is None:
        raise AnnotationError(400, "missing required field: id")
    if isinstance(payload["id"], bool) or not isinstance(payload["id"], (str, int)):
        raise AnnotationError(400, "invalid field: id must be a string")
    out = {"id": str(payload["id"])}
    if method == "PATCH":
        if "title" not in payload and "body" not in payload:
            raise AnnotationError(400, "missing field: at least one of title or body "
                                       "is required")
        if "title" in payload:
            if not isinstance(payload["title"], str):
                raise AnnotationError(400, "invalid field: title must be a string")
            out["title"] = payload["title"]
        if "body" in payload:
            if payload["body"] is not None and not isinstance(payload["body"], str):
                raise AnnotationError(400, "invalid field: body must be a string or null")
            out["body"] = payload["body"]
    return out


def apply_annotation_request(name, category, entry_id, method, raw):
    """Apply an annotation mutation; return (status, redirect location)."""
    if method not in ("POST", "PATCH", "DELETE"):
        raise AnnotationError(405, "Method not allowed")
    if not name or name in (".", "..") or "\0" in name:
        raise AnnotationError(404, f"vault '{name}' does not exist")
    try:
        data, version = read_catalog_raw(name)
    except MvaultError as exc:
        raise AnnotationError(404, str(exc))
    cats = view_categories(version)
    if category not in cats or not isinstance(data.get(category), list):
        raise AnnotationError(404, f"category '{category}' not found in vault '{name}'")
    index = next((i for i, e in enumerate(data[category])
                  if isinstance(e, dict) and e.get("id") == entry_id), None)
    if index is None:
        raise AnnotationError(404, f"Entry '{entry_id}' not found in {category} "
                                   f"of vault '{name}'")
    fields = _validate_annotation_body(method, raw)

    if version == VERSION:
        try:
            _validate_v3(name, data)
        except MvaultError as exc:
            raise AnnotationError(500, str(exc))
        catalog, new_cat, entry = data, category, data[category][index]
    else:
        try:
            catalog = migrate_catalog(name, data, version)
        except MvaultError as exc:
            raise AnnotationError(500, f"automatic migration to version {VERSION} "
                                       f"failed: {exc}")
        except Exception as exc:  # defensive: never leak tracebacks
            raise AnnotationError(500, f"automatic migration to version {VERSION} "
                                       f"failed: {type(exc).__name__}")
        new_cat = "episodes" if version == 1 else category
        # migration preserves entry order, so map by original position
        entry = catalog[new_cat][index]

    annotations = entry.get("annotations")
    if not isinstance(annotations, list):
        annotations = []
        entry["annotations"] = annotations
    location = f"/catalog/{_q(name)}/{_q(new_cat)}/{_q(entry_id)}"
    if method == "POST":
        annotations.append({
            "id": _next_annotation_id(annotations),
            "timecode": fields["timecode"],
            "title": fields["title"],
            "body": fields["body"],
        })
        location += f"?timecode={fields['timecode']}"
    else:
        pos = _find_annotation(annotations, fields["id"])
        if pos is None:
            raise AnnotationError(404, f"annotation '{fields['id']}' not found for entry "
                                       f"'{entry_id}'")
        if method == "PATCH":
            for key in ("title", "body"):
                if key in fields:
                    annotations[pos][key] = fields[key]
        else:
            del annotations[pos]
    try:
        save_catalog(name, catalog)
    except MvaultError as exc:
        raise AnnotationError(500, str(exc))
    return 303, location


# ---------------------------------------------------------------- viewer

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8840
RECENT_COOKIE = "mvault_recent"
RECENT_MAX = 20
RECENT_MAX_AGE = 10 * 365 * 24 * 3600


def _q(value):
    return urllib.parse.quote(str(value), safe="")


def viewer_link(name, category, entry_id, host=DEFAULT_HOST, port=DEFAULT_PORT):
    return f"http://{host}:{port}/catalog/{_q(name)}/{_q(category)}/{_q(entry_id)}"


def view_categories(version):
    return ("entries",) if version == 1 else CATEGORIES


def default_category(version):
    return view_categories(version)[0]


def load_view(name):
    """Read a vault of any version without migrating; return (version, {cat: entries})."""
    if not name or name in (".", "..") or "\0" in name:
        raise MvaultError(f"vault '{name}' does not exist")
    data, version = read_catalog_raw(name)
    cats = {}
    for cat in view_categories(version):
        items = data.get(cat)
        if not isinstance(items, list):
            raise MvaultError(f"vault '{name}' is invalid: missing '{cat}' array")
        cats[cat] = [e for e in items if isinstance(e, dict)]
    return version, cats


def default_route(name, version):
    return f"/catalog/{_q(name)}/{default_category(version)}"


def _media_names(name):
    try:
        return [f for f in os.listdir(os.path.join(name, "media"))
                if os.path.isfile(os.path.join(name, "media", f))]
    except OSError:
        return []


def _latest(history, version):
    vals = _ordered_values(history, version)
    return vals[-1] if vals else None


def load_view_source(name, version):
    """Return the vault source URL used for building source-platform links."""
    data, _ = read_catalog_raw(name)
    if version == 1:
        sid = data.get("source_id")
        return V1_SOURCE_PREFIX + (sid if isinstance(sid, str) else "")
    src = data.get("source")
    return src if isinstance(src, str) else ""


def source_link(source, entry_id):
    return f"{source}/entry/{entry_id}"


def chart_points(history, version):
    """Return [(iso_timestamp, value)] in chronological order (oldest first)."""
    if not isinstance(history, dict) or not history:
        return []
    if version == 1:
        keys = sorted(history.keys(), key=_v1_key)
    else:
        keys = sorted(history.keys())
    out = []
    for k in keys:
        ts = str(k)
        if version == 1:
            try:
                ts = _epoch_key_to_iso(str(k).strip())
            except (ValueError, OverflowError):
                pass
        out.append((ts, history[k]))
    return out


def find_asset(directory, entry_id):
    """Find a saved file in directory whose filename contains entry_id."""
    if not entry_id:
        return None
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return None
    candidates = [f for f in names
                  if entry_id in f and not _is_partial(f)
                  and os.path.isfile(os.path.join(directory, f))]
    if not candidates:
        return None

    def rank(f):
        if f == entry_id:
            return 0
        if f.startswith(entry_id + "."):
            return 1
        if f.startswith(entry_id):
            return 2
        return 3
    candidates.sort(key=lambda f: (rank(f), len(f), f))
    return candidates[0]


EXT_CONTENT_TYPE = {}
for _ct, _ext in CONTENT_TYPE_EXT.items():
    EXT_CONTENT_TYPE.setdefault(_ext, _ct)
EXT_CONTENT_TYPE.update({"jpeg": "image/jpeg", "m4v": "video/mp4", "ogv": "video/ogg",
                         "oga": "audio/ogg", "opus": "audio/ogg", "aac": "audio/aac"})


def _sniff_image(path):
    try:
        with open(path, "rb") as f:
            head = f.read(16)
    except OSError:
        return None
    if head.startswith(b"\x89PNG"):
        return "image/png"
    if head.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def guess_mime(path, kind):
    ext = os.path.splitext(path)[1].lstrip(".").lower()
    ctype = EXT_CONTENT_TYPE.get(ext) or mimetypes.guess_type(path)[0]
    if kind == "preview":
        if ctype and ctype.startswith("image/"):
            return ctype
        return _sniff_image(path) or "image/jpeg"
    if ctype:
        return ctype
    return "application/octet-stream"


def _svg_chart(points):
    nums = [(i, v) for i, (_, v) in enumerate(points)
            if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if len(nums) < 2:
        return ""
    w, h, pad = 600, 200, 10
    n = max(len(points) - 1, 1)
    lo = min(v for _, v in nums)
    hi = max(v for _, v in nums)
    span = (hi - lo) or 1
    pts = " ".join(
        f"{pad + (w - 2 * pad) * i / n:.1f},{h - pad - (h - 2 * pad) * (v - lo) / span:.1f}"
        for i, v in nums)
    return (f"<svg class=\"chart\" width=\"{w}\" height=\"{h}\" viewBox=\"0 0 {w} {h}\" "
            f"xmlns=\"http://www.w3.org/2000/svg\"><rect width=\"{w}\" height=\"{h}\" "
            f"fill=\"#fafafa\" stroke=\"#ccc\"/><polyline fill=\"none\" stroke=\"#36f\" "
            f"stroke-width=\"2\" points=\"{pts}\"/></svg>")


def _json_script(obj):
    text = json.dumps(obj, ensure_ascii=False)
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


VIEW_CSS = """
body { font-family: sans-serif; margin: 2em; }
table { border-collapse: collapse; }
td, th { border: 1px solid #ccc; padding: 4px 8px; text-align: left; }
tr.downloaded td.state { color: #070; font-weight: bold; }
tr.not-downloaded td.state { color: #999; }
tr.removed { text-decoration: line-through; background: #fee; }
tr.highlight { outline: 3px solid #36f; background: #eef; }
.error { color: #b00; font-weight: bold; }
nav a { margin-right: 1em; }
nav a.current { font-weight: bold; }
"""


def _page(title, body):
    return ("<!DOCTYPE html>\n<html><head><meta charset=\"utf-8\">"
            f"<title>{html_escape(title)}</title><style>{VIEW_CSS}</style></head>"
            f"<body>{body}</body></html>\n")


def html_escape(text):
    import html
    return html.escape(str(text), quote=True)


def _read_recent(cookie_header):
    from http.cookies import SimpleCookie
    if not cookie_header:
        return []
    jar = SimpleCookie()
    try:
        jar.load(cookie_header)
    except Exception:
        return []
    morsel = jar.get(RECENT_COOKIE)
    if morsel is None:
        return []
    try:
        names = json.loads(urllib.parse.unquote(morsel.value))
    except ValueError:
        return []
    if not isinstance(names, list):
        return []
    out = []
    for n in names:
        if isinstance(n, str) and n and n not in out:
            out.append(n)
    return out[:RECENT_MAX]


def _recent_cookie(names):
    value = urllib.parse.quote(json.dumps(names[:RECENT_MAX], ensure_ascii=False), safe="")
    return (f"{RECENT_COOKIE}={value}; Max-Age={RECENT_MAX_AGE}; Path=/; "
            f"SameSite=Lax")


def _make_handler():
    from http.server import BaseHTTPRequestHandler

    class Handler(BaseHTTPRequestHandler):
        server_version = "mvault"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            sys.stderr.write("mvault: %s - %s\n" % (self.address_string(), fmt % args))

        # -------------------------------------------------- responses
        def _send(self, status, body=b"", ctype="text/html; charset=utf-8",
                  headers=None, head_only=False):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (headers or []):
                self.send_header(k, v)
            self.end_headers()
            if not head_only and body:
                self.wfile.write(body)

        def _redirect(self, location, headers=None):
            hdrs = [("Location", location)] + list(headers or [])
            body = _page("Redirect", f"<p><a href=\"{html_escape(location)}\">"
                                     f"{html_escape(location)}</a></p>")
            self._send(302 if self.command in ("GET", "HEAD") else 303, body,
                       headers=hdrs)

        def _error(self, status, message):
            body = _page(f"Error {status}",
                         f"<h1>Error {status}</h1><p class=\"error\">"
                         f"{html_escape(message)}</p><p><a href=\"/\">Home</a></p>")
            self._send(status, body)

        def _visit_headers(self, name):
            recent = [n for n in _read_recent(self.headers.get("Cookie")) if n != name]
            recent.insert(0, name)
            return [("Set-Cookie", _recent_cookie(recent))]

        # -------------------------------------------------- dispatch
        def _guard(self, fn):
            try:
                fn()
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception:
                try:
                    self._error(500, "Internal server error")
                except Exception:
                    pass

        def do_GET(self):
            self._guard(self._get)

        def do_POST(self):
            self._guard(self._post)

        def do_HEAD(self):
            self._guard(self._get)

        def do_PATCH(self):
            self._guard(self._annotate)

        def do_DELETE(self):
            self._guard(self._annotate)

        def _read_body(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            return self.rfile.read(length) if length > 0 else b""

        def _post(self):
            path = urllib.parse.urlsplit(self.path).path
            if path != "/" and path.strip("/").startswith("catalog/"):
                self._annotate()
                return
            raw = self._read_body()
            if path != "/":
                self._error(404, "Not found")
                return
            try:
                fields = urllib.parse.parse_qs(raw.decode("utf-8", "replace"),
                                               keep_blank_values=True)
            except Exception:
                fields = {}
            value = (fields.get("catalog") or [""])[0].strip()
            if value:
                self._redirect(f"/catalog/{_q(value)}")
            else:
                self._redirect("/")

        def _annotate(self):
            raw = self._read_body()
            parts = urllib.parse.urlsplit(self.path)
            segs = [urllib.parse.unquote(s) for s in parts.path.split("/") if s != ""]
            if len(segs) != 4 or segs[0] != "catalog":
                self._error(404 if self.command == "POST" else 405,
                            "Not found" if self.command == "POST"
                            else "Method not allowed")
                return
            name, category, entry_id = segs[1], segs[2], segs[3]
            try:
                status, location = apply_annotation_request(
                    name, category, entry_id, self.command, raw)
            except AnnotationError as exc:
                self._error(exc.status, str(exc))
                return
            self._redirect(location)

        def _get(self):
            parts = urllib.parse.urlsplit(self.path)
            segs = [urllib.parse.unquote(s) for s in parts.path.split("/") if s != ""]
            if not segs:
                self._landing(urllib.parse.parse_qs(parts.query))
                return
            if segs[0] == "vault":
                self._static(parts.path, segs)
                return
            if segs[0] != "catalog" or len(segs) < 2 or len(segs) > 4:
                self._error(404, "Not found")
                return
            name = segs[1]
            try:
                version, cats = load_view(name)
            except MvaultError as exc:
                msg = str(exc)
                self._redirect("/?" + urllib.parse.urlencode(
                    {"notfound": name, "message": msg}))
                return
            visit = self._visit_headers(name)
            if len(segs) == 2:
                self._redirect(default_route(name, version), visit)
                return
            category = segs[2]
            if category not in cats:
                self._redirect(default_route(name, version), visit)
                return
            selected = segs[3] if len(segs) == 4 else None
            if selected is not None:
                entry = next((e for e in cats[category] if e.get("id") == selected), None)
                if entry is None:
                    self._error(404, f"Entry '{selected}' not found in {category} "
                                     f"of vault '{name}'")
                    return
                body = self._detail(name, version, category, entry)
            else:
                body = self._listing(name, version, cats, category, None)
            self._send(200, body, headers=visit, head_only=self.command == "HEAD")

        # -------------------------------------------------- static files
        def _static(self, raw_path, segs):
            raw_segs = [s for s in raw_path.split("/") if s != ""]
            if len(segs) < 2:
                self._error(404, "Not found")
                return
            name = segs[1]
            bad = any(s in (".", "..") or "/" in s or "\\" in s or "\0" in s
                      for s in segs[1:]) or len(raw_segs) != len(segs)
            if bad:
                self._error(403, "Forbidden")
                return
            if len(segs) != 4 or segs[2] not in ("media", "preview"):
                self._error(404, "Not found")
                return
            try:
                load_view(name)
            except MvaultError as exc:
                self._redirect("/?" + urllib.parse.urlencode(
                    {"notfound": name, "message": str(exc)}))
                return
            kind, item = segs[2], segs[3]
            if kind == "media":
                directory = os.path.join(name, "media")
                fname = item
            else:
                directory = os.path.join(name, "previews")
                fname = find_asset(directory, item)
                if fname is None:
                    self._error(404, f"Preview for '{item}' not found")
                    return
            base = os.path.realpath(directory)
            path = os.path.realpath(os.path.join(directory, fname))
            if os.path.dirname(path) != base:
                self._error(403, "Forbidden")
                return
            if not os.path.isfile(path) or _is_partial(fname):
                self._error(404, "File not found")
                return
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError:
                self._error(404, "File not found")
                return
            self._send(200, data, ctype=guess_mime(path, kind),
                       head_only=self.command == "HEAD")

        # -------------------------------------------------- pages
        def _landing(self, query):
            out = ["<h1>mvault viewer</h1>"]
            nf = (query.get("notfound") or [None])[0]
            if nf is not None:
                msg = (query.get("message") or [""])[0]
                out.append(f"<p class=\"error\" id=\"vault-not-found\">Vault not found: "
                           f"'{html_escape(nf)}'"
                           + (f" ({html_escape(msg)})" if msg else "") + "</p>")
            out.append("<form method=\"post\" action=\"/\">"
                       "<label for=\"catalog\">Vault name:</label> "
                       "<input type=\"text\" id=\"catalog\" name=\"catalog\" "
                       "autofocus> <button type=\"submit\">Open</button></form>")
            items = []
            for n in _read_recent(self.headers.get("Cookie")):
                try:
                    version, _ = load_view(n)
                except MvaultError:
                    continue
                items.append(f"<li><a href=\"{html_escape(default_route(n, version))}\">"
                             f"{html_escape(n)}</a></li>")
            out.append("<h2>Recent vaults</h2>")
            if items:
                out.append("<ul id=\"recent\">" + "".join(items) + "</ul>")
            else:
                out.append("<p>No recently visited vaults.</p>")
            self._send(200, _page("mvault", "".join(out)),
                       head_only=self.command == "HEAD")

        def _listing(self, name, version, cats, category, selected):
            media = _media_names(name)
            out = [f"<p><a href=\"/\">Home</a></p><h1>Vault {html_escape(name)}</h1>"]
            nav = []
            for cat in cats:
                cls = " class=\"current\"" if cat == category else ""
                nav.append(f"<a{cls} href=\"/catalog/{_q(name)}/{cat}\">"
                           f"{html_escape(cat)}</a>")
            out.append("<nav>" + "".join(nav) + "</nav>")
            out.append(f"<h2>{html_escape(category.capitalize())}</h2>")
            entries = cats[category]
            if not entries:
                out.append("<p>No entries.</p>")
            else:
                head = "<tr><th>Title</th><th>ID</th><th>Downloaded</th>"
                if version >= 3:
                    head += "<th>Status</th>"
                out.append("<table>" + head + "</tr>")
                for entry in entries:
                    eid = str(entry.get("id", ""))
                    title = _latest(entry.get("title"), version)
                    title = eid if title is None else str(title)
                    downloaded = bool(eid) and any(eid in f for f in media)
                    classes = ["entry", "downloaded" if downloaded else "not-downloaded"]
                    status = ""
                    if version >= 3:
                        removed = _latest(entry.get("removed"), version) is True
                        classes.append("removed" if removed else "active")
                        status = f"<td class=\"status\">" \
                                 f"{'Removed' if removed else 'Active'}</td>"
                    if selected is not None and eid == selected:
                        classes.append("highlight")
                    href = f"/catalog/{_q(name)}/{_q(category)}/{_q(eid)}"
                    out.append(
                        f"<tr id=\"entry-{html_escape(eid)}\" class=\"{' '.join(classes)}\" "
                        f"data-id=\"{html_escape(eid)}\">"
                        f"<td class=\"title\"><a href=\"{html_escape(href)}\">"
                        f"{html_escape(title)}</a></td>"
                        f"<td class=\"id\">{html_escape(eid)}</td>"
                        f"<td class=\"state\">"
                        f"{'Downloaded' if downloaded else 'Not downloaded'}</td>"
                        f"{status}</tr>")
                out.append("</table>")
            return _page(f"{name} - {category}", "".join(out))

        def _detail(self, name, version, category, entry):
            eid = str(entry.get("id", ""))
            title = _latest(entry.get("title"), version)
            title_text = eid if title is None else str(title)
            desc = _latest(entry.get("description"), version)
            desc_text = "" if desc is None else str(desc)
            published = entry.get("published")
            width, height = entry.get("width"), entry.get("height")
            link = source_link(load_view_source(name, version), eid)
            back = f"/catalog/{_q(name)}/{_q(category)}"
            out = [f"<p><a href=\"/\">Home</a> <a id=\"back\" class=\"back\" "
                   f"href=\"{html_escape(back)}\">Back to {html_escape(name)} / "
                   f"{html_escape(category)}</a></p>"]
            out.append(f"<h1 class=\"title\" id=\"title\">{html_escape(title_text)}</h1>")
            if version >= 3 and _latest(entry.get("removed"), version) is True:
                out.append("<p class=\"removed-note\">This entry has been removed from "
                           "the source.</p>")
            out.append("<dl class=\"metadata\">")
            out.append(f"<dt>ID</dt><dd class=\"id\">{html_escape(eid)}</dd>")
            out.append(f"<dt>Published</dt><dd class=\"published\" id=\"published\">"
                       f"{html_escape('' if published is None else published)}</dd>")
            out.append(f"<dt>Dimensions</dt><dd class=\"dimensions\" id=\"dimensions\">"
                       f"<span class=\"width\">{html_escape('' if width is None else width)}"
                       f"</span> x <span class=\"height\">"
                       f"{html_escape('' if height is None else height)}</span></dd>")
            out.append(f"<dt>Source</dt><dd><a class=\"source-link\" id=\"source-link\" "
                       f"href=\"{html_escape(link)}\">{html_escape(link)}</a></dd>")
            out.append("</dl>")
            out.append(f"<div class=\"description\" id=\"description\" "
                       f"style=\"white-space: pre-wrap\">{html_escape(desc_text)}</div>")
            media_file = find_asset(os.path.join(name, "media"), eid)
            preview_file = find_asset(os.path.join(name, "previews"), eid)
            poster = ""
            if preview_file is not None:
                purl = f"/vault/{_q(name)}/preview/{_q(eid)}"
                poster = f" poster=\"{html_escape(purl)}\""
            if media_file is not None:
                murl = f"/vault/{_q(name)}/media/{_q(media_file)}"
                mime = guess_mime(os.path.join(name, "media", media_file), "media")
                tag = "audio" if mime.startswith("audio/") else "video"
                out.append(f"<div class=\"media\"><{tag} id=\"player\" controls "
                           f"src=\"{html_escape(murl)}\""
                           f"{poster if tag == 'video' else ''}>"
                           f"<source src=\"{html_escape(murl)}\" "
                           f"type=\"{html_escape(mime)}\"></{tag}>"
                           f"<p><a href=\"{html_escape(murl)}\">"
                           f"{html_escape(media_file)}</a></p></div>")
            else:
                out.append("<p class=\"no-media\">Media not downloaded.</p>")
                if preview_file is not None:
                    out.append(f"<img class=\"preview\" alt=\"preview\" "
                               f"src=\"{html_escape(f'/vault/{_q(name)}/preview/{_q(eid)}')}\">")
            charts = {}
            for field in ("views", "likes"):
                pts = chart_points(entry.get(field), version)
                charts[field] = [{"timestamp": t, "value": v} for t, v in pts]
            out.append(f"<script type=\"application/json\" id=\"chart-data\">"
                       f"{_json_script(charts)}</script>")
            for field in ("views", "likes"):
                pts = charts[field]
                if len(pts) < 2:
                    continue
                svg = _svg_chart([(p["timestamp"], p["value"]) for p in pts])
                out.append(f"<h2>{field.capitalize()}</h2><div class=\"chart\" "
                           f"id=\"chart-{field}\" data-field=\"{field}\">{svg}"
                           f"<p class=\"range\">{html_escape(pts[0]['timestamp'])} &ndash; "
                           f"{html_escape(pts[-1]['timestamp'])}</p></div>")
            out.append(self._annotations_html(name, category, eid, entry))
            seek = self._seek_seconds()
            if seek is not None:
                out.append(f"<p class=\"seek\" id=\"seek\" data-timecode=\"{seek}\">"
                           f"Starting playback at {html_escape(format_timecode(seek))}"
                           f" ({seek}s)</p>")
                out.append("<script>(function(){var t=" + str(seek) + ";"
                           "var p=document.getElementById('player');if(!p)return;"
                           "function s(){try{p.currentTime=t;}catch(e){}}"
                           "if(p.readyState>=1){s();}else{"
                           "p.addEventListener('loadedmetadata',s,{once:true});}"
                           "})();</script>")
            return _page(f"{title_text} - {name}", "".join(out))

        def _seek_seconds(self):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            val = (query.get("timecode") or [None])[0]
            if val is None:
                return None
            try:
                return parse_timecode(val.strip())
            except ValueError:
                return None

        def _annotations_html(self, name, category, eid, entry):
            anns = entry.get("annotations")
            anns = [a for a in anns if isinstance(a, dict)] if isinstance(anns, list) else []
            out = ["<section class=\"annotations\" id=\"annotations\"><h2>Annotations</h2>"]
            if not anns:
                out.append("<p class=\"no-annotations\">No annotations.</p>")
            else:
                out.append("<ol class=\"annotation-list\">")
                base = f"/catalog/{_q(name)}/{_q(category)}/{_q(eid)}"
                for a in anns:
                    aid = str(a.get("id", ""))
                    tc = a.get("timecode")
                    try:
                        secs = parse_timecode(tc)
                    except ValueError:
                        secs = 0
                    title = a.get("title")
                    body = a.get("body")
                    out.append(
                        f"<li class=\"annotation\" id=\"annotation-{html_escape(aid)}\" "
                        f"data-id=\"{html_escape(aid)}\" data-timecode=\"{secs}\">"
                        f"<a class=\"timecode\" href=\"{html_escape(base)}?timecode={secs}\">"
                        f"{html_escape(format_timecode(secs))}</a> "
                        f"<span class=\"annotation-title\">"
                        f"{html_escape('' if title is None else title)}</span>")
                    if body is not None:
                        out.append(f"<div class=\"annotation-body\" "
                                   f"style=\"white-space: pre-wrap\">"
                                   f"{html_escape(body)}</div>")
                    out.append("</li>")
                out.append("</ol>")
            out.append("</section>")
            return "".join(out)

    return Handler


def cmd_serve(args):
    from http.server import ThreadingHTTPServer
    import threading
    import webbrowser
    host, port = args.host, args.port
    target = "/"
    if args.name is not None:
        try:
            version, _ = load_view(args.name)
            target = default_route(args.name, version)
        except MvaultError:
            target = f"/catalog/{_q(args.name)}"
    try:
        server = ThreadingHTTPServer((host, port), _make_handler())
    except OSError as exc:
        raise MvaultError(f"cannot bind to {host}:{port}: {exc}")
    server.daemon_threads = True
    url_host = f"[{host}]" if ":" in host else host
    url = f"http://{url_host}:{server.server_address[1]}{target}"
    print(f"Serving mvault viewer at {url}", flush=True)

    def _open():
        try:
            webbrowser.open(url)
        except Exception:
            pass
    threading.Thread(target=_open, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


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
    if args.format is not None:
        fmt = args.format.strip().lstrip(".")
        if not fmt or not re.fullmatch(r"[A-Za-z0-9_+-][A-Za-z0-9_.+-]*", fmt):
            raise MvaultError(f"invalid --format value {args.format!r}")
        args.format = fmt
    catalog = load_catalog(name)
    counts = None
    if not args.skip_metadata:
        source = fetch_source(catalog["source"])
        ts = sync_timestamp(catalog)
        changes = []
        counts = apply_sync(catalog, source, ts, changes)
        save_catalog(name, catalog)
    if not args.skip_download:
        limits = {"episodes": args.episodes, "streams": args.streams, "clips": args.clips}
        run_downloads(name, catalog, limits, args.format)
    print(f"Synced vault '{name}'")
    if counts is not None:
        added, removed, updated = counts
        print(f"Added: {added}, removed: {removed}, updated: {updated}")
        order = {"removed": 0, "added": 1, "updated": 2}
        for kind, cat, entry in sorted(
                changes, key=lambda c: (CATEGORIES.index(c[1]), order[c[0]])):
            title = _entry_title(entry, VERSION)
            link = viewer_link(name, cat, entry.get("id", ""))
            print(f"  {kind.capitalize()} {cat[:-1]}: {title} {link}")
    return 0


def cmd_migrate(args):
    name = args.name
    catalog, version = load_catalog_versioned(name)
    if version == VERSION:
        print(f"Vault '{name}' is already at version {VERSION}")
        return 0
    save_catalog(name, catalog)
    print(f"Migrated vault '{name}' from version {version} to version {VERSION}")
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="mvault",
        allow_abbrev=False,
        description="Create local vaults for media-platform metadata and record "
                    "tracked-field history.",
    )
    sub = parser.add_subparsers(dest="command", metavar="{init,sync,migrate,digest,serve}")
    p_init = sub.add_parser("init", help="create a new vault")
    p_init.add_argument("name", help="vault directory name")
    p_init.add_argument("url", help="source metadata URL")
    p_init.set_defaults(func=cmd_init)
    p_sync = sub.add_parser("sync", help="sync a vault with its source",
                            allow_abbrev=False)
    p_sync.add_argument("name", help="vault directory name")
    for cat in CATEGORIES:
        p_sync.add_argument(f"--{cat}", type=non_negative_int, default=None, metavar="N",
                            help=f"maximum number of {cat[:-1]} media downloads")
    p_sync.add_argument("--skip-metadata", action="store_true",
                        help="skip source fetch and metadata update")
    p_sync.add_argument("--skip-download", action="store_true",
                        help="skip the download phase")
    p_sync.add_argument("--format", default=None, metavar="FMT",
                        help="override media download format and extension")
    p_sync.set_defaults(func=cmd_sync)
    p_mig = sub.add_parser("migrate",
                           help="convert a legacy vault catalog to the current version")
    p_mig.add_argument("name", help="vault directory name")
    p_mig.set_defaults(func=cmd_migrate)
    p_dig = sub.add_parser("digest", help="summarize notable changes in a vault")
    p_dig.add_argument("name", help="vault directory name")
    p_dig.set_defaults(func=cmd_digest)
    p_srv = sub.add_parser("serve", help="start the local browser viewer")
    p_srv.add_argument("name", nargs="?", default=None, help="vault directory name")
    p_srv.add_argument("--host", default=DEFAULT_HOST, help="bind host")
    p_srv.add_argument("--port", type=non_negative_int, default=DEFAULT_PORT,
                       help="bind port")
    p_srv.set_defaults(func=cmd_serve)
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
