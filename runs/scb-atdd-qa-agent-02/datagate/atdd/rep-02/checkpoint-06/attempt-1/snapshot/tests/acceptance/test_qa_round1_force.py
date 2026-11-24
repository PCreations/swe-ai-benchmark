"""QA round 1 (checkpoint 5): `force` is presence-only.

Only the bare `force` (no `=`, no value) is valid. Any `force=<value>` must be
rejected with HTTP 400 and the JSON error envelope, and nothing is ingested.
"""

import pytest

from test_cache import (  # noqa: F401  (fixtures re-used)
    CONTENT, V1, V2, ROWS_V1, ROWS_V2, assert_error, cached, convert,
    convert_ok, mutable_server, rows_of, start_datagate, uncached,
)

VALUES = ["true", "1", "yes", "on", "ignored", "false", "0", ""]


def _slug(v):
    return v or "empty"


@pytest.mark.parametrize("value", VALUES)
def test_force_with_value_on_first_request_is_400(cached, mutable_server, value):
    path = f"/qa_force_first_{_slug(value)}.csv"
    CONTENT.set(path, V1)
    assert_error(convert(cached, mutable_server + path, f"force={value}"), 400)
    # nothing was downloaded / ingested
    assert CONTENT.hit_count(path) == 0


@pytest.mark.parametrize("value", VALUES)
def test_force_with_value_does_not_reingest(cached, mutable_server, value):
    path = f"/qa_force_prior_{_slug(value)}.csv"
    CONTENT.set(path, V1)
    src = mutable_server + path
    ep = convert_ok(cached, src).json()["endpoint"]
    CONTENT.set(path, V2)
    assert_error(convert(cached, src, f"force={value}"), 400)
    assert rows_of(cached, ep) == ROWS_V1
    # the cached dataset is still served by an unforced request
    r = convert_ok(cached, src)
    assert r.json()["endpoint"] == ep
    assert rows_of(cached, ep) == ROWS_V1


@pytest.mark.parametrize("value", ["true", "1"])
def test_force_with_value_is_400_when_cache_disabled(uncached, mutable_server, value):
    path = f"/qa_force_uncached_{value}.csv"
    CONTENT.set(path, V1)
    assert_error(convert(uncached, mutable_server + path, f"force={value}"), 400)
    assert CONTENT.hit_count(path) == 0


def test_bare_force_still_reingests(cached, mutable_server):
    path = "/qa_force_bare.csv"
    CONTENT.set(path, V1)
    src = mutable_server + path
    ep = convert_ok(cached, src).json()["endpoint"]
    CONTENT.set(path, V2)
    r = convert_ok(cached, src, "force")
    assert r.json()["endpoint"] == ep
    assert rows_of(cached, ep) == ROWS_V2


@pytest.mark.parametrize("extra", ["force&force", "force=true&force"])
def test_repeated_force_still_400(cached, mutable_server, extra):
    path = "/qa_force_repeat.csv"
    CONTENT.set(path, V1)
    assert_error(convert(cached, mutable_server + path, extra), 400)
