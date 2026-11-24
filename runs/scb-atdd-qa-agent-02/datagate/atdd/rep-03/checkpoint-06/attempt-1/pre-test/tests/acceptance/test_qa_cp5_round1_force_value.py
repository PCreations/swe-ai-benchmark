"""QA cp5 round 1: `force` is a presence flag; any value on it is HTTP 400."""
import pytest

from test_cp5_cache import (  # noqa: F401  (fixtures re-exported)
    V1, V2, assert_error, convert_raw, mfiles, q, rows_of, server_factory,
)


@pytest.mark.parametrize("value", ["true", "1", "yes", "on", "ignored", "TRUE", "0", "false"])
def test_force_with_value_is_400(server_factory, mfiles, value):
    dg = server_factory()
    path = f"/qa_forceval_{value}.csv"
    mfiles.set(path, b"name,val\na,1\n")
    status, _, data = convert_raw(dg, q(mfiles.base + path, f"force={value}"))
    assert_error(status, data, 400)
    assert "endpoint" not in data


@pytest.mark.parametrize("value", ["true", "1", "yes", "on", "ignored"])
def test_force_with_value_does_not_replace_cached(server_factory, mfiles, value):
    dg = server_factory()
    path = f"/qa_forceval_keep_{value}.csv"
    mfiles.set(path, V1)
    src = mfiles.base + path
    s1, _, d1 = convert_raw(dg, q(src))
    assert s1 == 200, d1
    mfiles.set(path, V2)
    status, _, data = convert_raw(dg, q(src, f"force={value}"))
    assert_error(status, data, 400)
    assert mfiles.count(path) == 1
    assert rows_of(dg, d1["endpoint"]) == [["alice", 30], ["bob", 25]]


def test_bare_force_still_reingests(server_factory, mfiles):
    dg = server_factory()
    path = "/qa_forceval_bare.csv"
    mfiles.set(path, V1)
    src = mfiles.base + path
    s1, _, d1 = convert_raw(dg, q(src))
    assert s1 == 200, d1
    mfiles.set(path, V2)
    s2, _, d2 = convert_raw(dg, q(src, "force"))
    assert s2 == 200 and d2 == d1
    assert rows_of(dg, d2["endpoint"]) == [["carol", 40]]
