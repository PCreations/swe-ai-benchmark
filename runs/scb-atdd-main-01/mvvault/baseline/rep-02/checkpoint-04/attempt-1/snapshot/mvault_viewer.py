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
        highlight = segs[3] if len(segs) == 4 else None
        body = render_listing(name, version, catalog, category, highlight)
        self.send(200, body, headers=[cookie])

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
