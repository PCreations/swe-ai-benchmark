"""mvault - local vaults for media-platform metadata with tracked-field history."""

import argparse
import json
import os
import shutil
import sys
import tempfile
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


def apply_sync(cat, src, ts):
    changed = False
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
                changed = True
                continue
            for f in TRACKED:
                hist = e.get(f)
                if not isinstance(hist, dict):
                    hist = e[f] = {}
                new = False if f == "removed" else s[f]
                if not hist or current_value(hist) != new or \
                        type(current_value(hist)) is not type(new):
                    hist[ts] = new
                    changed = True
        for e in entries:
            if e["id"] in present:
                continue
            hist = e.get("removed")
            if not isinstance(hist, dict):
                hist = e["removed"] = {}
            if current_value(hist) is not True:
                hist[ts] = True
                changed = True
        entries.sort(key=sort_key)
    return changed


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
    src = fetch_source(cat["source"])
    ts = sync_timestamp(cat)
    apply_sync(cat, src, ts)
    save_vault(name, cat)
    return 0


def cmd_migrate(args):
    name = args.name
    cat, version = load_vault_ex(name)
    if version != VERSION:
        save_vault(name, cat)
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="mvault",
        description="Create local vaults for media-platform metadata and record "
                    "tracked-field history by sync timestamp.",
    )
    sub = parser.add_subparsers(dest="command", metavar="{init,sync,migrate}")
    sub.required = True
    p_init = sub.add_parser("init", help="create a new vault with an empty catalog")
    p_init.add_argument("name", help="vault directory name")
    p_init.add_argument("url", help="source metadata URL")
    p_init.set_defaults(func=cmd_init)
    p_sync = sub.add_parser("sync", help="fetch source metadata and update the catalog")
    p_sync.add_argument("name", help="vault directory name")
    p_sync.set_defaults(func=cmd_sync)
    p_mig = sub.add_parser("migrate", help="convert a legacy (v1/v2) catalog to version 3")
    p_mig.add_argument("name", help="vault directory name")
    p_mig.set_defaults(func=cmd_migrate)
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
