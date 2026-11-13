"""Error handling: exit codes and single-line STDERR diagnostics."""
import re
import subprocess
import sys

import pytest

from conftest import DATA, MTL, ROOT, Result, versioned


def assert_error(res, code, kind):
    assert res.code == code, f"exit={res.code} stdout={res.stdout!r} stderr={res.stderr!r}"
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert len(lines) == 1, f"expected exactly one stderr line, got {res.stderr!r}"
    assert re.match(rf"^ERROR:{kind}:", lines[0], re.IGNORECASE), lines[0]


@pytest.mark.parametrize(
    "dsl",
    [
        "filter(price > 1)\n",  # no aggregate
        "aggregate count(*) as n\naggregate sum(price) as s\n",
        "group_by(location)\ngroup_by(category)\naggregate count(*) as n\n",
        "window(1h)\nwindow(1d)\naggregate count(*) as n\n",
        "filter(price >\naggregate count(*) as n\n",
        "aggregate sum(price)\n",  # missing alias
        "aggregate sum(price) as a, max(price) as a\n",  # duplicate alias
        "aggregate mode(price) as m\n",  # unknown fn
        "window(5s)\naggregate count(*) as n\n",  # invalid unit
        "select price\naggregate count(*) as n\n",  # unknown statement
        "",
    ],
)
def test_bad_dsl(mtl, dsl):
    assert_error(mtl(dsl), 1, "bad_dsl")


@pytest.mark.parametrize(
    "dsl",
    [
        "aggregate sum(item) as s\n",
        "aggregate average(timestamp) as s\n",
        "filter(item > 5)\naggregate count(*) as n\n",
        "filter(price == 'abc')\naggregate count(*) as n\n",
        "filter(timestamp > 5)\naggregate count(*) as n\n",
        "filter(timestamp == location)\naggregate count(*) as n\n",
        "filter(category in 'fruit')\naggregate count(*) as n\n",
        "filter('1' in price)\naggregate count(*) as n\n",
        "filter(price & true)\naggregate count(*) as n\n",
        "apply(len(price), x)\naggregate count(*) as n\n",
        "apply(day(item), x)\naggregate count(*) as n\n",
        "apply(month(price), x)\naggregate count(*) as n\n",
        "apply(round(item), x)\naggregate count(*) as n\n",
        "apply(round(price, 1.5), x)\naggregate count(*) as n\n",
        "apply(len(item), x)\nfilter(x == 'abc')\naggregate count(*) as n\n",
    ],
)
def test_type_errors(mtl, dsl):
    assert_error(mtl(dsl), 2, "type_error")


def _run(args):
    return Result(subprocess.run(
        [sys.executable, str(MTL)] + args,
        capture_output=True, text=True, timeout=30, cwd=str(ROOT), input="",
    ))


def test_missing_csv(tmp_path):
    dsl = tmp_path / "p.mtl"
    dsl.write_text(versioned("aggregate count(*) as n\n"))
    assert_error(_run(["--input", str(tmp_path / "nope.csv"), "--dsl", str(dsl)]), 3, "bad_io")


def test_missing_dsl(tmp_path):
    res = _run(["--input", str(DATA / "sales.csv"), "--dsl", str(tmp_path / "missing.mtl")])
    assert_error(res, 3, "bad_io")
