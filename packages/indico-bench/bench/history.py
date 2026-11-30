"""Squash commits reachable from indico/indico master (also those first merged on a release branch) that carry a PR number, with the files they change (local clone)."""
import re
import subprocess

PR_RE = re.compile(r'\(#(\d+)\)\s*$')


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, text=True).stdout


def is_test(path):
    return path.endswith('_test.py') or '/testing/' in path or path.startswith('indico/testing') or path.endswith(('.test.js', '.test.jsx')) or '__tests__' in path


def is_app_code(path):
    if is_test(path) or not path.startswith('indico/'):
        return False
    if '/migrations/' in path or path.startswith(('indico/translations', 'indico/web/client/styles')):
        return False
    return path.endswith(('.py', '.js', '.jsx', '.ts', '.tsx', '.html', '.txt', '.tpl'))


def squash_commits(repo, since, branch='master'):
    out = []
    log = git(repo, 'log', branch, f'--since={since}', '--no-merges', '--format=%x1e%H%x1f%P%x1f%cI%x1f%s', '--numstat')
    for chunk in log.split('\x1e')[1:]:
        head, _, stat = chunk.partition('\n')
        sha, parents, date, subject = head.split('\x1f')
        files = []
        for line in stat.strip().splitlines():
            a, d, p = line.split('\t', 2)
            files.append({'path': p, 'added': int(a) if a != '-' else 0, 'removed': int(d) if d != '-' else 0})
        m = PR_RE.search(subject)
        out.append({'sha': sha, 'parent': parents.split()[0], 'date': date, 'subject': subject,
                    'pr': int(m.group(1)) if m else None, 'files': files,
                    'app_files': [f['path'] for f in files if is_app_code(f['path'])],
                    'test_files': [f['path'] for f in files if f['path'].endswith('_test.py')]})
    return out
