"""QA round 1: PRESERVING RIGHT / BOTH when the left (anchor) side is empty.

QA scenario `23_empty_left_preserving_right` expected the unmatched right
rows ({'a.id': None, 'b.rid': 'r1'}, {'a.id': None, 'b.rid': 'r2'}) but got [].
Per the grammar, WHERE belongs to the anchor (`FROM <alias> [WHERE ...]`
precedes the CONFLATE clauses), so it filters anchor rows *before* conflation;
an anchor emptied by WHERE must still yield every right row under
PRESERVING RIGHT / BOTH, with the anchor's fields null.
"""
from conftest import assert_ok, run_raw

B = [{"rid": "r1", "k": "r1"}, {"rid": "r2", "k": "r2"}]


def _run(write_log, a_content, q):
    a = write_log(a_content, "a.ndjson")
    b = write_log(B, "b.ndjson")
    return assert_ok(run_raw(["--source", f"a={a}", "--source", f"b={b}", "--query", q]))


EXPECTED = [{"a.id": None, "b.rid": "r1"}, {"a.id": None, "b.rid": "r2"}]


def test_empty_left_file_preserving_right(write_log):
    out = _run(write_log, "", "SELECT a.id, b.rid FROM a CONFLATE PRESERVING RIGHT b UPON a.k = b.k")
    assert out == EXPECTED


def test_blank_only_left_file_preserving_right(write_log):
    out = _run(write_log, "\n  \n\n", "SELECT a.id, b.rid FROM a CONFLATE PRESERVING RIGHT b UPON a.k = b.k")
    assert out == EXPECTED


def test_where_empties_left_preserving_right(write_log):
    a = [{"id": 1, "k": "r1"}, {"id": 2, "k": "r2"}]
    out = _run(write_log, a,
               "SELECT a.id, b.rid FROM a WHERE a.id > 100 "
               "CONFLATE PRESERVING RIGHT b UPON a.k = b.k")
    assert out == EXPECTED


def test_where_empties_left_preserving_both(write_log):
    a = [{"id": 1, "k": "r1"}, {"id": 2, "k": "r2"}]
    out = _run(write_log, a,
               "SELECT a.id, b.rid FROM a WHERE a.id > 100 "
               "CONFLATE PRESERVING BOTH b UPON a.k = b.k")
    assert out == EXPECTED


def test_where_filters_anchor_before_preserving_right(write_log):
    a = [{"id": 1, "k": "r1"}, {"id": 2, "k": "r2"}]
    out = _run(write_log, a,
               "SELECT a.id, b.rid FROM a WHERE a.id = 2 "
               "CONFLATE PRESERVING RIGHT b UPON a.k = b.k")
    assert out == [{"a.id": 2, "b.rid": "r2"}, {"a.id": None, "b.rid": "r1"}]
