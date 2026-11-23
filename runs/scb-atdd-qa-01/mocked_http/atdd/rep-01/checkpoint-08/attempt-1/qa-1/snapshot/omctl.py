"""omctl - remote admin CLI for hmock.

Usage:
  python omctl.py push   [-d DIR] [-u URL] [-k SET_KEY]
  python omctl.py delete [-u URL] -k SET_KEY
(also available as ``python hmock.py omctl ...``)
"""
import argparse
import os
import sys
import urllib.error
import urllib.request
from urllib.parse import quote

DEFAULT_URL = "http://localhost:9998"
TIMEOUT = 30.0

# Admin calls go straight to the given URL, never through environment proxies.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _yaml_files(root, _seen=None):
    if _seen is None:
        _seen = set()
    real = os.path.realpath(root)
    if real in _seen:
        return
    _seen.add(real)
    for name in sorted(os.listdir(root)):
        path = os.path.join(root, name)
        if os.path.isdir(path):
            yield from _yaml_files(path, _seen)
        elif name.lower().endswith((".yaml", ".yml")) and os.path.isfile(path):
            yield path


def load_payload(directory):
    """Concatenate every YAML file under directory as a multi-document stream."""
    docs = []
    for path in _yaml_files(directory):
        with open(path, "rb") as f:
            text = f.read().decode("utf-8-sig")
        if not text.strip():
            continue
        if not text.endswith("\n"):
            text += "\n"
        docs.append(text)
    return "---\n".join(docs)


def _request(method, url, body=None, headers=None):
    req = urllib.request.Request(url, data=body, method=method)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with _OPENER.open(req, timeout=TIMEOUT) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def cmd_push(args):
    if not os.path.isdir(args.directory):
        print("omctl: directory not found: %s" % args.directory, file=sys.stderr)
        return 1
    try:
        payload = load_payload(args.directory)
    except (OSError, UnicodeError) as e:
        print("omctl: failed to read templates: %s" % e, file=sys.stderr)
        return 1
    base = args.url.rstrip("/")
    if args.set_key:
        url = "%s/api/v1/template_sets/%s" % (base, quote(args.set_key, safe=""))
    else:
        url = "%s/api/v1/templates" % base
    try:
        status, body = _request("POST", url, payload.encode("utf-8"),
                                {"Content-Type": "application/yaml"})
    except Exception as e:  # noqa: BLE001
        print("omctl: push failed: %s" % e, file=sys.stderr)
        return 1
    if not 200 <= status < 300:
        print("omctl: push failed: HTTP %d %s" % (status, body.decode("utf-8", "replace")),
              file=sys.stderr)
        return 1
    print("pushed templates from %s to %s" % (args.directory, url))
    return 0


def cmd_delete(args):
    url = "%s/api/v1/template_sets/%s" % (args.url.rstrip("/"), quote(args.set_key, safe=""))
    try:
        status, body = _request("DELETE", url)
    except Exception as e:  # noqa: BLE001
        print("omctl: delete failed: %s" % e, file=sys.stderr)
        return 1
    if status != 204:
        print("omctl: delete failed: expected 204, got HTTP %d %s"
              % (status, body.decode("utf-8", "replace")), file=sys.stderr)
        return 1
    print("deleted template set %s" % args.set_key)
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog="omctl", description="hmock admin CLI")
    sub = p.add_subparsers(dest="command", required=True)
    push = sub.add_parser("push", help="upload local YAML templates")
    push.add_argument("-d", "--directory", default="./demo_templates")
    push.add_argument("-u", "--url", default=DEFAULT_URL)
    push.add_argument("-k", "--set-key", dest="set_key", default=None)
    push.set_defaults(func=cmd_push)
    delete = sub.add_parser("delete", help="delete a template set")
    delete.add_argument("-u", "--url", default=DEFAULT_URL)
    delete.add_argument("-k", "--set-key", dest="set_key", required=True)
    delete.set_defaults(func=cmd_delete)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
