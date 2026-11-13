"""mvault - local vaults for media-platform metadata with tracked-field history."""

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
import http.client
import urllib.parse
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone

VERSION = 3
CATEGORIES = ("episodes", "streams", "clips")
TRACKED_SOURCE = ("title", "description", "views", "likes", "preview")
TRACKED = TRACKED_SOURCE + ("removed",)
STATIC = ("id", "published", "width", "height")
TS_FORMAT = "%Y-%m-%dT%H:%M:%S"
CATALOG = "catalog.json"
BACKUP = "catalog.bak"
FETCH_TIMEOUT = 20


class MvaultError(Exception):
    pass


class SourceError(MvaultError):
    pass


# ---------------------------------------------------------------- datetime helpers


def parse_datetime(text):
    """Parse ISO 8601 datetime or date-only text into a naive datetime (UTC if aware)."""
    if not isinstance(text, str):
        raise ValueError("not a string")
    s = text.strip()
    if s.endswith("Z") or s.endswith("z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        d = date.fromisoformat(s)
        dt = datetime(d.year, d.month, d.day)
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.replace(microsecond=0)


def format_datetime(dt):
    return dt.strftime(TS_FORMAT)


def history_key(key):
    try:
        return parse_datetime(key)
    except ValueError:
        return datetime.min


def current_value(history):
    if not history:
        return None
    latest = max(history, key=history_key)
    return history[latest]


# ---------------------------------------------------------------- vault I/O


def vault_paths(name):
    return name, os.path.join(name, CATALOG), os.path.join(name, BACKUP)


def is_valid_catalog(cat):
    if not isinstance(cat, dict):
        return False
    if cat.get("version") != VERSION or isinstance(cat.get("version"), bool):
        return False
    if not isinstance(cat.get("source"), str):
        return False
    for c in CATEGORIES:
        items = cat.get(c)
        if not isinstance(items, list):
            return False
        for e in items:
            if not isinstance(e, dict) or not isinstance(e.get("id"), str):
                return False
            for f in TRACKED:
                if f in e and not isinstance(e[f], dict):
                    return False
    return True


SUPPORTED_VERSIONS = (1, 2, 3)
V1_SOURCE_PREFIX = "https://media.example.com/channel/"


def read_catalog(name):
    """Read and JSON-decode catalog.json."""
    vdir, cpath, _ = vault_paths(name)
    if not os.path.isdir(vdir):
        raise MvaultError("vault '%s' does not exist" % name)
    if not os.path.isfile(cpath):
        raise MvaultError("vault '%s' is invalid: missing %s" % (name, CATALOG))
    try:
        with open(cpath, "rb") as fh:
            raw = fh.read()
        return json.loads(raw.decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise MvaultError("vault '%s' is invalid: cannot read %s (%s)" % (name, CATALOG, exc))


def catalog_version(name, cat):
    if not isinstance(cat, dict):
        raise MvaultError("vault '%s' is invalid: malformed %s" % (name, CATALOG))
    if "version" not in cat:
        raise MvaultError("vault '%s' is invalid: %s has no version field" % (name, CATALOG))
    v = cat["version"]
    if not _is_int(v):
        raise MvaultError("vault '%s' is invalid: unsupported catalog version %s "
                          "(version must be an integer)" % (name, json.dumps(v)))
    if v not in SUPPORTED_VERSIONS:
        raise MvaultError("vault '%s' has unsupported catalog version %d "
                          "(supported versions: 1, 2, 3)" % (name, v))
    return v


def epoch_to_iso(key):
    """Convert a UNIX-epoch-seconds string key to YYYY-MM-DDTHH:MM:SS in UTC."""
    if not isinstance(key, str):
        raise ValueError("not a string")
    body = key[1:] if key[:1] == "-" else key
    if not body or not body.isascii() or not body.isdigit():
        raise ValueError("not an epoch value")
    dt = datetime(1970, 1, 1) + timedelta(seconds=int(key))
    return format_datetime(dt)


def _check_legacy_entry(e, where, epoch_keys):
    if not isinstance(e, dict):
        raise ValueError("entry %s is not an object" % where)
    if not isinstance(e.get("id"), str):
        raise ValueError("entry %s has missing or invalid 'id'" % where)
    for f in TRACKED_SOURCE:
        if f not in e:
            continue
        hist = e[f]
        if not isinstance(hist, dict):
            raise ValueError("entry %s field '%s' is not a history object" % (where, f))
        if epoch_keys:
            seen = set()
            for k in hist:
                try:
                    iso = epoch_to_iso(k)
                except (ValueError, OverflowError):
                    raise ValueError("entry %s field '%s' has invalid epoch key %r"
                                     % (where, f, k))
                if iso in seen:
                    raise ValueError("entry %s field '%s' has duplicate history key %r"
                                     % (where, f, k))
                seen.add(iso)


def _migrate_entry(e, ts, epoch_keys):
    out = {}
    for k, v in e.items():
        if epoch_keys and k in TRACKED_SOURCE and isinstance(v, dict):
            v = {epoch_to_iso(hk): hv for hk, hv in v.items()}
        out[k] = v
    out["removed"] = {ts: False}
    out["annotations"] = []
    return out


def _check_unique_ids(items, where):
    ids = [e["id"] for e in items]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate entry id in '%s'" % where)


def upgrade_catalog(name, cat, version):
    """Validate a v1/v2 catalog and convert it to an in-memory v3 catalog."""
    ts = format_datetime(datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0))
    try:
        if version == 1:
            if not isinstance(cat.get("source_id"), str):
                raise ValueError("missing or invalid 'source_id'")
            entries = cat.get("entries")
            if not isinstance(entries, list):
                raise ValueError("'entries' is missing or not an array")
            for i, e in enumerate(entries):
                _check_legacy_entry(e, "entries[%d]" % i, True)
            _check_unique_ids(entries, "entries")
            return {"version": VERSION, "source": V1_SOURCE_PREFIX + cat["source_id"],
                    "episodes": [_migrate_entry(e, ts, True) for e in entries],
                    "streams": [], "clips": []}
        if not isinstance(cat.get("source"), str):
            raise ValueError("missing or invalid 'source'")
        new = {"version": VERSION, "source": cat["source"]}
        for c in CATEGORIES:
            items = cat.get(c)
            if not isinstance(items, list):
                raise ValueError("'%s' is missing or not an array" % c)
            for i, e in enumerate(items):
                _check_legacy_entry(e, "%s[%d]" % (c, i), False)
            _check_unique_ids(items, c)
            new[c] = [_migrate_entry(e, ts, False) for e in items]
        return new
    except ValueError as exc:
        raise MvaultError("vault '%s' is invalid: malformed version %d %s: %s"
                          % (name, version, CATALOG, exc))


def load_vault_ex(name):
    """Load any supported catalog version. Returns (v3_catalog, original_version)."""
    cat = read_catalog(name)
    version = catalog_version(name, cat)
    if version == VERSION:
        if not is_valid_catalog(cat):
            raise MvaultError("vault '%s' is invalid: malformed %s" % (name, CATALOG))
        return cat, version
    return upgrade_catalog(name, cat, version), version


def load_vault(name):
    """Load a vault for any command; legacy catalogs are upgraded in memory only."""
    return load_vault_ex(name)[0]


def dump_catalog(cat):
    return (json.dumps(cat, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def atomic_write(path, data):
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".catalog-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def save_vault(name, cat):
    _, cpath, bpath = vault_paths(name)
    data = dump_catalog(cat)
    if os.path.exists(cpath):
        try:
            with open(cpath, "rb") as fh:
                previous = fh.read()
            atomic_write(bpath, previous)
        except OSError as exc:
            raise MvaultError("cannot write backup %s for vault '%s': %s" % (BACKUP, name, exc))
    try:
        atomic_write(cpath, data)
    except OSError as exc:
        raise MvaultError("cannot write %s for vault '%s': %s" % (CATALOG, name, exc))


# ---------------------------------------------------------------- source


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


FIELD_CHECKS = {
    "id": lambda v: isinstance(v, str),
    "published": lambda v: isinstance(v, str),
    "width": _is_int,
    "height": _is_int,
    "title": lambda v: isinstance(v, str),
    "description": lambda v: isinstance(v, str),
    "views": _is_int,
    "likes": lambda v: v is None or _is_int(v),
    "preview": lambda v: isinstance(v, str),
}


def validate_source(doc):
    if not isinstance(doc, dict):
        raise SourceError("source response is not a JSON object")
    result = {}
    for c in CATEGORIES:
        items = doc.get(c)
        if not isinstance(items, list):
            raise SourceError("source response field '%s' is missing or not an array" % c)
        seen = set()
        cleaned = []
        for i, e in enumerate(items):
            where = "%s[%d]" % (c, i)
            if not isinstance(e, dict):
                raise SourceError("source entry %s is not an object" % where)
            for field, check in FIELD_CHECKS.items():
                if field not in e:
                    raise SourceError("source entry %s is missing field '%s'" % (where, field))
                if not check(e[field]):
                    raise SourceError("source entry %s has invalid type for '%s'" % (where, field))
            try:
                published = format_datetime(parse_datetime(e["published"]))
            except ValueError:
                raise SourceError("source entry %s has invalid 'published' value" % where)
            if e["id"] in seen:
                raise SourceError("source entry %s has duplicate id '%s'" % (where, e["id"]))
            seen.add(e["id"])
            item = {f: e[f] for f in FIELD_CHECKS}
            item["published"] = published
            cleaned.append(item)
        result[c] = cleaned
    return result


def fetch_source(url):
    req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json",
                                                              "User-Agent": "mvault"})
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            body = resp.read()
    except urllib.error.HTTPError as exc:
        raise SourceError("source returned HTTP %d" % exc.code)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise SourceError("cannot reach source: %s" % exc)
    try:
        doc = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise SourceError("source response is not valid JSON: %s" % exc)
    return validate_source(doc)


# ---------------------------------------------------------------- sync logic


def max_history_time(cat):
    latest = None
    for c in CATEGORIES:
        for e in cat[c]:
            for f in TRACKED:
                for k in (e.get(f) or {}):
                    t = history_key(k)
                    if t != datetime.min and (latest is None or t > latest):
                        latest = t
    return latest


def sync_timestamp(cat):
    now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    latest = max_history_time(cat)
    if latest is not None and now <= latest:
        now = latest + timedelta(seconds=1)
    return format_datetime(now)


def sort_key(e):
    try:
        published = parse_datetime(e.get("published"))
    except (ValueError, TypeError):
        published = datetime.min
    # Newest first: negate by sorting on ordinal descending; ids ascending.
    return (-published.toordinal(), -(published.hour * 3600 + published.minute * 60
                                        + published.second), e.get("id", ""))


def _one_line(text):
    return " ".join(str(text).split()) if ("\n" in text or "\r" in text) else text


def _entry_title(e):
    t = current_value(e.get("title")) if isinstance(e.get("title"), dict) else None
    if t is None:
        t = e.get("id")
    if not isinstance(t, str):
        t = json.dumps(t, ensure_ascii=False)
    return t


def apply_sync(cat, src, ts, changes=None):
    """Merge source metadata into the catalog. Returns counts of added/removed/updated.

    When ``changes`` is a list, (kind, category, entry, fields) tuples are appended."""
    if changes is None:
        changes = []
    counts = {"added": 0, "removed": 0, "updated": 0}
    for c in CATEGORIES:
        entries = cat[c]
        by_id = {e["id"]: e for e in entries}
        present = set()
        for s in src[c]:
            present.add(s["id"])
            e = by_id.get(s["id"])
            if e is None:
                e = {f: s[f] for f in STATIC}
                for f in TRACKED_SOURCE:
                    e[f] = {ts: s[f]}
                e["removed"] = {ts: False}
                e["annotations"] = []
                entries.append(e)
                by_id[s["id"]] = e
                counts["added"] += 1
                changes.append(("added", c, e, []))
                continue
            entry_changed = False
            fields = []
            for f in TRACKED:
                hist = e.get(f)
                if not isinstance(hist, dict):
                    hist = e[f] = {}
                new = False if f == "removed" else s[f]
                if not hist or current_value(hist) != new or \
                        type(current_value(hist)) is not type(new):
                    hist[ts] = new
                    entry_changed = True
                    fields.append("reappeared" if f == "removed" else f)
            if entry_changed:
                counts["updated"] += 1
                changes.append(("updated", c, e, fields))
        for e in entries:
            if e["id"] in present:
                continue
            hist = e.get("removed")
            if not isinstance(hist, dict):
                hist = e["removed"] = {}
            if current_value(hist) is not True:
                hist[ts] = True
                counts["removed"] += 1
                changes.append(("removed", c, e, []))
        entries.sort(key=sort_key)
    return counts


# ---------------------------------------------------------------- downloads

DOWNLOAD_ATTEMPTS = 3
RETRY_DELAYS = (0.2, 0.5)
DOWNLOAD_TIMEOUT = 30
CHUNK = 64 * 1024
PARTIAL_PREFIX = ".partial-"
MIME_EXTENSIONS = {
    "video/mp4": "mp4", "video/webm": "webm", "video/x-matroska": "mkv",
    "video/matroska": "mkv", "video/quicktime": "mov", "video/x-msvideo": "avi",
    "video/mpeg": "mpg", "video/ogg": "ogv", "video/mp2t": "ts", "video/3gpp": "3gp",
    "audio/mpeg": "mp3", "audio/mp4": "m4a", "audio/ogg": "ogg", "audio/webm": "weba",
    "audio/wav": "wav", "audio/x-wav": "wav", "audio/flac": "flac", "audio/aac": "aac",
    "image/jpeg": "jpg", "image/jpg": "jpg", "image/png": "png", "image/gif": "gif",
    "image/webp": "webp", "image/avif": "avif", "image/svg+xml": "svg", "image/bmp": "bmp",
    "application/octet-stream": "bin", "text/plain": "txt", "application/json": "json",
}


class TransientDownloadError(Exception):
    pass


class PermanentDownloadError(Exception):
    pass


def extension_for(content_type):
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    if mime in MIME_EXTENSIONS:
        return MIME_EXTENSIONS[mime]
    sub = mime.split("/", 1)[1] if "/" in mime else ""
    sub = sub.split("+", 1)[0]
    if sub.startswith("x-"):
        sub = sub[2:]
    sub = "".join(ch for ch in sub if ch.isascii() and (ch.isalnum() or ch in "-_"))
    return sub or "bin"


def safe_filename_id(id_):
    out = []
    for ch in id_:
        out.append(ch if (ch.isalnum() or ch in "-_.") else "_")
    name = "".join(out).lstrip(".") or "_"
    return name


def has_asset(directory, id_):
    base = safe_filename_id(id_)
    try:
        names = os.listdir(directory)
    except OSError:
        return False
    for n in names:
        if n.startswith(PARTIAL_PREFIX):
            continue
        if n == base or (n.startswith(base + ".") and
                         "." not in n[len(base) + 1:]):
            if os.path.isfile(os.path.join(directory, n)):
                return True
    return False


def asset_url(source, kind, id_, fmt=None):
    tail = urllib.parse.quote(id_, safe="")
    if fmt:
        tail += "." + urllib.parse.quote(fmt, safe="")
    return source.rstrip("/") + "/" + kind + "/" + tail


def fetch_to_file(url, directory, base, fixed_ext):
    """Download url into directory/<base>.<ext> atomically. Returns final path."""
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "mvault"})
    try:
        resp = urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT)
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code >= 500 or exc.code in (408, 425, 429):
            raise TransientDownloadError("HTTP %d" % exc.code)
        raise PermanentDownloadError("HTTP %d" % exc.code)
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as exc:
        raise TransientDownloadError(str(exc))
    with resp:
        ext = fixed_ext or extension_for(resp.headers.get("Content-Type"))
        expected = resp.headers.get("Content-Length")
        try:
            expected = int(expected) if expected is not None else None
        except ValueError:
            expected = None
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=PARTIAL_PREFIX, dir=directory)
        try:
            total = 0
            with os.fdopen(fd, "wb") as fh:
                try:
                    while True:
                        chunk = resp.read(CHUNK)
                        if not chunk:
                            break
                        fh.write(chunk)
                        total += len(chunk)
                except (OSError, http.client.HTTPException, ValueError) as exc:
                    raise TransientDownloadError("incomplete transfer: %s" % exc)
                if expected is not None and total != expected:
                    raise TransientDownloadError("incomplete transfer: got %d of %d bytes"
                                                 % (total, expected))
                fh.flush()
                os.fsync(fh.fileno())
            final = os.path.join(directory, base + "." + ext)
            os.replace(tmp, final)
            return final
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def download_with_retry(url, directory, base, fixed_ext):
    last = None
    for attempt in range(DOWNLOAD_ATTEMPTS):
        try:
            return fetch_to_file(url, directory, base, fixed_ext)
        except TransientDownloadError as exc:
            last = exc
            if attempt < len(RETRY_DELAYS):
                time.sleep(RETRY_DELAYS[attempt])
    raise TransientDownloadError("%s (after %d attempts)" % (last, DOWNLOAD_ATTEMPTS))


def cleanup_partials(directory):
    try:
        names = os.listdir(directory)
    except OSError:
        return
    for n in names:
        if n.startswith(PARTIAL_PREFIX):
            try:
                os.unlink(os.path.join(directory, n))
            except OSError:
                pass


def download_phase(name, cat, limits, fmt):
    media_dir = os.path.join(name, "media")
    preview_dir = os.path.join(name, "previews")
    cleanup_partials(media_dir)
    cleanup_partials(preview_dir)
    source = cat["source"]
    for c in CATEGORIES:
        limit = limits.get(c)
        candidates = [e for e in cat[c] if not has_asset(media_dir, e["id"])]
        if limit is not None:
            candidates = candidates[:limit]
        for e in candidates:
            id_ = e["id"]
            url = asset_url(source, "media", id_, fmt)
            try:
                download_with_retry(url, media_dir, safe_filename_id(id_), fmt)
            except (TransientDownloadError, PermanentDownloadError) as exc:
                print("mvault: warning: media download for %s '%s' failed: %s"
                      % (c[:-1], id_, exc), file=sys.stderr)
            except OSError as exc:
                print("mvault: warning: cannot store media for %s '%s': %s"
                      % (c[:-1], id_, exc), file=sys.stderr)
        for e in cat[c]:
            id_ = e["id"]
            if has_asset(preview_dir, id_):
                continue
            url = asset_url(source, "preview", id_)
            try:
                download_with_retry(url, preview_dir, safe_filename_id(id_), None)
            except (TransientDownloadError, PermanentDownloadError) as exc:
                print("mvault: warning: preview download for %s '%s' failed: %s"
                      % (c[:-1], id_, exc), file=sys.stderr)
            except OSError as exc:
                print("mvault: warning: cannot store preview for %s '%s': %s"
                      % (c[:-1], id_, exc), file=sys.stderr)


# ---------------------------------------------------------------- digest

CATEGORY_LABELS = {"episodes": "Episodes", "streams": "Streams", "clips": "Clips"}


def _ordered_values(hist, version):
    if not isinstance(hist, dict) or not hist:
        return []
    if version == 1:
        keys = sorted(hist, key=lambda k: int(k))
    else:
        keys = sorted(hist)
    return [hist[k] for k in keys]


def _differs(a, b):
    return a != b or type(a) is not type(b)


def classify_entry(e, version):
    """Returns (group, title, changed_fields) or None."""
    fields = TRACKED_SOURCE + (("removed",) if version == VERSION else ())
    values = {f: _ordered_values(e.get(f), version) for f in fields}
    titles = values.get("title") or []
    title = titles[-1] if titles else e.get("id")
    if not isinstance(title, str):
        title = json.dumps(title, ensure_ascii=False)
    if version == VERSION:
        rem = values["removed"]
        if rem and rem[-1] is True and (len(rem) < 2 or rem[-2] is False):
            return ("removed", title, [])
    if all(len(v) < 2 for v in values.values()):
        return ("added", title, [])
    changed = []
    for f in fields:
        v = values[f]
        if len(v) >= 2 and _differs(v[-1], v[-2]):
            if f == "removed":
                if v[-1] is False and v[-2] is True:
                    changed.append("reappeared")
                else:
                    changed.append("removed")
            else:
                changed.append(f)
    if changed:
        return ("updated", title, changed)
    return None


def load_digest_catalog(name):
    """Load any supported version without migrating. Returns (groups, source, version)."""
    cat = read_catalog(name)
    version = catalog_version(name, cat)
    if version == 1:
        if not isinstance(cat.get("source_id"), str) or not isinstance(cat.get("entries"), list):
            raise MvaultError("vault '%s' is invalid: malformed version 1 %s" % (name, CATALOG))
        try:
            for i, e in enumerate(cat["entries"]):
                _check_legacy_entry(e, "entries[%d]" % i, True)
        except ValueError as exc:
            raise MvaultError("vault '%s' is invalid: malformed version 1 %s: %s"
                              % (name, CATALOG, exc))
        return ([("Entries", "entries", cat["entries"])], V1_SOURCE_PREFIX + cat["source_id"],
                version)
    if version == 2:
        try:
            if not isinstance(cat.get("source"), str):
                raise ValueError("missing or invalid 'source'")
            for c in CATEGORIES:
                if not isinstance(cat.get(c), list):
                    raise ValueError("'%s' is missing or not an array" % c)
                for i, e in enumerate(cat[c]):
                    _check_legacy_entry(e, "%s[%d]" % (c, i), False)
        except ValueError as exc:
            raise MvaultError("vault '%s' is invalid: malformed version 2 %s: %s"
                              % (name, CATALOG, exc))
    elif not is_valid_catalog(cat):
        raise MvaultError("vault '%s' is invalid: malformed %s" % (name, CATALOG))
    return [(CATEGORY_LABELS[c], c, cat[c]) for c in CATEGORIES], cat["source"], version


GROUP_ORDER = (("removed", "Removed"), ("added", "Added"), ("updated", "Updated"))
VIEWER_HOST = "127.0.0.1"
VIEWER_PORT = 8840


def viewer_link(name, category, id_, host=VIEWER_HOST, port=VIEWER_PORT):
    return "http://%s:%d/catalog/%s/%s/%s" % (
        host, port, urllib.parse.quote(name, safe=""), category,
        urllib.parse.quote(id_, safe=""))


def render_digest(groups, source, version, now, name):
    out = []
    for label, category, entries in groups:
        buckets = {g: [] for g, _ in GROUP_ORDER}
        for e in entries:
            res = classify_entry(e, version)
            if res is not None:
                buckets[res[0]].append(res + (viewer_link(name, category, e["id"]),))
        if not any(buckets.values()):
            continue
        if out:
            out.append("")
        out.append(label)
        for g, heading in GROUP_ORDER:
            if not buckets[g]:
                continue
            out.append("  %s:" % heading)
            for _, title, fields, link in buckets[g]:
                line = "    - " + _one_line(title)
                if fields:
                    line += " (" + ", ".join(fields) + ")"
                line += " " + link
                out.append(line)
    if not out:
        out.append("No notable changes found.")
    out.append("")
    out.append("-- digest generated %sZ from %s (catalog version %d)"
               % (format_datetime(now), source, version))
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- commands


def cmd_init(args):
    name = args.name
    if os.path.lexists(name):
        raise MvaultError("cannot init vault '%s': directory already exists" % name)
    try:
        os.makedirs(name)
    except FileExistsError:
        raise MvaultError("cannot init vault '%s': directory already exists" % name)
    except OSError as exc:
        raise MvaultError("cannot create vault '%s': %s" % (name, exc))
    cat = {"version": VERSION, "source": args.url, "episodes": [], "streams": [], "clips": []}
    save_vault(name, cat)
    return 0


def cmd_sync(args):
    name = args.name
    cat = load_vault(name)
    if not args.skip_metadata:
        src = fetch_source(cat["source"])
        ts = sync_timestamp(cat)
        changes = []
        counts = apply_sync(cat, src, ts, changes)
        save_vault(name, cat)
        print("sync summary: %d added, %d removed, %d updated"
              % (counts["added"], counts["removed"], counts["updated"]))
        order = {k: i for i, (k, _) in enumerate(GROUP_ORDER)}
        changes.sort(key=lambda ch: (CATEGORIES.index(ch[1]), order[ch[0]]))
        for kind, c, e, fields in changes:
            line = "  %s %s: %s" % (c[:-1], kind, _one_line(_entry_title(e)))
            if fields:
                line += " (" + ", ".join(fields) + ")"
            line += " " + viewer_link(name, c, e["id"])
            print(line)
        sys.stdout.flush()
    if not args.skip_download:
        limits = {"episodes": args.episodes, "streams": args.streams, "clips": args.clips}
        download_phase(name, cat, limits, args.format)
    return 0


def cmd_digest(args):
    groups, source, version = load_digest_catalog(args.name)
    now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    sys.stdout.write(render_digest(groups, source, version, now, args.name))
    return 0


def non_negative_int(text):
    if not text or not text.isascii() or not text.isdigit():
        raise argparse.ArgumentTypeError("expected a non-negative integer, got %r" % text)
    return int(text)


def format_string(text):
    if not text or "/" in text or "\\" in text or text.startswith(".") or \
            any(ch.isspace() for ch in text):
        raise argparse.ArgumentTypeError("invalid format %r" % text)
    return text


def cmd_migrate(args):
    name = args.name
    cat, version = load_vault_ex(name)
    if version != VERSION:
        save_vault(name, cat)
    return 0


# ---------------------------------------------------------------- viewer (serve)

VIEWER_CATEGORIES = {1: ("entries",), 2: CATEGORIES, 3: CATEGORIES}
RECENT_COOKIE = "mvault_recent"
RECENT_MAX = 20
RECENT_MAX_AGE = 10 * 365 * 24 * 3600


class VaultNotFound(MvaultError):
    pass


def viewer_load(name):
    """Load a vault of any version read-only. Returns (version, {category: entries})."""
    version, cats, _source = viewer_load_ex(name)
    return version, cats


def viewer_vault_exists(name):
    return bool(name) and name not in (".", "..") and "/" not in name and "\\" not in name \
        and "\x00" not in name and os.path.isdir(name)


def viewer_load_ex(name):
    """Like viewer_load, but also returns the normalized source URL."""
    if not viewer_vault_exists(name):
        raise VaultNotFound("vault '%s' not found" % name)
    groups, source, version = load_digest_catalog(name)
    return version, {g[1]: g[2] for g in groups}, source


def chart_points(hist, version):
    """[[iso_ts, value], ...] oldest first; v1 epoch keys converted to ISO."""
    if not isinstance(hist, dict):
        return []
    try:
        if version == 1:
            keys = sorted(hist, key=lambda k: int(k))
            return [[epoch_to_iso(k), hist[k]] for k in keys]
        return [[k, hist[k]] for k in sorted(hist)]
    except (ValueError, TypeError, OverflowError):
        return []


def entry_source_link(source, id_):
    return source.rstrip("/") + "/entry/" + urllib.parse.quote(id_, safe="")


def find_media_file(name, id_):
    """Saved media filename in <vault>/media/ containing id_ (deterministic), or None."""
    base = safe_filename_id(id_)
    cands = sorted(m for m in media_names(name)
                   if id_ in m and os.path.isfile(os.path.join(name, "media", m)))
    if not cands:
        return None
    for m in cands:
        if m == base or m.startswith(base + "."):
            return m
    return cands[0]


def find_preview_file(name, id_):
    if not id_ or id_ in (".", "..") or "/" in id_ or "\\" in id_ or "\x00" in id_:
        return None
    d = os.path.join(name, "previews")
    try:
        names = sorted(n for n in os.listdir(d) if not n.startswith(PARTIAL_PREFIX))
    except OSError:
        return None
    base = safe_filename_id(id_)
    cands = [n for n in names if (id_ in n or base in n)
             and os.path.isfile(os.path.join(d, n))]
    if not cands:
        return None
    for n in cands:
        if n == base or (n.startswith(base + ".") and "." not in n[len(base) + 1:]):
            return n
    return cands[0]


STATIC_MIME = {
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm", ".mkv": "video/x-matroska",
    ".mov": "video/quicktime", ".avi": "video/x-msvideo", ".ogv": "video/ogg",
    ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".ogg": "audio/ogg", ".opus": "audio/opus",
    ".wav": "audio/wav", ".flac": "audio/flac",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif",
    ".webp": "image/webp", ".bmp": "image/bmp", ".svg": "image/svg+xml",
}


def sniff_image_type(data):
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def static_mime(filename, default):
    import mimetypes
    ext = os.path.splitext(filename)[1].lower()
    if ext in STATIC_MIME:
        return STATIC_MIME[ext]
    guessed = mimetypes.guess_type(filename)[0]
    return guessed or default


def default_category(version):
    return VIEWER_CATEGORIES[version][0]


def latest_value(hist, version):
    try:
        values = _ordered_values(hist, version)
    except (ValueError, TypeError):
        return None
    return values[-1] if values else None


def media_names(name):
    try:
        return [n for n in os.listdir(os.path.join(name, "media"))
                if not n.startswith(PARTIAL_PREFIX)]
    except OSError:
        return []


def html_escape(text):
    import html
    return html.escape(str(text), quote=True)


PAGE_STYLE = """
body{font-family:sans-serif;margin:2em;max-width:60em}
li.entry{margin:.3em 0;padding:.3em .5em;border-left:4px solid #bbb}
li.entry.downloaded{border-left-color:#2a2}
li.entry.not-downloaded{border-left-color:#ccc;color:#555}
li.entry.removed{text-decoration:line-through;opacity:.6}
li.entry.selected{background:#ffd}
.badge{font-size:.8em;padding:0 .4em;border-radius:3px;background:#eee;margin-left:.5em}
.error{color:#a00;font-weight:bold}
nav a{margin-right:1em}
"""


def page(title, body):
    return ("<!DOCTYPE html>\n<html><head><meta charset=\"utf-8\"><title>%s</title>"
            "<style>%s</style></head><body>\n%s\n</body></html>\n"
            % (html_escape(title), PAGE_STYLE, body))


def qname(name):
    return urllib.parse.quote(name, safe="")


def catalog_path(name, category=None, id_=None):
    p = "/catalog/" + qname(name)
    if category is not None:
        p += "/" + category
    if id_ is not None:
        p += "/" + urllib.parse.quote(id_, safe="")
    return p


def parse_recent(header):
    import http.cookies
    if not header:
        return []
    jar = http.cookies.SimpleCookie()
    try:
        jar.load(header)
    except http.cookies.CookieError:
        return []
    if RECENT_COOKIE not in jar:
        return []
    out = []
    for part in jar[RECENT_COOKIE].value.split(","):
        if not part:
            continue
        n = urllib.parse.unquote(part)
        if n and n not in out:
            out.append(n)
    return out[:RECENT_MAX]


def recent_cookie(names):
    value = ",".join(qname(n) for n in names[:RECENT_MAX])
    expires = (datetime.now(timezone.utc) + timedelta(seconds=RECENT_MAX_AGE)) \
        .strftime("%a, %d %b %Y %H:%M:%S GMT")
    return "%s=%s; Path=/; Max-Age=%d; Expires=%s; SameSite=Lax" % (
        RECENT_COOKIE, value, RECENT_MAX_AGE, expires)


def render_landing(recent, message=None):
    parts = ["<h1>mvault viewer</h1>"]
    if message:
        parts.append('<p class="error">%s</p>' % html_escape(message))
    parts.append('<form method="post" action="/">'
                 '<label for="catalog">Vault name</label> '
                 '<input type="text" id="catalog" name="catalog" required> '
                 '<button type="submit">Open</button></form>')
    links = []
    for n in recent:
        try:
            version, _ = viewer_load(n)
        except MvaultError:
            continue
        links.append('<li><a href="%s">%s</a></li>'
                     % (html_escape(catalog_path(n, default_category(version))), html_escape(n)))
    if links:
        parts.append('<h2>Recent vaults</h2><ul class="recent">%s</ul>' % "".join(links))
    return page("mvault viewer", "\n".join(parts))


def _text(v):
    if v is None:
        return ""
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)


def render_svg_chart(points):
    nums = [(i, p[1]) for i, p in enumerate(points)
            if isinstance(p[1], (int, float)) and not isinstance(p[1], bool)]
    if len(points) < 2 or not nums:
        return ""
    w, h, pad = 400.0, 120.0, 5.0
    lo = min(v for _, v in nums)
    hi = max(v for _, v in nums)
    span = (hi - lo) or 1
    n = len(points) - 1
    coords = " ".join("%.1f,%.1f" % (pad + (w - 2 * pad) * i / n,
                                     h - pad - (h - 2 * pad) * (v - lo) / span)
                      for i, v in nums)
    return ('<svg class="chart" width="%d" height="%d" viewBox="0 0 %d %d">'
            '<polyline fill="none" stroke="#36c" stroke-width="2" points="%s"/></svg>'
            % (w, h, w, h, coords))


def render_detail(name, version, category, e, source, rows, seek=None):
    id_ = e.get("id")
    title = latest_value(e.get("title"), version)
    desc = latest_value(e.get("description"), version)
    parts = ['<section class="entry-detail">',
             '<p><a class="back" href="%s">Back to %s / %s</a></p>'
             % (html_escape(catalog_path(name, category)), html_escape(name),
                html_escape(category)),
             "<h2>%s</h2>" % html_escape(_text(title) or id_),
             '<p class="description">%s</p>' % html_escape(_text(desc)),
             '<dl><dt>Published</dt><dd class="published">%s</dd>'
             '<dt>Dimensions</dt><dd class="dimensions">%s &times; %s</dd></dl>'
             % (html_escape(_text(e.get("published"))), html_escape(_text(e.get("width"))),
                html_escape(_text(e.get("height"))))]
    if isinstance(source, str):
        link = entry_source_link(source, id_)
        parts.append('<p><a class="source-link" href="%s">%s</a></p>'
                     % (html_escape(link), html_escape(link)))
    media = find_media_file(name, id_)
    if media is not None:
        url = "/vault/%s/media/%s" % (qname(name), urllib.parse.quote(media, safe=""))
        src = url if seek is None else "%s#t=%d" % (url, seek)
        attrs = "" if seek is None else ' data-timecode="%d"' % seek
        parts.append('<video class="media" id="player" controls preload="metadata" '
                     'src="%s"%s></video>'
                     '<p><a href="%s">%s</a></p>'
                     % (html_escape(src), attrs, html_escape(url), html_escape(media)))
        if seek is not None:
            parts.append('<script>(function(){var v=document.getElementById("player");'
                         'var t=%d;function go(){try{v.currentTime=t;}catch(e){}}'
                         'if(v.readyState>=1){go();}else{v.addEventListener('
                         '"loadedmetadata",go);}})();</script>' % seek)
    if find_preview_file(name, id_) is not None:
        parts.append('<img class="preview" alt="preview" src="%s">' % html_escape(
            "/vault/%s/preview/%s" % (qname(name), urllib.parse.quote(id_, safe=""))))
    parts.append("<table>%s</table>" % "".join(rows))
    parts.append(render_annotations(e))
    charts = {}
    for f in ("views", "likes"):
        pts = chart_points(e.get(f), version)
        charts[f] = pts
        if len(pts) >= 2:
            parts.append("<h3>%s</h3>%s" % (f, render_svg_chart(pts)))
    data = json.dumps(charts, ensure_ascii=False).replace("<", "\\u003c") \
        .replace(">", "\\u003e").replace("&", "\\u0026")
    parts.append('<script type="application/json" id="chart-data">%s</script>' % data)
    parts.append("</section>")
    return "\n".join(parts)


def render_listing(name, version, cats, category, selected=None, source=None, seek=None):
    media = media_names(name)
    nav = " ".join('<a href="%s">%s</a>' % (html_escape(catalog_path(name, c)), html_escape(c))
                   for c in VIEWER_CATEGORIES[version])
    items = []
    found = None
    for e in cats[category]:
        id_ = e.get("id")
        title = latest_value(e.get("title"), version)
        if title is None:
            title = id_
        downloaded = any(id_ in m for m in media)
        removed = version == VERSION and latest_value(e.get("removed"), version) is True
        classes = ["entry", "downloaded" if downloaded else "not-downloaded"]
        if removed:
            classes.append("removed")
        else:
            classes.append("active")
        if selected is not None and id_ == selected:
            classes.append("selected")
            found = e
        badges = '<span class="badge">%s</span>' % ("downloaded" if downloaded
                                                     else "not downloaded")
        if removed:
            badges += '<span class="badge">removed</span>'
        items.append('<li class="%s" id="entry-%s"><a href="%s">%s</a>%s</li>' % (
            " ".join(classes), html_escape(id_), html_escape(catalog_path(name, category, id_)),
            html_escape(title), badges))
    body = ['<nav><a href="/">Home</a> %s</nav>' % nav,
            "<h1>%s / %s</h1>" % (html_escape(name), html_escape(category))]
    if selected is not None:
        if found is None:
            body.append('<p class="error">Entry %s not found in %s.</p>'
                        % (html_escape(selected), html_escape(category)))
        else:
            rows = []
            for f in TRACKED_SOURCE + (("removed",) if version == VERSION else ()):
                v = latest_value(found.get(f), version)
                rows.append("<tr><th>%s</th><td>%s</td></tr>" % (
                    f, html_escape(v if isinstance(v, str) else json.dumps(v))))
            for f in ("published", "width", "height"):
                if f in found:
                    rows.append("<tr><th>%s</th><td>%s</td></tr>" % (f, html_escape(found[f])))
            body.append(render_detail(name, version, category, found, source, rows, seek))
    if items:
        body.append('<ul class="entries">%s</ul>' % "".join(items))
    else:
        body.append("<p>No entries in this category.</p>")
    return page("%s - %s" % (name, category), "\n".join(body)), found is not None


# ---------------------------------------------------------------- annotations

import re as _re
import threading as _threading
import uuid as _uuid

TIMECODE_RE = _re.compile(r"\A[0-9]+(?::[0-9]+){0,2}\Z")
ANNOTATION_LOCK = _threading.Lock()


class HttpError(Exception):
    def __init__(self, status, message):
        Exception.__init__(self, message)
        self.status = status
        self.message = message


def parse_timecode(text):
    """Parse SS, MM:SS or HH:MM:SS (non-negative integer components) into seconds."""
    if not isinstance(text, str) or not TIMECODE_RE.match(text):
        raise ValueError("invalid timecode format %r (expected SS, MM:SS or HH:MM:SS)"
                         % (text,))
    total = 0
    for part in text.split(":"):
        total = total * 60 + int(part)
    return total


def new_annotation_id(existing):
    used = {a.get("id") for a in existing if isinstance(a, dict)}
    while True:
        cand = _uuid.uuid4().hex[:12]
        if cand not in used:
            return cand


def parse_annotation_request(method, raw):
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise HttpError(400, "malformed JSON request body")
    if not isinstance(doc, dict):
        raise HttpError(400, "malformed JSON request body: expected an object")
    if method == "POST":
        for f in ("title", "timecode"):
            if f not in doc:
                raise HttpError(400, "missing required field '%s'" % f)
        if not isinstance(doc["title"], str):
            raise HttpError(400, "field 'title' must be a string")
        try:
            seconds = parse_timecode(doc["timecode"])
        except ValueError as exc:
            raise HttpError(400, str(exc))
        body = doc.get("body")
        if body is not None and not isinstance(body, str):
            raise HttpError(400, "field 'body' must be a string or null")
        return {"title": doc["title"], "timecode": seconds, "body": body}
    if "id" not in doc:
        raise HttpError(400, "missing required field 'id'")
    if not isinstance(doc["id"], str):
        raise HttpError(400, "field 'id' must be a string")
    if method == "DELETE":
        return {"id": doc["id"]}
    if "title" not in doc and "body" not in doc:
        raise HttpError(400, "at least one of 'title' or 'body' is required")
    if "title" in doc and not isinstance(doc["title"], str):
        raise HttpError(400, "field 'title' must be a string")
    if "body" in doc and doc["body"] is not None and not isinstance(doc["body"], str):
        raise HttpError(400, "field 'body' must be a string or null")
    out = {"id": doc["id"]}
    for f in ("title", "body"):
        if f in doc:
            out[f] = doc[f]
    return out


def apply_annotation(name, category, entry_id, method, req):
    """Load (auto-migrating legacy vaults), mutate and persist. Returns redirect path."""
    if not viewer_vault_exists(name):
        raise HttpError(404, "vault '%s' not found" % name)
    with ANNOTATION_LOCK:
        try:
            raw_cat = read_catalog(name)
            version = catalog_version(name, raw_cat)
        except MvaultError as exc:
            raise HttpError(500, str(exc))
        if category not in VIEWER_CATEGORIES[version]:
            raise HttpError(404, "category '%s' not found" % category)
        if version == 1:
            entries = raw_cat.get("entries")
        else:
            entries = raw_cat.get(category)
        if not isinstance(entries, list) or not any(
                isinstance(e, dict) and e.get("id") == entry_id for e in entries):
            raise HttpError(404, "entry '%s' not found in %s" % (entry_id, category))
        try:
            cat, _ = load_vault_ex(name)
        except MvaultError as exc:
            raise HttpError(500, "auto-migration failed: %s" % exc)
        new_category = "episodes" if version == 1 else category
        entry = next(e for e in cat[new_category] if e["id"] == entry_id)
        anns = entry.get("annotations")
        if not isinstance(anns, list):
            anns = entry["annotations"] = []
        if method == "POST":
            anns.append({"id": new_annotation_id(anns), "timecode": req["timecode"],
                         "title": req["title"], "body": req["body"]})
        else:
            idx = next((i for i, a in enumerate(anns)
                        if isinstance(a, dict) and a.get("id") == req["id"]), None)
            if idx is None:
                raise HttpError(404, "annotation '%s' not found" % req["id"])
            if method == "DELETE":
                del anns[idx]
            else:
                for f in ("title", "body"):
                    if f in req:
                        anns[idx][f] = req[f]
        try:
            save_vault(name, cat)
        except MvaultError as exc:
            if version != VERSION:
                raise HttpError(500, "auto-migration failed: %s" % exc)
            raise HttpError(500, str(exc))
    path = catalog_path(name, new_category, entry_id)
    if method == "POST":
        path += "?timecode=%d" % req["timecode"]
    return path


def format_timecode(seconds):
    h, rem = divmod(seconds, 3600)
    m, s_ = divmod(rem, 60)
    return "%d:%02d:%02d" % (h, m, s_) if h else "%d:%02d" % (m, s_)


def render_annotations(e):
    anns = e.get("annotations")
    if not isinstance(anns, list):
        return ""
    items = []
    for a in anns:
        if not isinstance(a, dict):
            continue
        tc = a.get("timecode")
        ok = _is_int(tc) and tc >= 0
        body = a.get("body")
        items.append('<li class="annotation" id="annotation-%s" data-timecode="%s">'
                     '<span class="annotation-timecode">%s</span> '
                     '<strong class="annotation-title">%s</strong>%s</li>'
                     % (html_escape(_text(a.get("id"))), html_escape(str(tc) if ok else ""),
                        html_escape(format_timecode(tc) if ok else ""),
                        html_escape(_text(a.get("title"))),
                        ('<p class="annotation-body">%s</p>' % html_escape(_text(body)))
                        if body is not None else ""))
    if not items:
        return '<h3>Annotations</h3><p class="annotations-empty">No annotations.</p>'
    return '<h3>Annotations</h3><ol class="annotations">%s</ol>' % "".join(items)


def make_handler():
    from http.server import BaseHTTPRequestHandler

    class Handler(BaseHTTPRequestHandler):
        server_version = "mvault"
        sys_version = ""
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, status, body=b"", ctype="text/html; charset=utf-8", headers=()):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _redirect(self, location, headers=()):
            self._send(303, page("Redirect", '<a href="%s">continue</a>'
                                 % html_escape(location)),
                       headers=(("Location", location),) + tuple(headers))

        def _error(self, status, message):
            self._send(status, page("Error", '<p class="error">%s</p><p><a href="/">Home</a></p>'
                                    % html_escape(message)))

        def _safe(self, fn):
            try:
                fn()
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception:  # never expose tracebacks
                try:
                    self._error(500, "internal error")
                except Exception:
                    pass

        def do_GET(self):  # noqa: N802
            self._safe(self._get)

        def do_HEAD(self):  # noqa: N802
            self._safe(self._get)

        def do_POST(self):  # noqa: N802
            self._safe(self._post)

        def do_PATCH(self):  # noqa: N802
            self._safe(self._annotate)

        def do_DELETE(self):  # noqa: N802
            self._safe(self._annotate)

        def _read_body(self):
            length = self.headers.get("Content-Length")
            try:
                n = int(length) if length else 0
            except ValueError:
                n = 0
            return self.rfile.read(n) if n > 0 else b""

        def _annotate(self, raw=None):
            if raw is None:
                raw = self._read_body()
            segs = self._segments()
            if len(segs) != 4 or segs[0] != "catalog":
                return self._error(404, "not found")
            try:
                req = parse_annotation_request(self.command, raw)
                location = apply_annotation(segs[1], segs[2], segs[3], self.command, req)
            except HttpError as exc:
                return self._error(exc.status, exc.message)
            return self._redirect(location)

        def _segments(self):
            path = urllib.parse.urlsplit(self.path).path
            return [urllib.parse.unquote(s) for s in path.split("/") if s != ""]

        def _post(self):
            raw = self._read_body()
            segs = self._segments()
            if len(segs) == 4 and segs[0] == "catalog":
                return self._annotate(raw)
            if segs:
                return self._error(404, "not found")
            fields = urllib.parse.parse_qs(raw.decode("utf-8", "replace"),
                                           keep_blank_values=True)
            value = (fields.get("catalog") or [""])[0].strip()
            if "catalog" in fields and value:
                return self._redirect(catalog_path(value))
            return self._redirect("/")

        def _get(self):
            segs = self._segments()
            if not segs:
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                msg = None
                if "notfound" in query:
                    msg = "Vault '%s' not found." % query["notfound"][0]
                return self._send(200, render_landing(
                    parse_recent(self.headers.get("Cookie")), msg))
            if segs[0] == "vault":
                return self._static(segs)
            if segs[0] != "catalog" or len(segs) < 2 or len(segs) > 4:
                return self._error(404, "not found")
            name = segs[1]
            try:
                version, cats, source = viewer_load_ex(name)
            except VaultNotFound:
                return self._redirect("/?" + urllib.parse.urlencode({"notfound": name}))
            except MvaultError as exc:
                return self._error(400, str(exc))
            recent = [name] + [n for n in parse_recent(self.headers.get("Cookie")) if n != name]
            cookie = (("Set-Cookie", recent_cookie(recent)),)
            default = default_category(version)
            if len(segs) == 2:
                return self._redirect(catalog_path(name, default), cookie)
            category = segs[2]
            if category not in VIEWER_CATEGORIES[version]:
                return self._redirect(catalog_path(name, default), cookie)
            selected = segs[3] if len(segs) == 4 else None
            seek = None
            if selected is not None:
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                try:
                    seek = parse_timecode((q.get("timecode") or [""])[0])
                except ValueError:
                    seek = None
            body, found = render_listing(name, version, cats, category, selected, source,
                                         seek)
            status = 404 if selected is not None and not found else 200
            return self._send(status, body, headers=cookie)

        def _static(self, segs):
            if len(segs) < 2:
                return self._error(404, "not found")
            name = segs[1]
            if not viewer_vault_exists(name):
                return self._redirect("/?" + urllib.parse.urlencode({"notfound": name}))
            if len(segs) != 4 or segs[2] not in ("media", "preview"):
                return self._error(404, "not found")
            item = segs[3]
            if not item or item in (".", "..") or "/" in item or "\\" in item \
                    or "\x00" in item or item.startswith(PARTIAL_PREFIX):
                return self._error(404, "not found")
            if segs[2] == "media":
                directory, fname, default = os.path.join(name, "media"), item, \
                    "application/octet-stream"
            else:
                directory = os.path.join(name, "previews")
                fname = find_preview_file(name, item)
                default = "image/jpeg"
                if fname is None:
                    return self._error(404, "preview not found")
            path = os.path.join(directory, fname)
            base = os.path.realpath(directory)
            real = os.path.realpath(path)
            if os.path.dirname(real) != base or not os.path.isfile(real):
                return self._error(404, "file not found")
            try:
                with open(real, "rb") as fh:
                    data = fh.read()
            except OSError:
                return self._error(404, "file not found")
            ctype = static_mime(fname, None)
            if segs[2] == "preview" and (ctype is None or not ctype.startswith("image/")):
                ctype = sniff_image_type(data) or default
            return self._send(200, data, ctype=ctype or default)

    return Handler


def cmd_serve(args):
    from http.server import ThreadingHTTPServer
    import threading
    import webbrowser
    host, port = args.host, args.port
    path = "/"
    if args.name is not None:
        try:
            version, _ = viewer_load(args.name)
            path = catalog_path(args.name, default_category(version))
        except MvaultError:
            path = catalog_path(args.name)
    try:
        server = ThreadingHTTPServer((host, port), make_handler())
    except OSError as exc:
        raise MvaultError("cannot listen on %s:%d: %s" % (host, port, exc))
    server.daemon_threads = True
    url_host = host if host not in ("", "0.0.0.0", "::") else "127.0.0.1"
    if ":" in url_host:
        url_host = "[%s]" % url_host
    url = "http://%s:%d%s" % (url_host, server.server_address[1], path)
    print("mvault viewer listening on %s" % url)
    sys.stdout.flush()

    def _open():
        try:
            webbrowser.open(url)
        except Exception:
            pass

    threading.Thread(target=_open, daemon=True).start()
    import signal
    signal.signal(signal.SIGTERM, lambda *a: (_ for _ in ()).throw(KeyboardInterrupt()))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def port_number(text):
    v = non_negative_int(text)
    if v > 65535:
        raise argparse.ArgumentTypeError("port out of range: %r" % text)
    return v


def build_parser():
    parser = argparse.ArgumentParser(
        prog="mvault",
        description="Create local vaults for media-platform metadata and record "
                    "tracked-field history by sync timestamp.",
    )
    sub = parser.add_subparsers(dest="command", metavar="{init,sync,migrate,digest,serve}")
    sub.required = True
    p_init = sub.add_parser("init", help="create a new vault with an empty catalog")
    p_init.add_argument("name", help="vault directory name")
    p_init.add_argument("url", help="source metadata URL")
    p_init.set_defaults(func=cmd_init)
    p_sync = sub.add_parser("sync", help="fetch source metadata and update the catalog")
    p_sync.add_argument("name", help="vault directory name")
    for c in CATEGORIES:
        p_sync.add_argument("--" + c, type=non_negative_int, default=None, metavar="N",
                            help="maximum number of %s media downloads" % c[:-1])
    p_sync.add_argument("--skip-metadata", action="store_true",
                        help="skip source fetch and metadata update")
    p_sync.add_argument("--skip-download", action="store_true",
                        help="skip media and preview downloads")
    p_sync.add_argument("--format", type=format_string, default=None,
                        help="override media download format and extension")
    p_sync.set_defaults(func=cmd_sync)
    p_mig = sub.add_parser("migrate", help="convert a legacy (v1/v2) catalog to version 3")
    p_mig.add_argument("name", help="vault directory name")
    p_mig.set_defaults(func=cmd_migrate)
    p_dig = sub.add_parser("digest", help="summarize notable changes from tracked-field history")
    p_dig.add_argument("name", help="vault directory name")
    p_dig.set_defaults(func=cmd_digest)
    p_srv = sub.add_parser("serve", help="start the local browser viewer")
    p_srv.add_argument("name", nargs="?", default=None, help="vault to open in the browser")
    p_srv.add_argument("--host", default=VIEWER_HOST, help="bind host (default %s)" % VIEWER_HOST)
    p_srv.add_argument("--port", type=port_number, default=VIEWER_PORT,
                       help="bind port (default %d)" % VIEWER_PORT)
    p_srv.set_defaults(func=cmd_serve)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except SourceError as exc:
        print("mvault: source metadata fetch failed: %s" % exc, file=sys.stderr)
        return 1
    except MvaultError as exc:
        print("mvault: error: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
