#!/usr/bin/env python3
"""mvault - local vaults for media-platform metadata with tracked-field history."""

import argparse
import datetime as _dt
import json
import os
import shutil
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

CATALOG_VERSION = 3
CATEGORIES = ("episodes", "streams", "clips")
STATIC_FIELDS = ("id", "published", "width", "height")
SOURCE_TRACKED = ("title", "description", "views", "likes", "preview")
TRACKED_FIELDS = SOURCE_TRACKED + ("removed",)
TS_FORMAT = "%Y-%m-%dT%H:%M:%S"


class MvaultError(Exception):
    pass


# ---------------------------------------------------------------- helpers

def _err(msg):
    sys.stderr.write("mvault: error: %s\n" % msg)


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _fmt(dt):
    return dt.strftime(TS_FORMAT)


def _parse_dt(text):
    """Parse ISO 8601 datetime or date-only text into a naive datetime."""
    if not isinstance(text, str):
        raise ValueError("not a string")
    s = text.strip()
    if not s:
        raise ValueError("empty")
    if s.endswith("Z") or s.endswith("z"):
        s = s[:-1] + "+00:00"
    if len(s) == 10:
        d = _dt.date.fromisoformat(s)
        return _dt.datetime(d.year, d.month, d.day)
    s = s.replace(" ", "T", 1) if "T" not in s and " " in s else s
    # Python 3.9 fromisoformat only accepts 3 or 6 fractional digits; normalise.
    if "." in s:
        head, rest = s.split(".", 1)
        i = 0
        while i < len(rest) and rest[i].isdigit():
            i += 1
        frac, tail = rest[:i], rest[i:]
        frac = (frac + "000000")[:6] if frac else ""
        s = head + ("." + frac if frac else "") + tail
    dt = _dt.datetime.fromisoformat(s)
    if dt.tzinfo is not None:
        dt = dt.astimezone(_dt.timezone.utc).replace(tzinfo=None)
    return dt.replace(microsecond=0)


def normalize_published(text):
    return _fmt(_parse_dt(text))


def _key_dt(key):
    try:
        return _parse_dt(key)
    except (ValueError, TypeError):
        return None


def current_value(history):
    best = None
    best_dt = None
    for k, v in history.items():
        d = _key_dt(k)
        if d is None:
            continue
        if best_dt is None or d > best_dt:
            best_dt, best = d, v
    return best


def _history_sorted(history):
    items = []
    for k, v in history.items():
        d = _key_dt(k)
        items.append((d or _dt.datetime.min, k, v))
    items.sort(key=lambda t: t[0])
    return {k: v for _, k, v in items}


# ---------------------------------------------------------------- catalog io

def catalog_path(name):
    return os.path.join(name, "catalog.json")


def write_catalog(name, catalog):
    path = catalog_path(name)
    if os.path.exists(path):
        shutil.copyfile(path, os.path.join(name, "catalog.bak"))
    data = json.dumps(catalog, indent=2, ensure_ascii=False) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".catalog.", suffix=".tmp", dir=name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _validate_history(h, check):
    if not isinstance(h, dict):
        return False
    for k, v in h.items():
        if _key_dt(k) is None or not check(v):
            return False
    return True


_CHECKS = {
    "title": lambda v: isinstance(v, str),
    "description": lambda v: isinstance(v, str),
    "views": _is_int,
    "likes": lambda v: v is None or _is_int(v),
    "preview": lambda v: isinstance(v, str),
    "removed": lambda v: isinstance(v, bool),
}


V1_SOURCE_PREFIX = "https://media.example.com/channel/"


def v1_source_url(source_id):
    return V1_SOURCE_PREFIX + source_id


def _read_raw(name):
    if not os.path.isdir(name):
        raise MvaultError("vault '%s' does not exist" % name)
    path = catalog_path(name)
    if not os.path.isfile(path):
        raise MvaultError("vault '%s' is invalid: missing catalog.json" % name)
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        raise MvaultError("vault '%s' is invalid: cannot read catalog.json (%s)" % (name, exc))
    try:
        catalog = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise MvaultError("vault '%s' is invalid: catalog.json is not valid JSON (%s)" % (name, exc))
    return raw, catalog


def _epoch_to_iso(key):
    if not isinstance(key, str):
        raise ValueError("bad epoch key")
    s = key.strip()
    body = s[1:] if s[:1] in ("+", "-") else s
    if not body or not body.isdigit():
        raise ValueError("bad epoch key %r" % key)
    dt = _dt.datetime(1970, 1, 1) + _dt.timedelta(seconds=int(s))
    return _fmt(dt)


def _validate_entry_static(e, bad, cat):
    if not isinstance(e, dict):
        raise MvaultError(bad + "malformed entry in '%s'" % cat)
    if not isinstance(e.get("id"), str) or not isinstance(e.get("published"), str):
        raise MvaultError(bad + "malformed entry in '%s'" % cat)
    if _key_dt(e["published"]) is None:
        raise MvaultError(bad + "malformed entry in '%s'" % cat)
    for f in ("width", "height"):
        if not _is_int(e.get(f)):
            raise MvaultError(bad + "malformed entry in '%s'" % cat)


def _migrate_entry(e, bad, cat, epoch_keys, ts):
    """Return a new v3 entry built from a validated v1/v2 entry."""
    _validate_entry_static(e, bad, cat)
    out = {k: v for k, v in e.items() if k not in ("removed", "annotations")}
    for f in SOURCE_TRACKED:
        h = e.get(f)
        if not isinstance(h, dict):
            raise MvaultError(bad + "malformed '%s' history in '%s'" % (f, cat))
        nh = {}
        for k, v in h.items():
            if epoch_keys:
                try:
                    nk = _epoch_to_iso(k)
                except (ValueError, OverflowError):
                    raise MvaultError(bad + "malformed '%s' history key %r in '%s'" % (f, k, cat))
                if nk in nh:
                    raise MvaultError(bad + "duplicate '%s' history key in '%s'" % (f, cat))
            else:
                nk = k
                if _key_dt(k) is None:
                    raise MvaultError(bad + "malformed '%s' history key %r in '%s'" % (f, k, cat))
            if not _CHECKS[f](v):
                raise MvaultError(bad + "malformed '%s' history in '%s'" % (f, cat))
            nh[nk] = v
        out[f] = _history_sorted(nh)
    out["removed"] = {ts: False}
    out["annotations"] = []
    return out


def _migration_timestamp():
    return _fmt(_dt.datetime.now().replace(microsecond=0))


def _validate_v3(catalog, bad):
    if not isinstance(catalog.get("source"), str):
        raise MvaultError(bad + "missing source URL")
    for cat in CATEGORIES:
        entries = catalog.get(cat)
        if not isinstance(entries, list):
            raise MvaultError(bad + "missing '%s' array" % cat)
        for e in entries:
            _validate_entry_static(e, bad, cat)
            for f in TRACKED_FIELDS:
                if not _validate_history(e.get(f), _CHECKS[f]):
                    raise MvaultError(bad + "malformed '%s' history in '%s'" % (f, cat))
    return catalog


def upgrade_catalog(catalog, name, ts=None):
    """Validate a parsed catalog of any supported version.

    Returns (v3_catalog, original_version). Pure; never touches disk."""
    bad = "vault '%s' is invalid: " % name
    if not isinstance(catalog, dict):
        raise MvaultError(bad + "catalog root is not an object")
    if "version" not in catalog:
        raise MvaultError(bad + "missing catalog version field")
    version = catalog["version"]
    if not _is_int(version):
        raise MvaultError(bad + "catalog version must be an integer (got %r)" % (version,))
    if version > CATALOG_VERSION:
        raise MvaultError(bad + "unsupported catalog version %d (newest supported is %d)"
                          % (version, CATALOG_VERSION))
    if version < 1:
        raise MvaultError(bad + "unsupported catalog version %d" % version)
    if version == CATALOG_VERSION:
        return _validate_v3(catalog, bad), version
    if ts is None:
        ts = _migration_timestamp()
    out = {"version": CATALOG_VERSION}
    if version == 1:
        sid = catalog.get("source_id")
        if not isinstance(sid, str) or not sid:
            raise MvaultError(bad + "missing source_id")
        entries = catalog.get("entries")
        if not isinstance(entries, list):
            raise MvaultError(bad + "missing 'entries' array")
        out["source"] = v1_source_url(sid)
        out["episodes"] = [_migrate_entry(e, bad, "entries", True, ts) for e in entries]
        out["streams"] = []
        out["clips"] = []
    else:
        if not isinstance(catalog.get("source"), str):
            raise MvaultError(bad + "missing source URL")
        out["source"] = catalog["source"]
        for cat in CATEGORIES:
            entries = catalog.get(cat)
            if not isinstance(entries, list):
                raise MvaultError(bad + "missing '%s' array" % cat)
            out[cat] = [_migrate_entry(e, bad, cat, False, ts) for e in entries]
    return out, version


def load_vault(name):
    """Load any supported catalog version into the v3 in-memory form.

    Returns (v3_catalog, original_version). Never writes to disk."""
    _raw, catalog = _read_raw(name)
    return upgrade_catalog(catalog, name)


def load_catalog(name):
    return load_vault(name)[0]


# ---------------------------------------------------------------- source

def fetch_source(url):
    fail = "Source metadata fetch failure: could not fetch %s: " % url
    try:
        req = urllib.request.Request(url, method="GET",
                                     headers={"Accept": "application/json",
                                              "User-Agent": "mvault/1"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise MvaultError(fail + str(exc))
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise MvaultError(fail + "invalid JSON (%s)" % exc)
    if not isinstance(data, dict):
        raise MvaultError(fail + "response is not a JSON object")
    result = {}
    for cat in CATEGORIES:
        entries = data.get(cat)
        if not isinstance(entries, list):
            raise MvaultError(fail + "missing '%s' array" % cat)
        clean = []
        for idx, e in enumerate(entries):
            where = "%s[%d]" % (cat, idx)
            if not isinstance(e, dict):
                raise MvaultError(fail + "malformed entry %s" % where)
            for f in ("id", "published", "title", "description", "preview"):
                if not isinstance(e.get(f), str):
                    raise MvaultError(fail + "malformed entry %s: bad '%s'" % (where, f))
            for f in ("width", "height", "views"):
                if not _is_int(e.get(f)):
                    raise MvaultError(fail + "malformed entry %s: bad '%s'" % (where, f))
            if "likes" not in e or not (e["likes"] is None or _is_int(e["likes"])):
                raise MvaultError(fail + "malformed entry %s: bad 'likes'" % where)
            try:
                published = normalize_published(e["published"])
            except (ValueError, TypeError):
                raise MvaultError(fail + "malformed entry %s: bad 'published'" % where)
            item = {f: e[f] for f in STATIC_FIELDS + SOURCE_TRACKED}
            item["published"] = published
            clean.append(item)
        result[cat] = clean
    return result


# ---------------------------------------------------------------- sync logic

def _max_history_dt(catalog):
    best = None
    for cat in CATEGORIES:
        for e in catalog[cat]:
            for f in TRACKED_FIELDS:
                for k in e.get(f, {}):
                    d = _key_dt(k)
                    if d is not None and (best is None or d > best):
                        best = d
    return best


def sync_timestamp(catalog):
    now = _dt.datetime.now().replace(microsecond=0)
    latest = _max_history_dt(catalog)
    if latest is not None and now <= latest:
        now = latest + _dt.timedelta(seconds=1)
    return _fmt(now)


def _sort_entries(entries):
    entries.sort(key=lambda e: e["id"])
    entries.sort(key=lambda e: _key_dt(e["published"]) or _dt.datetime.min, reverse=True)


def apply_sync(catalog, source, ts, counts=None):
    if counts is None:
        counts = {}
    counts.setdefault("added", 0)
    counts.setdefault("removed", 0)
    counts.setdefault("updated", 0)
    changes = counts.setdefault("changes", [])
    # Index existing entries by id.
    existing = {}
    for cat in CATEGORIES:
        for e in catalog[cat]:
            existing.setdefault(e["id"], (cat, e))

    new_lists = {cat: [] for cat in CATEGORIES}
    seen = set()

    for cat in CATEGORIES:
        for item in source[cat]:
            sid = item["id"]
            if sid in seen:
                continue
            seen.add(sid)
            if sid in existing:
                _, entry = existing[sid]
                changed = False
                for f in SOURCE_TRACKED:
                    hist = entry[f]
                    if not hist or current_value(hist) != item[f] or \
                            type(current_value(hist)) is not type(item[f]):
                        hist[ts] = item[f]
                        changed = True
                if current_value(entry["removed"]) is not False:
                    entry["removed"][ts] = False
                    changed = True
                if changed:
                    counts["updated"] += 1
                    changes.append(("updated", sid))
            else:
                entry = {f: item[f] for f in STATIC_FIELDS}
                for f in SOURCE_TRACKED:
                    entry[f] = {ts: item[f]}
                entry["removed"] = {ts: False}
                entry["annotations"] = []
                counts["added"] += 1
                changes.append(("added", sid))
            new_lists[cat].append(entry)

    # Entries absent from the source stay in their category, marked removed.
    for cat in CATEGORIES:
        for e in catalog[cat]:
            if e["id"] in seen:
                continue
            if current_value(e["removed"]) is not True:
                e["removed"][ts] = True
                counts["removed"] += 1
                changes.append(("removed", e["id"]))
            new_lists[cat].append(e)

    for cat in CATEGORIES:
        for e in new_lists[cat]:
            for f in TRACKED_FIELDS:
                e[f] = _history_sorted(e[f])
        _sort_entries(new_lists[cat])
        catalog[cat] = new_lists[cat]
    return catalog


# ---------------------------------------------------------------- downloads

DOWNLOAD_ATTEMPTS = 3
DOWNLOAD_BACKOFF = 0.5
PARTIAL_SUFFIXES = (".part", ".partial", ".tmp", ".download", ".crdownload", ".incomplete")
_MIME_EXT = {
    "video/mp4": "mp4",
    "video/webm": "webm",
    "video/x-matroska": "mkv",
    "video/matroska": "mkv",
    "video/quicktime": "mov",
    "video/x-msvideo": "avi",
    "video/mpeg": "mpg",
    "video/ogg": "ogv",
    "video/x-flv": "flv",
    "video/3gpp": "3gp",
    "video/mp2t": "ts",
    "audio/mpeg": "mp3",
    "audio/mp4": "m4a",
    "audio/aac": "aac",
    "audio/ogg": "ogg",
    "audio/opus": "opus",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/webm": "weba",
    "audio/flac": "flac",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/pjpeg": "jpg",
    "image/png": "png",
    "image/gif": "gif",
    "image/webp": "webp",
    "image/avif": "avif",
    "image/svg+xml": "svg",
    "image/bmp": "bmp",
    "text/plain": "txt",
    "text/html": "html",
    "application/json": "json",
    "application/octet-stream": "bin",
    "application/x-mpegurl": "m3u8",
    "application/vnd.apple.mpegurl": "m3u8",
}


class TransientDownloadError(Exception):
    pass


class PermanentDownloadError(Exception):
    pass


def _nonneg_int(text):
    s = text.strip() if isinstance(text, str) else ""
    if not s.isdigit() or not s.isascii():
        raise argparse.ArgumentTypeError("expected a non-negative integer, got %r" % text)
    return int(s)


def _warn(msg):
    sys.stderr.write("mvault: warning: %s\n" % msg)


def _ext_from_content_type(ctype):
    import mimetypes
    import re
    mime = (ctype or "").split(";", 1)[0].strip().lower()
    if not mime:
        return "bin"
    if mime in _MIME_EXT:
        return _MIME_EXT[mime]
    guess = mimetypes.guess_extension(mime)
    if guess:
        return guess.lstrip(".")
    sub = mime.split("/", 1)[-1]
    if sub.startswith("x-"):
        sub = sub[2:]
    sub = sub.split("+", 1)[0]
    sub = re.sub(r"[^a-z0-9]", "", sub)
    return sub or "bin"


def _is_partial_name(fname):
    low = fname.lower()
    return fname.startswith(".") or low.endswith(PARTIAL_SUFFIXES)


def _name_has_id(fname, entry_id, other_ids=()):
    """True if the filename contains entry_id.

    A containment match is not counted when a longer id from ``other_ids`` that
    itself contains entry_id also occurs in the filename (e.g. 'ep1' vs 'ep10').
    """
    if not entry_id or entry_id not in fname:
        return False
    if fname == entry_id or fname.startswith(entry_id + "."):
        return True
    for other in other_ids:
        if other != entry_id and len(other) > len(entry_id) \
                and entry_id in other and other in fname:
            # the filename may belong to the other entry; only count it if
            # entry_id also occurs outside every occurrence of the longer id
            stripped = fname.replace(other, "\0")
            if entry_id not in stripped:
                return False
    return True


def _has_asset(directory, entry_id, other_ids=()):
    try:
        names = os.listdir(directory)
    except OSError:
        return False
    for fname in names:
        if _is_partial_name(fname):
            continue
        if _name_has_id(fname, entry_id, other_ids):
            path = os.path.join(directory, fname)
            if os.path.isfile(path):
                return True
    return False


def _safe_component(entry_id):
    return entry_id.replace("/", "_").replace("\\", "_").replace("\0", "_")


def _fetch_once(url):
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "mvault/1"})
    try:
        resp = urllib.request.urlopen(req, timeout=60)
    except urllib.error.HTTPError as exc:
        code = exc.code
        try:
            exc.close()
        except Exception:
            pass
        if code in (408, 425, 429) or code >= 500:
            raise TransientDownloadError("HTTP %d" % code)
        raise PermanentDownloadError("HTTP %d" % code)
    except (urllib.error.URLError, OSError) as exc:
        raise TransientDownloadError(str(getattr(exc, "reason", exc)))
    except ValueError as exc:
        raise PermanentDownloadError(str(exc))
    try:
        with resp:
            ctype = resp.headers.get("Content-Type", "")
            data = resp.read()
    except (OSError, ValueError) as exc:  # includes IncompleteRead, timeouts
        raise TransientDownloadError(str(exc))
    except Exception as exc:  # http.client.HTTPException etc.
        raise TransientDownloadError(str(exc))
    return ctype, data


def _fetch_with_retry(url):
    import time
    last = None
    for attempt in range(DOWNLOAD_ATTEMPTS):
        try:
            return _fetch_once(url)
        except TransientDownloadError as exc:
            last = exc
            if attempt + 1 < DOWNLOAD_ATTEMPTS:
                time.sleep(DOWNLOAD_BACKOFF * (2 ** attempt))
    raise TransientDownloadError("%s (after %d attempts)" % (last, DOWNLOAD_ATTEMPTS))


def _store(directory, basename, data):
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + basename + ".", suffix=".part", dir=directory)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, os.path.join(directory, basename))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _download_asset(kind, url, directory, entry_id, ext_override=None):
    """Download one asset; returns True on success, warns and returns False on failure."""
    try:
        ctype, data = _fetch_with_retry(url)
    except PermanentDownloadError as exc:
        _warn("%s for '%s' is unavailable (%s): skipped %s" % (kind, entry_id, exc, url))
        return False
    except TransientDownloadError as exc:
        _warn("%s download for '%s' failed (%s): skipped %s" % (kind, entry_id, exc, url))
        return False
    ext = ext_override if ext_override else _ext_from_content_type(ctype)
    basename = _safe_component(entry_id) + "." + ext
    try:
        _store(directory, basename, data)
    except OSError as exc:
        _warn("cannot save %s for '%s': %s" % (kind, entry_id, exc))
        return False
    return True


def run_downloads(name, catalog, limits, fmt=None):
    base = catalog["source"].rstrip("/")
    media_dir = os.path.join(name, "media")
    preview_dir = os.path.join(name, "previews")
    quote = urllib.parse.quote
    ok = failed = 0
    all_ids = sorted({_safe_component(e["id"]) for c in CATEGORIES for e in catalog[c]})
    for cat in CATEGORIES:
        limit = limits.get(cat)
        candidates = [e for e in catalog[cat]
                      if not _has_asset(media_dir, _safe_component(e["id"]), all_ids)]
        if limit is not None:
            candidates = candidates[:limit]
        for e in candidates:
            eid = e["id"]
            qid = quote(eid, safe="")
            murl = "%s/media/%s" % (base, qid)
            if fmt:
                murl += "." + fmt
            if _download_asset("media", murl, media_dir, eid, fmt):
                ok += 1
            else:
                failed += 1
            if not _has_asset(preview_dir, _safe_component(eid), all_ids):
                _download_asset("preview", "%s/preview/%s" % (base, qid), preview_dir, eid)
    print("Downloaded %d media file(s), %d failed" % (ok, failed))
    return ok, failed


# ---------------------------------------------------------------- viewer links

VIEWER_HOST = "127.0.0.1"
VIEWER_PORT = 8840


def viewer_link(name, category, entry_id, host=VIEWER_HOST, port=VIEWER_PORT):
    q = urllib.parse.quote
    return "http://%s:%d/catalog/%s/%s/%s" % (host, port, q(name, safe=""),
                                             q(category, safe=""), q(entry_id, safe=""))


# ---------------------------------------------------------------- digest

DIGEST_TRACKED = {
    1: SOURCE_TRACKED,
    2: SOURCE_TRACKED,
    3: TRACKED_FIELDS,
}


def _epoch_num(key):
    try:
        return int(str(key).strip())
    except ValueError:
        return float("-inf")


def _ordered_values(history, version):
    if not isinstance(history, dict):
        return []
    if version == 1:
        keys = sorted(history, key=lambda k: (_epoch_num(k), k))
    else:
        keys = sorted(history)
    return [history[k] for k in keys]


def _classify(entry, version):
    """Return (group, changed_fields) or None."""
    fields = DIGEST_TRACKED[version]
    hists = {f: _ordered_values(entry.get(f), version) for f in fields}
    if version == 3:
        rem = hists.get("removed", [])
        if rem and rem[-1] is True and (len(rem) < 2 or rem[-2] is False):
            return ("removed", [])
    if all(len(v) <= 1 for v in hists.values()):
        return ("added", [])
    changed = []
    reappeared = False
    for f in fields:
        v = hists[f]
        if len(v) >= 2 and v[-1] != v[-2]:
            if f == "removed":
                reappeared = v[-1] is False and v[-2] is True
                if not reappeared:
                    continue
            else:
                changed.append(f)
    if reappeared:
        changed.insert(0, "reappeared")
    if changed:
        return ("updated", changed)
    return None


def _digest_title(entry, version):
    vals = _ordered_values(entry.get("title"), version)
    if vals and isinstance(vals[-1], str):
        return vals[-1]
    return "(untitled %s)" % entry.get("id", "?")


def cmd_digest(args):
    name = args.name
    _raw, raw = _read_raw(name)
    # Validate with the (pure, in-memory) upgrade path; raw catalog is not modified.
    import copy
    upgrade_catalog(copy.deepcopy(raw), name, ts="1970-01-01T00:00:00")
    version = raw["version"]
    if version == 1:
        groups = [("Entries", "entries", raw["entries"])]
        source = v1_source_url(raw["source_id"])
    else:
        groups = [(cat.capitalize(), cat, raw[cat]) for cat in CATEGORIES]
        source = raw["source"]
    labels = [("removed", "Removed"), ("added", "Added"), ("updated", "Updated")]
    lines = []
    for title, lcat, entries in groups:
        buckets = {"removed": [], "added": [], "updated": []}
        for e in entries:
            res = _classify(e, version)
            if res is None:
                continue
            group, changed = res
            text = _digest_title(e, version)
            if changed:
                text += " (%s)" % ", ".join(changed)
            text += " " + viewer_link(name, "entries" if version == 1 else lcat, e.get("id", ""))
            buckets[group].append(text)
        if not any(buckets.values()):
            continue
        if lines:
            lines.append("")
        lines.append("%s:" % title)
        for key, label in labels:
            if not buckets[key]:
                continue
            lines.append("  %s (%d):" % (label, len(buckets[key])))
            for text in buckets[key]:
                lines.append("    - %s" % text)
    if not lines:
        lines.append("No notable changes found.")
    lines.append("")
    now = _fmt(_dt.datetime.now().replace(microsecond=0))
    lines.append("Digest of vault '%s' (catalog version %d) generated at %s from %s"
                 % (name, version, now, source))
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


# ---------------------------------------------------------------- viewer

V1_CATEGORIES = ("entries",)
RECENT_COOKIE = "mvault_recent"
RECENT_MAX = 20


def _viewer_vault(name):
    """Return (raw_catalog, version) for a vault, or raise MvaultError."""
    import copy
    if not name or name in (".", "..") or "\0" in name:
        raise MvaultError("vault '%s' does not exist" % name)
    _raw, raw = _read_raw(name)
    try:
        upgrade_catalog(copy.deepcopy(raw), name, ts="1970-01-01T00:00:00")
    except MvaultError:
        # The viewer is read-only and lenient: serve any readable catalog
        # whose version is supported, even if strict validation fails.
        if not isinstance(raw, dict):
            raise
        version = raw.get("version")
        if not _is_int(version) or not 1 <= version <= CATALOG_VERSION:
            raise
    return raw, raw["version"]


def _valid_categories(version):
    return V1_CATEGORIES if version == 1 else CATEGORIES


def _default_category(version):
    return "entries" if version == 1 else "episodes"


def _cat_url(name, category, entry_id=None):
    q = urllib.parse.quote
    url = "/catalog/%s/%s" % (q(name, safe=""), q(category, safe=""))
    if entry_id is not None:
        url += "/" + q(entry_id, safe="")
    return url


def _media_names(name):
    try:
        names = os.listdir(os.path.join(name, "media"))
    except OSError:
        return []
    out = []
    for fname in names:
        if _is_partial_name(fname):
            continue
        if os.path.isfile(os.path.join(name, "media", fname)):
            out.append(fname)
    return out


_CSS = """
body{font-family:sans-serif;margin:2em;max-width:60em}
table{border-collapse:collapse;width:100%}
td,th{border:1px solid #ccc;padding:.3em .6em;text-align:left}
tr.downloaded td.state{color:#060;font-weight:bold}
tr.not-downloaded td.state{color:#999}
tr.removed{text-decoration:line-through;background:#fee;color:#900}
tr.highlight{outline:3px solid #36c;background:#eef}
.notice{padding:.5em;background:#fdd;border:1px solid #c00}
nav a{margin-right:1em}
"""


def _page(title, body):
    import html
    return ("<!DOCTYPE html>\n<html><head><meta charset=\"utf-8\">"
            "<title>%s</title><style>%s</style></head><body>\n%s\n</body></html>\n"
            % (html.escape(title), _CSS, body)).encode("utf-8")


def _parse_recent(cookie_header):
    from http.cookies import SimpleCookie, CookieError
    if not cookie_header:
        return []
    c = SimpleCookie()
    try:
        c.load(cookie_header)
    except CookieError:
        return []
    m = c.get(RECENT_COOKIE)
    if m is None:
        return []
    try:
        data = json.loads(urllib.parse.unquote(m.value))
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    return [x for x in data if isinstance(x, str)]


def _recent_cookie(recent):
    val = urllib.parse.quote(json.dumps(recent[:RECENT_MAX], separators=(",", ":")), safe="")
    expires = (_dt.datetime.utcnow() + _dt.timedelta(days=365)).strftime(
        "%a, %d %b %Y %H:%M:%S GMT")
    return "%s=%s; Path=/; Max-Age=31536000; Expires=%s; SameSite=Lax" % (
        RECENT_COOKIE, val, expires)


NOTFOUND_COOKIE = "mvault_notfound"
_PENDING_NOTFOUND = []


def _parse_notfound(header):
    if not header:
        return None
    for part in header.split(";"):
        k, _, v = part.strip().partition("=")
        if k == NOTFOUND_COOKIE and v:
            return urllib.parse.unquote(v)
    return None


def render_landing(recent, notfound=None):
    import html
    esc = html.escape
    parts = ["<h1>mvault viewer</h1>"]
    if notfound is not None:
        parts.append("<p class=\"notice vault-not-found\" id=\"vault-not-found\">"
                     "Vault not found: '%s'</p>" % esc(notfound))
    parts.append("<form method=\"post\" action=\"/\">"
                 "<label for=\"catalog\">Vault name</label> "
                 "<input type=\"text\" id=\"catalog\" name=\"catalog\" required> "
                 "<button type=\"submit\">Open</button></form>")
    items = []
    for name in recent:
        try:
            _raw, version = _viewer_vault(name)
            target = _cat_url(name, _default_category(version))
        except MvaultError:
            continue
        items.append("<li><a class=\"recent-vault\" href=\"%s\">%s</a></li>"
                     % (esc(target), esc(name)))
    if items:
        parts.append("<h2>Recent vaults</h2><ul id=\"recent-vaults\">%s</ul>" % "".join(items))
    return _page("mvault viewer", "\n".join(parts))


def render_listing(name, raw, version, category, highlight=None):
    import html
    esc = html.escape
    entries = raw.get(category, [])
    if not isinstance(entries, list):
        entries = []
    media = _media_names(name)
    parts = ["<p><a href=\"/\">&larr; Home</a></p>",
             "<h1>Vault '%s' &mdash; %s</h1>" % (esc(name), esc(category))]
    nav = []
    for c in _valid_categories(version):
        if c == category:
            nav.append("<strong>%s</strong>" % esc(c))
        else:
            nav.append("<a href=\"%s\">%s</a>" % (esc(_cat_url(name, c)), esc(c)))
    parts.append("<nav>%s</nav>" % "".join(nav))
    rows = []
    for e in entries:
        if not isinstance(e, dict):
            continue
        eid = e.get("id", "")
        if not isinstance(eid, str):
            eid = "" if eid is None else str(eid)
        vals = _ordered_values(e.get("title"), version)
        title = vals[-1] if vals and isinstance(vals[-1], str) else "(untitled %s)" % eid
        downloaded = bool(eid) and any(eid in f for f in media)
        classes = ["entry", "downloaded" if downloaded else "not-downloaded"]
        removed = False
        if version == 3:
            rv = _ordered_values(e.get("removed"), version)
            removed = bool(rv) and rv[-1] is True
            classes.append("removed" if removed else "active")
        if highlight is not None and eid == highlight:
            classes.append("highlight")
        state = "downloaded" if downloaded else "not downloaded"
        if removed:
            state += ", removed"
        rows.append(
            "<li id=\"entry-%s\" class=\"%s\" data-id=\"%s\" data-downloaded=\"%s\"%s>"
            "<a class=\"title\" href=\"%s\">%s</a> <span class=\"id\">%s</span> "
            "<span class=\"state\">%s%s</span></li>"
            % (esc(eid), " ".join(classes), esc(eid), "true" if downloaded else "false",
               (" data-removed=\"%s\"" % ("true" if removed else "false")) if version == 3 else "",
               esc(_cat_url(name, category, eid)), esc(title), esc(eid),
               "&#10003; " if downloaded else "&#10007; ", esc(state)))
    if rows:
        parts.append("<ul class=\"entries\" id=\"entries\">%s</ul>" % "".join(rows))
    else:
        parts.append("<p>No entries.</p>")
    title = "%s / %s" % (name, category)
    if highlight is not None:
        title += " / " + highlight
    return _page(title, "\n".join(parts))


def _sorted_history_items(history, version):
    """Chronologically ordered (key, value) pairs, version-aware."""
    if not isinstance(history, dict):
        return []
    if version == 1:
        keys = sorted(history, key=lambda k: (_epoch_num(k), k))
    else:
        keys = sorted(history)
    return [(k, history[k]) for k in keys]


def _chart_ts(key, version):
    if version == 1:
        try:
            return _epoch_to_iso(key)
        except (ValueError, OverflowError):
            return str(key)
    return key


def chart_points(history, version):
    return [{"timestamp": _chart_ts(k, version), "value": v}
            for k, v in _sorted_history_items(history, version)]


def detail_source_link(raw, version, entry_id):
    if version == 1:
        return "%s/entry/%s" % (v1_source_url(str(raw.get("source_id", ""))), entry_id)
    return "%s/entry/%s" % (raw.get("source", ""), entry_id)


def _pick_asset(names, entry_id, other_ids=()):
    """Choose the saved filename that best matches entry_id, or None."""
    if not entry_id:
        return None
    names = sorted(n for n in names if entry_id in n)
    if not names:
        return None
    for n in names:
        if n == entry_id or n.startswith(entry_id + "."):
            return n
    for n in names:
        if _name_has_id(n, entry_id, other_ids):
            return n
    return names[0]


def _asset_names(name, sub):
    d = os.path.join(name, sub)
    try:
        names = os.listdir(d)
    except OSError:
        return []
    return [f for f in names
            if not _is_partial_name(f) and os.path.isfile(os.path.join(d, f))]


def _all_ids(raw, version):
    ids = []
    for c in _valid_categories(version):
        lst = raw.get(c)
        if isinstance(lst, list):
            ids.extend(str(e.get("id")) for e in lst if isinstance(e, dict))
    return ids


def _svg_chart(points):
    import html
    nums = [p["value"] for p in points if _is_int(p["value"]) or isinstance(p["value"], float)]
    if len(points) < 2 or not nums:
        return ""
    w, h, pad = 600.0, 160.0, 10.0
    lo, hi = min(nums), max(nums)
    span = (hi - lo) or 1
    n = len(points)
    coords = []
    for i, p in enumerate(points):
        v = p["value"]
        if v is None or isinstance(v, bool) or not isinstance(v, (int, float)):
            continue
        x = pad + (w - 2 * pad) * i / (n - 1)
        y = h - pad - (h - 2 * pad) * (v - lo) / span
        coords.append("%.1f,%.1f" % (x, y))
    title = "%s .. %s" % (points[0]["timestamp"], points[-1]["timestamp"])
    return ("<svg class=\"chart-svg\" width=\"%d\" height=\"%d\" viewBox=\"0 0 %d %d\">"
            "<title>%s</title><polyline fill=\"none\" stroke=\"#36c\" stroke-width=\"2\" "
            "points=\"%s\"/></svg>" % (w, h, w, h, html.escape(title), " ".join(coords)))


_TIMECODE_RE = None


def parse_timecode(value):
    """Parse SS, MM:SS or HH:MM:SS into whole seconds; raise ValueError if invalid."""
    import re
    global _TIMECODE_RE
    if _is_int(value) and value >= 0:
        return value
    if not isinstance(value, str):
        raise ValueError("timecode must be a string in SS, MM:SS or HH:MM:SS format")
    if _TIMECODE_RE is None:
        _TIMECODE_RE = re.compile(r"[0-9]+(?::[0-9]+){0,2}\Z")
    s = value.strip()
    if not _TIMECODE_RE.match(s):
        raise ValueError("invalid timecode %r: expected SS, MM:SS or HH:MM:SS "
                         "with non-negative integer components" % (value,))
    total = 0
    for part in s.split(":"):
        total = total * 60 + int(part)
    return total


def _fmt_timecode(seconds):
    if not _is_int(seconds):
        return str(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        clock = "%d:%02d:%02d" % (h, m, s)
    else:
        clock = "%d:%02d" % (m, s)
    return "%d seconds (%s)" % (seconds, clock)


def _render_annotations(name, category, eid, entry):
    import html
    esc = html.escape
    anns = entry.get("annotations")
    if not isinstance(anns, list):
        anns = []
    base = _cat_url(name, category, eid)
    items = []
    for a in anns:
        if not isinstance(a, dict):
            continue
        aid = a.get("id", "")
        aid = aid if isinstance(aid, str) else str(aid)
        tc = a.get("timecode")
        title = a.get("title")
        title = title if isinstance(title, str) else ""
        body = a.get("body")
        body_html = ("<p class=\"annotation-body\">%s</p>" % esc(body)) \
            if isinstance(body, str) else ""
        href = "%s?timecode=%s" % (base, tc if _is_int(tc) else "")
        items.append(
            "<li class=\"annotation\" id=\"annotation-%s\" data-id=\"%s\" data-timecode=\"%s\">"
            "<a class=\"annotation-timecode\" href=\"%s\">%s</a> "
            "<span class=\"annotation-title\">%s</span>%s</li>"
            % (esc(aid), esc(aid), esc(str(tc)), esc(href), esc(_fmt_timecode(tc)),
               esc(title), body_html))
    out = ["<h2>Annotations</h2>"]
    if items:
        out.append("<ol class=\"annotations\" id=\"annotations\">%s</ol>" % "".join(items))
    else:
        out.append("<p class=\"no-annotations\" id=\"no-annotations\">No annotations.</p>")
    return "\n".join(out)


def render_detail(name, raw, version, category, entry, timecode=None):
    import html
    esc = html.escape
    q = urllib.parse.quote
    eid = entry.get("id", "")
    eid = eid if isinstance(eid, str) else str(eid)

    def cur(field):
        vals = _ordered_values(entry.get(field), version)
        return vals[-1] if vals else None

    title = cur("title")
    if not isinstance(title, str):
        title = "(untitled %s)" % eid
    desc = cur("description")
    desc = desc if isinstance(desc, str) else ""
    published = entry.get("published", "")
    width, height = entry.get("width"), entry.get("height")
    src = detail_source_link(raw, version, eid)
    others = _all_ids(raw, version)

    parts = ["<p><a class=\"back\" id=\"back-link\" href=\"%s\">&larr; Back to %s / %s</a></p>"
             % (esc(_cat_url(name, category)), esc(name), esc(category)),
             "<h1 class=\"entry-title\" id=\"title\">%s</h1>" % esc(title)]
    if version == 3:
        rv = cur("removed")
        if rv is True:
            parts.append("<p class=\"notice removed\" id=\"removed\">This entry has been "
                         "removed from the source.</p>")

    media = _pick_asset(_asset_names(name, "media"), eid, others)
    if media:
        murl = "/vault/%s/media/%s" % (q(name, safe=""), q(media, safe=""))
        vsrc = murl + ("#t=%d" % timecode if timecode is not None else "")
        parts.append("<div class=\"media\"><video id=\"media-player\" controls "
                     "preload=\"metadata\" src=\"%s\"%s></video>"
                     "<p><a class=\"media-link\" href=\"%s\">%s</a></p></div>"
                     % (esc(vsrc),
                        (" data-timecode=\"%d\"" % timecode) if timecode is not None else "",
                        esc(murl), esc(media)))
        if timecode is not None:
            parts.append(
                "<script>(function(){var v=document.getElementById('media-player');"
                "var t=%d;function seek(){try{v.currentTime=t;}catch(e){}}"
                "if(v.readyState>=1){seek();}else{v.addEventListener('loadedmetadata',seek,"
                "{once:true});}})();</script>" % timecode)
    else:
        parts.append("<p class=\"no-media\" id=\"no-media\">Media not downloaded.</p>")
    if timecode is not None:
        parts.append("<p class=\"seek\" id=\"seek-timecode\" data-timecode=\"%d\">"
                     "Playback position: %s</p>" % (timecode, esc(_fmt_timecode(timecode))))
    if _pick_asset(_asset_names(name, "previews"), eid, others):
        purl = "/vault/%s/preview/%s" % (q(name, safe=""), q(eid, safe=""))
        parts.append("<p><img class=\"preview\" id=\"preview\" alt=\"preview\" "
                     "style=\"max-width:320px\" src=\"%s\"></p>" % esc(purl))

    parts.append(
        "<dl class=\"metadata\" id=\"metadata\">"
        "<dt>ID</dt><dd class=\"entry-id\" id=\"entry-id\">%s</dd>"
        "<dt>Description</dt><dd class=\"description\" id=\"description\">%s</dd>"
        "<dt>Published</dt><dd class=\"published\" id=\"published\">%s</dd>"
        "<dt>Dimensions</dt><dd class=\"dimensions\" id=\"dimensions\">"
        "<span class=\"width\">%s</span>x<span class=\"height\">%s</span></dd>"
        "<dt>Source</dt><dd><a class=\"source-link\" id=\"source-link\" href=\"%s\">%s</a></dd>"
        "</dl>"
        % (esc(eid), esc(desc), esc(str(published)), esc(str(width)), esc(str(height)),
           esc(src), esc(src)))

    charts = {f: chart_points(entry.get(f), version) for f in ("views", "likes")}
    payload = json.dumps(charts, ensure_ascii=False).replace("</", "<\\/")
    parts.append("<script type=\"application/json\" id=\"chart-data\">%s</script>" % payload)
    for f in ("views", "likes"):
        svg = _svg_chart(charts[f])
        if svg:
            parts.append("<h2>%s</h2><div class=\"chart\" id=\"chart-%s\" data-field=\"%s\">%s</div>"
                         % (f.capitalize(), f, f, svg))
    if version == 3:
        parts.append(_render_annotations(name, category, eid, entry))
    return _page("%s - %s" % (title, name), "\n".join(parts))


def _guess_mime(fname, fallback):
    import mimetypes
    ext = fname.rsplit(".", 1)[-1].lower() if "." in fname else ""
    for mime, e in _MIME_EXT.items():
        if e == ext and ext not in ("bin",):
            return mime
    guess = mimetypes.guess_type(fname)[0]
    return guess or fallback


def _is_traversal(seg):
    return seg in (".", "..") or "/" in seg or "\\" in seg or "\0" in seg


def _safe_filename(fname):
    return bool(fname) and fname not in (".", "..") and "/" not in fname \
        and "\\" not in fname and "\0" not in fname


import threading as _threading

_ANNOTATION_LOCK = _threading.Lock()


def _validate_annotation_payload(method, payload):
    """Return an error message for an invalid payload, or None."""
    if method == "POST":
        for f in ("title", "timecode"):
            if f not in payload or payload[f] is None:
                return "Missing required field '%s'." % f
        if not isinstance(payload["title"], str):
            return "Field 'title' must be a string."
        try:
            parse_timecode(payload["timecode"])
        except ValueError as exc:
            return "Invalid 'timecode' format: %s" % exc
        if payload.get("body") is not None and not isinstance(payload["body"], str):
            return "Field 'body' must be a string or null."
        return None
    if "id" not in payload or payload["id"] is None:
        return "Missing required field 'id'."
    if not isinstance(payload["id"], str):
        return "Field 'id' must be a string."
    if method == "PATCH":
        if "title" not in payload and "body" not in payload:
            return "At least one of 'title' or 'body' is required."
        if "title" in payload and not isinstance(payload["title"], str):
            return "Field 'title' must be a string."
        if "body" in payload and payload["body"] is not None \
                and not isinstance(payload["body"], str):
            return "Field 'body' must be a string or null."
    return None


def _new_annotation_id(existing):
    import uuid
    used = {a.get("id") for a in existing if isinstance(a, dict)}
    while True:
        aid = uuid.uuid4().hex[:12]
        if aid not in used:
            return aid


def annotation_request(name, category, eid, method, payload):
    """Apply an annotation mutation. Returns (status, location_or_error_message)."""
    msg = _validate_annotation_payload(method, payload)
    if msg is not None:
        return 400, msg
    with _ANNOTATION_LOCK:
        try:
            raw, version = _viewer_vault(name)
        except MvaultError:
            return 404, "Vault '%s' not found." % name
        if category not in _valid_categories(version):
            return 404, "Unknown category '%s' for vault '%s'." % (category, name)
        entries = raw.get(category)
        if not isinstance(entries, list) or not any(
                isinstance(e, dict) and str(e.get("id")) == eid for e in entries):
            return 404, "No entry '%s' in %s / %s." % (eid, name, category)
        if version < CATALOG_VERSION:
            try:
                catalog, _v = upgrade_catalog(raw, name, ts=_migration_timestamp())
            except MvaultError as exc:
                return 500, "Automatic migration to catalog version %d failed: %s" % (
                    CATALOG_VERSION, exc)
            except Exception as exc:  # defensive: never leak a traceback
                return 500, "Automatic migration to catalog version %d failed: %s" % (
                    CATALOG_VERSION, exc)
            new_category = "episodes" if version == 1 else category
        else:
            catalog, new_category = raw, category
        entry = None
        for e in catalog.get(new_category, []):
            if isinstance(e, dict) and str(e.get("id")) == eid:
                entry = e
                break
        if entry is None:
            return 404, "No entry '%s' in %s / %s." % (eid, name, new_category)
        anns = entry.get("annotations")
        if not isinstance(anns, list):
            anns = []
            entry["annotations"] = anns
        location = _cat_url(name, new_category, eid)
        if method == "POST":
            seconds = parse_timecode(payload["timecode"])
            anns.append({"id": _new_annotation_id(anns), "timecode": seconds,
                         "title": payload["title"], "body": payload.get("body")})
            location += "?timecode=%d" % seconds
        else:
            idx = None
            for i, a in enumerate(anns):
                if isinstance(a, dict) and a.get("id") == payload["id"]:
                    idx = i
                    break
            if idx is None:
                return 404, "No annotation '%s' on entry '%s'." % (payload["id"], eid)
            if method == "PATCH":
                for f in ("title", "body"):
                    if f in payload:
                        anns[idx][f] = payload[f]
            else:
                del anns[idx]
        try:
            write_catalog(name, catalog)
        except OSError as exc:
            return 500, "Cannot save catalog for vault '%s': %s" % (name, exc)
        return 303, location


def make_handler():
    from http.server import BaseHTTPRequestHandler

    class Handler(BaseHTTPRequestHandler):
        server_version = "mvault"
        sys_version = ""

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, body=b"", ctype="text/html; charset=utf-8", headers=()):
            self.send_response(code)
            for k, v in headers:
                self.send_header(k, v)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _redirect(self, location, headers=(), code=302):
            import html
            body = _page("Redirect", "<p>Redirecting to <a href=\"%s\">%s</a></p>"
                         % (html.escape(location), html.escape(location)))
            self._send(code, body, headers=[("Location", location)] + list(headers))

        def _error(self, code, msg):
            import html
            self._send(code, _page("Error %d" % code, "<h1>Error %d</h1><p>%s</p>"
                                   "<p><a href=\"/\">Home</a></p>" % (code, html.escape(msg))))

        def _safe(self, fn):
            try:
                fn()
            except Exception:
                try:
                    self._error(400, "The request could not be processed.")
                except Exception:
                    pass

        def do_GET(self):
            self._safe(self._get)

        def do_HEAD(self):
            self._safe(self._get)

        def do_POST(self):
            self._safe(self._post)

        def _get(self):
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            recent = _parse_recent(self.headers.get("Cookie"))
            if path in ("/", ""):
                qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
                nf = qs.get("notfound", [None])[0]
                headers = []
                cnf = _parse_notfound(self.headers.get("Cookie"))
                if nf is None and cnf is not None:
                    nf = cnf
                    _PENDING_NOTFOUND[:] = []
                elif nf is None and _PENDING_NOTFOUND:
                    nf = _PENDING_NOTFOUND.pop()
                if cnf is not None:
                    headers.append(("Set-Cookie", NOTFOUND_COOKIE + "=; Path=/; Max-Age=0"))
                self._send(200, render_landing(recent, nf), headers=headers)
                return
            segs = path.split("/")[1:]
            if segs and segs[0] == "vault":
                self._static(segs[1:])
                return
            if segs and segs[-1] == "" and len(segs) > 1:
                segs = segs[:-1]
            if not segs or segs[0] != "catalog":
                self._error(404, "Not found.")
                return
            segs = [urllib.parse.unquote(s) for s in segs[1:]]
            if not segs or not segs[0]:
                self._redirect("/")
                return
            if len(segs) > 3:
                self._error(404, "Not found.")
                return
            name = segs[0]
            try:
                raw, version = _viewer_vault(name)
            except MvaultError:
                _PENDING_NOTFOUND[:] = [name]
                self._redirect("/", [("Set-Cookie", "%s=%s; Path=/; SameSite=Lax" % (
                    NOTFOUND_COOKIE, urllib.parse.quote(name, safe="")))])
                return
            recent = [name] + [r for r in recent if r != name]
            cookie = [("Set-Cookie", _recent_cookie(recent))]
            default = _default_category(version)
            if len(segs) == 1:
                self._redirect(_cat_url(name, default), cookie)
                return
            category = segs[1]
            if category not in _valid_categories(version):
                self._redirect(_cat_url(name, default), cookie)
                return
            if len(segs) == 2:
                self._send(200, render_listing(name, raw, version, category), headers=cookie)
                return
            eid = segs[2]
            cat_entries = raw.get(category, [])
            if not isinstance(cat_entries, list):
                cat_entries = []
            entry = None
            for e in cat_entries:
                if isinstance(e, dict) and str(e.get("id")) == eid:
                    entry = e
                    break
            if entry is None:
                import html
                body = _page("Entry not found", "<h1>Entry not found</h1>"
                             "<p class=\"notice entry-not-found\">No entry '%s' in %s / %s.</p>"
                             "<p><a href=\"%s\">&larr; Back to %s</a></p>"
                             % (html.escape(eid), html.escape(name), html.escape(category),
                                html.escape(_cat_url(name, category)), html.escape(category)))
                self._send(404, body, headers=cookie)
                return
            qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            timecode = None
            tvals = qs.get("timecode")
            if tvals:
                try:
                    timecode = parse_timecode(tvals[0])
                except ValueError:
                    timecode = None
            self._send(200, render_detail(name, raw, version, category, entry, timecode),
                       headers=cookie)

        def _vault_not_found(self, name):
            _PENDING_NOTFOUND[:] = [name]
            self._redirect("/", [("Set-Cookie", "%s=%s; Path=/; SameSite=Lax" % (
                NOTFOUND_COOKIE, urllib.parse.quote(name, safe="")))])

        def _static(self, raw_segs):
            segs = [urllib.parse.unquote(s) for s in raw_segs]
            if any(_is_traversal(s) for s in segs[1:]) or (
                    segs and ".." in segs[0].replace("\\", "/").split("/")):
                self._error(403, "Forbidden.")
                return
            if not segs or not segs[0]:
                self._error(404, "Not found.")
                return
            name = segs[0]
            if len(segs) != 3 or segs[1] not in ("media", "preview"):
                self._error(404, "Not found.")
                return
            try:
                _viewer_vault(name)
            except MvaultError:
                self._vault_not_found(name)
                return
            kind, target = segs[1], segs[2]
            if not _safe_filename(target):
                self._error(403, "Forbidden.")
                return
            if kind == "media":
                directory = os.path.join(name, "media")
                fname = target
                fallback = "application/octet-stream"
            else:
                directory = os.path.join(name, "previews")
                try:
                    raw, version = _viewer_vault(name)
                    others = _all_ids(raw, version)
                except MvaultError:
                    others = []
                fname = _pick_asset(_asset_names(name, "previews"), target, others)
                fallback = "image/jpeg"
                if fname is None:
                    self._error(404, "Preview not found.")
                    return
            path = os.path.join(directory, fname)
            base = os.path.realpath(directory)
            real = os.path.realpath(path)
            if os.path.commonpath([base, real]) != base:
                self._error(403, "Forbidden.")
                return
            if _is_partial_name(fname) or not os.path.isfile(real):
                self._error(404, "File not found.")
                return
            try:
                with open(real, "rb") as fh:
                    data = fh.read()
            except OSError:
                self._error(404, "File not found.")
                return
            ctype = _guess_mime(fname, fallback)
            if kind == "preview" and not ctype.startswith("image/"):
                ctype = "image/jpeg"
            rng = self.headers.get("Range")
            if rng and rng.startswith("bytes=") and "," not in rng and data:
                start_s, _, end_s = rng[6:].strip().partition("-")
                try:
                    total = len(data)
                    if start_s == "":
                        start, end = max(0, total - int(end_s)), total - 1
                    else:
                        start = int(start_s)
                        end = int(end_s) if end_s else total - 1
                    end = min(end, total - 1)
                    if start <= end and start < total:
                        self._send(206, data[start:end + 1], ctype, headers=[
                            ("Accept-Ranges", "bytes"),
                            ("Content-Range", "bytes %d-%d/%d" % (start, end, total))])
                        return
                except ValueError:
                    pass
            self._send(200, data, ctype, headers=[("Accept-Ranges", "bytes")])

        def do_PATCH(self):
            self._safe(lambda: self._annotate("PATCH"))

        def do_DELETE(self):
            self._safe(lambda: self._annotate("DELETE"))

        def _read_body(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            return self.rfile.read(length) if length > 0 else b""

        def _annotate(self, method):
            parsed = urllib.parse.urlsplit(self.path)
            segs = parsed.path.split("/")[1:]
            if segs and segs[-1] == "" and len(segs) > 1:
                segs = segs[:-1]
            if len(segs) != 4 or segs[0] != "catalog":
                self._error(404 if method == "POST" else 405,
                            "Not found." if method == "POST" else "Method not allowed.")
                return
            name, category, eid = [urllib.parse.unquote(s) for s in segs[1:]]
            data = self._read_body()
            try:
                payload = json.loads(data.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                self._error(400, "Malformed JSON request body.")
                return
            if not isinstance(payload, dict):
                self._error(400, "Malformed JSON request body: expected a JSON object.")
                return
            status, result = annotation_request(name, category, eid, method, payload)
            if status >= 400:
                self._error(status, result)
                return
            self._redirect(result, code=303)

        def _post(self):
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path.startswith("/catalog/"):
                self._annotate("POST")
                return
            if parsed.path not in ("/", ""):
                self._error(404, "Not found.")
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            data = self.rfile.read(length) if length > 0 else b""
            try:
                form = urllib.parse.parse_qs(data.decode("utf-8", "replace"),
                                             keep_blank_values=True)
            except Exception:
                form = {}
            vals = form.get("catalog")
            value = vals[0].strip() if vals else ""
            if not value:
                self._redirect("/")
                return
            self._redirect("/catalog/" + urllib.parse.quote(value, safe=""))

    return Handler


def cmd_serve(args):
    import threading
    import webbrowser
    from http.server import ThreadingHTTPServer
    host, port = args.host, args.port
    try:
        httpd = ThreadingHTTPServer((host, port), make_handler())
    except (OSError, OverflowError) as exc:
        raise MvaultError("cannot bind %s:%s: %s" % (host, port, exc))
    httpd.daemon_threads = True
    url_host = "[%s]" % host if ":" in host else host
    url = "http://%s:%d/" % (url_host, port)
    if args.name:
        try:
            _raw, version = _viewer_vault(args.name)
            url = url.rstrip("/") + _cat_url(args.name, _default_category(version))
        except MvaultError:
            url += "catalog/" + urllib.parse.quote(args.name, safe="")
    print("Serving mvault viewer at http://%s:%d/ (Ctrl-C to stop)" % (url_host, port))
    sys.stdout.flush()

    def _open():
        try:
            webbrowser.open(url)
        except Exception:
            pass
    if not os.environ.get("MVAULT_NO_BROWSER"):
        threading.Thread(target=_open, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


# ---------------------------------------------------------------- commands

def cmd_init(args):
    name, url = args.name, args.url
    if os.path.lexists(name):
        raise MvaultError("vault '%s' already exists" % name)
    try:
        os.makedirs(name)
    except OSError as exc:
        raise MvaultError("cannot create vault '%s': %s" % (name, exc))
    catalog = {"version": CATALOG_VERSION, "source": url}
    for cat in CATEGORIES:
        catalog[cat] = []
    write_catalog(name, catalog)
    print("Initialized vault '%s'" % name)
    return 0


def cmd_sync(args):
    name = args.name
    catalog = load_catalog(name)
    counts = None
    if not args.skip_metadata:
        source = fetch_source(catalog["source"])
        ts = sync_timestamp(catalog)
        counts = {}
        apply_sync(catalog, source, ts, counts)
        try:
            write_catalog(name, catalog)
        except OSError as exc:
            raise MvaultError("cannot write catalog for vault '%s': %s" % (name, exc))
        print("Synced vault '%s' at %s" % (name, ts))
        sys.stdout.flush()
    if not args.skip_download:
        limits = {"episodes": args.episodes, "streams": args.streams, "clips": args.clips}
        run_downloads(name, catalog, limits, args.format)
    if counts is not None:
        print("Summary: %d added, %d removed, %d updated"
              % (counts["added"], counts["removed"], counts["updated"]))
        where = {}
        for cat in CATEGORIES:
            for e in catalog[cat]:
                where.setdefault(e["id"], (cat, e))
        for kind, eid in counts.get("changes", []):
            if eid not in where:
                continue
            cat, e = where[eid]
            title = current_value(e.get("title", {}))
            if not isinstance(title, str):
                title = "(untitled %s)" % eid
            print("  - %s: %s %s" % (kind.capitalize(), title, viewer_link(name, cat, eid)))
    return 0


def cmd_migrate(args):
    name = args.name
    catalog, version = load_vault(name)
    if version == CATALOG_VERSION:
        print("Vault '%s' is already at catalog version %d" % (name, CATALOG_VERSION))
        return 0
    try:
        write_catalog(name, catalog)
    except OSError as exc:
        raise MvaultError("cannot migrate vault '%s': %s" % (name, exc))
    print("Migrated vault '%s' from version %d to version %d" % (name, version, CATALOG_VERSION))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="mvault", allow_abbrev=False,
        description="Create local vaults for media-platform metadata and "
                    "record tracked-field history by sync timestamp.")
    sub = parser.add_subparsers(dest="command", metavar="<subcommand>")
    p_init = sub.add_parser("init", help="create a new vault",
                            description="Create a new vault with an empty catalog.")
    p_init.add_argument("name", help="vault directory name")
    p_init.add_argument("url", help="source metadata URL")
    p_init.set_defaults(func=cmd_init)
    p_sync = sub.add_parser("sync", allow_abbrev=False, help="sync a vault from its source",
                            description="Fetch source metadata and update the catalog.")
    p_sync.add_argument("name", help="vault directory name")
    for cat in CATEGORIES:
        p_sync.add_argument("--" + cat, type=_nonneg_int, default=None, metavar="N",
                            help="maximum number of %s media downloads" % cat[:-1])
    p_sync.add_argument("--skip-metadata", action="store_true",
                        help="skip source fetch and metadata update")
    p_sync.add_argument("--skip-download", action="store_true",
                        help="skip media and preview downloads")
    p_sync.add_argument("--format", default=None, metavar="FMT",
                        help="override media download format and extension")
    p_sync.set_defaults(func=cmd_sync)
    p_dig = sub.add_parser("digest", help="summarize notable changes in a vault",
                           description="Print a read-only summary of notable changes.")
    p_dig.add_argument("name", help="vault directory name")
    p_dig.set_defaults(func=cmd_digest)
    p_mig = sub.add_parser("migrate", help="upgrade a vault catalog to version 3",
                           description="Convert a legacy (v1/v2) catalog to version 3 on disk.")
    p_mig.add_argument("name", help="vault directory name")
    p_mig.set_defaults(func=cmd_migrate)
    p_srv = sub.add_parser("serve", allow_abbrev=False, help="run the local browser viewer",
                           description="Start the local viewer web server.")
    p_srv.add_argument("name", nargs="?", default=None, help="vault directory name")
    p_srv.add_argument("--host", default=VIEWER_HOST, help="bind host (default 127.0.0.1)")
    p_srv.add_argument("--port", type=_nonneg_int, default=VIEWER_PORT,
                       help="bind port (default 8840)")
    p_srv.set_defaults(func=cmd_serve)
    return parser


def main(argv=None):
    parser = build_parser()
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        parser.print_usage(sys.stderr)
        sys.stderr.write("mvault: error: a subcommand is required (init, sync, migrate, digest, serve)\n")
        return 2
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_usage(sys.stderr)
        sys.stderr.write("mvault: error: a subcommand is required (init, sync, migrate, digest, serve)\n")
        return 2
    try:
        return args.func(args)
    except MvaultError as exc:
        _err(str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
