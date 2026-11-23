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
            else:
                entry = {f: item[f] for f in STATIC_FIELDS}
                for f in SOURCE_TRACKED:
                    entry[f] = {ts: item[f]}
                entry["removed"] = {ts: False}
                entry["annotations"] = []
                counts["added"] += 1
            new_lists[cat].append(entry)

    # Entries absent from the source stay in their category, marked removed.
    for cat in CATEGORIES:
        for e in catalog[cat]:
            if e["id"] in seen:
                continue
            if current_value(e["removed"]) is not True:
                e["removed"][ts] = True
                counts["removed"] += 1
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
        groups = [("Entries", raw["entries"])]
        source = v1_source_url(raw["source_id"])
    else:
        groups = [(cat.capitalize(), raw[cat]) for cat in CATEGORIES]
        source = raw["source"]
    labels = [("removed", "Removed"), ("added", "Added"), ("updated", "Updated")]
    lines = []
    for title, entries in groups:
        buckets = {"removed": [], "added": [], "updated": []}
        for e in entries:
            res = _classify(e, version)
            if res is None:
                continue
            group, changed = res
            text = _digest_title(e, version)
            if changed:
                text += " (%s)" % ", ".join(changed)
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
    return parser


def main(argv=None):
    parser = build_parser()
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        parser.print_usage(sys.stderr)
        sys.stderr.write("mvault: error: a subcommand is required (init, sync, migrate, digest)\n")
        return 2
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_usage(sys.stderr)
        sys.stderr.write("mvault: error: a subcommand is required (init, sync, migrate, digest)\n")
        return 2
    try:
        return args.func(args)
    except MvaultError as exc:
        _err(str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
