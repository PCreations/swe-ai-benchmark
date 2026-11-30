"""Phase 1, step 1: texts of indico/indico PRs and issues, through the search API.

The repository API is not reachable from this environment (indico/indico is not attached to the session), the search
API is. Search returns at most 1000 results per query, so queries are cut into date windows of at most 100 results x 10
pages. Writes <data>/mining/{prs,issues}.json (outside git).
Usage: python -m bench.mine <data-dir> <since YYYY-MM-DD>
"""
import json
import sys
import time
import urllib.parse
from datetime import date, timedelta
from pathlib import Path

from .gh import rest

FIELDS = ('number', 'title', 'body', 'created_at', 'closed_at', 'state', 'state_reason', 'comments')


def search(q):
    items, page = [], 1
    while True:
        time.sleep(2.2)  # 30 search requests per minute
        r = rest(f'search/issues?q={urllib.parse.quote(q)}&per_page=100&page={page}&sort=created&order=asc')
        items.extend(r['items'])
        if len(r['items']) < 100 or page == 10:
            if r['total_count'] > 1000:
                raise RuntimeError(f'window too large: {q} ({r["total_count"]})')
            return items
        page += 1


def slim(i):
    out = {k: i.get(k) for k in FIELDS}
    out['body'] = out['body'] or ''
    out['labels'] = [l['name'] for l in i.get('labels', [])]
    out['author'] = (i.get('user') or {}).get('login')
    pr = i.get('pull_request')
    if pr:
        out['merged_at'] = pr.get('merged_at')
    return out


def windows(since, days):
    d = date.fromisoformat(since)
    while d <= date.today():
        e = d + timedelta(days=days - 1)
        yield d.isoformat(), e.isoformat()
        d = e + timedelta(days=1)


def main(data_dir, since):
    root = Path(data_dir) / 'mining'
    root.mkdir(parents=True, exist_ok=True)
    for kind, q, days in (('prs', 'is:pr is:merged', 60), ('issues', 'is:issue', 120)):
        found = {}
        for a, b in windows(since, days):
            for i in search(f'repo:indico/indico {q} created:{a}..{b}'):
                found[i['number']] = slim(i)
            print(f'{kind} {a}..{b}: {len(found)}', file=sys.stderr)
        (root / f'{kind}.json').write_text(json.dumps(sorted(found.values(), key=lambda x: x['number']), indent=1))
        print(f'{kind}: {len(found)}')


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
