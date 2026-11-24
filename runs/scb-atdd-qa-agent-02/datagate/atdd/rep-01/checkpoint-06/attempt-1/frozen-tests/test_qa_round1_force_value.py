"""QA round 1: `force` is presence-only; `force=<value>` must be HTTP 400.

QA report: a single `force=true` / `force=1` / `force=yes` / `force=on` /
`force=<arbitrary>` was accepted like a bare `force` (HTTP 200, source
ingested). Expected: HTTP 400 with the error envelope, cached or not, and
nothing is ingested.
"""
import pytest

from test_cache import (V1, V1_ROWS, V2, assert_error, convert_raw, q,
                        rows_of, source, server_factory, default_client)  # noqa: F401

VALUES = ["true", "1", "yes", "on", "ignored", "false", "0"]


@pytest.mark.parametrize("value", VALUES)
def test_force_with_value_on_new_source_is_400(default_client, source, value):
    path, url = source.new_url(V1)
    s, _, b = convert_raw(default_client, q(url, "force=" + value))
    assert_error(s, b, 400)
    # Nothing ingested: the source was never downloaded.
    assert source.count(path) == 0
    # A later normal convert performs the first download.
    s2, _, b2 = default_client.convert(url)
    assert s2 == 200, b2
    assert source.count(path) == 1
    assert rows_of(default_client, b2["endpoint"]) == V1_ROWS


@pytest.mark.parametrize("value", VALUES)
def test_force_with_value_on_cached_source_is_400(default_client, source,
                                                  value):
    path, url = source.new_url(V1)
    s1, _, b1 = default_client.convert(url)
    assert s1 == 200, b1
    assert source.count(path) == 1
    source.set(path, V2)
    s, _, b = convert_raw(default_client, q(url, "force=" + value))
    assert_error(s, b, 400)
    # Not re-ingested: no new download, prior data still served.
    assert source.count(path) == 1
    assert rows_of(default_client, b1["endpoint"]) == V1_ROWS


@pytest.mark.parametrize("value", ["true", "1", "ignored"])
def test_force_with_value_is_400_when_cache_disabled(server_factory, source,
                                                     value):
    client = server_factory("false")
    path, url = source.new_url(V1)
    s, _, b = convert_raw(client, q(url, "force=" + value))
    assert_error(s, b, 400)
    assert source.count(path) == 0
