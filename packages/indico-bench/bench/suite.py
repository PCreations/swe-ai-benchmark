"""Runs Indico's pytest suite (or part of it) in a workspace and returns the outcome of every test."""
import os
import shutil
import tempfile
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path


def run(ws, db_uri, junit, tests=(), timeout=2400, extra_env=None):
    ws, junit = Path(ws), Path(junit)
    junit.parent.mkdir(parents=True, exist_ok=True)
    # Short path: pytest-redis puts a Unix socket under basetemp, and socket paths are limited to 107 characters.
    basetemp = Path(tempfile.mkdtemp(prefix='ib-', dir='/tmp')) / 't'
    env = {**os.environ, 'INDICO_TEST_DATABASE_URI': db_uri, **(extra_env or {})}
    env.pop('INDICO_TEST_DATABASE_HAS_TABLES', None)
    # A test module that no longer imports (a renamed name) must fail alone, not abort the whole session.
    cmd = [str(ws / '.venv/bin/pytest'), '-q', '-p', 'no:cacheprovider', '--continue-on-collection-errors', f'--basetemp={basetemp}', f'--junitxml={junit}', *tests]
    t0 = time.time()
    p = subprocess.run(cmd, cwd=ws, env=env, capture_output=True, text=True, timeout=timeout)
    dur = time.time() - t0
    shutil.rmtree(basetemp.parent, ignore_errors=True)
    (junit.parent / f'{junit.stem}.log').write_text(p.stdout[-200_000:] + '\n--- stderr ---\n' + p.stderr[-50_000:])
    return {'exit': p.returncode, 'duration_s': round(dur, 1), 'tests': parse_junit(junit) if junit.exists() else {}}


def parse_junit(path):
    out = {}
    for tc in ET.parse(path).getroot().iter('testcase'):
        cls, name = tc.get('classname', ''), tc.get('name', '')
        file = tc.get('file') or cls.replace('.', '/') + '.py'
        key = f'{cls}::{name}'
        if tc.find('failure') is not None or tc.find('error') is not None:
            out[key] = 'failed'
        elif tc.find('skipped') is not None:
            out[key] = 'skipped'
        else:
            out[key] = 'passed'
        del file
    return out
