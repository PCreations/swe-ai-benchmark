"""QA round 1, checkpoint 5: length_max message and malformed validation rules.

Malformed validation rules must be reported as an `Error: ...` line on stderr
with exit code 1, no stdout events and no file modifications.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MIGRATE = ROOT / "migrate.py"
TIMEOUT = 30

APP_YAML = (
    "app:\n"
    "  name: demo\n"
    "environment: production\n"
    "timeout: 30\n"
    "services:\n"
    "  - name: api\n"
    "    port: 8080\n"
    "  - name: api\n"
    "    port: 8081\n"
)


def go(tmp_path, rules, files):
    rules_path = tmp_path / "rules.json"
    rules_path.write_text(json.dumps(rules), encoding="utf-8")
    target = tmp_path / "configs"
    target.mkdir()
    for rel, content in files.items():
        (target / rel).write_text(content, encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(MIGRATE), str(rules_path), str(target)],
        capture_output=True, text=True, timeout=TIMEOUT, cwd=ROOT,
        stdin=subprocess.DEVNULL,
    )
    return proc, target


def events(stdout):
    return [json.loads(line) for line in stdout.splitlines() if line.strip()]


def test_validate_name_length_max(tmp_path):
    rules = {
        "validate_name_length": {
            "type": "validate_value",
            "scope": "validation",
            "key": "app.name",
            "constraint": {"length_min": 3, "length_max": 20},
        }
    }
    name = "abcdefghijklmnopqrstuvwxy"  # 25 chars
    proc, _ = go(tmp_path, rules, {"app.yaml": f"app:\n  name: {name}\n"})
    assert proc.returncode == 1, proc.stderr
    assert events(proc.stdout) == [
        {
            "event": "validation_failed",
            "file": "app.yaml",
            "rule": "validate_name_length",
            "error": "value at key 'app.name' length 25 is greater than max length: 20",
        }
    ]


MALFORMED = {
    "require_keys_missing_keys": {
        "type": "require_keys",
        "scope": "validation",
    },
    "unique_array_missing_field": {
        "type": "unique_array_values",
        "scope": "validation",
        "array_path": "services",
    },
    "validate_type_invalid_expected_type": {
        "type": "validate_type",
        "scope": "validation",
        "key": "timeout",
        "expected_type": "integer",
    },
    "validate_value_missing_constraint": {
        "type": "validate_value",
        "scope": "validation",
        "key": "environment",
    },
    "validation_rule_missing_scope": {
        "type": "require_keys",
        "keys": ["timeout"],
    },
}


@pytest.mark.parametrize("case", sorted(MALFORMED))
def test_malformed_validation_rule_is_error(tmp_path, case):
    rules = {
        "bad_rule": MALFORMED[case],
        "set_env": {"type": "replace_value", "key": "environment", "value": "staging"},
    }
    proc, target = go(tmp_path, rules, {"app.yaml": APP_YAML})
    assert proc.returncode == 1, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
    assert re.search(r"^Error:.*", proc.stderr, re.MULTILINE), proc.stderr
    assert proc.stdout.strip() == ""
    assert (target / "app.yaml").read_text(encoding="utf-8") == APP_YAML
