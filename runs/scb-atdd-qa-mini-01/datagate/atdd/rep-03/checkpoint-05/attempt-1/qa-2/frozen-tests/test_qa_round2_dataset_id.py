"""QA round 2 (caching checkpoint): dataset ids are deterministic per source URL.

QA observed endpoints such as /datasets/fd0738602716a011 where the URL-derived
id (/datasets/<sha256(url)[:16]>) was expected, after a forced refresh had
happened for that URL.  Re-ingestion must replace the data under the same id.
"""
import hashlib

from test_cache import (  # noqa: F401
    CSV_V1, CSV_V2, ROWS_V1, ROWS_V2, gate_default, gate_off, ok_endpoint, source,
)
from test_datagate import assert_error


def expected_endpoint(url):
    return "/datasets/" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]


def test_dataset_id_url_deterministic(gate_default, source):
    path = source.new_path(body=CSV_V1)
    url = source.url(path)
    assert ok_endpoint(gate_default.convert(url)) == expected_endpoint(url)
    assert ok_endpoint(gate_default.convert(url, "force")) == expected_endpoint(url)
    assert ok_endpoint(gate_default.convert(url, "force")) == expected_endpoint(url)
    assert ok_endpoint(gate_default.convert(url)) == expected_endpoint(url)


def test_dataset_id_url_deterministic_cache_disabled(gate_off, source):
    path = source.new_path(body=CSV_V1)
    url = source.url(path)
    assert ok_endpoint(gate_off.convert(url)) == expected_endpoint(url)
    source.set(path, 200, CSV_V2)
    assert ok_endpoint(gate_off.convert(url)) == expected_endpoint(url)
    assert gate_off.rows(expected_endpoint(url)) == ROWS_V2


def test_force_then_cache_source_down(gate_default, source):
    path = source.new_path(body=CSV_V1)
    url = source.url(path)
    ok_endpoint(gate_default.convert(url))
    source.set(path, 200, CSV_V2)
    ok_endpoint(gate_default.convert(url, "force"))
    source.set(path, 500, b"down")
    ep = ok_endpoint(gate_default.convert(url))
    assert ep == expected_endpoint(url)
    assert source.hit_count(path) == 2
    assert gate_default.rows(ep) == ROWS_V2


def test_no_force_after_refresh_updated(gate_default, source):
    path = source.new_path(body=CSV_V1)
    url = source.url(path)
    ep1 = ok_endpoint(gate_default.convert(url))
    assert gate_default.rows(ep1) == ROWS_V1
    source.set(path, 200, CSV_V2)
    ok_endpoint(gate_default.convert(url, "force=1"))
    ep = ok_endpoint(gate_default.convert(url))
    assert ep == expected_endpoint(url)
    assert gate_default.rows(ep) == ROWS_V2


def test_forced_failure_after_refresh_keeps_same_endpoint(gate_default, source):
    path = source.new_path(body=CSV_V1)
    url = source.url(path)
    ok_endpoint(gate_default.convert(url))
    source.set(path, 200, CSV_V2)
    ok_endpoint(gate_default.convert(url, "force"))
    source.set(path, 500, b"boom")
    assert_error(gate_default.convert(url, "force"), 404)
    assert gate_default.rows(expected_endpoint(url)) == ROWS_V2
