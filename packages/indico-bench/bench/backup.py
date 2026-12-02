"""Back up run outputs to the data branch (`indico-bench-data`, authorized at gate 0), from a separate clone.

Copies <data>/runs, journal.csv, invalid.csv and the logs of the batches into an orphan branch and pushes it.
Usage: python -m bench.backup [message]
"""
import shutil
import subprocess
import sys
from pathlib import Path

from .config import DATA

REMOTE = 'https://github.com/PCreations/swe-ai-benchmark'
BRANCH = 'indico-bench-data'
CLONE = DATA / 'backup-repo'


def git(*args, check=True):
    return subprocess.run(['git', '-C', str(CLONE), *args], check=check, capture_output=True, text=True)


def main(message='backup'):
    if not (CLONE / '.git').exists():
        CLONE.mkdir(parents=True, exist_ok=True)
        subprocess.run(['git', 'init', '-q', str(CLONE)], check=True)
        git('remote', 'add', 'origin', REMOTE)
        if git('fetch', '-q', '--depth=1', 'origin', BRANCH, check=False).returncode == 0:
            git('checkout', '-q', '-b', BRANCH, 'FETCH_HEAD')
        else:
            git('checkout', '-q', '--orphan', BRANCH)
    for name in ('runs', 'runs2', 'runs2-superseded'):
        if (DATA / name).exists():
            shutil.rmtree(CLONE / name, ignore_errors=True)
            shutil.copytree(DATA / name, CLONE / name)
    for f in [*DATA.glob('*.csv'), *DATA.glob('*.log')]:
        shutil.copy(f, CLONE / f.name)
    git('add', '-A')
    if git('diff', '--cached', '--quiet', check=False).returncode == 0:
        return 'nothing to back up'
    git('-c', 'user.name=bench', '-c', 'user.email=bench@localhost', '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', message)
    for _ in range(4):
        if git('push', '-q', 'origin', BRANCH, check=False).returncode == 0:
            return 'pushed'
    raise RuntimeError('push failed')


if __name__ == '__main__':
    print(main(' '.join(sys.argv[1:]) or 'backup'))
