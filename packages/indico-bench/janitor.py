"""Frees the disk the bench no longer needs: the deployment directory of a run (a built copy of Indico, about
370 MB) is only used while its QA session runs. Deletes deploy/<run>-d<n> for every run that is finished
(result.json present) or superseded; a run still in progress keeps its deployments.
usage: python3 janitor.py [loop]"""
import shutil
import sys
import time
from pathlib import Path

DATA = Path('/home/user/bench-data')


def once():
    freed = 0
    for d in sorted((DATA / 'deploy').iterdir()):
        run = d.name.rsplit('-d', 1)[0]
        running = (DATA / 'runs2' / run).is_dir() and not (DATA / 'runs2' / run / 'result.json').exists()
        if d.is_dir() and not running:
            shutil.rmtree(d, ignore_errors=True)
            freed += 1
    return freed


if __name__ == '__main__':
    while True:
        n = once()
        if n:
            print(time.strftime('%H:%M:%S'), 'deployments removed', n, flush=True)
        if len(sys.argv) < 2:
            break
        time.sleep(300)
