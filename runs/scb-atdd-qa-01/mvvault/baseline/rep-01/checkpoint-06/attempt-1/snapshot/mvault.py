#!/usr/bin/env python3
"""mvault - local vaults for media-platform metadata with tracked-field history."""

import argparse
import json
import os
import shutil
import sys
import copy
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

VERSION = 3
CATEGORIES = ("episodes", "streams", "clips")
TRACKED = ("title", "description", "views", "likes", "preview")
DT_FMT = "%Y-%m-%dT%H:%M:%S"
CATALOG = "catalog.json"
BACKUP = "catalog.bak"
V1_SOURCE_PREFIX = "https://media.example.com/channel/"


class MVaultError(Exception):
    pass


# ---------------------------------------------------------------- helpers

def parse_dt(text):
    """Parse ISO 8601 datetime or date-only text into a naive datetime."""
    if not isinstance(text, str):
        raise ValueError("not a string")
    s = text.strip()
    if s.endswith("Z") or s.endswith("z"):
        s = s[:-1] + "+00:00"
    if len(s) == 10:
        d = datetime.strptime(s, "%Y-%m-%d")
        return d
    s = s.replace(" ", "T", 1) if "T" not in s and " " in s else s
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        # Handle fractional seconds of non-standard length
        base, sep, rest = s.partition(".")
        if not sep:
            raise
        tz = ""
        for i, ch in enumerate(rest):
            if ch in "+-":
                tz = rest[i:]
                break
        d = datetime.fromisoformat(base + tz)
    return d.replace(tzinfo=None, microsecond=0)


def fmt_dt(d):
    return d.strftime(DT_FMT)


def normalize_published(text):
    return fmt_dt(parse_dt(text))


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def history_current(hist):
    if not hist:
        return None
    key = max(hist, key=lambda k: parse_dt(k))
    return hist[key]


def write_json_atomic(path, data):
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".catalog.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- vault

def read_catalog(name):
    """Read and version-check catalog.json. Returns (data, version)."""
    if not os.path.isdir(name):
        raise MVaultError("vault '%s' does not exist" % name)
    path = os.path.join(name, CATALOG)
    if not os.path.isfile(path):
        raise MVaultError("vault '%s' is invalid: missing %s" % (name, CATALOG))
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise MVaultError("vault '%s' is invalid: cannot read %s (%s)" % (name, CATALOG, e))
    if not isinstance(data, dict):
        raise MVaultError("vault '%s' is invalid: catalog root is not an object" % name)
    if "version" not in data:
        raise MVaultError("vault '%s' is invalid: missing catalog version field" % name)
    version = data["version"]
    if not is_int(version):
        raise MVaultError("vault '%s' is invalid: catalog version %s is not an integer"
                          % (name, json.dumps(version)))
    if version > VERSION:
        raise MVaultError("vault '%s' has unsupported catalog version %d (newer than %d)"
                          % (name, version, VERSION))
    if version < 1:
        raise MVaultError("vault '%s' has unsupported catalog version %d" % (name, version))
    return data, version


def epoch_to_iso(key):
    if not isinstance(key, str):
        raise ValueError("epoch key is not a string")
    s = key.strip()
    try:
        secs = int(s)
    except ValueError:
        secs = float(s)
        if secs != secs or secs in (float("inf"), float("-inf")):
            raise ValueError("invalid epoch key")
    d = datetime.fromtimestamp(secs, tz=timezone.utc)
    return fmt_dt(d.replace(tzinfo=None, microsecond=0))


LEGACY_VALUE_CHECKS = {
    "title": lambda v: isinstance(v, str),
    "description": lambda v: isinstance(v, str),
    "views": is_int,
    "likes": lambda v: v is None or is_int(v),
    "preview": lambda v: isinstance(v, str),
}


def convert_legacy_entry(name, version, entry, where, stamp):
    """Validate a v1/v2 entry and return its v3 form (new dict)."""
    def bad(msg):
        return MVaultError("vault '%s' is invalid: malformed v%d entry %s: %s"
                           % (name, version, where, msg))
    if not isinstance(entry, dict):
        raise bad("not an object")
    if not isinstance(entry.get("id"), str):
        raise bad("missing or invalid 'id'")
    if not isinstance(entry.get("published"), str):
        raise bad("missing or invalid 'published'")
    try:
        parse_dt(entry["published"])
    except ValueError:
        raise bad("invalid 'published' datetime")
    for f in ("width", "height"):
        if not is_int(entry.get(f)):
            raise bad("missing or invalid '%s'" % f)
    out = {}
    for k in ("id", "published", "width", "height"):
        out[k] = entry[k]
    for field in TRACKED:
        hist = entry.get(field)
        if not isinstance(hist, dict):
            raise bad("missing or invalid '%s' history" % field)
        new_hist = {}
        for k, v in hist.items():
            if not LEGACY_VALUE_CHECKS[field](v):
                raise bad("'%s' history has value of wrong type" % field)
            try:
                if version == 1:
                    nk = epoch_to_iso(k)
                else:
                    parse_dt(k)
                    nk = k
            except (ValueError, OverflowError, OSError):
                raise bad("'%s' history has invalid timestamp key %r" % (field, k))
            if nk in new_hist:
                raise bad("'%s' history has duplicate timestamp %r" % (field, nk))
            new_hist[nk] = v
        out[field] = new_hist
    for k, v in entry.items():
        if k not in out and k not in ("removed", "annotations"):
            out[k] = copy.deepcopy(v)
    out["removed"] = {stamp: False}
    out["annotations"] = []
    return out


def migrate_catalog(name, data, version):
    """Return a new v3 catalog built from a v1 or v2 catalog."""
    stamp = fmt_dt(datetime.now().replace(microsecond=0))
    if version == 1:
        source_id = data.get("source_id")
        if not isinstance(source_id, str) or not source_id:
            raise MVaultError("vault '%s' is invalid: missing or invalid 'source_id'" % name)
        entries = data.get("entries")
        if not isinstance(entries, list):
            raise MVaultError("vault '%s' is invalid: missing 'entries' array" % name)
        result = {"version": VERSION, "source": V1_SOURCE_PREFIX + source_id,
                  "episodes": [], "streams": [], "clips": []}
        for i, entry in enumerate(entries):
            result["episodes"].append(
                convert_legacy_entry(name, 1, entry, "entries[%d]" % i, stamp))
        return result
    if version == 2:
        if not isinstance(data.get("source"), str):
            raise MVaultError("vault '%s' is invalid: missing source" % name)
        result = {"version": VERSION, "source": data["source"]}
        for cat in CATEGORIES:
            items = data.get(cat)
            if not isinstance(items, list):
                raise MVaultError("vault '%s' is invalid: missing '%s' array" % (name, cat))
            result[cat] = [convert_legacy_entry(name, 2, e, "%s[%d]" % (cat, i), stamp)
                           for i, e in enumerate(items)]
        return result
    raise MVaultError("vault '%s' has unsupported catalog version %d" % (name, version))


def load_vault_versioned(name):
    """Load any supported catalog version; returns (v3 catalog, original version)."""
    data, version = read_catalog(name)
    if version == VERSION:
        validate_v3(name, data)
        return data, version
    return migrate_catalog(name, data, version), version


def load_vault(name):
    return load_vault_versioned(name)[0]


def write_backup(name):
    path = os.path.join(name, CATALOG)
    try:
        shutil.copyfile(path, os.path.join(name, BACKUP))
    except OSError as e:
        raise MVaultError("cannot write backup %s for vault '%s': %s" % (BACKUP, name, e))


def validate_v3(name, data):
    if not isinstance(data.get("source"), str):
        raise MVaultError("vault '%s' is invalid: missing source" % name)
    for cat in CATEGORIES:
        if not isinstance(data.get(cat), list):
            raise MVaultError("vault '%s' is invalid: missing '%s' array" % (name, cat))
        for entry in data[cat]:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                raise MVaultError("vault '%s' is invalid: malformed entry in '%s'" % (name, cat))
            for field in TRACKED + ("removed",):
                hist = entry.get(field)
                if not isinstance(hist, dict):
                    raise MVaultError("vault '%s' is invalid: malformed history in '%s'" % (name, cat))
                try:
                    for k in hist:
                        parse_dt(k)
                except ValueError:
                    raise MVaultError("vault '%s' is invalid: bad history timestamp" % name)


# ---------------------------------------------------------------- annotations

class AnnotationError(Exception):
    """Annotation request failure carrying an HTTP status code."""

    def __init__(self, status, message):
        Exception.__init__(self, message)
        self.status = status
        self.message = message


def parse_timecode(value):
    """Parse SS, MM:SS or HH:MM:SS into whole seconds; raise ValueError if invalid."""
    if is_int(value):
        if value < 0:
            raise ValueError("negative timecode")
        return value
    if not isinstance(value, str):
        raise ValueError("timecode is not a string")
    parts = value.split(":")
    if not 1 <= len(parts) <= 3:
        raise ValueError("bad timecode")
    for p in parts:
        if not p or not all("0" <= ch <= "9" for ch in p):
            raise ValueError("bad timecode")
    total = 0
    for p in parts:
        total = total * 60 + int(p)
    return total


def format_timecode(secs):
    if not is_int(secs) or secs < 0:
        return str(secs)
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    if h:
        return "%d:%02d:%02d" % (h, m, s)
    return "%d:%02d" % (m, s)


def _next_annotation_id(annotations):
    used = {a.get("id") for a in annotations if isinstance(a, dict)}
    n = len(annotations) + 1
    for u in used:
        if isinstance(u, str) and u[:1] == "a" and u[1:].isdigit():
            n = max(n, int(u[1:]) + 1)
    while ("a%d" % n) in used:
        n += 1
    return "a%d" % n


def parse_annotation_body(raw):
    try:
        text = raw.decode("utf-8")
        body = json.loads(text)
    except (UnicodeDecodeError, ValueError):
        raise AnnotationError(400, "Malformed JSON request body.")
    if not isinstance(body, dict):
        raise AnnotationError(400, "Malformed JSON request body: expected a JSON object.")
    return body


def validate_annotation_request(method, body):
    """Validate a request body; returns a normalized dict of changes."""
    def need_str(field):
        if field not in body or body[field] is None:
            raise AnnotationError(400, "Missing required field '%s'." % field)
        if not isinstance(body[field], str):
            raise AnnotationError(400, "Field '%s' must be a string." % field)
        return body[field]

    def opt_body():
        v = body.get("body")
        if v is not None and not isinstance(v, str):
            raise AnnotationError(400, "Field 'body' must be a string or null.")
        return v

    if method == "POST":
        title = need_str("title")
        if "timecode" not in body or body["timecode"] is None:
            raise AnnotationError(400, "Missing required field 'timecode'.")
        try:
            secs = parse_timecode(body["timecode"])
        except ValueError:
            raise AnnotationError(400, "Invalid timecode format %s: expected SS, MM:SS or "
                                       "HH:MM:SS with non-negative integer components."
                                  % json.dumps(body["timecode"]))
        return {"title": title, "timecode": secs, "body": opt_body()}
    aid = need_str("id")
    if method == "DELETE":
        return {"id": aid}
    changes = {"id": aid}
    if "title" in body:
        if not isinstance(body["title"], str):
            raise AnnotationError(400, "Field 'title' must be a string.")
        changes["title"] = body["title"]
    if "body" in body:
        changes["body"] = opt_body()
    if "title" not in changes and "body" not in changes:
        raise AnnotationError(400, "Missing field: at least one of 'title' or 'body' "
                                   "is required.")
    return changes


def apply_annotation(name, category, eid, method, req):
    """Load vault (auto-migrating to v3), apply annotation change, persist.

    Returns (category after migration, timecode seconds or None)."""
    try:
        data, version = read_catalog(name)
    except MVaultError as e:
        status = 404 if not os.path.isdir(name) else 500
        raise AnnotationError(status, str(e))
    cats = viewer_categories(version)
    if category not in cats:
        raise AnnotationError(404, "Category not found in vault '%s': %s" % (name, category))
    items = data.get(category)
    if not isinstance(items, list) or not any(
            isinstance(e, dict) and e.get("id") == eid for e in items):
        raise AnnotationError(404, "Entry not found in %s: %s" % (category, eid))
    if version != VERSION:
        try:
            catalog = migrate_catalog(name, data, version)
        except MVaultError as e:
            raise AnnotationError(500, "Migration to catalog version %d failed: %s"
                                  % (VERSION, e))
        except Exception as e:
            raise AnnotationError(500, "Migration to catalog version %d failed: %s"
                                  % (VERSION, e.__class__.__name__))
        if version == 1:
            category = "episodes"
    else:
        catalog = data
        if not isinstance(catalog.get(category), list):
            raise AnnotationError(500, "vault '%s' is invalid: missing '%s' array"
                                  % (name, category))
    entry = None
    for e in catalog[category]:
        if isinstance(e, dict) and e.get("id") == eid:
            entry = e
            break
    if entry is None:
        raise AnnotationError(404, "Entry not found in %s: %s" % (category, eid))
    anns = entry.get("annotations")
    if not isinstance(anns, list):
        anns = []
        entry["annotations"] = anns
    timecode = None
    if method == "POST":
        ann = {"id": _next_annotation_id(anns), "timecode": req["timecode"],
               "title": req["title"], "body": req["body"]}
        anns.append(ann)
        timecode = req["timecode"]
    else:
        idx = None
        for i, a in enumerate(anns):
            if isinstance(a, dict) and a.get("id") == req["id"]:
                idx = i
                break
        if idx is None:
            raise AnnotationError(404, "Annotation not found: %s" % req["id"])
        if method == "DELETE":
            del anns[idx]
        else:
            if "title" in req:
                anns[idx]["title"] = req["title"]
            if "body" in req:
                anns[idx]["body"] = req["body"]
    try:
        write_backup(name)
        write_json_atomic(os.path.join(name, CATALOG), catalog)
    except (MVaultError, OSError) as e:
        raise AnnotationError(500, "Cannot save catalog: %s" % e)
    return category, timecode


# ---------------------------------------------------------------- source

def validate_source_entry(entry, cat, idx):
    where = "%s[%d]" % (cat, idx)
    if not isinstance(entry, dict):
        raise MVaultError("malformed source entry %s: not an object" % where)
    checks = {
        "id": lambda v: isinstance(v, str),
        "published": lambda v: isinstance(v, str),
        "width": is_int,
        "height": is_int,
        "title": lambda v: isinstance(v, str),
        "description": lambda v: isinstance(v, str),
        "views": is_int,
        "likes": lambda v: v is None or is_int(v),
        "preview": lambda v: isinstance(v, str),
    }
    for field, ok in checks.items():
        if field not in entry:
            raise MVaultError("malformed source entry %s: missing field '%s'" % (where, field))
        if not ok(entry[field]):
            raise MVaultError("malformed source entry %s: field '%s' has wrong type" % (where, field))
    try:
        parse_dt(entry["published"])
    except ValueError:
        raise MVaultError("malformed source entry %s: invalid 'published' datetime" % where)


def fetch_source(url):
    try:
        req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json",
                                                                   "User-Agent": "mvault"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            status = getattr(resp, "status", None)
            if status is not None and status != 200 and not (200 <= status < 300):
                raise MVaultError("Source metadata fetch failure: HTTP %s" % status)
            body = resp.read()
    except MVaultError:
        raise
    except urllib.error.HTTPError as e:
        raise MVaultError("Source metadata fetch failure: HTTP %s" % e.code)
    except Exception as e:
        raise MVaultError("Source metadata fetch failure: %s" % e)
    try:
        data = json.loads(body.decode("utf-8"))
    except Exception as e:
        raise MVaultError("Source metadata fetch failure: invalid JSON (%s)" % e)
    if not isinstance(data, dict):
        raise MVaultError("Source metadata fetch failure: response is not an object")
    for cat in CATEGORIES:
        if not isinstance(data.get(cat), list):
            raise MVaultError("Source metadata fetch failure: missing '%s' array" % cat)
        seen = set()
        for i, entry in enumerate(data[cat]):
            try:
                validate_source_entry(entry, cat, i)
            except MVaultError as e:
                raise MVaultError("Source metadata fetch failure: %s" % e)
            if entry["id"] in seen:
                raise MVaultError("Source metadata fetch failure: duplicate id '%s' in %s"
                                  % (entry["id"], cat))
            seen.add(entry["id"])
    return data


# ---------------------------------------------------------------- sync

class Clock:
    """Produces sync timestamps strictly later than any existing history key."""

    def __init__(self, catalog):
        latest = None
        for cat in CATEGORIES:
            for entry in catalog[cat]:
                for field in TRACKED + ("removed",):
                    for k in entry.get(field, {}):
                        d = parse_dt(k)
                        if latest is None or d > latest:
                            latest = d
        now = datetime.now().replace(microsecond=0)
        if latest is not None and now <= latest:
            now = latest + timedelta(seconds=1)
        self.ts = fmt_dt(now)

    def stamp(self, hist):
        """Return timestamp to use for a new entry in hist (strictly newer than all keys)."""
        ts = parse_dt(self.ts)
        for k in hist:
            d = parse_dt(k)
            if d >= ts:
                ts = d + timedelta(seconds=1)
        return fmt_dt(ts)


def append(hist, clock, value):
    hist[clock.stamp(hist)] = value


def sort_entries(entries):
    entries.sort(key=lambda e: e["id"])
    entries.sort(key=lambda e: parse_dt(e["published"]), reverse=True)


def do_sync(catalog, source, changes=None):
    """Apply source metadata to catalog. Returns (added, removed, updated) counts.

    When ``changes`` is a list, (kind, category, entry) tuples are appended to it."""
    if changes is None:
        changes = []
    clock = Clock(catalog)
    added = removed = updated = 0
    for cat in CATEGORIES:
        existing = {e["id"]: e for e in catalog[cat]}
        present = set()
        for src in source[cat]:
            eid = src["id"]
            present.add(eid)
            entry = existing.get(eid)
            if entry is None:
                entry = {
                    "id": eid,
                    "published": normalize_published(src["published"]),
                    "width": src["width"],
                    "height": src["height"],
                }
                for field in TRACKED:
                    entry[field] = {clock.ts: src[field]}
                entry["removed"] = {clock.ts: False}
                entry["annotations"] = []
                catalog[cat].append(entry)
                existing[eid] = entry
                added += 1
                changes.append(("added", cat, entry))
                continue
            changed = False
            for field in TRACKED:
                hist = entry[field]
                if not hist or history_current(hist) != src[field] or \
                        type(history_current(hist)) is not type(src[field]):
                    append(hist, clock, src[field])
                    changed = True
            if history_current(entry["removed"]) is not False:
                if history_current(entry["removed"]) is True:
                    changed = True
                append(entry["removed"], clock, False)
            if changed:
                updated += 1
                changes.append(("updated", cat, entry))
        for eid, entry in existing.items():
            if eid not in present and history_current(entry["removed"]) is not True:
                append(entry["removed"], clock, True)
                removed += 1
                changes.append(("removed", cat, entry))
        sort_entries(catalog[cat])
    return added, removed, updated


# ---------------------------------------------------------------- downloads

PARTIAL_SUFFIX = ".part"
RETRIES = 3
RETRY_DELAYS = (0.5, 1.0, 2.0)

CONTENT_TYPE_EXT = {
    "video/mp4": "mp4", "video/webm": "webm", "video/x-matroska": "mkv",
    "video/quicktime": "mov", "video/x-msvideo": "avi", "video/mpeg": "mpg",
    "video/ogg": "ogv", "video/mp2t": "ts", "audio/mpeg": "mp3", "audio/mp4": "m4a",
    "audio/ogg": "ogg", "audio/webm": "weba", "audio/wav": "wav", "audio/x-wav": "wav",
    "audio/flac": "flac", "audio/aac": "aac", "image/jpeg": "jpg", "image/jpg": "jpg",
    "image/png": "png", "image/gif": "gif", "image/webp": "webp", "image/avif": "avif",
    "image/svg+xml": "svg", "image/bmp": "bmp", "text/plain": "txt",
    "application/json": "json", "application/octet-stream": "bin",
    "text/html": "html",
}


class TransientError(Exception):
    pass


class PermanentError(Exception):
    pass


def ext_from_content_type(ctype):
    if not ctype:
        return "bin"
    base = ctype.split(";", 1)[0].strip().lower()
    if base in CONTENT_TYPE_EXT:
        return CONTENT_TYPE_EXT[base]
    import mimetypes
    ext = mimetypes.guess_extension(base)
    if ext:
        return ext.lstrip(".")
    sub = base.split("/", 1)[-1]
    sub = "".join(ch for ch in sub if ch.isalnum())
    return sub or "bin"


def _contains_id(name, eid):
    """True if eid occurs in name, not embedded within a longer alphanumeric run."""
    if not eid:
        return False
    start = 0
    while True:
        i = name.find(eid, start)
        if i < 0:
            return False
        j = i + len(eid)
        before_ok = i == 0 or not name[i - 1].isalnum()
        after_ok = j == len(name) or not name[j].isalnum()
        if before_ok and after_ok:
            return True
        start = i + 1


def find_existing(directory, eid, other_ids=()):
    """Return True if directory contains a completed file whose name contains entry id."""
    try:
        names = os.listdir(directory)
    except OSError:
        return False
    others = set(other_ids) - {eid}
    for n in names:
        if n.startswith("."):
            continue
        if n.endswith(PARTIAL_SUFFIX) or n.endswith(".tmp"):
            continue
        if not os.path.isfile(os.path.join(directory, n)):
            continue
        if n == eid or n.startswith(eid + "."):
            return True
        if not _contains_id(n, eid):
            continue
        # Do not attribute a file that clearly belongs to another entry
        # (e.g. "ep1_x.mp4" for entry "ep1" when "ep1_x" also exists).
        stem = n.split(".", 1)[0]
        if stem in others:
            continue
        if any(len(o) > len(eid) and eid in o and _contains_id(n, o) for o in others):
            continue
        return True
    return False


def http_fetch_to(url, directory, eid, ext_override):
    """Download url into directory/<eid>.<ext>. Returns final path."""
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "mvault"})
    try:
        resp = urllib.request.urlopen(req, timeout=60)
    except urllib.error.HTTPError as e:
        if e.code in (408, 425, 429) or e.code >= 500:
            raise TransientError("HTTP %d" % e.code)
        raise PermanentError("HTTP %d" % e.code)
    except Exception as e:
        raise TransientError(str(e) or e.__class__.__name__)
    with resp:
        status = getattr(resp, "status", 200) or 200
        if not (200 <= status < 300):
            if status in (408, 425, 429) or status >= 500:
                raise TransientError("HTTP %d" % status)
            raise PermanentError("HTTP %d" % status)
        ext = ext_override if ext_override else ext_from_content_type(
            resp.headers.get("Content-Type"))
        final = os.path.join(directory, "%s.%s" % (eid, ext))
        partial = final + PARTIAL_SUFFIX
        try:
            with open(partial, "wb") as f:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    f.write(chunk)
            os.replace(partial, final)
        except OSError as e:
            try:
                os.unlink(partial)
            except OSError:
                pass
            raise PermanentError("cannot write %s: %s" % (final, e))
        except Exception as e:
            try:
                os.unlink(partial)
            except OSError:
                pass
            raise TransientError(str(e) or e.__class__.__name__)
    return final


def download_with_retry(url, directory, eid, ext_override, label):
    import time
    last = None
    for attempt in range(RETRIES):
        try:
            return http_fetch_to(url, directory, eid, ext_override)
        except PermanentError as e:
            sys.stderr.write("mvault: warning: %s for '%s' unavailable (%s); skipping\n"
                             % (label, eid, e))
            return None
        except TransientError as e:
            last = e
            if attempt + 1 < RETRIES:
                time.sleep(RETRY_DELAYS[attempt])
    sys.stderr.write("mvault: warning: %s for '%s' failed after %d attempts (%s); skipping\n"
                     % (label, eid, RETRIES, last))
    return None


def do_downloads(name, catalog, limits, fmt):
    source = catalog["source"].rstrip("/")
    media_dir = os.path.join(name, "media")
    preview_dir = os.path.join(name, "previews")
    os.makedirs(media_dir, exist_ok=True)
    os.makedirs(preview_dir, exist_ok=True)
    all_ids = [e["id"] for c in CATEGORIES for e in catalog[c]]
    for cat in CATEGORIES:
        limit = limits.get(cat)
        candidates = [e for e in catalog[cat]
                      if not find_existing(media_dir, e["id"], all_ids)]
        if limit is not None:
            candidates = candidates[:limit]
        for entry in candidates:
            eid = entry["id"]
            quoted = urllib.parse.quote(eid, safe="")
            if fmt:
                url = "%s/media/%s.%s" % (source, quoted, urllib.parse.quote(fmt, safe=""))
            else:
                url = "%s/media/%s" % (source, quoted)
            download_with_retry(url, media_dir, eid, fmt, "media")
            if not find_existing(preview_dir, eid, all_ids):
                download_with_retry("%s/preview/%s" % (source, quoted), preview_dir, eid,
                                    None, "preview")


# ---------------------------------------------------------------- digest

DIGEST_CATEGORIES = (("episodes", "Episodes"), ("streams", "Streams"), ("clips", "Clips"))


def _epoch_key(k):
    try:
        return (0, float(k), k)
    except (TypeError, ValueError):
        return (1, 0.0, str(k))


def digest_sorted_values(hist, version):
    if not isinstance(hist, dict) or not hist:
        return []
    if version == 1:
        keys = sorted(hist, key=_epoch_key)
    else:
        keys = sorted(hist, key=lambda k: str(k))
    return [hist[k] for k in keys]


def classify_entry(entry, version):
    """Return (group, details) or None. group in removed/added/updated."""
    if not isinstance(entry, dict):
        return None
    reappeared = False
    if version >= 3:
        rem = digest_sorted_values(entry.get("removed"), version)
        if rem and rem[-1] is True and (len(rem) < 2 or rem[-2] is False):
            return ("removed", [])
        if len(rem) >= 2 and rem[-1] is False and rem[-2] is True:
            reappeared = True
    changed = []
    multi = False
    for field in TRACKED:
        vals = digest_sorted_values(entry.get(field), version)
        if len(vals) >= 2:
            multi = True
            if vals[-1] != vals[-2] or type(vals[-1]) is not type(vals[-2]):
                changed.append(field)
    if not multi and not reappeared:
        if version >= 3 and isinstance(entry.get("removed"), dict) and len(entry["removed"]) > 1:
            return None
        return ("added", [])
    if reappeared or changed:
        return ("updated", (["reappeared"] if reappeared else []) + changed)
    return None


def entry_title(entry, version):
    vals = digest_sorted_values(entry.get("title"), version)
    if vals:
        return str(vals[-1])
    return str(entry.get("id", "?"))


def build_digest(name, data, version):
    if version == 1:
        source_id = data.get("source_id")
        if not isinstance(source_id, str):
            raise MVaultError("vault '%s' is invalid: missing or invalid 'source_id'" % name)
        source = V1_SOURCE_PREFIX + source_id
        entries = data.get("entries")
        if not isinstance(entries, list):
            raise MVaultError("vault '%s' is invalid: missing 'entries' array" % name)
        groups = [("Entries", "entries", entries)]
    else:
        source = data.get("source")
        if not isinstance(source, str):
            raise MVaultError("vault '%s' is invalid: missing source" % name)
        groups = []
        for key, label in DIGEST_CATEGORIES:
            items = data.get(key)
            if not isinstance(items, list):
                raise MVaultError("vault '%s' is invalid: missing '%s' array" % (name, key))
            groups.append((label, key, items))
    group_order = (("removed", "Removed"), ("added", "Added"), ("updated", "Updated"))
    if version < 3:
        group_order = group_order[1:]
    lines = []
    for label, cat_key, items in groups:
        buckets = {g: [] for g, _ in group_order}
        for entry in items:
            res = classify_entry(entry, version)
            if res is None or res[0] not in buckets:
                continue
            text = entry_title(entry, version)
            if res[0] == "updated":
                text += " (%s)" % ", ".join(res[1])
            text += " " + viewer_link(name, cat_key, entry.get("id", ""))
            buckets[res[0]].append(text)
        if not any(buckets.values()):
            continue
        if lines:
            lines.append("")
        lines.append("%s:" % label)
        for g, glabel in group_order:
            if buckets[g]:
                lines.append("  %s (%d):" % (glabel, len(buckets[g])))
                for t in buckets[g]:
                    lines.append("    - %s" % t)
    if not lines:
        lines.append("No notable changes found.")
    lines.append("")
    now = datetime.now(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines.append("Digest generated %s for vault '%s' (catalog version %d, source %s)"
                 % (now, name, version, source))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- viewer

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8840
VIEWER_SCHEME = "http://"
RECENT_COOKIE = "mvault_recent"
RECENT_MAX = 10
RECENT_MAX_AGE = 10 * 365 * 24 * 3600


def viewer_path(name, category=None, eid=None):
    parts = ["catalog", name]
    if category is not None:
        parts.append(category)
    if eid is not None:
        parts.append(eid)
    return "/" + "/".join(urllib.parse.quote(str(p), safe="") for p in parts)


def viewer_link(name, category, eid, host=DEFAULT_HOST, port=DEFAULT_PORT):
    return "%s%s:%d%s" % (VIEWER_SCHEME, host, port, viewer_path(name, category, eid))


def viewer_categories(version):
    return ("entries",) if version == 1 else CATEGORIES


def viewer_default_category(version):
    return viewer_categories(version)[0]


def viewer_downloaded(media_names, eid, all_ids):
    """True when a completed media filename contains the entry id."""
    if not eid:
        return False
    longer = [o for o in all_ids if o != eid and eid in o]
    for n in media_names:
        if n.startswith(".") or n.endswith(PARTIAL_SUFFIX) or n.endswith(".tmp"):
            continue
        if eid not in n:
            continue
        if n == eid or n.startswith(eid + "."):
            return True
        # Skip files that belong to a longer id containing this one,
        # unless the id also appears elsewhere in the name on its own.
        if longer:
            stripped = n
            for o in sorted(longer, key=len, reverse=True):
                stripped = stripped.replace(o, "\0")
            if eid not in stripped:
                continue
        return True
    return False


def viewer_load(name, with_data=False):
    """Return (version, {category: [entries]}) for any supported vault version."""
    data, version = read_catalog(name)
    cats = {}
    for cat in viewer_categories(version):
        items = data.get(cat)
        cats[cat] = [e for e in items if isinstance(e, dict)] if isinstance(items, list) else []
    if with_data:
        return version, cats, data
    return version, cats


def _latest(hist, version):
    vals = digest_sorted_values(hist, version)
    return vals[-1] if vals else None


def chart_points(hist, version):
    """Chronological [(iso_timestamp, value)] for a tracked-field history."""
    if not isinstance(hist, dict) or not hist:
        return []
    if version == 1:
        keys = sorted(hist, key=_epoch_key)
    else:
        keys = sorted(hist, key=lambda k: str(k))
    out = []
    for k in keys:
        ts = str(k)
        if version == 1:
            try:
                ts = epoch_to_iso(k)
            except (ValueError, OverflowError, OSError):
                pass
        else:
            try:
                ts = fmt_dt(parse_dt(k))
            except (ValueError, TypeError):
                pass
        out.append((ts, hist[k]))
    return out


def viewer_source_link(data, version, eid):
    if version == 1:
        sid = data.get("source_id")
        base = V1_SOURCE_PREFIX + (sid if isinstance(sid, str) else "")
    else:
        src = data.get("source")
        base = src if isinstance(src, str) else ""
    return "%s/entry/%s" % (base.rstrip("/"), eid)


def _usable_file(directory, n):
    return (not n.startswith(".") and not n.endswith(PARTIAL_SUFFIX)
            and not n.endswith(".tmp") and os.path.isfile(os.path.join(directory, n)))


def find_asset(directory, eid, all_ids=()):
    """Return the saved filename in directory matching entry id, or None."""
    if not eid:
        return None
    try:
        names = sorted(n for n in os.listdir(directory) if _usable_file(directory, n))
    except OSError:
        return None
    # Prefer exact stem matches, then any filename that contains the id.
    for n in names:
        if n == eid or n.startswith(eid + "."):
            return n
    for n in names:
        if eid in n and viewer_downloaded([n], eid, all_ids):
            return n
    for n in names:
        if eid in n:
            return n
    return None


EXTRA_MIME = {"mkv": "video/x-matroska", "webm": "video/webm", "mp4": "video/mp4",
              "m4v": "video/mp4", "mov": "video/quicktime", "ogv": "video/ogg",
              "ts": "video/mp2t", "mp3": "audio/mpeg", "m4a": "audio/mp4",
              "ogg": "audio/ogg", "weba": "audio/webm", "wav": "audio/wav",
              "flac": "audio/flac", "aac": "audio/aac", "jpg": "image/jpeg",
              "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif",
              "webp": "image/webp", "avif": "image/avif", "svg": "image/svg+xml",
              "bmp": "image/bmp"}


def guess_mime(filename, kind):
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext in EXTRA_MIME:
        return EXTRA_MIME[ext]
    import mimetypes
    t, _ = mimetypes.guess_type(filename)
    if t and (t.split("/")[0] in ("video", "audio", "image")):
        return t
    if kind == "preview":
        return "image/jpeg"
    return t or "application/octet-stream"


def _unsafe_segment(s):
    return (not s or s in (".", "..") or "/" in s or "\\" in s or "\0" in s
            or ".." in s.replace("\\", "/").split("/"))


VIEWER_CSS = """
body{font-family:sans-serif;margin:2em;color:#222}
a{color:#0645ad}
ul#entries{margin-top:1em;padding-left:1.5em}
li.entry{padding:3px 0}
li.downloaded .state{color:#060;font-weight:bold}
li.no-media .state{color:#999}
li.removed{text-decoration:line-through;color:#a00;background:#fee}
li.highlight{outline:3px solid #f90;background:#ffd}
.error{color:#a00;font-weight:bold}
nav a{margin-right:1em}
"""


def html_page(title, body):
    import html as _html
    return ("<!DOCTYPE html>\n<html><head><meta charset=\"utf-8\"><title>%s</title>"
            "<style>%s</style></head><body>\n%s\n</body></html>\n"
            % (_html.escape(title), VIEWER_CSS, body)).encode("utf-8")


def parse_recent_cookie(header):
    if not header:
        return None
    import http.cookies
    jar = http.cookies.SimpleCookie()
    try:
        jar.load(header)
    except Exception:
        return None
    morsel = jar.get(RECENT_COOKIE)
    if morsel is None:
        return None
    try:
        names = json.loads(urllib.parse.unquote(morsel.value))
    except ValueError:
        return []
    if not isinstance(names, list):
        return []
    return [n for n in names if isinstance(n, str) and n][:RECENT_MAX]


_SERVER_RECENT = []


FLASH_COOKIE = "mvault_flash"
_SERVER_FLASH = []

import threading as _threading
_ANNOTATION_LOCK = _threading.Lock()


def make_handler():
    import html as _html
    from http.server import BaseHTTPRequestHandler

    esc = _html.escape

    class Handler(BaseHTTPRequestHandler):
        server_version = "mvault"
        sys_version = ""

        def log_message(self, fmt, *args):
            sys.stderr.write("mvault: %s - %s\n" % (self.address_string(), fmt % args))

        # -------------------------------------------------- plumbing
        def _send(self, status, body=b"", ctype="text/html; charset=utf-8", headers=()):
            self.send_response(status)
            for k, v in headers:
                self.send_header(k, v)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _redirect(self, location, headers=()):
            body = html_page("Redirect", "<p>Redirecting to <a href=\"%s\">%s</a></p>"
                             % (esc(location), esc(location)))
            self._send(303 if self.command in ("POST", "PATCH", "DELETE") else 302, body,
                       headers=[("Location", location)] + list(headers))

        def _error(self, status, message):
            body = html_page("Error %d" % status,
                             "<h1>Error %d</h1><p class=\"error\">%s</p>"
                             "<p><a href=\"/\">Back to start</a></p>" % (status, esc(message)))
            self._send(status, body)

        def _safe(self, fn):
            try:
                fn()
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception:
                try:
                    self._error(500, "Internal server error.")
                except Exception:
                    pass

        def _recent(self):
            names = parse_recent_cookie(self.headers.get("Cookie"))
            if names is None:
                names = list(_SERVER_RECENT)
            return names

        def _remember(self, name):
            names = [n for n in self._recent() if n != name]
            names.insert(0, name)
            names = names[:RECENT_MAX]
            _SERVER_RECENT[:] = [name] + [n for n in _SERVER_RECENT if n != name][:RECENT_MAX - 1]
            value = urllib.parse.quote(json.dumps(names), safe="")
            return [("Set-Cookie", "%s=%s; Path=/; Max-Age=%d; SameSite=Lax"
                     % (RECENT_COOKIE, value, RECENT_MAX_AGE))]

        # -------------------------------------------------- dispatch
        def do_GET(self):
            self._safe(self._get)

        def do_HEAD(self):
            self._safe(self._get)

        def do_POST(self):
            self._safe(self._post)

        def do_PATCH(self):
            self._safe(self._annotate)

        def do_DELETE(self):
            self._safe(self._annotate)

        def _read_body(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            return self.rfile.read(length) if length > 0 else b""

        def _annotate(self, raw=None):
            if raw is None:
                raw = self._read_body()
            segs, _ = self._segments()
            if len(segs) != 4 or segs[0] != "catalog":
                return self._error(404 if self.command == "POST" else 405,
                                   "Page not found." if self.command == "POST"
                                   else "Method not allowed.")
            name, category, eid = segs[1], segs[2], segs[3]
            if not name or name in (".", "..") or "\0" in name or "/" in name:
                return self._error(404, "Vault not found: %s" % name)
            method = self.command
            try:
                req = validate_annotation_request(method, parse_annotation_body(raw))
                with _ANNOTATION_LOCK:
                    category, timecode = apply_annotation(name, category, eid, method, req)
            except AnnotationError as e:
                return self._error(e.status, e.message)
            location = viewer_path(name, category, eid)
            if method == "POST" and timecode is not None:
                location += "?timecode=%d" % timecode
            self._redirect(location)

        def _segments(self):
            raw = urllib.parse.urlsplit(self.path)
            segs = [urllib.parse.unquote(s) for s in raw.path.split("/") if s != ""]
            return segs, urllib.parse.parse_qs(raw.query)

        def _get(self):
            segs, query = self._segments()
            if not segs:
                return self._landing(query)
            if segs[0] == "vault":
                return self._static(segs)
            if segs[0] != "catalog":
                return self._error(404, "Page not found.")
            if len(segs) == 1:
                return self._redirect("/")
            if len(segs) > 4:
                return self._error(404, "Page not found.")
            name = segs[1]
            try:
                if not name or name in (".", "..") or "\0" in name:
                    raise MVaultError("vault '%s' does not exist" % name)
                version, cats, data = viewer_load(name, with_data=True)
            except MVaultError as e:
                return self._vault_error(name, e)
            cookies = self._remember(name)
            default = viewer_default_category(version)
            if len(segs) == 2:
                return self._redirect(viewer_path(name, default), cookies)
            category = segs[2]
            if category not in cats:
                return self._redirect(viewer_path(name, default), cookies)
            if len(segs) == 4:
                return self._detail(name, version, data, cats, category, segs[3], cookies,
                                    query)
            self._listing(name, version, cats, category, None, cookies)

        def _vault_error(self, name, e):
            missing = True
            try:
                if name and "\0" not in name and name not in (".", ".."):
                    missing = not os.path.isdir(name)
            except Exception:
                missing = True
            key = "notfound" if missing else "invalid"
            info = {"kind": key, "name": name, "msg": str(e)}
            _SERVER_FLASH[:] = [info]
            value = urllib.parse.quote(json.dumps(info), safe="")
            return self._redirect("/", [("Set-Cookie", "%s=%s; Path=/; SameSite=Lax"
                                              % (FLASH_COOKIE, value))])

        def _static(self, segs):
            if any(_unsafe_segment(s) for s in segs[1:]):
                return self._error(403, "Forbidden.")
            if len(segs) != 4 or segs[2] not in ("media", "preview"):
                return self._error(404, "Page not found.")
            name, kind, target = segs[1], segs[2], segs[3]
            try:
                version, cats = viewer_load(name)
            except MVaultError as e:
                return self._vault_error(name, e)
            base = os.path.realpath(os.path.join(name, "media" if kind == "media" else "previews"))
            if kind == "media":
                fname = target
                if fname.endswith(PARTIAL_SUFFIX) or fname.startswith("."):
                    return self._error(404, "Media file not found.")
            else:
                all_ids = [e.get("id") for c in cats.values() for e in c
                           if isinstance(e.get("id"), str)]
                fname = find_asset(base, target, all_ids)
                if fname is None:
                    return self._error(404, "Preview image not found.")
            path = os.path.realpath(os.path.join(base, fname))
            if os.path.dirname(path) != base:
                return self._error(403, "Forbidden.")
            if not os.path.isfile(path):
                return self._error(404, "%s not found." % ("Media file" if kind == "media"
                                                            else "Preview image"))
            try:
                with open(path, "rb") as f:
                    body = f.read()
            except OSError:
                return self._error(404, "File not found.")
            ctype = guess_mime(fname, kind)
            rng = self.headers.get("Range")
            if rng and rng.startswith("bytes=") and "," not in rng:
                start_s, _, end_s = rng[6:].strip().partition("-")
                size = len(body)
                try:
                    if start_s == "":
                        n = int(end_s)
                        start, end = max(size - n, 0), size - 1
                    else:
                        start = int(start_s)
                        end = int(end_s) if end_s else size - 1
                    end = min(end, size - 1)
                    if start > end or start >= size:
                        raise ValueError
                except ValueError:
                    return self._send(416, b"", ctype,
                                      headers=[("Content-Range", "bytes */%d" % size)])
                return self._send(206, body[start:end + 1], ctype,
                                  headers=[("Accept-Ranges", "bytes"),
                                           ("Content-Range", "bytes %d-%d/%d"
                                            % (start, end, size))])
            self._send(200, body, ctype, headers=[("Accept-Ranges", "bytes")])

        def _post(self):
            raw = self._read_body()
            segs, _ = self._segments()
            if segs:
                if segs[0] == "catalog" and len(segs) == 4:
                    return self._annotate(raw)
                return self._error(404, "Page not found.")
            try:
                form = urllib.parse.parse_qs(raw.decode("utf-8", "replace"),
                                             keep_blank_values=True)
            except Exception:
                form = {}
            values = form.get("catalog")
            value = values[0].strip() if values else ""
            if not value:
                return self._redirect("/")
            self._redirect(viewer_path(value))

        # -------------------------------------------------- pages
        def _landing(self, query):
            parts = ["<h1>mvault viewer</h1>"]
            extra_headers = []
            flash = None
            try:
                from http.cookies import SimpleCookie
                ck = SimpleCookie()
                ck.load(self.headers.get("Cookie") or "")
                if FLASH_COOKIE in ck:
                    flash = json.loads(urllib.parse.unquote(ck[FLASH_COOKIE].value))
                    extra_headers.append(("Set-Cookie", "%s=; Path=/; Max-Age=0; SameSite=Lax"
                                          % FLASH_COOKIE))
            except Exception:
                flash = None
            if flash is None and _SERVER_FLASH:
                flash = _SERVER_FLASH[0]
            _SERVER_FLASH[:] = []
            if isinstance(flash, dict) and isinstance(flash.get("name"), str):
                key = "notfound" if flash.get("kind") == "notfound" else "invalid"
                query = dict(query)
                query.setdefault(key, [flash["name"]])
                if key == "invalid":
                    query.setdefault("msg", [str(flash.get("msg", ""))])
            nf = query.get("notfound")
            if nf:
                parts.append("<p class=\"error\" id=\"vault-not-found\">Vault not found: %s</p>"
                             % esc(nf[0]))
            inv = query.get("invalid")
            if inv:
                parts.append("<p class=\"error\" id=\"vault-invalid\">Vault could not be "
                             "opened: %s (%s)</p>"
                             % (esc(inv[0]), esc((query.get("msg") or [""])[0])))
            parts.append("<form method=\"post\" action=\"/\">"
                         "<label for=\"catalog\">Vault name:</label> "
                         "<input type=\"text\" id=\"catalog\" name=\"catalog\" required> "
                         "<button type=\"submit\">Open</button></form>")
            items = []
            for n in self._recent():
                try:
                    version, _ = viewer_load(n)
                except MVaultError:
                    continue
                href = viewer_path(n, viewer_default_category(version))
                items.append("<li><a class=\"recent-vault\" href=\"%s\">%s</a></li>"
                             % (esc(href), esc(n)))
            if items:
                parts.append("<h2>Recent vaults</h2><ul id=\"recent-vaults\">%s</ul>"
                             % "".join(items))
            self._send(200, html_page("mvault viewer", "\n".join(parts)), headers=extra_headers)

        def _listing(self, name, version, cats, category, eid, cookies):
            entries = cats[category]
            media_dir = os.path.join(name, "media")
            try:
                media_names = [n for n in os.listdir(media_dir)
                               if os.path.isfile(os.path.join(media_dir, n))]
            except OSError:
                media_names = []
            all_ids = [e.get("id") for c in cats.values() for e in c
                       if isinstance(e.get("id"), str)]
            nav = " ".join(
                "<a href=\"%s\"%s>%s</a>" % (esc(viewer_path(name, c)),
                                              " class=\"current\"" if c == category else "",
                                              esc(c))
                for c in viewer_categories(version))
            rows = []
            found = eid is None
            for e in entries:
                rid = e.get("id")
                rid = rid if isinstance(rid, str) else str(rid)
                title = _latest(e.get("title"), version)
                title = rid if title is None else str(title)
                downloaded = viewer_downloaded(media_names, rid, all_ids)
                removed = version >= 3 and _latest(e.get("removed"), version) is True
                classes = ["entry", "downloaded" if downloaded else "no-media",
                           "removed" if removed else "active"]
                if eid is not None and rid == eid:
                    classes.append("highlight")
                    found = True
                state = "downloaded" if downloaded else "no media file"
                status = "removed" if removed else "active"
                rows.append(
                    "<li id=\"entry-%s\" class=\"%s\" data-id=\"%s\" data-media=\"%s\""
                    " data-status=\"%s\"><a href=\"%s\">%s</a> &mdash; <span class=\"title\">%s</span>"
                    " <span class=\"state\">%s %s</span>%s</li>"
                    % (esc(rid), " ".join(classes), esc(rid),
                       "yes" if downloaded else "no", status,
                       esc(viewer_path(name, category, rid)), esc(rid), esc(title),
                       "&#10003;" if downloaded else "&#10007;", state,
                       (" <span class=\"status\">[%s]</span>" % status) if version >= 3 else ""))
            parts = ["<p><a href=\"/\">&larr; All vaults</a></p>",
                     "<h1>%s &mdash; %s</h1>" % (esc(name), esc(category)),
                     "<p>Catalog version %d</p>" % version,
                     "<nav>%s</nav>" % nav]
            if eid is not None:
                if found:
                    parts.append("<p id=\"selected\">Selected entry: <strong>%s</strong></p>"
                                 % esc(eid))
                else:
                    parts.append("<p class=\"error\">Entry not found in %s: %s</p>"
                                 % (esc(category), esc(eid)))
            if rows:
                parts.append("<ul id=\"entries\">%s</ul>" % "".join(rows))
            else:
                parts.append("<p>No entries in this category.</p>")
            self._send(200 if found else 404,
                       html_page("%s / %s" % (name, category), "\n".join(parts)),
                       headers=cookies)

        def _detail(self, name, version, data, cats, category, eid, cookies, query=None):
            seek = None
            tc_values = (query or {}).get("timecode")
            if tc_values:
                try:
                    seek = parse_timecode(tc_values[0])
                except ValueError:
                    seek = None
            entry = None
            for e in cats[category]:
                if e.get("id") == eid:
                    entry = e
                    break
            back = viewer_path(name, category)
            if entry is None:
                body = html_page("Entry not found",
                                 "<p><a id=\"back\" href=\"%s\">&larr; Back to %s</a></p>"
                                 "<h1>Entry not found</h1><p class=\"error\" id=\"entry-not-found\">"
                                 "Entry not found in %s: %s</p>"
                                 % (esc(back), esc(category), esc(category), esc(eid)))
                return self._send(404, body, headers=cookies)
            all_ids = [e.get("id") for c in cats.values() for e in c
                       if isinstance(e.get("id"), str)]
            title = _latest(entry.get("title"), version)
            title = eid if title is None else str(title)
            desc = _latest(entry.get("description"), version)
            desc = "" if desc is None else str(desc)
            removed = version >= 3 and _latest(entry.get("removed"), version) is True
            source_link = viewer_source_link(data, version, eid)
            media_file = find_asset(os.path.join(name, "media"), eid, all_ids)
            preview_file = find_asset(os.path.join(name, "previews"), eid, all_ids)
            charts = {}
            for field in ("views", "likes"):
                charts[field] = [{"timestamp": t, "value": v}
                                 for t, v in chart_points(entry.get(field), version)]
            payload = json.dumps(charts, ensure_ascii=True)
            payload = (payload.replace("<", "\\u003c").replace(">", "\\u003e")
                       .replace("&", "\\u0026"))
            parts = [
                "<p><a id=\"back\" href=\"%s\">&larr; Back to %s / %s</a></p>"
                % (esc(back), esc(name), esc(category)),
                "<h1 id=\"title\">%s</h1>" % esc(title),
            ]
            if removed:
                parts.append("<p class=\"error\" id=\"removed\">This entry was removed "
                             "from the source.</p>")
            parts.append(
                "<dl id=\"metadata\">"
                "<dt>ID</dt><dd id=\"entry-id\">%s</dd>"
                "<dt>Category</dt><dd id=\"category\">%s</dd>"
                "<dt>Published</dt><dd id=\"published\">%s</dd>"
                "<dt>Dimensions</dt><dd id=\"dimensions\"><span id=\"width\">%s</span>"
                " &times; <span id=\"height\">%s</span></dd>"
                "<dt>Source</dt><dd><a id=\"source-link\" href=\"%s\">%s</a></dd>"
                "</dl>"
                % (esc(eid), esc(category), esc(str(entry.get("published", ""))),
                   esc(str(entry.get("width", ""))), esc(str(entry.get("height", ""))),
                   esc(source_link), esc(source_link)))
            parts.append("<h2>Description</h2><div id=\"description\" "
                         "style=\"white-space:pre-wrap\">%s</div>" % esc(desc))
            if media_file is not None:
                murl = "/vault/%s/media/%s" % (urllib.parse.quote(name, safe=""),
                                                urllib.parse.quote(media_file, safe=""))
                mime = guess_mime(media_file, "media")
                tag = "audio" if mime.startswith("audio/") else "video"
                poster = ""
                if preview_file is not None and tag == "video":
                    poster = " poster=\"/vault/%s/preview/%s\"" % (
                        esc(urllib.parse.quote(name, safe="")),
                        esc(urllib.parse.quote(eid, safe="")))
                src = murl
                seek_attr = ""
                if seek is not None:
                    src = "%s#t=%d" % (murl, seek)
                    seek_attr = " data-timecode=\"%d\"" % seek
                parts.append("<h2>Media</h2><%s id=\"media\" controls src=\"%s\"%s%s>"
                             "<a href=\"%s\">Download %s</a></%s>"
                             % (tag, esc(src), poster, seek_attr, esc(murl),
                                esc(media_file), tag))
                if seek is not None:
                    parts.append(
                        "<script>(function(){var m=document.getElementById('media');"
                        "var t=%d;function s(){try{m.currentTime=t;}catch(e){}}"
                        "if(m.readyState>=1){s();}else{m.addEventListener("
                        "'loadedmetadata',s,{once:true});}})();</script>" % seek)
            if seek is not None:
                parts.append("<p id=\"seek\" data-timecode=\"%d\">Playback position: "
                             "%s (%d seconds)</p>" % (seek, format_timecode(seek), seek))
            else:
                parts.append("<p id=\"no-media\">No downloaded media file.</p>")
                if preview_file is not None:
                    parts.append("<img id=\"preview\" alt=\"preview\" style=\"max-width:480px\""
                                 " src=\"/vault/%s/preview/%s\">"
                                 % (esc(urllib.parse.quote(name, safe="")),
                                    esc(urllib.parse.quote(eid, safe=""))))
            anns = entry.get("annotations")
            anns = [a for a in anns if isinstance(a, dict)] if isinstance(anns, list) else []
            parts.append("<h2>Annotations</h2>")
            if anns:
                items = []
                for a in anns:
                    aid = str(a.get("id", ""))
                    tc = a.get("timecode")
                    tc_int = tc if is_int(tc) else None
                    href = viewer_path(name, category, eid)
                    if tc_int is not None:
                        href += "?timecode=%d" % tc_int
                    abody = a.get("body")
                    items.append(
                        "<li class=\"annotation\" id=\"annotation-%s\" data-id=\"%s\""
                        " data-timecode=\"%s\"><a class=\"timecode\" href=\"%s\">%s</a> "
                        "<strong class=\"annotation-title\">%s</strong>"
                        " <span class=\"annotation-id\">[%s]</span>%s</li>"
                        % (esc(aid), esc(aid), esc(str(tc)), esc(href),
                           esc(format_timecode(tc)), esc(str(a.get("title", ""))), esc(aid),
                           "" if abody is None else
                           "<div class=\"annotation-body\" style=\"white-space:pre-wrap\">"
                           "%s</div>" % esc(str(abody))))
                parts.append("<ol id=\"annotations\">%s</ol>" % "".join(items))
            else:
                parts.append("<p id=\"no-annotations\">No annotations.</p>")
            parts.append("<h2>History</h2>")
            for field in ("views", "likes"):
                pts = charts[field]
                parts.append("<h3>%s</h3>" % field)
                if len(pts) >= 2:
                    parts.append(svg_chart(field, pts))
                rows = "".join("<tr><td>%s</td><td>%s</td></tr>"
                               % (esc(p["timestamp"]),
                                  "&mdash;" if p["value"] is None else esc(str(p["value"])))
                               for p in pts)
                parts.append("<table class=\"history\" id=\"history-%s\"><tr><th>Time</th>"
                             "<th>%s</th></tr>%s</table>" % (field, field, rows))
            parts.append("<script type=\"application/json\" id=\"chart-data\">%s</script>"
                         % payload)
            self._send(200, html_page("%s / %s / %s" % (name, category, title),
                                      "\n".join(parts)), headers=cookies)

    return Handler


def svg_chart(field, pts, w=480, h=160, pad=24):
    vals = [p["value"] for p in pts if is_int(p["value"]) or isinstance(p["value"], float)]
    if not vals:
        return ""
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1
    n = len(pts)
    coords = []
    segs = []
    for i, p in enumerate(pts):
        v = p["value"]
        if v is None or isinstance(v, bool) or not isinstance(v, (int, float)):
            if coords:
                segs.append(coords)
            coords = []
            continue
        x = pad + (w - 2 * pad) * (i / (n - 1) if n > 1 else 0.5)
        y = h - pad - (h - 2 * pad) * ((v - lo) / span)
        coords.append("%.1f,%.1f" % (x, y))
    if coords:
        segs.append(coords)
    lines = "".join("<polyline fill=\"none\" stroke=\"#0645ad\" stroke-width=\"2\" "
                    "points=\"%s\"/>" % " ".join(c) for c in segs)
    dots = "".join("<circle r=\"3\" fill=\"#0645ad\" cx=\"%s\" cy=\"%s\"/>"
                   % tuple(c.split(",")) for s in segs for c in s)
    return ("<svg class=\"chart\" id=\"chart-%s\" width=\"%d\" height=\"%d\" "
            "viewBox=\"0 0 %d %d\"><rect width=\"100%%\" height=\"100%%\" fill=\"#f8f8f8\"/>"
            "<text x=\"4\" y=\"14\" font-size=\"11\">%s</text>"
            "<text x=\"4\" y=\"%d\" font-size=\"11\">%s</text>%s%s</svg>"
            % (field, w, h, w, h, hi, h - 4, lo, lines, dots))


def cmd_serve(args):
    from http.server import ThreadingHTTPServer
    host = args.host or DEFAULT_HOST
    port = args.port
    try:
        server = ThreadingHTTPServer((host, port), make_handler())
    except OSError as e:
        raise MVaultError("cannot start server on %s:%d: %s" % (host, port, e))
    server.daemon_threads = True
    path = "/"
    if args.name:
        try:
            version, _ = viewer_load(args.name)
            path = viewer_path(args.name, viewer_default_category(version))
        except MVaultError:
            path = viewer_path(args.name)
    url_host = host if host else DEFAULT_HOST
    if ":" in url_host:
        url_host = "[%s]" % url_host
    url = "http://%s:%d%s" % (url_host, port, path)
    sys.stdout.write("Serving mvault viewer at http://%s:%d/ (press Ctrl+C to stop)\n"
                     % (url_host, port))
    sys.stdout.flush()

    def _open():
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:
            pass
    if not os.environ.get("MVAULT_NO_BROWSER"):
        import threading
        threading.Thread(target=_open, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def port_value(text):
    s = text.strip()
    if not s.isdigit() or not (0 <= int(s) <= 65535):
        raise argparse.ArgumentTypeError("invalid port value: %r" % text)
    return int(s)


# ---------------------------------------------------------------- commands

def cmd_init(args):
    name, url = args.name, args.url
    if os.path.lexists(name):
        raise MVaultError("vault '%s' already exists" % name)
    try:
        os.makedirs(name)
    except OSError as e:
        raise MVaultError("cannot create vault '%s': %s" % (name, e))
    catalog = {"version": VERSION, "source": url, "episodes": [], "streams": [], "clips": []}
    write_json_atomic(os.path.join(name, CATALOG), catalog)
    return 0


def cmd_sync(args):
    name = args.name
    catalog = load_vault(name)
    counts = None
    changes = []
    if not args.skip_metadata:
        source = fetch_source(catalog["source"])
        counts = do_sync(catalog, source, changes)
        path = os.path.join(name, CATALOG)
        write_backup(name)
        write_json_atomic(path, catalog)
    if not args.skip_download:
        limits = {"episodes": args.episodes, "streams": args.streams, "clips": args.clips}
        do_downloads(name, catalog, limits, args.format)
    if counts is not None:
        sys.stdout.write("Sync complete: %d added, %d removed, %d updated\n" % counts)
        labels = {"added": "Added", "removed": "Removed", "updated": "Updated"}
        for kind in ("added", "removed", "updated"):
            for k, cat, entry in changes:
                if k != kind:
                    continue
                title = history_current(entry.get("title") or {})
                if title is None:
                    title = entry["id"]
                sys.stdout.write("  %s [%s]: %s %s\n" % (
                    labels[kind], cat, title, viewer_link(name, cat, entry["id"])))
    return 0


def cmd_digest(args):
    name = args.name
    data, version = read_catalog(name)
    if version not in (1, 2, 3):
        raise MVaultError("vault '%s' has unsupported catalog version %d" % (name, version))
    sys.stdout.write(build_digest(name, data, version))
    return 0


def non_negative_int(text):
    s = text.strip()
    if not s.isdigit():
        raise argparse.ArgumentTypeError("invalid non-negative integer value: %r" % text)
    return int(s)


def format_value(text):
    if not text or "/" in text or "\\" in text or text.startswith("."):
        raise argparse.ArgumentTypeError("invalid format value: %r" % text)
    return text


def cmd_migrate(args):
    name = args.name
    catalog, version = load_vault_versioned(name)
    if version == VERSION:
        return 0
    write_backup(name)
    write_json_atomic(os.path.join(name, CATALOG), catalog)
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="mvault",
        description="Create local vaults for media-platform metadata and record "
                    "tracked-field history by sync timestamp.")
    sub = parser.add_subparsers(dest="command", metavar="<subcommand>")
    p = sub.add_parser("init", allow_abbrev=False, help="create a new vault with an empty catalog")
    p.add_argument("name", help="vault directory name")
    p.add_argument("url", help="source metadata URL")
    p.set_defaults(func=cmd_init)
    p = sub.add_parser("sync", allow_abbrev=False, help="fetch source metadata and update the vault catalog")
    p.add_argument("name", help="vault directory name")
    p.add_argument("--episodes", type=non_negative_int, default=None, metavar="N",
                   help="maximum number of episode media downloads")
    p.add_argument("--streams", type=non_negative_int, default=None, metavar="N",
                   help="maximum number of stream media downloads")
    p.add_argument("--clips", type=non_negative_int, default=None, metavar="N",
                   help="maximum number of clip media downloads")
    p.add_argument("--skip-metadata", action="store_true",
                   help="skip source fetch and metadata update")
    p.add_argument("--skip-download", action="store_true", help="skip the download phase")
    p.add_argument("--format", type=format_value, default=None, metavar="FMT",
                   help="override media download format and extension")
    p.set_defaults(func=cmd_sync)
    p = sub.add_parser("migrate", allow_abbrev=False, help="convert a legacy vault catalog to the current version")
    p.add_argument("name", help="vault directory name")
    p.set_defaults(func=cmd_migrate)
    p = sub.add_parser("digest", allow_abbrev=False, help="summarize notable changes from tracked-field history")
    p.add_argument("name", help="vault directory name")
    p.set_defaults(func=cmd_digest)
    p = sub.add_parser("serve", allow_abbrev=False, help="start the local browser viewer")
    p.add_argument("name", nargs="?", default=None, help="vault directory name to open")
    p.add_argument("--host", default=DEFAULT_HOST, help="bind host (default %s)" % DEFAULT_HOST)
    p.add_argument("--port", type=port_value, default=DEFAULT_PORT,
                   help="bind port (default %d)" % DEFAULT_PORT)
    p.set_defaults(func=cmd_serve)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_usage(sys.stderr)
        sys.stderr.write("mvault: error: a subcommand is required (init, sync, migrate, digest, serve)\n")
        return 2
    try:
        return args.func(args)
    except MVaultError as e:
        sys.stderr.write("mvault: error: %s\n" % e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
