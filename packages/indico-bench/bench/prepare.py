"""Phase 1: prepare a candidate task, check its hidden tests quickly, validate it fully, freeze it.

  python -m bench.prepare init <pr>          # candidates/pr<N>/: task.json + ticket.md (sanitized issue text)
  python -m bench.prepare quick <pr>         # hidden tests only, at the start commit and with the reference
  python -m bench.prepare validate <dir>     # full oracle validation (3 start runs, 2 reference runs) -> oracle.json

Hidden tests of a candidate are either the test functions its PR added or changed (`"hidden_source": "pr"`), or the
bench's own files under `<dir>/hidden/` (`"hidden_source": "bench"`), which may only use names that exist at the start
commit or that the ticket states.
"""
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

from . import oracle, services, suite, workspace
from .config import DATA, PKG

CAND = PKG / 'candidates'
POOL = DATA / 'mining' / 'pool.json'


def sanitize(text):
    """Remove from an issue body what could point to the solution or cannot be read: links to PRs, commits and code
    lines of the repository, commit hashes, HTML comments, images."""
    text = text.replace('\r\n', '\n')
    text = re.sub(r'<!--.*?-->', '', text, flags=re.S)
    text = re.sub(r'<img[^>]*>', '[screenshot not available]', text)
    text = re.sub(r'!\[[^\]]*\]\([^)]*\)', '[screenshot not available]', text)
    text = re.sub(r'https?://github\.com/indico/indico/(?:pull|commit|compare|blob|tree)/\S+', '[link removed]', text)
    text = re.sub(r'\b[0-9a-f]{40}\b', '[commit removed]', text)
    return re.sub(r'\n{3,}', '\n\n', text).strip()


def init(pr):
    c = next(c for c in json.loads(POOL.read_text()) if c['pr'] == pr)
    cls = {x['pr']: x for f in (PKG / 'records/phase1').glob('classify-*.json') for x in json.loads(f.read_text())}[pr]
    d = CAND / f'pr{pr}'
    d.mkdir(parents=True, exist_ok=True)
    # A PR that closes several issues: the ticket gives all of them, in issue-number order.
    ticket = '\n\n---\n\n'.join(f'# {i["title"]}\n\n{sanitize(i["body"])}' for i in c['issues']) + '\n'
    (d / 'ticket.md').write_text(ticket)
    task = {'pr': pr, 'issue': [i['number'] for i in c['issues']], 'merged_at': c['merged_at'], 'type': cls['type'], 'start': c['parent'],
            'reference': c['sha'], 'modules': cls['modules'], 'touches_unnamed_code': cls['touches_unnamed_code'],
            'hidden_source': 'pr' if c['test_files'] else 'bench', 'hidden_tests': [],
            'caps': {'turns': 150, 'minutes': 60, 'usd': 15}}
    if task['hidden_source'] == 'pr':
        task['hidden_tests'] = oracle.changed_test_functions(task)
    (d / 'task.json').write_text(json.dumps(task, indent=1))
    print(d)


def bench_hidden_prefixes(d):
    out = []
    for f in sorted((d / 'hidden').rglob('*_test.py')):
        mod = str(f.relative_to(d / 'hidden'))[:-3].replace('/', '.')
        out += [f'{mod}::{n}' for n in oracle._functions(f.read_text())]
    return out


def load(d):
    d = Path(d)
    task = json.loads((d / 'task.json').read_text())
    task['id'] = d.name
    if task['hidden_source'] == 'bench':
        task['hidden_tests'] = bench_hidden_prefixes(d)
    return task


def quick(d):
    """Hidden tests only, at start and with the reference, once each: for authoring."""
    d = Path(d)
    task = load(d)
    files = sorted({p.split('::')[0].replace('.', '/') + '.py' for p in task['hidden_tests']})
    out = {}
    for label, rev in (('start', task['start']), ('reference', task['reference'])):
        work = DATA / 'quick' / d.name / label
        ws = work / 'ws'
        workspace.export_tree(rev, ws)
        workspace.init_repo(ws)
        oracle.lay_test_tree(ws, task, d)
        workspace.install_venv(ws)
        db = f'q_{d.name}_{label}'
        uri = services.create_db(db)
        try:
            r = suite.run(ws, uri, work / 'junit.xml', tests=files, timeout=900)
        finally:
            services.drop_db(db)
        hid = oracle.hidden_ids(task, r['tests'])
        out[label] = {n: r['tests'][n] for n in hid}
        out[label + '_log_tail'] = (work / 'junit.log').read_text()[-3000:]
        shutil.rmtree(ws, ignore_errors=True)
    ok = bool(out['start']) and any(v != 'passed' for v in out['start'].values()) and out['reference'] and all(
        v == 'passed' for v in out['reference'].values()) and set(out['start']) == set(out['reference'])
    out['ok'] = ok
    (d / 'quick.json').write_text(json.dumps(out, indent=1))
    return out


def validate(d):
    d = Path(d)
    task = load(d)
    report = oracle.validate(task, d, DATA / 'validate' / d.name)
    hidden_files = sorted(f for f in (d / 'hidden').rglob('*') if f.is_file()) if (d / 'hidden').is_dir() else []
    report['hidden_sha256'] = {str(f.relative_to(d / 'hidden')): hashlib.sha256(f.read_bytes()).hexdigest() for f in hidden_files}
    if task['hidden_source'] == 'pr':
        report['hidden_sha256'] = {p: hashlib.sha256(oracle.git_show(task['reference'], p) or b'').hexdigest()
                                   for p in oracle.pr_test_files(task) if p.endswith('_test.py')}
    (d / 'oracle.json').write_text(json.dumps(report, indent=1))
    return {k: v for k, v in report.items() if k not in ('regression_set', 'excluded_unstable_or_failing')}


if __name__ == '__main__':
    cmd, arg = sys.argv[1], sys.argv[2]
    if cmd == 'init':
        init(int(arg))
    elif cmd == 'quick':
        print(json.dumps(quick(CAND / f'pr{arg}' if arg.isdigit() else arg), indent=1))
    elif cmd == 'validate':
        print(json.dumps(validate(CAND / f'pr{arg}' if arg.isdigit() else arg), indent=1))

