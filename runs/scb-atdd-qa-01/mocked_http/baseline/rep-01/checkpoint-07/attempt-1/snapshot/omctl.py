#!/usr/bin/env python3
"""omctl - remote admin CLI for hmock."""

import argparse
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_URL = "http://localhost:9998"


def collect_yaml(directory):
    paths = []
    for dirpath, dirnames, filenames in os.walk(directory, followlinks=True):
        dirnames.sort()
        for name in sorted(filenames):
            if name.endswith((".yaml", ".yml")):
                paths.append(os.path.join(dirpath, name))
    paths.sort()
    docs = []
    for p in paths:
        with open(p, "rb") as fh:
            text = fh.read().decode("utf-8", "replace")
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if text.strip() == "":
            continue
        if not text.endswith("\n"):
            text += "\n"
        docs.append(text)
    return "---\n".join(docs)


def _request(method, url, body=None, headers=None):
    req = urllib.request.Request(url, data=body, method=method)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=30) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        try:
            data = e.read()
        except Exception:
            data = b""
        return e.code, data


def _base(url):
    url = url.strip()
    if "://" not in url:
        url = "http://" + url
    return url.rstrip("/")


def cmd_push(args):
    if not os.path.isdir(args.directory):
        print("error: directory not found: %s" % args.directory, file=sys.stderr)
        return 1
    payload = collect_yaml(args.directory)
    if args.set_key:
        url = "%s/api/v1/template_sets/%s" % (_base(args.url), urllib.parse.quote(args.set_key, safe=""))
    else:
        url = "%s/api/v1/templates" % _base(args.url)
    try:
        status, body = _request("POST", url, payload.encode("utf-8"),
                                {"Content-Type": "application/yaml"})
    except Exception as e:
        print("error: request failed: %s" % e, file=sys.stderr)
        return 1
    text = body.decode("utf-8", "replace")
    if 200 <= status < 300:
        print("push succeeded (%d)" % status)
        if text:
            print(text)
        return 0
    print("error: push failed with status %d: %s" % (status, text), file=sys.stderr)
    return 1


def cmd_delete(args):
    url = "%s/api/v1/template_sets/%s" % (_base(args.url), urllib.parse.quote(args.set_key, safe=""))
    try:
        status, body = _request("DELETE", url)
    except Exception as e:
        print("error: request failed: %s" % e, file=sys.stderr)
        return 1
    if status == 204:
        print("template set %s deleted" % args.set_key)
        return 0
    print("error: delete failed with status %d: %s" % (status, body.decode("utf-8", "replace")),
          file=sys.stderr)
    return 1


def build_parser():
    p = argparse.ArgumentParser(prog="omctl", description="hmock admin CLI")
    sub = p.add_subparsers(dest="command")
    push = sub.add_parser("push", help="push local YAML templates to the admin API")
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
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help(sys.stderr)
        return 2
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
