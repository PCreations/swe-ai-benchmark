"""QA round 1 (checkpoint 16): the USAGE error for watch mode with a secondary
store but no --secondary-store-poll-interval must contain the phrase
"poll interval" (with a space, any case), in text stderr and in the JSON
`message`. Clients detect this phrase to relaunch with an interval.

The error still carries no members besides `code` and `message` (§4), fails
before resolution, exits 2 and writes nothing on stdout.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "cfgpipe.py"
TIMEOUT = 30
PHRASE = re.compile(r"poll interval", re.IGNORECASE)
SCHEMA = {"cache": {"ttl": {"type": "integer", "secondary-store": "ttl"}}}


# The error must be raised before resolution, so no store is ever contacted.
# An unused loopback URL is enough (no server needs to listen): if the program
# did contact it, the run would fail with a STORE error instead of USAGE.
STORE_URL = "http://127.0.0.1:9"


def run(tmp_path, flags):
    schema_path = tmp_path / "schema.json"
    schema_path.write_text(json.dumps(SCHEMA), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(PROGRAM), *flags, str(schema_path)],
        cwd=str(tmp_path), capture_output=True, text=True,
        timeout=TIMEOUT, stdin=subprocess.DEVNULL,
    )


def test_text_error_contains_poll_interval_phrase(tmp_path):
    proc = run(tmp_path, ["--secondary-store", STORE_URL, "--watch"])
    assert proc.returncode == 2, proc.stderr
    assert proc.stdout == ""
    assert PHRASE.search(proc.stderr), proc.stderr


def test_text_error_explicit_text_format_contains_phrase(tmp_path):
    proc = run(tmp_path, ["--error-format", "text", "--secondary-store", STORE_URL,
                          "--watch"])
    assert proc.returncode == 2, proc.stderr
    assert proc.stdout == ""
    assert PHRASE.search(proc.stderr), proc.stderr


def test_json_message_contains_poll_interval_phrase(tmp_path):
    proc = run(tmp_path, ["--error-format", "json", "--secondary-store", STORE_URL,
                          "--watch"])
    assert proc.returncode == 2, proc.stderr
    assert proc.stdout == ""
    err_lines = [l for l in proc.stderr.splitlines()
                 if l.strip() and "warning" not in json.loads(l)]
    assert len(err_lines) == 1, proc.stderr
    doc = json.loads(err_lines[0])
    assert doc["code"] == "USAGE"
    assert PHRASE.search(doc["message"]), doc
    assert set(doc) == {"code", "message"}, doc
