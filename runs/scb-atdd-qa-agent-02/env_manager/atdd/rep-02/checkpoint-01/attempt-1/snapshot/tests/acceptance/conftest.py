import os
from pathlib import Path

import pytest

from helpers import Tree


@pytest.fixture
def tree(tmp_path):
    root = Path(os.path.realpath(tmp_path)) / "rig"
    root.mkdir()
    return Tree(root)
