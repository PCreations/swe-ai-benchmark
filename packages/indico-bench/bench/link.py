"""Phase 1, step 2: join squash commits (local git) with PR texts and the issues they close.

A PR is linked to an issue when its body says so (closes/fixes/resolves #N, or the full issue URL), when an entry of
CHANGES.rst cites both (:issue:`N` ... :pr:`M`), or when the search API marks the issue `linked:pr` and the issue was
closed within 120 seconds of the PR's merge (GitHub closes linked issues at merge time; links made through the web
interface appear nowhere in the PR body). Writes <data>/mining/linked.json.
Usage: python -m bench.link <indico-clone> <data-dir> <since>
"""
import json
import re
import sys
from datetime import datetime
from pathlib import Path

from .history import git, squash_commits

BODY_RE = re.compile(r'\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+(?:https://github\.com/indico/indico/issues/|#)(\d+)', re.I)
ISSUE_RE = re.compile(r':issue:`(\d+)`')
PR_RE = re.compile(r':pr:`(\d+)`')


def changelog_links(repo):
    links = {}
    text = git(repo, 'show', 'HEAD:CHANGES.rst')
    for entry in re.split(r'\n- ', text):
        prs, issues = PR_RE.findall(entry), ISSUE_RE.findall(entry)
        for p in prs:
            links.setdefault(int(p), set()).update(int(i) for i in issues)
    return links


def main(repo, data_dir, since):
    root = Path(data_dir) / 'mining'
    prs = {p['number']: p for p in json.loads((root / 'prs.json').read_text())}
    issues = {i['number']: i for i in json.loads((root / 'issues.json').read_text())}
    cl = changelog_links(repo)
    linked_pr = set(json.loads((root / 'issues_linked_pr.json').read_text()))
    ts = lambda x: datetime.fromisoformat(x.replace('Z', '+00:00')).timestamp()  # noqa: E731
    closed_at = {n: ts(issues[n]['closed_at']) for n in linked_pr if n in issues and issues[n].get('closed_at')}
    out, stats = [], {'squash_with_pr': 0, 'linked': 0, 'linked_code_tests': 0}
    for c in squash_commits(repo, since):
        if c['pr'] is None:
            continue
        stats['squash_with_pr'] += 1
        pr = prs.get(c['pr'])
        nums = {int(n) for n in BODY_RE.findall(pr['body'])} if pr else set()
        nums |= cl.get(c['pr'], set())
        if pr and pr.get('merged_at'):
            m = ts(pr['merged_at'])
            nums |= {n for n, t in closed_at.items() if abs(t - m) <= 120}
        linked = [issues[n] for n in sorted(nums) if n in issues]
        if not linked:
            continue
        stats['linked'] += 1
        if c['app_files'] and c['test_files']:
            stats['linked_code_tests'] += 1
        out.append({**c, 'pr_title': pr['title'] if pr else c['subject'], 'pr_body': pr['body'] if pr else '',
                    'merged_at': pr['merged_at'] if pr else c['date'], 'issues': linked})
    (root / 'linked.json').write_text(json.dumps(out, indent=1))
    print(json.dumps(stats))


if __name__ == '__main__':
    main(*sys.argv[1:])
