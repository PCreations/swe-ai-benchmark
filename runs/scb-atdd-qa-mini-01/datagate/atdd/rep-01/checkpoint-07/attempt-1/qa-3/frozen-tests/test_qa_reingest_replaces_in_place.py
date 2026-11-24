"""Checkpoint 6 QA round 1: re-ingesting a URL replaces its dataset in place.

QA failures `test disabled convert replaces`, `test force updates dataset`,
`test disabled force no extra effect`, `test force reingest when disabled`
all report `[['a', 1]] == [['a', 2]]`: after the source content changes and
the URL is re-ingested (cache disabled, or `force`), the endpoint returned
for that URL -- the same one as before -- must serve the new rows.
"""
import pytest

from test_cache import (  # noqa: F401  (fixtures re-exported for pytest)
    convert_ok, launch, rows_of, upstream,
)

A1 = b"k,v\na,1\n"
A2 = b"k,v\na,2\n"


def _reingest(launch, upstream, cache_enabled, extra):
    path = upstream.new_path(A1)
    src = upstream.url(path)
    srv = launch(cache_enabled)
    _, b1 = convert_ok(srv, [("source", src)])
    assert rows_of(srv, b1["endpoint"]) == [["a", 1]]
    upstream.set(path, A2)
    _, b2 = convert_ok(srv, [("source", src)] + extra)
    assert upstream.count(path) == 2
    # checkpoint 7 QA round 2: any force value keeps the URL endpoint
    assert b2 == b1, b2
    # the old endpoint now serves the re-ingested rows
    assert rows_of(srv, b1["endpoint"]) == [["a", 2]]
    return srv, src, b1


@pytest.mark.parametrize("value", ["false", "0", "off"])
def test_disabled_convert_replaces(launch, upstream, value):
    _reingest(launch, upstream, value, [])


# checkpoint 7 QA round 3: valued force (new endpoint) is covered by
# test_qa_ck7_round3.py
@pytest.mark.parametrize("force", [""])
def test_force_updates_dataset(launch, upstream, force):
    srv, src, b1 = _reingest(launch, upstream, None, [("force", force)])
    _, b3 = convert_ok(srv, [("source", src)])
    assert upstream.count(upstream_path(src)) == 2  # served from cache
    # checkpoint 7 QA round 2: valued and empty force behave identically
    assert b3 == b1, b3
    assert rows_of(srv, b1["endpoint"]) == [["a", 2]]


def upstream_path(src):
    import urllib.parse
    return urllib.parse.urlsplit(src).path


@pytest.mark.parametrize("force", ["", "yes"])
def test_disabled_force_no_extra_effect(launch, upstream, force):
    _reingest(launch, upstream, "false", [("force", force)])


def test_force_reingest_when_disabled_repeatedly(launch, upstream):
    path = upstream.new_path(A1)
    src = upstream.url(path)
    srv = launch("no")
    _, b1 = convert_ok(srv, [("source", src)])
    for n in (2, 3, 4):
        upstream.set(path, b"k,v\na,%d\n" % n)
        _, b = convert_ok(srv, [("source", src), ("force", "")])
        assert b == b1
        assert rows_of(srv, b1["endpoint"]) == [["a", n]]
    assert upstream.count(path) == 4


def test_replaced_dataset_survives_restart(launch, upstream):
    """Persisted (default STORAGE_DIR) dataset is the replaced one."""
    srv, src, b1 = _reingest(launch, upstream, None, [("force", "")])
    srv.stop()
    srv2 = launch()
    assert rows_of(srv2, b1["endpoint"]) == [["a", 2]]
