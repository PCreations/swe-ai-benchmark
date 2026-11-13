"""Pluggable storage backends for TextDrop (stdlib only)."""

import datetime
import hashlib
import hmac
import json
import os
import re
import secrets
import string
import threading
import urllib.error
import urllib.request
from urllib.parse import quote, urlsplit

ID_ALPHABET = string.ascii_letters + string.digits
ID_LENGTH = 8
ID_RE = re.compile(r"^[A-Za-z0-9]{4,12}$")
MODES = ("", "markdown")
OBJECT_KEYS = ("url", "key_id", "key_secret", "container")
HTTP_TIMEOUT = 15


class StoreConfigError(Exception):
    """Invalid storage configuration or inaccessible backend at startup."""


class StoreError(Exception):
    """Runtime backend failure (read or write)."""


def now_utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_ts(value):
    """Return value as YYYY-MM-DDTHH:MM:SSZ, or '' if it cannot be parsed."""
    if not isinstance(value, str) or not value:
        return ""
    v = value.strip()
    if v.endswith("Z") or v.endswith("z"):
        v = v[:-1] + "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(v)
    except ValueError:
        m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})", value)
        return m.group(1) + "Z" if m else ""
    if dt.tzinfo is not None:
        dt = dt.astimezone(datetime.timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def new_id(user_id=None):
    if not user_id:
        return "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LENGTH))
    digest = hmac.new(user_id.encode("utf-8"), secrets.token_bytes(16),
                      hashlib.sha256).digest()
    return "".join(ID_ALPHABET[b % len(ID_ALPHABET)] for b in digest[:ID_LENGTH])


def _record(content, mode, created_at):
    return {"content": content, "mode": mode, "created_at": created_at}


def _parse_record(data):
    """Parse a stored JSON record (bytes) into (content, mode, created_at)."""
    try:
        obj = json.loads(data.decode("utf-8", "surrogatepass"))
    except (ValueError, UnicodeDecodeError):
        raise StoreError("corrupt note record")
    if not isinstance(obj, dict) or not isinstance(obj.get("content"), str):
        raise StoreError("corrupt note record")
    mode = obj.get("mode")
    if mode not in MODES:
        mode = ""
    return obj["content"], mode, normalize_ts(obj.get("created_at"))


def _dump_record(content, mode, created_at):
    return json.dumps(_record(content, mode, created_at),
                      ensure_ascii=True).encode("utf-8")


class LocalStore:
    """File-backed store: one JSON record per note inside ``directory``."""

    def __init__(self, directory):
        self.directory = directory
        self.lock = threading.Lock()
        self.cache = {}
        try:
            os.makedirs(directory, exist_ok=True)
        except OSError as exc:
            raise StoreConfigError("cannot create storage directory %r: %s"
                                   % (directory, exc))
        if not os.path.isdir(directory):
            raise StoreConfigError("storage path %r is not a directory" % directory)

    def _path(self, note_id, ext=".json"):
        return os.path.join(self.directory, note_id + ext)

    def _exists(self, note_id):
        return (note_id in self.cache or os.path.exists(self._path(note_id))
                or os.path.exists(self._path(note_id, ".txt")))

    def create(self, content, mode="", user_id=None):
        with self.lock:
            while True:
                note_id = new_id(user_id)
                if not self._exists(note_id):
                    break
            created = now_utc()
            data = _dump_record(content, mode, created)
            tmp = self._path(note_id) + ".%s.tmp" % secrets.token_hex(4)
            try:
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, self._path(note_id))
            except OSError as exc:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise StoreError("write failed: %s" % exc)
            self.cache[note_id] = (content, mode, created)
            return note_id

    def get(self, note_id):
        if not ID_RE.match(note_id):
            return None
        with self.lock:
            if note_id in self.cache:
                return self.cache[note_id]
            path = self._path(note_id)
            if os.path.exists(path):
                try:
                    with open(path, "rb") as f:
                        data = f.read()
                except OSError as exc:
                    raise StoreError("read failed: %s" % exc)
                rec = _parse_record(data)
            else:
                rec = self._get_legacy(note_id)
                if rec is None:
                    return None
            self.cache[note_id] = rec
            return rec

    def _get_legacy(self, note_id):
        """Read notes stored by earlier versions (.txt + optional .mode)."""
        path = self._path(note_id, ".txt")
        if not os.path.exists(path):
            return None
        try:
            with open(path, "rb") as f:
                content = f.read().decode("utf-8", "surrogatepass")
            created = datetime.datetime.fromtimestamp(
                os.path.getmtime(path), datetime.timezone.utc
            ).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (OSError, UnicodeDecodeError) as exc:
            raise StoreError("read failed: %s" % exc)
        mode = ""
        try:
            with open(self._path(note_id, ".mode"), "r", encoding="utf-8") as f:
                mode = f.read().strip()
        except OSError:
            pass
        if mode not in MODES:
            mode = ""
        return content, mode, created


# --------------------------------------------------------------------------
# S3-compatible object storage (AWS Signature Version 4, path-style).

def _region_for(host):
    m = re.match(r"^s3[.-]([a-z0-9-]+)\.amazonaws\.com(\.cn)?$", host)
    if m and m.group(1) not in ("external-1", "accelerate", "dualstack"):
        return m.group(1)
    if host.endswith("storage.googleapis.com"):
        return "auto"
    return "us-east-1"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class ObjectStore:
    def __init__(self, config):
        self.base = config["url"].rstrip("/")
        self.key_id = config["key_id"]
        self.key_secret = config["key_secret"]
        self.container = config["container"]
        parts = urlsplit(self.base)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise StoreConfigError("object storage url must be an http(s) URL")
        self.host = parts.netloc
        self.base_path = parts.path.rstrip("/")
        self.region = _region_for((parts.hostname or "").lower())
        self.opener = urllib.request.build_opener(_NoRedirect)
        self.lock = threading.Lock()
        self.cache = {}
        self._check_container()

    # --- signing ---------------------------------------------------------
    def _sign(self, method, path, body):
        t = datetime.datetime.now(datetime.timezone.utc)
        amz_date = t.strftime("%Y%m%dT%H%M%SZ")
        date = t.strftime("%Y%m%d")
        payload_hash = hashlib.sha256(body or b"").hexdigest()
        headers = {
            "host": self.host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        signed = sorted(headers)
        canonical = "\n".join([
            method,
            path,
            "",
            "".join("%s:%s\n" % (k, headers[k]) for k in signed),
            ";".join(signed),
            payload_hash,
        ])
        scope = "%s/%s/s3/aws4_request" % (date, self.region)
        to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope,
                             hashlib.sha256(canonical.encode("utf-8")).hexdigest()])

        def h(key, msg):
            return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

        k = h(("AWS4" + self.key_secret).encode("utf-8"), date)
        k = h(k, self.region)
        k = h(k, "s3")
        k = h(k, "aws4_request")
        sig = hmac.new(k, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        out = {
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
            "Authorization": "AWS4-HMAC-SHA256 Credential=%s/%s, SignedHeaders=%s, "
                             "Signature=%s" % (self.key_id, scope, ";".join(signed), sig),
        }
        return out

    def _request(self, method, key=None, body=None, content_type=None):
        """Return (status, body bytes). Raises OSError-ish on connection failure."""
        path = self.base_path + "/" + quote(self.container, safe="-_.~")
        if key is not None:
            path += "/" + quote(key, safe="-_.~")
        headers = self._sign(method, path, body)
        if content_type:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(
            "%s://%s%s" % (urlsplit(self.base).scheme, self.host, path),
            data=body, method=method, headers=headers)
        try:
            with self.opener.open(req, timeout=HTTP_TIMEOUT) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            try:
                data = exc.read()
            except Exception:
                data = b""
            return exc.code, data

    def _check_container(self):
        try:
            status, _ = self._request("HEAD")
        except Exception as exc:
            raise StoreConfigError("cannot connect to object storage at %s: %s"
                                   % (self.base, exc))
        if status != 200:
            raise StoreConfigError(
                "object storage container %r is not accessible (HTTP %d)"
                % (self.container, status))

    def create(self, content, mode="", user_id=None):
        with self.lock:
            while True:
                note_id = new_id(user_id)
                if note_id not in self.cache:
                    break
        created = now_utc()
        data = _dump_record(content, mode, created)
        try:
            status, _ = self._request("PUT", note_id + ".json", data,
                                      "application/json")
        except Exception as exc:
            raise StoreError("object write failed: %s" % exc)
        if not 200 <= status < 300:
            raise StoreError("object write failed: HTTP %d" % status)
        with self.lock:
            self.cache[note_id] = (content, mode, created)
        return note_id

    def get(self, note_id):
        if not ID_RE.match(note_id):
            return None
        with self.lock:
            if note_id in self.cache:
                return self.cache[note_id]
        try:
            status, data = self._request("GET", note_id + ".json")
        except Exception as exc:
            raise StoreError("object read failed: %s" % exc)
        if status == 404:
            return None
        if status != 200:
            raise StoreError("object read failed: HTTP %d" % status)
        rec = _parse_record(data)
        with self.lock:
            self.cache[note_id] = rec
        return rec


def open_store(spec):
    """Parse a ``<type>:<config>`` spec and return a ready store."""
    if not isinstance(spec, str) or ":" not in spec:
        raise StoreConfigError("malformed storage spec %r; expected <type>:<config>"
                               % (spec,))
    kind, config = spec.split(":", 1)
    if kind == "local":
        if not config:
            raise StoreConfigError("local storage requires a directory path")
        return LocalStore(config)
    if kind == "object":
        try:
            cfg = json.loads(config)
        except ValueError as exc:
            raise StoreConfigError("object storage config is not valid JSON: %s" % exc)
        if not isinstance(cfg, dict):
            raise StoreConfigError("object storage config must be a JSON object")
        missing = [k for k in OBJECT_KEYS if k not in cfg]
        if missing:
            raise StoreConfigError("object storage config missing keys: %s"
                                   % ", ".join(missing))
        extra = sorted(k for k in cfg if k not in OBJECT_KEYS)
        if extra:
            raise StoreConfigError("object storage config has unexpected keys: %s"
                                   % ", ".join(extra))
        bad = [k for k in OBJECT_KEYS if not isinstance(cfg[k], str)]
        if bad:
            raise StoreConfigError("object storage config values must be strings: %s"
                                   % ", ".join(bad))
        empty = [k for k in ("url", "container") if not cfg[k]]
        if empty:
            raise StoreConfigError("object storage config values must not be empty: %s"
                                   % ", ".join(empty))
        return ObjectStore(cfg)
    raise StoreConfigError("unknown storage type %r; expected 'local' or 'object'"
                           % kind)
