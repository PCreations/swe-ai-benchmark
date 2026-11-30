"""Minimal GitHub REST client through `gh api` (authentication is added by the environment's proxy).

GraphQL is not available from this environment, so mining uses REST and the local clone.
"""
import json
import os
import subprocess
import time


def rest(path, raw=False):
    env = {k: v for k, v in os.environ.items() if k != 'GH_TOKEN'}
    for attempt in range(5):
        p = subprocess.run(['gh', 'api', path], capture_output=True, text=True, env=env)
        if p.returncode == 0:
            return p.stdout if raw else json.loads(p.stdout)
        if attempt == 4 or '404' in p.stderr:
            raise RuntimeError(f'gh api {path}: {p.stderr.strip()[:300]}')
        time.sleep(3 * 2 ** attempt)


def paged(path, per_page=100, max_pages=1000):
    sep = '&' if '?' in path else '?'
    for page in range(1, max_pages + 1):
        items = rest(f'{path}{sep}per_page={per_page}&page={page}')
        if not items:
            return
        yield from items
