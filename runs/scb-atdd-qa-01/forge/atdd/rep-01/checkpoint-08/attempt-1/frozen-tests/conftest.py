import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FORGE = ROOT / "forge.py"


COLLECTION_KEYS = ("blueprints", "allocations", "units", "modules", "tags", "capabilities")


def unwrap(body):
    """View of a response body with the revision envelope removed.

    Revision negotiation adds a top-level ``revision`` field to every non-version
    response and nests collections under a resource-type key. Earlier acceptance
    tests assert on resource content, so they use this unwrapped view; ``raw``
    keeps the exact body for envelope assertions.
    """
    if isinstance(body, dict) and "revision" in body:
        rest = {k: v for k, v in body.items() if k != "revision"}
        if len(rest) == 1:
            ((key, value),) = rest.items()
            if key in COLLECTION_KEYS and isinstance(value, list):
                return value
        return rest
    return body


class Result:
    def __init__(self, proc):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        try:
            self.raw = json.loads(proc.stdout)
        except (ValueError, TypeError):
            self.raw = None
        self.json = unwrap(self.raw)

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

    return run
