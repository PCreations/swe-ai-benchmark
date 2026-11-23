import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FORGE = ROOT / "forge.py"
TIMEOUT = 30


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    @property
    def raw(self):
        """Parsed stdout exactly as emitted (including the revision envelope)."""
        try:
            return json.loads(self.stdout)
        except ValueError as exc:  # pragma: no cover - diagnostic
            raise AssertionError(
                f"stdout is not valid JSON: {self.stdout!r} (stderr={self.stderr!r})"
            ) from exc

    @property
    def json(self):
        """Parsed stdout with the revision envelope removed.

        Revision negotiation adds a top-level ``revision`` field to every
        non-version response and nests collections under a resource key.
        Earlier-checkpoint tests reason about the payload itself, so this
        strips the envelope.
        """
        return unwrap(self.raw)


COLLECTION_KEYS = ("blueprints", "allocations", "units", "modules", "tags", "capabilities")


def unwrap(body):
    if isinstance(body, dict) and "revision" in body:
        body = {k: v for k, v in body.items() if k != "revision"}
        if len(body) == 1:
            (key, value), = body.items()
            if key in COLLECTION_KEYS and isinstance(value, list):
                return value
    return body


class Forge:
    def __init__(self, data_dir):
        self.data_dir = str(data_dir)

    def run(self, *args, stdin=None):
        if stdin is not None and not isinstance(stdin, str):
            stdin = json.dumps(stdin)
        proc = subprocess.run(
            [sys.executable, str(FORGE), "--data-dir", self.data_dir, "blueprint", *args],
            input=stdin if stdin is not None else "",
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            cwd=str(ROOT),
            env=dict(os.environ),
        )
        return Result(proc)

    def create(self, payload):
        return self.run("create", stdin=payload)

    def create_ok(self, payload):
        r = self.create(payload)
        assert r.returncode == 0, (r.stdout, r.stderr)
        return r.json


@pytest.fixture
def forge(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    return Forge(data)


def assert_error(result, category):
    assert result.returncode == 1, (result.returncode, result.stdout, result.stderr)
    body = result.json
    assert isinstance(body, dict)
    assert body.get("error") == category, body
    assert "detail" in body, body
    return body


def detail_text(body):
    d = body["detail"]
    return d if isinstance(d, str) else json.dumps(d)
