"""Freezes the committed oracle (HEAD of this repository) into the directory the judge reads, atomically: the scenarios
being authored in the working tree never reach a judgment until they are committed and synced."""
import io
import shutil
import subprocess
import tarfile
from pathlib import Path

from tbench.run import PKG, SUITE

repo = Path(subprocess.run(['git', 'rev-parse', '--show-toplevel'], cwd=PKG, capture_output=True, text=True, check=True).stdout.strip())
prefix = str((PKG / 'oracle').relative_to(repo))
tar = subprocess.run(['git', 'archive', '--format=tar', 'HEAD', prefix], cwd=repo, capture_output=True, check=True).stdout
tmp = SUITE.with_name(SUITE.name + '.new')
shutil.rmtree(tmp, ignore_errors=True)
tmp.mkdir(parents=True)
with tarfile.open(fileobj=io.BytesIO(tar)) as t:
    t.extractall(tmp, filter='data')
old = SUITE.with_name(SUITE.name + '.old')
shutil.rmtree(old, ignore_errors=True)
if SUITE.exists():
    SUITE.rename(old)
(tmp / prefix).rename(SUITE)
shutil.rmtree(tmp, ignore_errors=True)
shutil.rmtree(old, ignore_errors=True)
print('synced', SUITE, 'cases', len(list((SUITE / 'cases').glob('T*.cases.ts'))))
