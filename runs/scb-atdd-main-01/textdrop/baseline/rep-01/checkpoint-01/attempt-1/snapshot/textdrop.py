#!/usr/bin/env python3
"""TextDrop - a self-hosted text sharing service (stdlib only)."""

import argparse
import html
import json
import os
import re
import secrets
import string
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

ID_ALPHABET = string.ascii_letters + string.digits
ID_LENGTH = 8
ID_RE = re.compile(r"^[A-Za-z0-9]{4,12}$")
MAX_BODY = 10 * 1024 * 1024


class NoteStore:
    """Thread-safe note store persisted as one file per note."""

    def __init__(self, directory):
        self.directory = directory
        self.lock = threading.Lock()
        self.cache = {}
        os.makedirs(directory, exist_ok=True)

    def _path(self, note_id):
        return os.path.join(self.directory, note_id + ".txt")

    def create(self, content):
        with self.lock:
            while True:
                note_id = "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LENGTH))
                if note_id not in self.cache and not os.path.exists(self._path(note_id)):
                    break
            self.cache[note_id] = content
            try:
                tmp = self._path(note_id) + ".tmp"
                with open(tmp, "wb") as f:
                    f.write(content.encode("utf-8", "surrogatepass"))
                os.replace(tmp, self._path(note_id))
            except OSError:
                pass  # keep in memory even if disk persistence fails
            return note_id

    def get(self, note_id):
        if not ID_RE.match(note_id):
            return None
        with self.lock:
            if note_id in self.cache:
                return self.cache[note_id]
            try:
                with open(self._path(note_id), "rb") as f:
                    content = f.read().decode("utf-8", "surrogatepass")
            except OSError:
                return None
            self.cache[note_id] = content
            return content


def page(title, body):
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>%s</title>\n"
        "<style>body{font-family:sans-serif;max-width:60em;margin:2em auto;padding:0 1em}"
        "textarea{width:100%%;min-height:20em;font-family:monospace}"
        "pre{background:#f4f4f4;padding:1em;overflow:auto;white-space:pre-wrap}</style>\n"
        "</head>\n<body>\n%s\n</body>\n</html>\n"
    ) % (html.escape(title), body)


EDITOR_PAGE = page(
    "TextDrop",
    '<h1><a href="/">TextDrop</a></h1>\n'
    '<form method="post" action="/submit" enctype="application/x-www-form-urlencoded">\n'
    '<p><textarea name="content" placeholder="Paste or type your text here" required></textarea></p>\n'
    '<input type="hidden" name="mode" value="">\n'
    '<p><button type="submit">Save</button></p>\n'
    "</form>",
)


def error_page(status, message):
    from http import HTTPStatus

    try:
        phrase = HTTPStatus(status).phrase
    except ValueError:
        phrase = "Error"
    title = "%d %s" % (status, phrase)
    return page(
        title,
        "<h1>%s</h1>\n<p>%s</p>\n<p><a href=\"/\">Back to editor</a></p>"
        % (html.escape(title), html.escape(message)),
    )


class Handler(BaseHTTPRequestHandler):
    server_version = "TextDrop/1.0"
    protocol_version = "HTTP/1.1"
    store = None

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, status, body, ctype, headers=None, head_only=False):
        data = body.encode("utf-8", "surrogatepass") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def _html(self, status, body, head_only=False):
        self._send(status, body, "text/html; charset=utf-8", head_only=head_only)

    def _error(self, status, message, head_only=False, headers=None):
        self._send(status, error_page(status, message), "text/html; charset=utf-8",
                   headers=headers, head_only=head_only)

    def _path(self):
        return urlsplit(self.path).path

    def _handle_get(self, head_only=False):
        path = self._path()
        if path in ("/", "/submit"):
            return self._html(200, EDITOR_PAGE, head_only)
        if path == "/health":
            return self._send(200, json.dumps({"status": "active"}, separators=(",", ":")),
                              "application/json", head_only=head_only)
        parts = path.split("/")
        # /n/{id} -> ['', 'n', id]; /n/{id}/text -> ['', 'n', id, 'text']
        if len(parts) >= 3 and parts[1] == "n" and parts[2]:
            note_id = parts[2]
            if len(parts) == 3 or (len(parts) == 4 and parts[3] == "text"):
                content = self.store.get(note_id)
                if content is None:
                    return self._error(404, "Note not found.", head_only)
                if len(parts) == 4:
                    return self._send(200, content, "text/plain; charset=utf-8",
                                      head_only=head_only)
                body = (
                    '<h1><a href="/">TextDrop</a></h1>\n'
                    '<p><a href="/n/%s/text">Raw text</a></p>\n'
                    "<pre><code>%s</code></pre>"
                ) % (note_id, html.escape(content, quote=True).replace("&#x27;", "&#39;"))
                return self._html(200, page("Note " + note_id, body), head_only)
        return self._error(404, "The requested page was not found.", head_only)

    def do_GET(self):
        self._handle_get()

    def do_HEAD(self):
        self._handle_get(head_only=True)

    def do_POST(self):
        path = self._path()
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0:
            self.close_connection = True
            return self._error(400, "Invalid Content-Length.")
        if length > MAX_BODY:
            self.close_connection = True
            return self._error(413, "Submission too large.")
        raw = self.rfile.read(length) if length else b""

        if path != "/submit":
            return self._error(404, "The requested page was not found.")

        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return self._error(400, "Request body must be UTF-8.")
        fields = parse_qs(text, keep_blank_values=True)
        content = fields.get("content", [""])[0]
        mode = fields.get("mode", [""])[0]
        if mode != "":
            return self._error(400, "Unsupported rendering mode.")
        if not content.strip():
            return self._error(400, "Content must not be empty.")
        note_id = self.store.create(content)
        location = "/n/" + note_id
        self._send(302, page("Redirecting", '<p><a href="%s">%s</a></p>' % (location, location)),
                   "text/html; charset=utf-8", headers={"Location": location})

    def _not_allowed(self):
        self._error(405, "Method not allowed.")

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _not_allowed


def main(argv=None):
    parser = argparse.ArgumentParser(description="TextDrop text sharing service")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", default=None)
    args = parser.parse_args(argv)

    host = args.host if args.host is not None else os.environ.get("TEXTDROP_HOST", "")
    port_raw = args.port if args.port is not None else os.environ.get("TEXTDROP_PORT", "8080")
    try:
        port = int(port_raw)
        if not 0 <= port <= 65535:
            raise ValueError
    except ValueError:
        parser.error("invalid port: %r" % port_raw)

    data_dir = os.environ.get(
        "TEXTDROP_DATA_DIR",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"),
    )
    Handler.store = NoteStore(data_dir)

    ThreadingHTTPServer.allow_reuse_address = True
    ThreadingHTTPServer.daemon_threads = True
    server = ThreadingHTTPServer((host, port), Handler)
    sys.stderr.write("TextDrop listening on %s:%d\n" % (host or "0.0.0.0", port))
    sys.stderr.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
