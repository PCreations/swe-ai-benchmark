"""QA round 1 (checkpoint 7): a re-ingesting /convert without exact
`enrich=yes` replaces the stored dataset with a non-enriched one.

Re-ingestion happens with `force` (cache enabled) or on every request when
CACHE_ENABLED=false. Enrichment follows the re-ingesting request only.
"""

from test_cache import (  # noqa: F401  (fixtures re-used)
    CONTENT, V1, V2, ROWS_V2, cached, convert_ok, mutable_server,
    start_datagate, uncached,
)
from test_enrich import META_KEYS, query


def _assert_plain(payload):
    for k in META_KEYS:
        assert k not in payload, f"{k} should be absent after plain re-ingestion"


def test_force_without_enrich_removes_metadata(cached, mutable_server):
    path = "/qa_e_force_plain.csv"
    CONTENT.set(path, V1)
    src = mutable_server + path
    ep = convert_ok(cached, src, "enrich=yes").json()["endpoint"]
    p = query(cached, ep)
    assert "dataset_summary" in p and "column_details" in p
    convert_ok(cached, src, "force")
    _assert_plain(query(cached, ep))


def test_force_with_non_exact_enrich_removes_metadata(cached, mutable_server):
    path = "/qa_e_force_enrich_no.csv"
    CONTENT.set(path, V1)
    src = mutable_server + path
    ep = convert_ok(cached, src, "enrich=yes").json()["endpoint"]
    assert "dataset_summary" in query(cached, ep)
    CONTENT.set(path, V2)
    convert_ok(cached, src, "force&enrich=no")
    p = query(cached, ep)
    assert p["rows"] == ROWS_V2
    _assert_plain(p)


def test_force_plain_then_cached_plain_stays_plain(cached, mutable_server):
    path = "/qa_e_force_then_plain.csv"
    CONTENT.set(path, V1)
    src = mutable_server + path
    ep = convert_ok(cached, src, "enrich=yes").json()["endpoint"]
    convert_ok(cached, src, "force")
    convert_ok(cached, src)
    _assert_plain(query(cached, ep))


def test_enrich_cache_disabled_plain_request_removes_metadata(uncached, mutable_server):
    path = "/qa_e_uncached_plain.csv"
    CONTENT.set(path, b"name,val\na,1\n")
    src = mutable_server + path
    ep = convert_ok(uncached, src, "enrich=yes").json()["endpoint"]
    p = query(uncached, ep)
    assert p["dataset_summary"]["row_count"] == 1
    assert "column_details" in p
    convert_ok(uncached, src)
    _assert_plain(query(uncached, ep))


def test_enrich_cache_disabled_reenrich_after_plain(uncached, mutable_server):
    path = "/qa_e_uncached_toggle.csv"
    CONTENT.set(path, b"name,val\na,1\n")
    src = mutable_server + path
    ep = convert_ok(uncached, src, "enrich=yes").json()["endpoint"]
    convert_ok(uncached, src)
    _assert_plain(query(uncached, ep))
    convert_ok(uncached, src, "enrich=yes")
    p = query(uncached, ep)
    assert p["dataset_summary"]["row_count"] == 1
    assert p["column_details"]["name"]["distinct_count"] == 1
