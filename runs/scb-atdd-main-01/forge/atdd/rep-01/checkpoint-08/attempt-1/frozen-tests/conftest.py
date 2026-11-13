import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FORGE = ROOT / "forge.py"


COLLECTION_KEYS = ("blueprints", "allocations", "units", "modules", "tags", "capabilities")


def legacy_view(obj, revision="1.0"):
    """Adapt a revision-negotiated response to the pre-revision body shape.

    Since the revision-negotiation checkpoint, every non-version response
    carries a top-level ``revision`` field and collections are wrapped in an
    object under a resource-named key.  Earlier tests were written against the
    raw shapes; this strips the envelope (after checking it is present and has
    the default revision) so their assertions keep testing the same content.
    """
    if not isinstance(obj, dict) or obj.get("revision") != revision:
        return None  # envelope missing: treat as unusable output
    rest = {k: v for k, v in obj.items() if k != "revision"}
    if len(rest) == 1:
        (key, value), = rest.items()
        if key in COLLECTION_KEYS and isinstance(value, list):
            return value
    return rest


class Result:
    def __init__(self, proc):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        try:
            self.raw = json.loads(proc.stdout)
            self.json = legacy_view(self.raw)
        except (ValueError, TypeError):
            self.raw = None
            self.json = None

    def __repr__(self):
        return f"Result(code={self.code}, stdout={self.stdout!r}, stderr={self.stderr!r})"


@pytest.fixture
def forge(tmp_path):
    data_dir = tmp_path / "data"

    def run(*args, stdin=None):
        if stdin is not None and not isinstance(stdin, str):
            stdin = json.dumps(stdin)
        proc = subprocess.run(
            [sys.executable, str(FORGE), "--data-dir", str(data_dir), "blueprint", *args],
            input=stdin if stdin is not None else "",
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(tmp_path),
        )
        return Result(proc)

    run.data_dir = data_dir
    return run
