"""Local browser viewer for mvault vaults (any supported catalog version)."""

import html
import json
import os
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import mvault

RECENT_COOKIE = "mvault_recent"
FLASH_COOKIE = "mvault_flash"
RECENT_LIMIT = 20
COOKIE_MAX_AGE = 10 * 365 * 24 * 3600

V1_CATEGORIES = ("entries",)
V23_CATEGORIES = mvault.CATEGORIES


class VaultNotFound(Exception):
    pass


# ---------------------------------------------------------------- vault access


def load_raw(name):
    """Return (version, catalog dict) for a vault without migrating it."""
    if not name or name in (".", "..") or "\x00" in name:
        raise VaultNotFound(name)
    try:
        _text, catalog = mvault.read_catalog_file(name)
    except mvault.MvaultError:
        raise VaultNotFound(name)
    if not isinstance(catalog, dict):
        raise VaultNotFound(name)
    version = catalog.get("version")
    if not mvault._is_int(version) or version < 1 or \
            version > mvault.CURRENT_VERSION:
        raise VaultNotFound(name)
    return version, catalog


def valid_categories(version):
    return V1_CATEGORIES if version == 1 else V23_CATEGORIES


def default_category(version):
    return valid_categories(version)[0]


def current_value(hist, version):
    values = mvault._sorted_history(hist, version)
    if not values:
        return None, False
    return values[-1], True


def media_names(name):
    try:
        names = os.listdir(os.path.join(name, "media"))
    except OSError:
        return []
    return [n for n in names
            if not n.startswith(".") and not n.endswith(mvault.PART_SUFFIX)]


def q(text):
    return urllib.parse.quote(str(text), safe="")


def catalog_url(name, category=None, eid=None):
    url = "/catalog/" + q(name)
    if category is not None:
        url += "/" + q(category)
        if eid is not None:
            url += "/" + q(eid)
    return url


def default_url(name):
    try:
        version, _catalog = load_raw(name)
    except VaultNotFound:
        return catalog_url(name)
    return catalog_url(name, default_category(version))


# ---------------------------------------------------------------- html

STYLE = """
body { font-family: sans-serif; margin: 2em; color: #222; }
table { border-collapse: collapse; }
td, th { padding: 4px 10px; border-bottom: 1px solid #ddd; text-align: left; }
tr.downloaded td.state { color: #0a7a0a; font-weight: bold; }
tr.not-downloaded td.state { color: #999; }
tr.removed { text-decoration: line-through; background: #fbe9e9; color: #a33; }
tr.active { }
tr.highlight { outline: 3px solid #f0b400; background: #fff7d6; }
.error { color: #b00; font-weight: bold; }
nav a { margin-right: 1em; }
nav a.current { font-weight: bold; }
"""


def page(title, body):
    return ("<!DOCTYPE html>\n<html><head><meta charset=\"utf-8\">"
            "<title>%s</title><style>%s</style></head><body>\n%s\n"
            "</body></html>\n" % (html.escape(title), STYLE, body))


def render_landing(recent, notfound):
    parts = ["<h1>mvault viewer</h1>"]
    if notfound is not None:
        parts.append("<p class=\"error\" id=\"vault-not-found\">Vault not found: "
                     "%s</p>" % html.escape(notfound))
    parts.append(
        "<form method=\"post\" action=\"/\">"
        "<label for=\"catalog\">Vault name:</label> "
        "<input type=\"text\" id=\"catalog\" name=\"catalog\" required> "
        "<button type=\"submit\">Open</button></form>")
    if recent:
        parts.append("<h2>Recent vaults</h2><ul id=\"recent-vaults\">")
        for name in recent:
            parts.append("<li><a href=\"%s\">%s</a></li>"
                         % (html.escape(default_url(name)), html.escape(name)))
        parts.append("</ul>")
    return page("mvault viewer", "\n".join(parts))


def render_listing(name, version, catalog, category, highlight=None):
    entries = catalog.get(category)
    if not isinstance(entries, list):
        entries = []
    media = media_names(name)
    parts = ["<p><a href=\"/\">&larr; All vaults</a></p>",
             "<h1>Vault %s</h1>" % html.escape(name),
             "<p>Catalog version %d</p>" % version, "<nav>"]
    for cat in valid_categories(version):
        cls = " class=\"current\"" if cat == category else ""
        parts.append("<a href=\"%s\"%s>%s</a>"
                     % (html.escape(catalog_url(name, cat)), cls,
                        html.escape(cat)))
    parts.append("</nav>")
    parts.append("<h2>%s</h2>" % html.escape(category))
    found = highlight is None
    rows = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        eid = entry.get("id")
        if not isinstance(eid, str):
            eid = "" if eid is None else str(eid)
        title, ok = current_value(entry.get("title"), version)
        if not ok:
            title = eid
        elif not isinstance(title, str):
            title = str(title)
        downloaded = bool(eid) and any(eid in m for m in media)
        classes = ["entry", "downloaded" if downloaded else "not-downloaded"]
        status = ""
        if version >= 3:
            removed, _ok = current_value(entry.get("removed"), version)
            if removed is True:
                classes.append("removed")
                status = "Removed"
            else:
                classes.append("active")
                status = "Active"
        if highlight is not None and eid == highlight:
            classes.append("highlight")
            found = True
        cells = [
            "<td class=\"id\">%s</td>" % html.escape(eid),
            "<td class=\"title\"><a href=\"%s\">%s</a></td>"
            % (html.escape(catalog_url(name, category, eid)), html.escape(title)),
            "<td class=\"state\">%s</td>"
            % ("&#10004; Downloaded" if downloaded else "&#10008; Not downloaded"),
        ]
        if version >= 3:
            cells.append("<td class=\"status\">%s</td>" % status)
        rows.append("<tr id=\"entry-%s\" class=\"%s\" data-downloaded=\"%s\"%s>%s"
                    "</tr>" % (html.escape(eid), " ".join(classes),
                               "true" if downloaded else "false",
                               (" data-removed=\"%s\"" % (
                                   "true" if status == "Removed" else "false"))
                               if version >= 3 else "",
                               "".join(cells)))
    if highlight is not None and not found:
        parts.append("<p class=\"error\">Entry not found: %s</p>"
                     % html.escape(highlight))
    if rows:
        head = "<tr><th>ID</th><th>Title</th><th>Media</th>%s</tr>" % (
            "<th>Status</th>" if version >= 3 else "")
        parts.append("<table>%s\n%s</table>" % (head, "\n".join(rows)))
    else:
        parts.append("<p>No entries.</p>")
    return page("%s - %s" % (name, category), "\n".join(parts))


# ---------------------------------------------------------------- detail page


def sorted_items(hist, version):
    """Return (key, value) pairs ordered oldest -> newest (version-aware)."""
    if not isinstance(hist, dict):
        return []
    if version == 1:
        def k(key):
            try:
                return (0, float(key), str(key))
            except (TypeError, ValueError):
                return (1, 0.0, str(key))
        keys = sorted(hist.keys(), key=k)
    else:
        keys = sorted(hist.keys(), key=str)
    return [(key, hist[key]) for key in keys]


def chart_ts(key, version):
    if version == 1:
        try:
            return mvault.epoch_key_to_iso(str(key))
        except ValueError:
            return str(key)
    return str(key)


def chart_points(hist, version):
    return [{"timestamp": chart_ts(k, version), "value": v}
            for k, v in sorted_items(hist, version)]


def source_link(version, catalog, eid):
    if version == 1:
        sid = catalog.get("source_id")
        base = mvault.v1_source_url(sid if isinstance(sid, str) else "")
    else:
        src = catalog.get("source")
        base = src if isinstance(src, str) else ""
    return "%s/entry/%s" % (base.rstrip("/"),
                            urllib.parse.quote(str(eid), safe=""))


def find_entry(catalog, category, eid):
    entries = catalog.get(category)
    if not isinstance(entries, list):
        return None
    for entry in entries:
        if isinstance(entry, dict) and str(entry.get("id")) == eid \
                and entry.get("id") is not None:
            return entry
    return None


def find_asset(directory, eid):
    """Saved filename in directory matching entry id (exact match preferred)."""
    if not eid:
        return None
    exact = mvault.find_existing(directory, eid)
    if exact is not None:
        return exact
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return None
    for fname in names:
        if fname.startswith(".") or fname.endswith(mvault.PART_SUFFIX):
            continue
        if eid in fname and os.path.isfile(os.path.join(directory, fname)):
            return fname
    return None


def json_for_script(data):
    text = json.dumps(data, ensure_ascii=False)
    return (text.replace("&", "\\u0026").replace("<", "\\u003c")
            .replace(">", "\\u003e"))


def svg_chart(points, field):
    nums = [p["value"] for p in points if mvault._is_int(p["value"])]
    if len(points) < 2 or not nums:
        return ""
    w, h, pad = 600, 200, 20
    lo, hi = min(nums), max(nums)
    span = (hi - lo) or 1
    n = len(points)
    segs, cur = [], []
    for i, p in enumerate(points):
        if not mvault._is_int(p["value"]):
            if cur:
                segs.append(cur)
            cur = []
            continue
        x = pad + (w - 2 * pad) * i / (n - 1)
        y = h - pad - (h - 2 * pad) * (p["value"] - lo) / span
        cur.append("%.1f,%.1f" % (x, y))
    if cur:
        segs.append(cur)
    lines = "".join("<polyline fill=\"none\" stroke=\"#36c\" stroke-width=\"2\" "
                    "points=\"%s\"/>" % " ".join(s) for s in segs)
    return ("<figure class=\"chart\" id=\"chart-%s\"><figcaption>%s</figcaption>"
            "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"%d\" height=\"%d\" "
            "viewBox=\"0 0 %d %d\">%s</svg></figure>"
            % (field, field, w, h, w, h, lines))


def render_detail(name, version, catalog, category, entry):
    eid = str(entry.get("id"))
    title, ok = current_value(entry.get("title"), version)
    if not ok or title is None:
        title = eid
    desc, ok = current_value(entry.get("description"), version)
    if not ok or desc is None:
        desc = ""
    published = entry.get("published")
    width, height = entry.get("width"), entry.get("height")
    fmt = lambda v: "" if v is None else str(v)
    link = source_link(version, catalog, eid)
    listing = catalog_url(name, category)
    parts = ["<p><a id=\"back\" href=\"%s\">&larr; Back to %s / %s</a></p>"
             % (html.escape(listing), html.escape(name), html.escape(category)),
             "<h1 id=\"title\">%s</h1>" % html.escape(str(title))]
    if version >= 3:
        removed, _ok = current_value(entry.get("removed"), version)
        if removed is True:
            parts.append("<p class=\"error\" id=\"status\">Removed</p>")
        else:
            parts.append("<p id=\"status\">Active</p>")
    parts.append("<dl>")
    parts.append("<dt>ID</dt><dd id=\"entry-id\">%s</dd>" % html.escape(eid))
    parts.append("<dt>Description</dt><dd id=\"description\">%s</dd>"
                 % html.escape(str(desc)))
    parts.append("<dt>Published</dt><dd id=\"published\">%s</dd>"
                 % html.escape(fmt(published)))
    parts.append("<dt>Dimensions</dt><dd id=\"dimensions\">"
                 "<span id=\"width\">%s</span> &times; <span id=\"height\">%s"
                 "</span></dd>" % (html.escape(fmt(width)),
                                   html.escape(fmt(height))))
    parts.append("<dt>Source</dt><dd><a id=\"source-link\" href=\"%s\">%s</a>"
                 "</dd>" % (html.escape(link), html.escape(link)))
    parts.append("</dl>")
    media = find_asset(os.path.join(name, "media"), eid)
    preview = find_asset(os.path.join(name, "previews"), eid)
    if media is not None:
        murl = "/vault/%s/media/%s" % (q(name), q(media))
        poster = (" poster=\"%s\"" % html.escape(
            "/vault/%s/preview/%s" % (q(name), q(eid)))) if preview else ""
        parts.append("<video id=\"media\" controls src=\"%s\"%s></video>"
                     "<p><a id=\"media-link\" href=\"%s\">%s</a></p>"
                     % (html.escape(murl), poster, html.escape(murl),
                        html.escape(media)))
    else:
        parts.append("<p id=\"media-missing\">Media not downloaded.</p>")
        if preview is not None:
            parts.append("<img id=\"preview\" src=\"%s\" alt=\"preview\">"
                         % html.escape("/vault/%s/preview/%s" % (q(name), q(eid))))
    data = {"views": chart_points(entry.get("views"), version),
            "likes": chart_points(entry.get("likes"), version)}
    parts.append("<h2>History</h2>")
    for field in ("views", "likes"):
        parts.append(svg_chart(data[field], field))
    parts.append("<script type=\"application/json\" id=\"chart-data\">%s"
                 "</script>" % json_for_script(data))
    return page("%s - %s" % (name, title), "\n".join(p for p in parts if p))


_SNIFF = (
    (b"\x89PNG\r\n\x1a\n", 0, "image/png"),
    (b"\xff\xd8\xff", 0, "image/jpeg"),
    (b"GIF8", 0, "image/gif"),
    (b"BM", 0, "image/bmp"),
    (b"ftyp", 4, "video/mp4"),
    (b"\x1aE\xdf\xa3", 0, "video/webm"),
    (b"ID3", 0, "audio/mpeg"),
    (b"OggS", 0, "video/ogg"),
)


def guess_mime(path, kind):
    import mimetypes
    mime, _enc = mimetypes.guess_type(path)
    prefixes = ("image/",) if kind == "image" else ("video/", "audio/")
    if mime and mime.startswith(prefixes):
        return mime
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
    except OSError:
        head = b""
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    for magic, off, sniffed in _SNIFF:
        if head[off:off + len(magic)] == magic and sniffed.startswith(prefixes):
            return sniffed
    return "image/jpeg" if kind == "image" else "video/mp4"


def is_traversal(text):
    return (text in ("", ".", "..") or "/" in text or "\\" in text
            or "\x00" in text or ".." in text.replace("\\", "/").split("/"))


# ---------------------------------------------------------------- server


class ViewerState(object):
    def __init__(self):
        self.lock = threading.Lock()
        self.recent = []          # fallback when the client sends no cookie
        self.pending_notfound = {}  # client address -> vault name


def parse_cookies(header):
    cookies = {}
    if not header:
        return cookies
    for part in header.split(";"):
        key, eq, value = part.strip().partition("=")
        if eq:
            cookies[key.strip()] = value.strip()
    return cookies


def decode_recent(value):
    try:
        data = json.loads(urllib.parse.unquote(value))
    except (ValueError, TypeError):
        return []
    if not isinstance(data, list):
        return []
    return [n for n in data if isinstance(n, str) and n][:RECENT_LIMIT]


def encode_recent(names):
    return urllib.parse.quote(json.dumps(names, separators=(",", ":")), safe="")


class Handler(BaseHTTPRequestHandler):
    server_version = "mvault-viewer/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # -- helpers

    @property
    def state(self):
        return self.server.viewer_state

    def cookies(self):
        return parse_cookies(self.headers.get("Cookie"))

    def recent_list(self):
        cookies = self.cookies()
        if RECENT_COOKIE in cookies:
            return decode_recent(cookies[RECENT_COOKIE])
        with self.state.lock:
            return list(self.state.recent)

    def send(self, status, body=b"", ctype="text/html; charset=utf-8",
             headers=()):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def redirect(self, location, headers=()):
        body = "<a href=\"%s\">Redirecting</a>" % html.escape(location)
        self.send(302, body, headers=[("Location", location)] + list(headers))

    def error_page(self, status, message):
        self.send(status, page("Error %d" % status,
                               "<h1>Error %d</h1><p>%s</p><p><a href=\"/\">"
                               "Home</a></p>" % (status, html.escape(message))))

    def safe(self, fn):
        try:
            fn()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            try:
                self.error_page(500, "Internal error")
            except Exception:
                pass

    def visit(self, name):
        recent = [n for n in self.recent_list() if n != name]
        recent.insert(0, name)
        recent = recent[:RECENT_LIMIT]
        with self.state.lock:
            srv = [n for n in self.state.recent if n != name]
            srv.insert(0, name)
            self.state.recent = srv[:RECENT_LIMIT]
        return ("Set-Cookie", "%s=%s; Path=/; Max-Age=%d; SameSite=Lax"
                % (RECENT_COOKIE, encode_recent(recent), COOKIE_MAX_AGE))

    def not_found_redirect(self, name):
        with self.state.lock:
            self.state.pending_notfound[self.client_address[0]] = name
        self.redirect("/", headers=[(
            "Set-Cookie", "%s=%s; Path=/; SameSite=Lax"
            % (FLASH_COOKIE, q(name)))])

    # -- methods

    def do_GET(self):
        self.safe(self._get)

    def do_HEAD(self):
        self.safe(self._get)

    def do_POST(self):
        self.safe(self._post)

    def _segments(self):
        path = urllib.parse.urlsplit(self.path).path
        raw = [s for s in path.split("/")]
        if raw and raw[0] == "":
            raw = raw[1:]
        while raw and raw[-1] == "":
            raw.pop()
        return [urllib.parse.unquote(s) for s in raw]

    def _get(self):
        segs = self._segments()
        if not segs:
            return self.landing()
        if segs[0] == "vault":
            return self.static(segs)
        if segs[0] != "catalog":
            return self.error_page(404, "Not found")
        if len(segs) < 2 or len(segs) > 4:
            if len(segs) < 2:
                return self.redirect("/")
            return self.error_page(404, "Not found")
        name = segs[1]
        try:
            version, catalog = load_raw(name)
        except VaultNotFound:
            return self.not_found_redirect(name)
        cookie = self.visit(name)
        default = catalog_url(name, default_category(version))
        if len(segs) == 2:
            return self.redirect(default, headers=[cookie])
        category = segs[2]
        if category not in valid_categories(version):
            return self.redirect(default, headers=[cookie])
        if len(segs) == 4:
            entry = find_entry(catalog, category, segs[3])
            if entry is None:
                body = page("Entry not found", (
                    "<h1>Error 404</h1><p class=\"error\" id=\"entry-not-found\">"
                    "Entry not found: %s</p><p><a href=\"%s\">&larr; Back to "
                    "%s</a></p>") % (html.escape(segs[3]),
                                     html.escape(catalog_url(name, category)),
                                     html.escape(category)))
                return self.send(404, body, headers=[cookie])
            body = render_detail(name, version, catalog, category, entry)
            return self.send(200, body, headers=[cookie])
        body = render_listing(name, version, catalog, category)
        self.send(200, body, headers=[cookie])

    def static(self, segs):
        raw_path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        if any(s in (".", "..") for s in segs) or "/../" in raw_path + "/" \
                or "\\" in raw_path or "\x00" in raw_path:
            return self.error_page(403, "Forbidden")
        if len(segs) != 4 or segs[2] not in ("media", "preview"):
            return self.error_page(404, "Not found")
        name, kind, target = segs[1], segs[2], segs[3]
        if is_traversal(name) or is_traversal(target):
            return self.error_page(403, "Forbidden")
        try:
            load_raw(name)
        except VaultNotFound:
            return self.not_found_redirect(name)
        if kind == "media":
            directory = os.path.join(name, "media")
            fname = target
            if fname.startswith(".") or fname.endswith(mvault.PART_SUFFIX):
                fname = None
        else:
            directory = os.path.join(name, "previews")
            fname = find_asset(directory, target)
        if fname is None:
            return self.error_page(404, "File not found")
        base = os.path.realpath(directory)
        path = os.path.realpath(os.path.join(directory, fname))
        if os.path.dirname(path) != base:
            return self.error_page(403, "Forbidden")
        if not os.path.isfile(path):
            return self.error_page(404, "File not found")
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError:
            return self.error_page(404, "File not found")
        mime = guess_mime(path, "image" if kind == "preview" else "media")
        self.send(200, data, ctype=mime)

    def landing(self):
        notfound = None
        headers = []
        cookies = self.cookies()
        if FLASH_COOKIE in cookies:
            notfound = urllib.parse.unquote(cookies[FLASH_COOKIE])
            headers.append(("Set-Cookie", "%s=; Path=/; Max-Age=0"
                            % FLASH_COOKIE))
        with self.state.lock:
            pending = self.state.pending_notfound.pop(self.client_address[0],
                                                      None)
        if notfound is None:
            notfound = pending
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        if notfound is None and query.get("notfound"):
            notfound = query["notfound"][0]
        self.send(200, render_landing(self.recent_list(), notfound),
                  headers=headers)

    def _post(self):
        segs = self._segments()
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        data = self.rfile.read(length) if length > 0 else b""
        if segs:
            return self.error_page(405, "Method not allowed")
        try:
            fields = urllib.parse.parse_qs(data.decode("utf-8", "replace"),
                                           keep_blank_values=True)
        except Exception:
            fields = {}
        if "catalog" in fields:
            value = fields["catalog"][0].strip()
            if value:
                return self.redirect(catalog_url(value))
        return self.redirect("/")


def serve(name, host, port):
    try:
        httpd = ThreadingHTTPServer((host, port), Handler)
    except OSError as exc:
        raise mvault.MvaultError("cannot bind %s:%d: %s" % (host, port, exc))
    httpd.daemon_threads = True
    httpd.viewer_state = ViewerState()
    url_host = host if ":" not in host else "[%s]" % host
    if url_host in ("0.0.0.0", "", "::", "[::]"):
        url_host = "127.0.0.1"
    url = "http://%s:%d%s" % (url_host, port,
                              catalog_url(name) if name else "/")
    print("Serving mvault viewer at http://%s:%d/ (press Ctrl+C to stop)"
          % (url_host, port))
    print("Opening %s" % url)
    sys.stdout.flush()

    def _open():
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:
            pass
    threading.Thread(target=_open, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0
