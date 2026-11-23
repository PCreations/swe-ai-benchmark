"""Pluggable storage backends for TextDrop."""

import datetime
import hashlib
import hmac
import json
import os
import re
import sqlite3
import threading
import urllib.error
import urllib.request
from urllib.parse import quote, urlsplit


class StoreConfigError(Exception):
    """Invalid storage configuration or unreachable backend at startup."""


class BackendError(Exception):
    """Runtime backend failure (read or write)."""


def utc_now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_ISO_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?"
    r"(Z|[+-]\d{2}:?\d{2})?$")


def normalize_iso(value):
    """Normalise a timestamp to YYYY-MM-DDTHH:MM:SSZ (UTC); '' if unparseable."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.datetime.fromtimestamp(value, datetime.timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
        except (OverflowError, OSError, ValueError):
            return ""
    if not isinstance(value, str):
        return ""
    m = _ISO_RE.match(value.strip())
    if not m:
        return ""
    try:
        dt = datetime.datetime(*(int(m.group(i)) for i in range(1, 7)))
    except ValueError:
        return ""
    tz = m.group(7)
    if tz and tz != "Z":
        sign = 1 if tz[0] == "+" else -1
        digits = tz[1:].replace(":", "")
        offset = datetime.timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
        dt = dt - sign * offset
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# Local (SQLite file) backend
# ---------------------------------------------------------------------------

class LocalStore:
    DB_NAME = "textdrop.sqlite3"

    def __init__(self, directory):
        directory = directory or "."
        try:
            os.makedirs(directory, exist_ok=True)
        except OSError as exc:
            raise StoreConfigError("cannot create storage directory %r: %s" % (directory, exc))
        if not os.path.isdir(directory):
            raise StoreConfigError("storage path %r is not a directory" % directory)
        path = os.path.join(directory, self.DB_NAME)
        self._lock = threading.Lock()
        try:
            self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS notes ("
                "id TEXT PRIMARY KEY, content TEXT NOT NULL, mode TEXT NOT NULL, "
                "created_at TEXT NOT NULL, user TEXT NOT NULL DEFAULT '')")
        except sqlite3.Error as exc:
            raise StoreConfigError("cannot open local storage at %r: %s" % (path, exc))

    def exists(self, note_id):
        with self._lock:
            try:
                row = self._db.execute("SELECT 1 FROM notes WHERE id=?", (note_id,)).fetchone()
            except sqlite3.Error as exc:
                raise BackendError(str(exc))
        return row is not None

    def put(self, note_id, record):
        with self._lock:
            try:
                self._db.execute(
                    "INSERT INTO notes (id, content, mode, created_at, user) VALUES (?,?,?,?,?)",
                    (note_id, record["content"], record["mode"], record["created_at"],
                     record.get("user", "")))
            except sqlite3.IntegrityError:
                return False
            except sqlite3.Error as exc:
                raise BackendError(str(exc))
        return True

    def get(self, note_id):
        with self._lock:
            try:
                row = self._db.execute(
                    "SELECT content, mode, created_at FROM notes WHERE id=?",
                    (note_id,)).fetchone()
            except sqlite3.Error as exc:
                raise BackendError(str(exc))
        if row is None:
            return None
        return {"content": row[0], "mode": row[1], "created_at": row[2]}

    def count(self):
        with self._lock:
            try:
                return self._db.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
            except sqlite3.Error:
                return 0


# ---------------------------------------------------------------------------
# Object (S3-compatible) backend
# ---------------------------------------------------------------------------

OBJECT_KEYS = ("url", "key_id", "key_secret", "container")
_EMPTY_SHA = hashlib.sha256(b"").hexdigest()


def _guess_region(host):
    host = host.lower()
    if host.endswith("googleapis.com"):
        return "auto"
    m = re.search(r"(?:^|[.-])s3[.-]([a-z0-9-]+)\.amazonaws\.com(?:\.cn)?$", host)
    if m and m.group(1) not in ("external-1", "accelerate", "dualstack"):
        return m.group(1)
    return "us-east-1"


class ObjectStore:
    TIMEOUT = 15

    def __init__(self, url, key_id, key_secret, container):
        self.base = url.rstrip("/")
        self.key_id = key_id
        self.key_secret = key_secret
        self.container = container
        parts = urlsplit(self.base)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise StoreConfigError("object storage url must be an http(s) URL")
        self._host = parts.netloc
        self._prefix = parts.path.rstrip("/")
        self._region = _guess_region(parts.hostname or "")
        self._lock = threading.Lock()
        self._written = {}
        try:
            status, _ = self._request("HEAD", "")
        except BackendError as exc:
            raise StoreConfigError("cannot reach object storage: %s" % exc)
        if status != 200:
            raise StoreConfigError(
                "object storage container %r is not accessible (HTTP %d)" % (container, status))

    # --- signing ---------------------------------------------------------
    def _sign(self, method, path, payload_hash, headers):
        now = datetime.datetime.now(datetime.timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        datestamp = now.strftime("%Y%m%d")
        headers["Host"] = self._host
        headers["x-amz-date"] = amz_date
        headers["x-amz-content-sha256"] = payload_hash
        signed = sorted((k.lower(), " ".join(str(v).strip().split())) for k, v in headers.items())
        canonical_headers = "".join("%s:%s\n" % kv for kv in signed)
        signed_names = ";".join(k for k, _ in signed)
        canonical = "\n".join([method, path, "", canonical_headers, signed_names, payload_hash])
        scope = "%s/%s/s3/aws4_request" % (datestamp, self._region)
        to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope,
                             hashlib.sha256(canonical.encode("utf-8")).hexdigest()])

        def h(key, msg):
            return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

        k = h(("AWS4" + self.key_secret).encode("utf-8"), datestamp)
        k = h(k, self._region)
        k = h(k, "s3")
        k = h(k, "aws4_request")
        sig = hmac.new(k, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        headers["Authorization"] = (
            "AWS4-HMAC-SHA256 Credential=%s/%s, SignedHeaders=%s, Signature=%s"
            % (self.key_id, scope, signed_names, sig))

    def _request(self, method, key, body=None, content_type=None):
        path = self._prefix + "/" + quote(self.container, safe="-_.~")
        if key:
            path += "/" + quote(key, safe="-_.~")
        payload = body if body is not None else b""
        headers = {}
        if content_type:
            headers["Content-Type"] = content_type
        try:
            self._sign(method, path, hashlib.sha256(payload).hexdigest()
                       if body is not None else _EMPTY_SHA, headers)
        except Exception as exc:  # pragma: no cover - defensive
            raise BackendError("signing failed: %s" % exc)
        headers.pop("Host", None)  # urllib sets Host itself (same value)
        url = "%s://%s%s" % (urlsplit(self.base).scheme, self._host, path)
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.TIMEOUT) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            try:
                data = exc.read()
            except Exception:
                data = b""
            return exc.code, data
        except Exception as exc:
            raise BackendError(str(exc))

    # --- store API -------------------------------------------------------
    def exists(self, note_id):
        with self._lock:
            return note_id in self._written

    def put(self, note_id, record):
        payload = {"content": record["content"], "mode": record["mode"],
                   "created_at": record["created_at"]}
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        status, _ = self._request("PUT", note_id + ".json", data, "application/json")
        if not 200 <= status < 300:
            raise BackendError("PUT failed with HTTP %d" % status)
        with self._lock:
            self._written[note_id] = payload
        return True

    def get(self, note_id):
        status, data = self._request("GET", note_id + ".json")
        if status == 404:
            # Read-after-write within this process even on eventually
            # consistent providers.
            with self._lock:
                cached = self._written.get(note_id)
            return dict(cached) if cached is not None else None
        if status != 200:
            raise BackendError("GET failed with HTTP %d" % status)
        try:
            record = json.loads(data.decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise BackendError("invalid stored record: %s" % exc)
        if not isinstance(record, dict) or not isinstance(record.get("content"), str):
            raise BackendError("invalid stored record")
        mode = record.get("mode", "")
        return {"content": record["content"], "mode": mode if isinstance(mode, str) else "",
                "created_at": record.get("created_at", "")}

    def count(self):
        with self._lock:
            return len(self._written)


# ---------------------------------------------------------------------------

def open_store(spec):
    if not isinstance(spec, str) or ":" not in spec:
        raise StoreConfigError("malformed store spec %r: expected <type>:<config>" % spec)
    kind, config = spec.split(":", 1)
    if kind == "local":
        return LocalStore(config)
    if kind == "object":
        try:
            cfg = json.loads(config)
        except (ValueError, RecursionError) as exc:
            raise StoreConfigError("invalid JSON for object storage config: %s" % exc)
        if not isinstance(cfg, dict):
            raise StoreConfigError("object storage config must be a JSON object")
        missing = [k for k in OBJECT_KEYS if k not in cfg]
        if missing:
            raise StoreConfigError("object storage config missing keys: %s" % ", ".join(missing))
        extra = sorted(k for k in cfg if k not in OBJECT_KEYS)
        if extra:
            raise StoreConfigError("object storage config has unexpected keys: %s"
                                   % ", ".join(extra))
        bad = [k for k in OBJECT_KEYS if not isinstance(cfg[k], str)]
        if bad:
            raise StoreConfigError("object storage config values must be strings: %s"
                                   % ", ".join(bad))
        return ObjectStore(cfg["url"], cfg["key_id"], cfg["key_secret"], cfg["container"])
    raise StoreConfigError("unknown storage type %r (expected 'local' or 'object')" % kind)
