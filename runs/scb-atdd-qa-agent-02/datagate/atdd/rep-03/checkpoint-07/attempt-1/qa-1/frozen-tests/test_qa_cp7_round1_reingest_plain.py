"""QA round 1 (checkpoint 7): a re-ingestion without exact enrich=yes stores
the dataset as non-enriched. Only a cache hit leaves stored state unchanged."""
from test_cp7_enrichment import (  # noqa: F401  (fixtures re-exported)
    META_KEYS,
    assert_plain,
    convert,
    dataset,
    mfiles,
    serve,
    server_factory,
    dgs,
)

QA_CSV = b"name,age,city\nAlice,30,Paris\nBob,25,Lyon\n"


def test_force_without_enrich_removes_metadata(dgs, mfiles):
    path = "/qa7_force_plain.csv"
    src = serve(mfiles, path, QA_CSV)
    status, _, d1 = convert(dgs, src, "enrich=yes")
    assert status == 200, d1
    before = dataset(dgs, d1["endpoint"])
    assert "dataset_summary" in before and "column_details" in before

    status, _, d2 = convert(dgs, src, "force")
    assert status == 200, d2
    assert d2 == {"ok": True, "endpoint": d1["endpoint"]}
    assert mfiles.count(path) == 2  # really re-ingested

    after = dataset(dgs, d1["endpoint"])
    assert_plain(after)
    assert after["columns"] == ["name", "age", "city"]
    assert after["rows"] == [["Alice", 30, "Paris"], ["Bob", 25, "Lyon"]]


def test_force_with_non_exact_enrich_removes_metadata(dgs, mfiles):
    path = "/qa7_force_enrich_no.csv"
    src = serve(mfiles, path, QA_CSV)
    _, _, d1 = convert(dgs, src, "enrich=yes")
    assert "dataset_summary" in dataset(dgs, d1["endpoint"])
    status, _, d2 = convert(dgs, src, "force&enrich=YES")
    assert status == 200 and d2 == d1
    assert mfiles.count(path) == 2
    assert_plain(dataset(dgs, d1["endpoint"]))


def test_cache_disabled_plain_convert_removes_metadata(server_factory, mfiles):
    dg = server_factory("false")
    path = "/qa7_nocache_plain.csv"
    src = serve(mfiles, path, QA_CSV)
    status, _, d1 = convert(dg, src, "enrich=yes")
    assert status == 200, d1
    assert "dataset_summary" in dataset(dg, d1["endpoint"])

    status, _, d2 = convert(dg, src)
    assert status == 200 and d2 == d1
    assert mfiles.count(path) == 2

    after = dataset(dg, d1["endpoint"])
    assert_plain(after)
    assert after["rows"] == [["Alice", 30, "Paris"], ["Bob", 25, "Lyon"]]


def test_force_plain_then_enrich_restores_metadata(dgs, mfiles):
    path = "/qa7_force_roundtrip.csv"
    src = serve(mfiles, path, QA_CSV)
    _, _, d1 = convert(dgs, src, "enrich=yes")
    convert(dgs, src, "force")
    assert_plain(dataset(dgs, d1["endpoint"]))
    # cached non-enriched + enrich=yes -> re-ingest and upgrade again
    status, _, d3 = convert(dgs, src, "enrich=yes")
    assert status == 200 and d3 == d1
    assert mfiles.count(path) == 3
    data = dataset(dgs, d1["endpoint"])
    assert data["dataset_summary"]["row_count"] == 2
    assert data["dataset_summary"]["column_count"] == 3
