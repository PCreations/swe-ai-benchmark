"""QA round 1: explicit null for optional object fields must be rejected with 400."""
import re

import pytest

CODE_RE = re.compile(r"^[A-Z][A-Z0-9]*(_[A-Z0-9]+)*$")


@pytest.mark.parametrize(
    "payload",
    [
        {"command": "echo test", "env": None},
        {"command": "echo test", "files": None},
    ],
    ids=["env_is_null", "files_is_null"],
)
def test_null_optional_object_fields_rejected(server, payload):
    status, hdrs, body = server.execute(payload)
    assert status == 400, (status, body)
    assert "application/json" in (hdrs.get("Content-Type") or "")
    assert isinstance(body, dict)
    assert isinstance(body.get("error"), str) and body["error"]
    assert isinstance(body.get("code"), str) and CODE_RE.match(body["code"]), body.get("code")
