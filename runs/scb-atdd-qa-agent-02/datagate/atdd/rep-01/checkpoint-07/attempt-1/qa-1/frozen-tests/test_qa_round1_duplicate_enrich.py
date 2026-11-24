"""QA round 1: a repeated `enrich` parameter never enables enrichment.

QA report: `enrich=no&enrich=yes` used the last occurrence and stored the
dataset as enriched. Expected (team decision): when `enrich` appears more than
once it is not the exact single value `enrich=yes`, so enrichment stays off
regardless of order, and /convert still succeeds.
"""
import pytest

from test_cache import MutableSource, q, server_factory  # noqa: F401

BODY = b"name,val\na,1\n"


@pytest.fixture(scope="module")
def source():
    s = MutableSource()
    yield s
    s.close()


@pytest.fixture
def dg(server_factory):  # noqa: F811
    return server_factory(None)


@pytest.mark.parametrize("extra", [
    "enrich=no&enrich=yes",
    "enrich=yes&enrich=no",
    "enrich=yes&enrich=yes",
    "enrich=&enrich=yes",
], ids=["no-then-yes", "yes-then-no", "yes-twice", "empty-then-yes"])
def test_duplicate_enrich_params_do_not_enable_metadata(dg, source, extra):
    _, url = source.new_url(BODY)
    status, _, body = dg.get("/convert?" + q(url, extra))
    assert status == 200, body
    assert body == {"ok": True, "endpoint": body["endpoint"]}
    assert body["endpoint"].startswith("/datasets/")
    status, _, data = dg.get(body["endpoint"])
    assert status == 200, data
    assert "dataset_summary" not in data, data
    assert "column_details" not in data, data
    assert set(data) == {"ok", "columns", "rows", "total", "query_ms"}, data
    assert data["ok"] is True
    assert data["columns"] == ["name", "val"]
    assert data["rows"] == [["a", 1]]
    assert data["total"] == 1
