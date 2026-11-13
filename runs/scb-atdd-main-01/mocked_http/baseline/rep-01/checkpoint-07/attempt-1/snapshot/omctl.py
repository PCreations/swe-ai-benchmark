#!/usr/bin/env python3
"""omctl - remote admin CLI for hmock."""
import argparse
import os
import sys
import urllib.error
import urllib.request
from urllib.parse import quote

import yaml

DEFAULT_URL = "http://localhost:9998"


def _walk(root):
    try:
        names = sorted(os.listdir(root))
    except OSError as e:
        raise SystemExit("omctl: cannot read directory %s: %s" % (root, e))
    for name in names:
        p = os.path.join(root, name)
        if os.path.isdir(p):
            for x in _walk(p):
                yield x
        elif name.lower().endswith((".yaml", ".yml")) and os.path.isfile(p):
            yield p


def load_templates(directory):
    if not os.path.isdir(directory):
        raise SystemExit("omctl: directory not found: %s" % directory)
    mocks = []
    for path in _walk(directory):
        try:
            with open(path, "rb") as f:
                docs = list(yaml.safe_load_all(f))
        except Exception as e:
            raise SystemExit("omctl: failed to parse %s: %s" % (path, e))
        for doc in docs:
            if doc is None:
                continue
            if isinstance(doc, list):
                mocks.extend(doc)
            else:
                mocks.append(doc)
    return mocks


def _request(method, url, body=None, headers=None):
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        raise SystemExit("omctl: request to %s failed: %s" % (url, e))


def cmd_push(args):
    mocks = load_templates(args.directory)
    payload = yaml.safe_dump(mocks, allow_unicode=True, sort_keys=False).encode("utf-8")
    base = args.url.rstrip("/")
    if args.set_key:
        url = "%s/api/v1/template_sets/%s" % (base, quote(args.set_key, safe=""))
    else:
        url = "%s/api/v1/templates" % base
    status, body = _request("POST", url, payload, {"Content-Type": "application/yaml"})
    if not 200 <= status < 300:
        sys.stderr.write("omctl: push failed: HTTP %d: %s\n"
                         % (status, body.decode("utf-8", "replace").strip()))
        return 1
    print("pushed %d template(s) to %s" % (len(mocks), url))
    return 0


def cmd_delete(args):
    base = args.url.rstrip("/")
    url = "%s/api/v1/template_sets/%s" % (base, quote(args.set_key, safe=""))
    status, body = _request("DELETE", url)
    if status != 204:
        sys.stderr.write("omctl: delete failed: HTTP %d: %s\n"
                         % (status, body.decode("utf-8", "replace").strip()))
        return 1
    print("deleted template set %s" % args.set_key)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="omctl", description="hmock admin CLI")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("push", help="upload templates")
    p.add_argument("-d", "--directory", default="./demo_templates")
    p.add_argument("-u", "--url", default=DEFAULT_URL)
    p.add_argument("-k", "--set-key", default=None)
    p.set_defaults(func=cmd_push)
    d = sub.add_parser("delete", help="delete a template set")
    d.add_argument("-u", "--url", default=DEFAULT_URL)
    d.add_argument("-k", "--set-key", required=True)
    d.set_defaults(func=cmd_delete)
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
