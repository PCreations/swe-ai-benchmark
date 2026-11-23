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
    """Merge source metadata into catalog; return (added, removed, updated) counts."""
    added = removed = updated = 0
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
        for id_, entry in existing.items():
            if id_ not in seen and current_value(entry["removed"]) is not True:
                entry["removed"][ts] = True
                removed += 1
        sort_entries(catalog[cat])
    return added, removed, updated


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
        added, removed, updated = counts
        print(f"Synced vault '{name}': {added} added, {removed} removed, {updated} updated")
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
        groups = [("Entries", catalog["entries"])]
        fields, key_fn, has_removed = SOURCE_TRACKED, _epoch_sort_key, False
    else:
        if not _is_str(catalog.get("source")) or any(
            not isinstance(catalog.get(c), list) for c in CATEGORIES
        ):
            raise MvaultError(malformed)
        source = catalog["source"]
        groups = [(c.capitalize(), catalog[c]) for c in CATEGORIES]
        has_removed = version >= 3
        fields = TRACKED if has_removed else SOURCE_TRACKED
        key_fn = _iso_sort_key

    lines = []
    for label, entries in groups:
        buckets = {g: [] for g, _ in DIGEST_GROUPS}
        for entry in entries:
            result = classify_entry(name, entry, fields, key_fn, has_removed)
            if result is None:
                continue
            group, title, suffix = result
            text = title + (f" ({', '.join(suffix)})" if suffix else "")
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
