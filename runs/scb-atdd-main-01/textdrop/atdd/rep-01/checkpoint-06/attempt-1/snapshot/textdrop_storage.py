"""Pluggable storage backends for TextDrop.

A store spec has the form ``<type>:<config>``:

* ``local:<directory>`` -- notes are JSON files under ``<directory>/textdrop-notes/``.
* ``object:<json>``     -- notes are objects at ``{url}/{container}/{id}.json`` on an
  S3-compatible service (path-style, AWS Signature V4).
"""

import datetime
import hashlib
import hmac
import http.client
import json
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import quote, urlsplit

DEFAULT_STORE = "local:./"
OBJECT_KEYS = ("url", "key_id", "key_secret", "container")
_NOTE_ID_RE = re.compile(r"[A-Za-z0-9]{1,64}")
_TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
REQUEST_TIMEOUT = 15


class StoreConfigError(Exception):
    """Invalid storage configuration or inaccessible backend at startup."""


class StoreError(Exception):
    """Runtime backend failure (read or write)."""


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def format_timestamp(value):
    """Normalize a stored timestamp to 'YYYY-MM-DDTHH:MM:SSZ' (UTC); '' if unparseable."""
    if not isinstance(value, str):
        return ""
    if _TS_RE.fullmatch(value):
        return value
    try:
        dt = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def valid_note_id(note_id):
    return bool(_NOTE_ID_RE.fullmatch(note_id or ""))


def make_record(content, mode):
    return {"content": content, "mode": mode, "created_at": utc_now()}


def _decode_record(data):
    try:
        record = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise StoreError(f"corrupt note record: {e}") from e
    if not isinstance(record, dict) or not isinstance(record.get("content"), str):
        raise StoreError("corrupt note record")
    mode = record.get("mode")
    record["mode"] = mode if isinstance(mode, str) else ""
    return record


def _encode_record(record):
    return json.dumps(record, ensure_ascii=False).encode("utf-8")


# ---------------------------------------------------------------- local


class LocalStore:
    SUBDIR = "textdrop-notes"

    def __init__(self, directory):
        if not directory:
            raise StoreConfigError("local store requires a directory path")
        self.root = Path(directory) / self.SUBDIR
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            probe = tempfile.NamedTemporaryFile(dir=self.root, prefix=".probe-", delete=True)
            probe.close()
        except OSError as e:
            raise StoreConfigError(f"local store directory {directory!r} is not usable: {e}") from e

    def _path(self, note_id):
        return self.root / f"{note_id}.json"

    def create(self, note_id, record):
        """Persist a new record; return False if the ID already exists."""
        path = self._path(note_id)
        data = _encode_record(record)
        try:
            fd, tmp = tempfile.mkstemp(dir=self.root, prefix=".tmp-")
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                try:
                    os.link(tmp, path)  # atomic, fails if the ID is taken
                except FileExistsError:
                    return False
                except OSError:
                    if path.exists():
                        return False
                    os.replace(tmp, path)
                    tmp = None
            finally:
                if tmp is not None:
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
        except OSError as e:
            raise StoreError(f"local write failed: {e}") from e
        return True

    def get(self, note_id):
        try:
            data = self._path(note_id).read_bytes()
        except FileNotFoundError:
            return None
        except OSError as e:
            raise StoreError(f"local read failed: {e}") from e
        return _decode_record(data)


# ---------------------------------------------------------------- object (S3)


def _region_for(host):
    m = re.match(r"^s3[.-]([a-z0-9-]+)\.amazonaws\.com(\.cn)?$", host)
    if m and m.group(1) not in ("external-1", "accelerate"):
        return m.group(1)
    if host.endswith("storage.googleapis.com"):
        return "auto"
    return "us-east-1"


class ObjectStore:
    def __init__(self, config):
        url = config["url"].rstrip("/")
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise StoreConfigError(f"object store url must be an http(s) URL: {config['url']!r}")
        if not config["container"] or "/" in config["container"]:
            raise StoreConfigError("object store container name is invalid")
        self.scheme = parts.scheme
        self.netloc = parts.netloc
        self.host = parts.hostname
        self.port = parts.port
        self.base_path = parts.path.rstrip("/")
        self.key_id = config["key_id"]
        self.key_secret = config["key_secret"]
        self.container = config["container"]
        self.region = _region_for(self.host)
        self._check_container()

    # ---- signing (AWS SigV4, accepted by S3, GCS interop and generic S3 services)
    def _sign(self, method, path, payload_hash, headers):
        now = datetime.datetime.now(datetime.timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        datestamp = now.strftime("%Y%m%d")
        headers["host"] = self.netloc
        headers["x-amz-date"] = amz_date
        headers["x-amz-content-sha256"] = payload_hash
        names = sorted(k.lower() for k in headers)
        canon_headers = "".join(f"{k}:{' '.join(str(headers[k]).split())}\n" for k in names)
        signed = ";".join(names)
        canonical = "\n".join([method, path, "", canon_headers, signed, payload_hash])
        scope = f"{datestamp}/{self.region}/s3/aws4_request"
        to_sign = "\n".join(
            ["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()]
        )

        def _h(key, msg):
            return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

        k = _h(("AWS4" + self.key_secret).encode("utf-8"), datestamp)
        k = _h(_h(_h(k, self.region), "s3"), "aws4_request")
        sig = hmac.new(k, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        headers["authorization"] = (
            f"AWS4-HMAC-SHA256 Credential={self.key_id}/{scope}, "
            f"SignedHeaders={signed}, Signature={sig}"
        )

    def _request(self, method, key=None, body=b"", content_type=None):
        path = f"{self.base_path}/{quote(self.container, safe='-_.~')}"
        if key is not None:
            path += "/" + quote(key, safe="-_.~")
        headers = {}
        if content_type:
            headers["content-type"] = content_type
        if body or method == "PUT":
            headers["content-length"] = str(len(body))
        self._sign(method, path, hashlib.sha256(body).hexdigest(), headers)
        cls = http.client.HTTPSConnection if self.scheme == "https" else http.client.HTTPConnection
        conn = cls(self.host, self.port, timeout=REQUEST_TIMEOUT)
        try:
            conn.request(method, path, body=body if (body or method == "PUT") else None,
                         headers=headers)
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, data
        finally:
            conn.close()

    def _check_container(self):
        try:
            status, _ = self._request("HEAD")
        except (OSError, http.client.HTTPException) as e:
            raise StoreConfigError(f"cannot connect to object store {self.netloc}: {e}") from e
        if status != 200:
            raise StoreConfigError(
                f"object store container {self.container!r} is not accessible (HTTP {status})"
            )

    def create(self, note_id, record):
        try:
            status, _ = self._request(
                "PUT", f"{note_id}.json", _encode_record(record), "application/json"
            )
        except (OSError, http.client.HTTPException) as e:
            raise StoreError(f"object write failed: {e}") from e
        if not 200 <= status < 300:
            raise StoreError(f"object write failed (HTTP {status})")
        return True

    def get(self, note_id):
        try:
            status, data = self._request("GET", f"{note_id}.json")
        except (OSError, http.client.HTTPException) as e:
            raise StoreError(f"object read failed: {e}") from e
        if status == 404:
            return None
        if status != 200:
            raise StoreError(f"object read failed (HTTP {status})")
        return _decode_record(data)


# ---------------------------------------------------------------- spec parsing


def parse_object_config(text):
    try:
        cfg = json.loads(text)
    except ValueError as e:
        raise StoreConfigError(f"object store config is not valid JSON: {e}") from e
    if not isinstance(cfg, dict):
        raise StoreConfigError("object store config must be a JSON object")
    missing = [k for k in OBJECT_KEYS if k not in cfg]
    if missing:
        raise StoreConfigError(f"object store config is missing keys: {', '.join(missing)}")
    extra = sorted(k for k in cfg if k not in OBJECT_KEYS)
    if extra:
        raise StoreConfigError(f"object store config has unexpected keys: {', '.join(map(repr, extra))}")
    bad = [k for k in OBJECT_KEYS if not isinstance(cfg[k], str)]
    if bad:
        raise StoreConfigError(f"object store config values must be strings: {', '.join(bad)}")
    return cfg


def open_store(spec):
    """Parse a '<type>:<config>' spec and return a ready backend (raises StoreConfigError)."""
    if ":" not in spec:
        raise StoreConfigError(f"malformed store spec {spec!r}: expected '<type>:<config>'")
    kind, config = spec.split(":", 1)
    if kind == "local":
        return LocalStore(config)
    if kind == "object":
        return ObjectStore(parse_object_config(config))
    raise StoreConfigError(f"unknown store type {kind!r}: expected 'local' or 'object'")
