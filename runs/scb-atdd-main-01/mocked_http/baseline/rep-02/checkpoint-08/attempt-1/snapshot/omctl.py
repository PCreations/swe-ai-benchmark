#!/usr/bin/env python3
"""omctl - remote admin CLI for hmock.

usage:
  omctl push   [-d DIR] [-u URL] [-k SET_KEY]
  omctl delete [-u URL] -k SET_KEY
"""
import argparse
import os
import sys
import urllib.error
import urllib.request
from urllib.parse import quote

import yaml

DEFAULT_URL = 'http://localhost:9998'
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def iter_yaml_files(d):
    for root, dirs, files in os.walk(d):
        dirs.sort()
        for name in sorted(files):
            if name.lower().endswith(('.yaml', '.yml')):
                yield os.path.join(root, name)


def load_directory(d):
    if not os.path.isdir(d):
        raise SystemExit('omctl: directory %s does not exist' % d)
    items = []
    for path in iter_yaml_files(d):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                docs = list(yaml.safe_load_all(f))
        except Exception as e:
            raise SystemExit('omctl: failed to parse %s: %s' % (path, e))
        for doc in docs:
            if doc is None:
                continue
            if isinstance(doc, dict):
                doc = [doc]
            if not isinstance(doc, list):
                raise SystemExit('omctl: %s: expected a list of mocks' % path)
            items.extend(x for x in doc if x is not None)
    return items


def do_request(method, url, body=None, headers=None):
    req = urllib.request.Request(url, data=body, method=method)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with _OPENER.open(req, timeout=30) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        try:
            data = e.read()
        except Exception:
            data = b''
        return e.code, data
    except Exception as e:
        raise SystemExit('omctl: request to %s failed: %s' % (url, e))


def cmd_push(args):
    items = load_directory(args.directory)
    if not items:
        raise SystemExit('omctl: no templates found in %s' % args.directory)
    payload = yaml.safe_dump(items, sort_keys=False, allow_unicode=True).encode('utf-8')
    base = args.url.rstrip('/')
    if args.set_key:
        url = '%s/api/v1/template_sets/%s' % (base, quote(args.set_key, safe=''))
    else:
        url = '%s/api/v1/templates' % base
    status, data = do_request('POST', url, payload, {'Content-Type': 'application/yaml'})
    if status < 200 or status >= 300:
        sys.stderr.write('omctl: push failed: %d %s\n' % (status, data.decode('utf-8', 'replace')))
        return 1
    print('pushed %d template(s) to %s (status %d)' % (len(items), url, status))
    return 0


def cmd_delete(args):
    base = args.url.rstrip('/')
    url = '%s/api/v1/template_sets/%s' % (base, quote(args.set_key, safe=''))
    status, data = do_request('DELETE', url)
    if status != 204:
        sys.stderr.write('omctl: delete failed: expected 204, got %d %s\n'
                         % (status, data.decode('utf-8', 'replace')))
        return 1
    print('deleted template set %s' % args.set_key)
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog='omctl', description='hmock admin CLI')
    sub = p.add_subparsers(dest='command')
    sub.required = True

    pp = sub.add_parser('push', help='push local YAML templates to the admin API')
    pp.add_argument('-d', '--directory', default='./demo_templates')
    pp.add_argument('-u', '--url', default=DEFAULT_URL)
    pp.add_argument('-k', '--set-key', dest='set_key', default=None)
    pp.set_defaults(func=cmd_push)

    pd = sub.add_parser('delete', help='delete a template set')
    pd.add_argument('-u', '--url', default=DEFAULT_URL)
    pd.add_argument('-k', '--set-key', dest='set_key', required=True)
    pd.set_defaults(func=cmd_delete)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
