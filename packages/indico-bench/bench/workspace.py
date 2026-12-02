"""A ready workspace at any Indico commit: the tree only, as a fresh single-commit repository, with its venv.

The agent finds no later history, no remote and no branch: `git archive` exports the tree, `git init` starts a new
repository. Dependencies are installed before the session (uv, from its local cache), so the session downloads nothing.
"""
import os
import shutil
import subprocess
from pathlib import Path

from .config import BENCH_ROOT, INDICO, SHARED_ROOT

PYTHON = str(next((SHARED_ROOT / 'python').glob('cpython-3.12*/bin/python3.12')))
PYTHON_311 = str(next((SHARED_ROOT / 'python').glob('cpython-3.11*/bin/python3.11'), PYTHON))


def python_for(dest):
    """The interpreter the commit declares: Indico before 2024 requires Python < 3.12 (setup.cfg python_requires)."""
    dest = Path(dest)
    text = ''.join((dest / f).read_text() for f in ('pyproject.toml', 'setup.cfg') if (dest / f).exists())
    return PYTHON_311 if '<3.12' in text.replace(' ', '') else PYTHON

GIT_ID = {'GIT_AUTHOR_NAME': 'Indico', 'GIT_AUTHOR_EMAIL': 'indico@localhost', 'GIT_COMMITTER_NAME': 'Indico',
          'GIT_COMMITTER_EMAIL': 'indico@localhost', 'GIT_AUTHOR_DATE': '2000-01-01T00:00:00Z',
          'GIT_COMMITTER_DATE': '2000-01-01T00:00:00Z'}


def sh(*args, cwd=None, env=None, check=True):
    return subprocess.run(args, cwd=cwd, env={**os.environ, **(env or {})}, check=check, capture_output=True, text=True)


def export_tree(commit, dest, repo=INDICO):
    dest = Path(dest)
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    archive = subprocess.Popen(['git', '-C', str(repo), 'archive', '--format=tar', commit], stdout=subprocess.PIPE)
    subprocess.run(['tar', '-x', '-C', str(dest)], stdin=archive.stdout, check=True)
    if archive.wait() != 0:
        raise RuntimeError(f'git archive {commit} failed')
    return dest


def init_repo(dest):
    sh('git', 'init', '-q', '-b', 'master', cwd=dest)
    for k, v in (('user.name', 'Developer'), ('user.email', 'dev@localhost'), ('commit.gpgsign', 'false'),
                 ('tag.gpgsign', 'false'), ('core.hooksPath', '/dev/null')):
        sh('git', 'config', k, v, cwd=dest)
    sh('git', 'add', '-A', cwd=dest)
    sh('git', 'commit', '-q', '-m', 'Initial commit', cwd=dest, env=GIT_ID)
    return sh('git', 'rev-parse', 'HEAD', cwd=dest).stdout.strip()


def install_venv(dest):
    """`.venv` with the pinned dev requirements and Indico itself in editable mode (as CONTRIBUTING describes)."""
    venv = Path(dest) / '.venv'
    # The interpreter must live where the agent's sandbox can read it (not under /root).
    sh('uv', 'venv', '-q', '-p', python_for(dest), str(venv))
    sh('uv', 'pip', 'install', '-q', '-r', 'requirements.dev.txt', '-e', '.', cwd=dest, env={'VIRTUAL_ENV': str(venv)})
    # Older commits (pywebpack 2.0, 2024) import pkg_resources, which a Python 3.12 venv no longer ships. A pip-made
    # venv had setuptools in those days; add it only when it is needed.
    if sh(str(venv / 'bin/python'), '-c', 'import pywebpack', cwd=dest, check=False).returncode != 0:
        sh('uv', 'pip', 'install', '-q', 'setuptools<81', cwd=dest, env={'VIRTUAL_ENV': str(venv)})
    return venv


def build(commit, dest, venv=True):
    export_tree(commit, dest)
    head = init_repo(dest)
    if venv:
        install_venv(dest)
    return head
