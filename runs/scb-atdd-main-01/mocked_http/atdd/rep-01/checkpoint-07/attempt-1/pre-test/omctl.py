"""omctl - command line client for the hmock admin API."""

import argparse
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

import yaml

DEFAULT_URL = "http://localhost:9998"
DEFAULT_DIR = "./demo_templates"


def load_directory(directory):
    """Load every YAML document under directory (recursively) as a flat list."""
    if not os.path.isdir(directory):
        raise SystemExit("omctl: directory not found: %s" % directory)
    files = []
    for root, dirs, fnames in os.walk(directory, followlinks=True):
        dirs.sort()
        for fn in sorted(fnames):
            if fn.lower().endswith((".yaml", ".yml")):
                files.append(os.path.join(root, fn))
    items = []
    for path in files:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                docs = list(yaml.safe_load_all(fh))
        except (OSError, yaml.YAMLError, UnicodeDecodeError) as e:
            raise SystemExit("omctl: cannot load %s: %s" % (path, e))
        for doc in docs:
            if doc is None:
                continue
            items.extend(doc if isinstance(doc, list) else [doc])
    return items


def _request(method, url, body=None, headers=None, timeout=30):
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def cmd_push(args):
    items = load_directory(args.directory)
    payload = yaml.safe_dump(items, sort_keys=False, allow_unicode=True).encode("utf-8")
    base = args.url.rstrip("/")
    if args.set_key:
        url = base + "/api/v1/template_sets/" + urllib.parse.quote(args.set_key, safe="")
    else:
        url = base + "/api/v1/templates"
    try:
        status, data = _request("POST", url, payload, {"Content-Type": "application/yaml"})
    except (urllib.error.URLError, OSError) as e:
        print("omctl: push failed: %s" % e, file=sys.stderr)
        return 1
    if not 200 <= status < 300:
        print("omctl: push failed: HTTP %d: %s" % (status, data.decode("utf-8", "replace")),
              file=sys.stderr)
        return 1
    print("pushed %d template(s) to %s" % (len(items), url))
    return 0


def cmd_delete(args):
    url = (args.url.rstrip("/") + "/api/v1/template_sets/"
           + urllib.parse.quote(args.set_key, safe=""))
    try:
        status, data = _request("DELETE", url)
    except (urllib.error.URLError, OSError) as e:
        print("omctl: delete failed: %s" % e, file=sys.stderr)
        return 1
    if status != 204:
        print("omctl: delete failed: HTTP %d: %s" % (status, data.decode("utf-8", "replace")),
              file=sys.stderr)
        return 1
    print("deleted template set %s" % args.set_key)
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog="omctl", description="hmock admin CLI")
    sub = p.add_subparsers(dest="command")
    sub.required = True
    push = sub.add_parser("push", help="push YAML templates to the admin API")
    push.add_argument("-d", "--directory", default=DEFAULT_DIR)
    push.add_argument("-u", "--url", default=DEFAULT_URL)
    push.add_argument("-k", "--set-key", default=None)
    push.set_defaults(func=cmd_push)
    delete = sub.add_parser("delete", help="delete a template set")
    delete.add_argument("-u", "--url", default=DEFAULT_URL)
    delete.add_argument("-k", "--set-key", required=True)
    delete.set_defaults(func=cmd_delete)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
