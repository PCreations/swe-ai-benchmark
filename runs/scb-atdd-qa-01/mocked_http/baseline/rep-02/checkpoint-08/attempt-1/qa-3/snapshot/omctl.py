#!/usr/bin/env python3
"""omctl - remote admin CLI for hmock.

    omctl push   [-d DIR] [-u URL] [-k SET_KEY]
    omctl delete [-u URL] -k SET_KEY
"""

import argparse
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
_VENDOR_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_vendor')
if os.path.isdir(_VENDOR_DIR):
    sys.path.insert(1, _VENDOR_DIR)

import yaml  # noqa: E402

DEFAULT_URL = 'http://localhost:9998'
DEFAULT_DIR = './demo_templates'


def _yaml_files(root):
    out = []
    for d, dirs, files in os.walk(root):
        dirs.sort()
        for f in sorted(files):
            if f.lower().endswith(('.yaml', '.yml')):
                out.append(os.path.join(d, f))
    return sorted(out)


def load_payload(directory):
    """Collect all mocks defined under directory into one YAML document."""
    if not os.path.isdir(directory):
        raise SystemExit('omctl: directory not found: %s' % directory)
    try:
        import hmock
        items = [item for item, _ in hmock.load_raw_mocks(directory)]
        return yaml.safe_dump(items, sort_keys=False, allow_unicode=True,
                              default_flow_style=False).encode('utf-8')
    except SystemExit:
        raise
    except Exception:
        pass
    # Fallback: concatenate raw YAML list documents.
    chunks = []
    for p in _yaml_files(directory):
        with open(p, 'rb') as fh:
            data = fh.read().replace(b'\r\n', b'\n')
        lines = [ln for ln in data.split(b'\n') if ln.strip() != b'---']
        chunks.append(b'\n'.join(lines).rstrip(b'\n') + b'\n')
    return b''.join(chunks)


def _request(method, url, data=None, headers=None):
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _base(url):
    url = url.strip()
    if '://' not in url:
        url = 'http://' + url
    return url.rstrip('/')


def cmd_push(args):
    payload = load_payload(args.directory)
    if args.set_key:
        url = '%s/api/v1/template_sets/%s' % (_base(args.url),
                                              urllib.parse.quote(args.set_key, safe=''))
    else:
        url = '%s/api/v1/templates' % _base(args.url)
    try:
        status, body = _request('POST', url, payload, {'Content-Type': 'application/yaml'})
    except Exception as e:
        sys.stderr.write('omctl: push failed: %s\n' % e)
        return 1
    if 200 <= status < 300:
        print('pushed templates from %s to %s (status %d)' % (args.directory, url, status))
        return 0
    sys.stderr.write('omctl: push failed: status %d: %s\n'
                     % (status, body.decode('utf-8', 'replace')))
    return 1


def cmd_delete(args):
    url = '%s/api/v1/template_sets/%s' % (_base(args.url),
                                          urllib.parse.quote(args.set_key, safe=''))
    try:
        status, body = _request('DELETE', url)
    except Exception as e:
        sys.stderr.write('omctl: delete failed: %s\n' % e)
        return 1
    if status == 204:
        print('deleted template set %s' % args.set_key)
        return 0
    sys.stderr.write('omctl: delete failed: expected status 204, got %d: %s\n'
                     % (status, body.decode('utf-8', 'replace')))
    return 1


def main(argv=None):
    parser = argparse.ArgumentParser(prog='omctl', description='hmock admin CLI')
    sub = parser.add_subparsers(dest='command')
    p = sub.add_parser('push', help='push local templates to the admin API')
    p.add_argument('-d', '--directory', default=DEFAULT_DIR)
    p.add_argument('-u', '--url', default=DEFAULT_URL)
    p.add_argument('-k', '--set-key', dest='set_key', default=None)
    d = sub.add_parser('delete', help='delete a template set')
    d.add_argument('-u', '--url', default=DEFAULT_URL)
    d.add_argument('-k', '--set-key', dest='set_key', required=True)
    args = parser.parse_args(argv)
    if args.command == 'push':
        return cmd_push(args)
    if args.command == 'delete':
        return cmd_delete(args)
    parser.print_help()
    return 2


if __name__ == '__main__':
    sys.exit(main())
