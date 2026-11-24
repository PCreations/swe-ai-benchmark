"""Acceptance tests: optional dataset enrichment via `/convert?enrich=yes`."""
import urllib.parse

import pytest

from test_cache import (  # noqa: F401  (fixtures re-exported for pytest)
    convert_ok, launch, rows_of, upstream,
)
from test_datagate import assert_error

CSV_A = (b"id,name,score,city\n"
         b"1,alpha,1.5,Paris\n"
         b"2,beta,2.5,\n"
         b"3,alpha,3.25,Lyon\n")
CSV_B = (b"id,name,score,city\n"
         b"1,alpha,1.5,Paris\n"
         b"2,beta,2.5,Rome\n"
         b"3,gamma,3.25,Lyon\n"
         b"4,delta,4.75,Oslo\n"
         b"5,eps,5.5,\n")

META_KEYS = ("dataset_summary", "column_details")


def get_ds(srv, endpoint, **params):
    d = srv.get(endpoint, **params)
    assert d.status == 200, (d.status, d.body)
    return d.json()


def assert_not_enriched(body):
    for k in META_KEYS:
        assert k not in body, body


def assert_enriched_a(body):
    s = body["dataset_summary"]
    assert s["filetype"] == "csv", s
    assert s["row_count"] == 3, s
    assert s["column_count"] == 4, s
    cd = body["column_details"]
    assert set(cd) == {"id", "name", "score", "city"}, cd
    assert cd["id"]["type"] == "integer"
    assert cd["id"]["distinct_count"] == 3
    assert cd["id"]["missing_count"] == 0
    assert cd["name"]["type"] == "text"
    assert cd["name"]["distinct_count"] == 2
    assert cd["name"]["missing_count"] == 0
    assert cd["score"]["type"] == "float"
    assert cd["score"]["distinct_count"] == 3
    assert cd["score"]["missing_count"] == 0
    assert cd["city"]["type"] == "text"
    assert cd["city"]["missing_count"] == 1


def assert_enriched_b(body):
    s = body["dataset_summary"]
    assert s["filetype"] == "csv", s
    assert s["row_count"] == 5, s
    assert s["column_count"] == 4, s
    cd = body["column_details"]
    assert cd["name"]["distinct_count"] == 5
    assert cd["id"]["distinct_count"] == 5
    assert cd["city"]["missing_count"] == 1


def q(pairs):
    return "/convert?" + urllib.parse.urlencode(pairs)


# ---------------------------------------------------------------- trigger

def test_enrich_yes_adds_csv_metadata(launch, upstream):
    srv = launch()
    src = upstream.url(upstream.new_path(CSV_A))
    r, b = convert_ok(srv, [("source", src), ("enrich", "yes")])
    assert set(b) == {"ok", "endpoint"}
    body = get_ds(srv, b["endpoint"])
    assert body["ok"] is True
    assert body["columns"] == ["id", "name", "score", "city"]
    assert body["rows"] == [[1, "alpha", 1.5, "Paris"], [2, "beta", 2.5, ""],
                            [3, "alpha", 3.25, "Lyon"]]
    assert "query_ms" in body
    assert_enriched_a(body)


def test_enriched_response_rows_unchanged_vs_plain(launch, upstream):
    srv1 = launch()
    srv2 = launch()
    src = upstream.url(upstream.new_path(CSV_A))
    _, b1 = convert_ok(srv1, [("source", src)])
    _, b2 = convert_ok(srv2, [("source", src), ("enrich", "yes")])
    plain = get_ds(srv1, b1["endpoint"], _size="2")
    rich = get_ds(srv2, b2["endpoint"], _size="2")
    for k in ("ok", "columns", "rows", "total"):
        assert plain.get(k) == rich.get(k), k
    assert set(rich) - set(plain) == set(META_KEYS)


def test_enriched_summary_counts_whole_dataset_not_page(launch, upstream):
    srv = launch()
    src = upstream.url(upstream.new_path(CSV_A))
    _, b = convert_ok(srv, [("source", src), ("enrich", "yes")])
    body = get_ds(srv, b["endpoint"], _size="1")
    assert len(body["rows"]) == 1
    assert_enriched_a(body)


def test_mixed_numeric_column_type_label(launch, upstream):
    srv = launch()
    src = upstream.url(upstream.new_path(b"v,w\n1,x\n2.5,y\n3,z\n"))
    _, b = convert_ok(srv, [("source", src), ("enrich", "yes")])
    cd = get_ds(srv, b["endpoint"])["column_details"]
    assert cd["v"]["type"] in ("number", "float"), cd
    assert cd["w"]["type"] == "text"
    assert cd["v"]["distinct_count"] == 3


def test_plain_convert_has_no_metadata(launch, upstream):
    srv = launch()
    src = upstream.url(upstream.new_path(CSV_A))
    _, b = convert_ok(srv, [("source", src)])
    assert_not_enriched(get_ds(srv, b["endpoint"]))


@pytest.mark.parametrize("value", ["YES", "Yes", "1", "true", "on", "no", "", " yes", "yes "])
def test_non_exact_enrich_values_stay_off(launch, upstream, value):
    srv = launch()
    src = upstream.url(upstream.new_path(CSV_A))
    _, b = convert_ok(srv, [("source", src), ("enrich", value)])
    assert_not_enriched(get_ds(srv, b["endpoint"]))


def test_bare_enrich_flag_stays_off(launch, upstream):
    srv = launch()
    src = upstream.url(upstream.new_path(CSV_A))
    r = srv.request(q([("source", src)]) + "&enrich")
    assert r.status == 200, r.body
    assert_not_enriched(get_ds(srv, r.json()["endpoint"]))


def test_enrich_before_source_param(launch, upstream):
    srv = launch()
    src = upstream.url(upstream.new_path(CSV_A))
    r = srv.request(q([("enrich", "yes"), ("source", src)]))
    assert r.status == 200, r.body
    assert_enriched_a(get_ds(srv, r.json()["endpoint"]))


# ---------------------------------------------------------------- spreadsheets

@pytest.mark.parametrize("name", ["sheet.xlsx", "sheet.xls"])
def test_enrich_spreadsheet_summary_only(server, file_server, name):
    src = f"{file_server}/{name}"
    r = server.request(q([("source", src), ("enrich", "yes"), ("force", "")]))
    assert r.status == 200, r.body
    assert set(r.json()) == {"ok", "endpoint"}
    body = get_ds(server, r.json()["endpoint"])
    assert body["dataset_summary"]["filetype"] == "excel", body
    assert "column_details" not in body


# ---------------------------------------------------------------- cache

def test_enrich_on_cached_plain_dataset_reingests_and_upgrades(launch, upstream):
    srv = launch()
    path = upstream.new_path(CSV_A)
    src = upstream.url(path)
    _, b1 = convert_ok(srv, [("source", src)])
    assert upstream.count(path) == 1
    assert_not_enriched(get_ds(srv, b1["endpoint"]))
    upstream.set(path, CSV_B)
    _, b2 = convert_ok(srv, [("source", src), ("enrich", "yes")])
    assert upstream.count(path) == 2
    assert b2 == b1
    body = get_ds(srv, b2["endpoint"])
    assert len(body["rows"]) == 5
    assert_enriched_b(body)
    # later plain request hits the cache and keeps the enriched state
    _, b3 = convert_ok(srv, [("source", src)])
    assert upstream.count(path) == 2
    assert_enriched_b(get_ds(srv, b3["endpoint"]))


def test_enrich_on_cached_enriched_dataset_stays_enriched(launch, upstream):
    srv = launch()
    path = upstream.new_path(CSV_A)
    src = upstream.url(path)
    _, b1 = convert_ok(srv, [("source", src), ("enrich", "yes")])
    _, b2 = convert_ok(srv, [("source", src), ("enrich", "yes")])
    assert upstream.count(path) in (1, 2)
    assert b2 == b1
    assert_enriched_a(get_ds(srv, b2["endpoint"]))


def test_plain_cached_request_does_not_downgrade(launch, upstream):
    srv = launch()
    path = upstream.new_path(CSV_A)
    src = upstream.url(path)
    _, b1 = convert_ok(srv, [("source", src), ("enrich", "yes")])
    for value in (None, "no", "YES"):
        pairs = [("source", src)] + ([("enrich", value)] if value is not None else [])
        convert_ok(srv, pairs)
    assert upstream.count(path) == 1
    assert_enriched_a(get_ds(srv, b1["endpoint"]))


def test_plain_cached_request_does_not_upgrade(launch, upstream):
    srv = launch()
    path = upstream.new_path(CSV_A)
    src = upstream.url(path)
    _, b1 = convert_ok(srv, [("source", src)])
    convert_ok(srv, [("source", src), ("enrich", "YES")])
    assert upstream.count(path) == 1
    assert_not_enriched(get_ds(srv, b1["endpoint"]))


def test_forced_enrich_recomputes_metadata(launch, upstream):
    srv = launch()
    path = upstream.new_path(CSV_A)
    src = upstream.url(path)
    _, b1 = convert_ok(srv, [("source", src), ("enrich", "yes")])
    assert_enriched_a(get_ds(srv, b1["endpoint"]))
    upstream.set(path, CSV_B)
    _, b2 = convert_ok(srv, [("source", src), ("enrich", "yes"), ("force", "")])
    assert upstream.count(path) == 2
    assert b2 == b1
    assert_enriched_b(get_ds(srv, b2["endpoint"]))


def test_enrich_with_cache_disabled_recomputes(launch, upstream):
    srv = launch("false")
    path = upstream.new_path(CSV_A)
    src = upstream.url(path)
    _, b1 = convert_ok(srv, [("source", src), ("enrich", "yes")])
    assert_enriched_a(get_ds(srv, b1["endpoint"]))
    upstream.set(path, CSV_B)
    _, b2 = convert_ok(srv, [("source", src), ("enrich", "yes")])
    assert upstream.count(path) == 2
    assert_enriched_b(get_ds(srv, b2["endpoint"]))


def test_enrich_param_ignored_on_dataset_query(launch, upstream):
    srv = launch()
    src = upstream.url(upstream.new_path(CSV_A))
    _, b = convert_ok(srv, [("source", src)])
    body = get_ds(srv, b["endpoint"], enrich="yes")
    assert_not_enriched(body)
    assert len(body["rows"]) == 3
    # and did not upgrade the stored state
    assert_not_enriched(get_ds(srv, b["endpoint"]))


# ---------------------------------------------------------------- errors

@pytest.mark.parametrize("bad,status", [(b"", 400), (b"<html><body>x</body></html>", 400)])
def test_enrich_failure_first_request_standard_error(launch, upstream, bad, status):
    srv = launch()
    src = upstream.url(upstream.new_path(bad))
    assert_error(srv.convert_pairs([("source", src), ("enrich", "yes")]), status)


def test_enrich_failure_unreachable_standard_error(launch, upstream):
    srv = launch()
    src = upstream.url(upstream.new_path(b"gone", status=404))
    assert_error(srv.convert_pairs([("source", src), ("enrich", "yes")]), 404)


def test_failed_forced_enrich_keeps_enriched_dataset(launch, upstream):
    srv = launch()
    path = upstream.new_path(CSV_A)
    src = upstream.url(path)
    _, b1 = convert_ok(srv, [("source", src), ("enrich", "yes")])
    upstream.set(path, b"")
    assert_error(srv.convert_pairs([("source", src), ("enrich", "yes"), ("force", "")]), 400)
    assert_enriched_a(get_ds(srv, b1["endpoint"]))
    # cached request still serves enriched data
    _, b2 = convert_ok(srv, [("source", src)])
    assert_enriched_a(get_ds(srv, b2["endpoint"]))


def test_failed_upgrade_keeps_prior_plain_dataset(launch, upstream):
    srv = launch()
    path = upstream.new_path(CSV_A)
    src = upstream.url(path)
    _, b1 = convert_ok(srv, [("source", src)])
    upstream.set(path, b"boom", status=500)
    r = srv.convert_pairs([("source", src), ("enrich", "yes")])
    assert_error(r, 404)
    assert upstream.count(path) == 2
    body = get_ds(srv, b1["endpoint"])
    assert len(body["rows"]) == 3
    # a later enrich=yes still attempts the upgrade (state not marked enriched)
    upstream.set(path, CSV_B)
    _, b3 = convert_ok(srv, [("source", src), ("enrich", "yes")])
    assert upstream.count(path) == 3
    assert_enriched_b(get_ds(srv, b3["endpoint"]))
