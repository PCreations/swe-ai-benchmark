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


def load_vault(name):
    vdir, cpath, _ = vault_paths(name)
    if not os.path.isdir(vdir):
        raise MvaultError("vault '%s' does not exist" % name)
    if not os.path.isfile(cpath):
        raise MvaultError("vault '%s' is invalid: missing %s" % (name, CATALOG))
    try:
        with open(cpath, "r", encoding="utf-8") as fh:
            cat = json.load(fh)
    except (OSError, ValueError) as exc:
        raise MvaultError("vault '%s' is invalid: cannot read %s (%s)" % (name, CATALOG, exc))
    if not is_valid_catalog(cat):
        raise MvaultError("vault '%s' is invalid: malformed %s" % (name, CATALOG))
    return cat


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
        with open(cpath, "rb") as fh:
            previous = fh.read()
        atomic_write(bpath, previous)
    atomic_write(cpath, data)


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


def build_parser():
    parser = argparse.ArgumentParser(
        prog="mvault",
        description="Create local vaults for media-platform metadata and record "
                    "tracked-field history by sync timestamp.",
    )
    sub = parser.add_subparsers(dest="command", metavar="{init,sync}")
    sub.required = True
    p_init = sub.add_parser("init", help="create a new vault with an empty catalog")
    p_init.add_argument("name", help="vault directory name")
    p_init.add_argument("url", help="source metadata URL")
    p_init.set_defaults(func=cmd_init)
    p_sync = sub.add_parser("sync", help="fetch source metadata and update the catalog")
    p_sync.add_argument("name", help="vault directory name")
    p_sync.set_defaults(func=cmd_sync)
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
