"""QA round 1 regressions: explicit null for optional object fields must be rejected.

The spec types `env` and `files` as optional object<string,string>; an explicit
JSON null is not an object, so it is an invalid input (400), not "use the default".
"""
import pytest

from test_execute import _assert_error


@pytest.mark.parametrize(
    "payload",
    [
        {"command": "echo test", "env": None},
        {"command": "echo test", "files": None},
    ],
    ids=["env_is_null", "files_is_null"],
)
def test_null_object_fields_are_rejected_with_400(client, payload):
    status, hdrs, body = client.execute(payload)
    assert status == 400, (status, body)
    _assert_error(status, hdrs, body)
