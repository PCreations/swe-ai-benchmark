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


def do_sync(catalog, source):
    """Apply source metadata to catalog. Returns (added, removed, updated) counts."""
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
        for eid, entry in existing.items():
            if eid not in present and history_current(entry["removed"]) is not True:
                append(entry["removed"], clock, True)
                removed += 1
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
        groups = [("Entries", entries)]
    else:
        source = data.get("source")
        if not isinstance(source, str):
            raise MVaultError("vault '%s' is invalid: missing source" % name)
        groups = []
        for key, label in DIGEST_CATEGORIES:
            items = data.get(key)
            if not isinstance(items, list):
                raise MVaultError("vault '%s' is invalid: missing '%s' array" % (name, key))
            groups.append((label, items))
    group_order = (("removed", "Removed"), ("added", "Added"), ("updated", "Updated"))
    if version < 3:
        group_order = group_order[1:]
    lines = []
    for label, items in groups:
        buckets = {g: [] for g, _ in group_order}
        for entry in items:
            res = classify_entry(entry, version)
            if res is None or res[0] not in buckets:
                continue
            text = entry_title(entry, version)
            if res[0] == "updated":
                text += " (%s)" % ", ".join(res[1])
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
    if not args.skip_metadata:
        source = fetch_source(catalog["source"])
        counts = do_sync(catalog, source)
        path = os.path.join(name, CATALOG)
        write_backup(name)
        write_json_atomic(path, catalog)
    if not args.skip_download:
        limits = {"episodes": args.episodes, "streams": args.streams, "clips": args.clips}
        do_downloads(name, catalog, limits, args.format)
    if counts is not None:
        sys.stdout.write("Sync complete: %d added, %d removed, %d updated\n" % counts)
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
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_usage(sys.stderr)
        sys.stderr.write("mvault: error: a subcommand is required (init, sync, migrate, digest)\n")
        return 2
    try:
        return args.func(args)
    except MVaultError as e:
        sys.stderr.write("mvault: error: %s\n" % e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
