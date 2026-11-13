import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FORGE = ROOT / "forge.py"
TIMEOUT = 30


COLLECTION_KEYS = ("blueprints", "allocations", "units", "modules", "tags", "capabilities")


def normalize(value):
    if not isinstance(value, dict) or "revision" not in value:
        return value
    body = {k: v for k, v in value.items() if k != "revision"}
    if len(body) == 1:
        (key, inner), = body.items()
        if key in COLLECTION_KEYS and isinstance(inner, list):
            return inner
    return body


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        try:
            self.raw = json.loads(proc.stdout)
        except ValueError:
            self.raw = None
        # Normalized view used by tests from earlier checkpoints: the
        # revision-negotiation envelope (top-level "revision" field and the
        # resource-key wrapper around collections) is stripped so those tests
        # keep asserting on the resource payloads themselves.
        self.json = normalize(self.raw)

    def __repr__(self):
        return (
            f"Result(rc={self.returncode}, stdout={self.stdout!r}, "
            f"stderr={self.stderr[-2000:]!r})"
        )


class Forge:
    def __init__(self, data_dir):
        self.data_dir = data_dir

    def run(self, *args, stdin=""):
        if not isinstance(stdin, str):
            stdin = json.dumps(stdin)
        proc = subprocess.run(
            [sys.executable, str(FORGE), "--data-dir", str(self.data_dir), *args],
            input=stdin,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            cwd=str(ROOT),
        )
        return Result(proc)

    def blueprint(self, *args, stdin=""):
        return self.run("blueprint", *args, stdin=stdin)

    def create(self, payload):
        return self.blueprint("create", stdin=payload)

    def create_ok(self, payload):
        r = self.create(payload)
        assert r.returncode == 0, r
        assert isinstance(r.json, dict), r
        return r.json


@pytest.fixture
def forge(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    return Forge(d)


def simple_bp(name, **extra_set):
    rs = {"resource_type": "gpu", "resource_count": 1}
    rs.update(extra_set)
    return {"name": name, "requirement_sets": [rs]}


def assert_error(result, category):
    assert result.returncode == 1, result
    assert isinstance(result.json, dict), result
    assert result.json.get("error") == category, result
    assert "detail" in result.json, result


def detail_text(result):
    d = result.json["detail"]
    return d if isinstance(d, str) else json.dumps(d)
