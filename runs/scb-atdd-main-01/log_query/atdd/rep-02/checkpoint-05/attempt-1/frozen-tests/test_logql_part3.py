import json

import pytest

from conftest import assert_error, assert_ok, run_cli

A_LINES = [
    '{"id":1,"service":"api","req":"r1","bytes":100,"host":"h1"}',
    '{"id":2,"service":"api","req":"r2","bytes":null,"host":"h2"}',
    '{"id":3,"service":"web","req":"r3","bytes":250,"host":"h1"}',
    '{"id":4,"service":"api","req":"r1","bytes":-50,"host":"h1"}',
    '{"id":5,"service":null,"req":"r4","bytes":0,"host":"h3"}',
]
B_LINES = [
    '{"edge_id":"e1","req":"r1","status":200}',
    '{"edge_id":"e2","req":"r2","status":502}',
    '{"edge_id":"e3","req":"r5","status":404}',
    '{"edge_id":"e4","req":null,"status":504}',
]
C_LINES = [
    '{"req":"r1","geo":"us","meta":{"k":1}}',
    '{"req":"r2","geo":"eu","meta":{"k":1}}',
    '{"req":"r3","geo":"us","meta":{"k":2}}',
    '{"req":"r4","geo":null}',
]


def _write(path, lines):
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def files(tmp_path):
    return {
        "a": _write(tmp_path / "a.ndjson", A_LINES),
        "b": _write(tmp_path / "b.ndjson", B_LINES),
        "c": _write(tmp_path / "c.ndjson", C_LINES),
    }


@pytest.fixture
def mq(files):
    """Run a query with --source a=..., b=..., c=... bound."""

    def _q(sql, extra=None):
        args = []
        for alias in ("a", "b", "c"):
            args += ["--source", f"{alias}={files[alias]}"]
        args += ["--query", sql]
        if extra:
            args += extra
        return run_cli(args)

    return _q


@pytest.fixture
def src(tmp_path):
    """Run a query with custom sources given as {alias: [records]}."""

    def _q(sql, sources):
        args = []
        for alias, recs in sources.items():
            p = tmp_path / f"src_{alias}.ndjson"
            if isinstance(recs, str):
                p.write_text(recs, encoding="utf-8")
            else:
                _write(p, [r if isinstance(r, str) else json.dumps(r) for r in recs])
            args += ["--source", f"{alias}={p}"]
        args += ["--query", sql]
        return run_cli(args)

    return _q


def semantic_error(res):
    assert_error(res)
    assert "E_SEMANTIC" in res.stderr


# ---------------------------------------------------------------- spec examples


def test_ex1_inner_conflation_with_grouping(mq):
    out = assert_ok(
        mq(
            "SELECT a.service, b.status, COUNT(*) AS n FROM a "
            "CONFLATE INTERSECTING b UPON a.req = b.req "
            "GROUP BY a.service, b.status"
        )
    )
    assert out == [
        {"a.service": "api", "b.status": 200, "n": 2},
        {"a.service": "api", "b.status": 502, "n": 1},
    ]


def test_ex2_preserving_left_with_star(mq):
    out = assert_ok(
        mq(
            "SELECT a.*, b.status AS edge_status FROM a "
            "CONFLATE PRESERVING LEFT b UPON a.req = b.req"
        )
    )
    assert out == [
        {"a.id": 1, "a.service": "api", "a.req": "r1", "a.bytes": 100, "a.host": "h1", "edge_status": 200},
        {"a.id": 2, "a.service": "api", "a.req": "r2", "a.bytes": None, "a.host": "h2", "edge_status": 502},
        {"a.id": 3, "a.service": "web", "a.req": "r3", "a.bytes": 250, "a.host": "h1", "edge_status": None},
        {"a.id": 4, "a.service": "api", "a.req": "r1", "a.bytes": -50, "a.host": "h1", "edge_status": 200},
        {"a.id": 5, "a.service": None, "a.req": "r4", "a.bytes": 0, "a.host": "h3", "edge_status": None},
    ]


def test_ex2_star_key_order(mq):
    res = mq(
        "SELECT a.*, b.status AS edge_status FROM a "
        "CONFLATE PRESERVING LEFT b UPON a.req = b.req"
    )
    assert res.returncode == 0, res.stderr
    rows = json.loads(res.stdout)
    for r in rows:
        assert list(r.keys()) == ["a.id", "a.service", "a.req", "a.bytes", "a.host", "edge_status"]


def test_ex3_preserving_right(mq):
    out = assert_ok(
        mq(
            "SELECT b.edge_id, b.status FROM a "
            "CONFLATE PRESERVING RIGHT b UPON a.req = b.req"
        )
    )
    assert out == [
        {"b.edge_id": "e1", "b.status": 200},
        {"b.edge_id": "e2", "b.status": 502},
        {"b.edge_id": "e1", "b.status": 200},
        {"b.edge_id": "e3", "b.status": 404},
        {"b.edge_id": "e4", "b.status": 504},
    ]


def test_preserving_right_anchor_fields_null(mq):
    out = assert_ok(
        mq(
            "SELECT a.id, b.edge_id FROM a "
            "CONFLATE PRESERVING RIGHT b UPON a.req = b.req"
        )
    )
    assert out == [
        {"a.id": 1, "b.edge_id": "e1"},
        {"a.id": 2, "b.edge_id": "e2"},
        {"a.id": 4, "b.edge_id": "e1"},
        {"a.id": None, "b.edge_id": "e3"},
        {"a.id": None, "b.edge_id": "e4"},
    ]


def test_ex4_preserving_both(mq):
    out = assert_ok(
        mq(
            "SELECT a.id AS aid, b.edge_id AS bid FROM a "
            "CONFLATE PRESERVING BOTH b UPON a.req = b.req"
        )
    )
    assert out == [
        {"aid": 1, "bid": "e1"},
        {"aid": 4, "bid": "e1"},
        {"aid": 2, "bid": "e2"},
        {"aid": 3, "bid": None},
        {"aid": 5, "bid": None},
        {"aid": None, "bid": "e3"},
        {"aid": None, "bid": "e4"},
    ]


def test_ex5_multi_conflation_chain(mq):
    out = assert_ok(
        mq(
            "SELECT a.service, c.geo, COUNT(*) AS n, SUM(a.bytes) AS bytes_sum FROM a "
            "CONFLATE INTERSECTING b UPON a.req = b.req "
            "CONFLATE PRESERVING LEFT c UPON a.req = c.req "
            "GROUP BY a.service, c.geo"
        )
    )
    assert out == [
        {"a.service": "api", "c.geo": "us", "n": 2, "bytes_sum": 50},
        {"a.service": "api", "c.geo": "eu", "n": 1, "bytes_sum": None},
    ]


def test_ex6_structural_equality_and_null(src):
    out = assert_ok(
        src(
            "SELECT a.id, b.rid FROM a CONFLATE INTERSECTING b UPON a.k = b.k",
            {
                "a": [
                    '{"id":1,"k":[1,2]}',
                    '{"id":2,"k":{"a":1,"b":2}}',
                    '{"id":3,"k":null}',
                ],
                "b": [
                    '{"rid":"x1","k":[1,2]}',
                    '{"rid":"x2","k":{"b":2,"a":1}}',
                    '{"rid":"x3","k":null}',
                    '{"rid":"x4","k":[1,2,3]}',
                ],
            },
        )
    )
    assert out == [
        {"a.id": 1, "b.rid": "x1"},
        {"a.id": 2, "b.rid": "x2"},
        {"a.id": 3, "b.rid": "x3"},
    ]


# ---------------------------------------------------------------- join behavior


def test_default_flavor_is_intersecting(mq):
    out = assert_ok(mq("SELECT a.id, b.edge_id FROM a CONFLATE b UPON a.req = b.req"))
    assert out == [
        {"a.id": 1, "b.edge_id": "e1"},
        {"a.id": 2, "b.edge_id": "e2"},
        {"a.id": 4, "b.edge_id": "e1"},
    ]


def test_upon_sides_reversed(mq):
    out = assert_ok(mq("SELECT a.id, b.edge_id FROM a CONFLATE INTERSECTING b UPON b.req = a.req"))
    assert out == [
        {"a.id": 1, "b.edge_id": "e1"},
        {"a.id": 2, "b.edge_id": "e2"},
        {"a.id": 4, "b.edge_id": "e1"},
    ]


def test_keywords_case_insensitive(mq):
    out = assert_ok(
        mq("select a.id, b.edge_id from a conflate preserving left b upon a.req = b.req")
    )
    # Ordering follows spec Example 2 (PRESERVING LEFT keeps anchor file order,
    # unmatched anchor rows padded in place), consistent with test_ex2_*.
    assert [r["a.id"] for r in out] == [1, 2, 3, 4, 5]
    assert [r["b.edge_id"] for r in out] == ["e1", "e2", None, "e1", None]


def test_multiple_matches_in_conflate_file_order(src):
    out = assert_ok(
        src(
            "SELECT a.id, b.n FROM a CONFLATE INTERSECTING b UPON a.k = b.k",
            {
                "a": [{"id": 1, "k": "x"}, {"id": 2, "k": "y"}, {"id": 3, "k": "x"}],
                "b": [{"n": 10, "k": "x"}, {"n": 20, "k": "y"}, {"n": 30, "k": "x"}],
            },
        )
    )
    assert out == [
        {"a.id": 1, "b.n": 10},
        {"a.id": 1, "b.n": 30},
        {"a.id": 2, "b.n": 20},
        {"a.id": 3, "b.n": 10},
        {"a.id": 3, "b.n": 30},
    ]


def test_multi_conjunct_upon(src):
    out = assert_ok(
        src(
            "SELECT a.id, b.n FROM a CONFLATE INTERSECTING b UPON a.x = b.x AND a.y = b.y",
            {
                "a": [{"id": 1, "x": 1, "y": 1}, {"id": 2, "x": 1, "y": 2}],
                "b": [{"n": 10, "x": 1, "y": 2}, {"n": 20, "x": 1, "y": 1}, {"n": 30, "x": 2, "y": 1}],
            },
        )
    )
    assert out == [{"a.id": 1, "b.n": 20}, {"a.id": 2, "b.n": 10}]


def test_equality_is_type_strict(src):
    out = assert_ok(
        src(
            "SELECT a.id, b.n FROM a CONFLATE INTERSECTING b UPON a.k = b.k",
            {
                "a": [{"id": 1, "k": 1}, {"id": 2, "k": "1"}, {"id": 3, "k": True}],
                "b": [{"n": 10, "k": "1"}, {"n": 20, "k": 1}, {"n": 30, "k": True}],
            },
        )
    )
    assert out == [
        {"a.id": 1, "b.n": 20},
        {"a.id": 2, "b.n": 10},
        {"a.id": 3, "b.n": 30},
    ]


def test_array_order_matters_in_upon(src):
    out = assert_ok(
        src(
            "SELECT a.id, b.n FROM a CONFLATE INTERSECTING b UPON a.k = b.k",
            {
                "a": [{"id": 1, "k": [1, 2]}],
                "b": [{"n": 10, "k": [2, 1]}, {"n": 20, "k": [1, 2]}],
            },
        )
    )
    assert out == [{"a.id": 1, "b.n": 20}]


def test_nested_object_structural_equality(src):
    out = assert_ok(
        src(
            "SELECT a.id, b.n FROM a CONFLATE INTERSECTING b UPON a.k = b.k",
            {
                "a": [{"id": 1, "k": {"x": {"p": 1, "q": [1, {"r": 2}]}, "y": None}}],
                "b": [
                    {"n": 10, "k": {"y": None, "x": {"q": [1, {"r": 2}], "p": 1}}},
                    {"n": 20, "k": {"x": {"p": 1, "q": [1, {"r": 3}]}, "y": None}},
                    {"n": 30, "k": {"x": {"p": 1, "q": [1, {"r": 2}]}}},
                ],
            },
        )
    )
    assert out == [{"a.id": 1, "b.n": 10}]


def test_missing_field_matches_null(src):
    out = assert_ok(
        src(
            "SELECT a.id, b.n FROM a CONFLATE INTERSECTING b UPON a.k = b.k",
            {
                "a": [{"id": 1}, {"id": 2, "k": None}, {"id": 3, "k": 5}],
                "b": [{"n": 10, "k": None}, {"n": 20}],
            },
        )
    )
    assert out == [
        {"a.id": 1, "b.n": 10},
        {"a.id": 1, "b.n": 20},
        {"a.id": 2, "b.n": 10},
        {"a.id": 2, "b.n": 20},
    ]


def test_dotted_qualified_refs(src):
    out = assert_ok(
        src(
            "SELECT a.http.status, b.meta.region AS region FROM a "
            "CONFLATE INTERSECTING b UPON a.ctx.req = b.meta.req",
            {
                "a": [
                    {"http": {"status": 200}, "ctx": {"req": "r1"}},
                    {"http": {"status": 500}, "ctx": {"req": "r2"}},
                ],
                "b": [{"meta": {"req": "r2", "region": "eu"}}, {"meta": {"req": "r1", "region": "us"}}],
            },
        )
    )
    assert out == [
        {"a.http.status": 200, "region": "us"},
        {"a.http.status": 500, "region": "eu"},
    ]


def test_inner_no_matches_returns_empty(src):
    out = assert_ok(
        src(
            "SELECT a.id, b.n FROM a CONFLATE INTERSECTING b UPON a.k = b.k",
            {"a": [{"id": 1, "k": 1}], "b": [{"n": 1, "k": 2}]},
        )
    )
    assert out == []


def test_left_with_empty_right_source(src):
    out = assert_ok(
        src(
            "SELECT a.id, b.n FROM a CONFLATE PRESERVING LEFT b UPON a.k = b.k",
            {"a": [{"id": 1, "k": 1}, {"id": 2, "k": 2}], "b": ""},
        )
    )
    assert out == [{"a.id": 1, "b.n": None}, {"a.id": 2, "b.n": None}]


def test_right_with_empty_left_source(src):
    out = assert_ok(
        src(
            "SELECT a.id, b.n FROM a CONFLATE PRESERVING RIGHT b UPON a.k = b.k",
            {"a": "\n  \n", "b": [{"n": 1, "k": 1}, {"n": 2, "k": 2}]},
        )
    )
    assert out == [{"a.id": None, "b.n": 1}, {"a.id": None, "b.n": 2}]


def test_blank_lines_ignored_in_sources(src):
    out = assert_ok(
        src(
            "SELECT a.id, b.n FROM a CONFLATE INTERSECTING b UPON a.k = b.k",
            {
                "a": '\n{"id":1,"k":1}\n   \n{"id":2,"k":2}\n\n',
                "b": '  \n{"n":10,"k":2}\n\t\n{"n":20,"k":1}\n',
            },
        )
    )
    assert out == [{"a.id": 1, "b.n": 20}, {"a.id": 2, "b.n": 10}]


def test_star_expansion_multiple_aliases(mq):
    out = assert_ok(
        mq("SELECT a.id, b.* FROM a CONFLATE INTERSECTING b UPON a.req = b.req")
    )
    assert out == [
        {"a.id": 1, "b.edge_id": "e1", "b.req": "r1", "b.status": 200},
        {"a.id": 2, "b.edge_id": "e2", "b.req": "r2", "b.status": 502},
        {"a.id": 4, "b.edge_id": "e1", "b.req": "r1", "b.status": 200},
    ]


def test_star_expansion_unmatched_side_null(src):
    out = assert_ok(
        src(
            "SELECT a.*, b.* FROM a CONFLATE PRESERVING BOTH b UPON a.k = b.k",
            {
                "a": [{"id": 1, "k": 1}, {"id": 2, "k": 2}],
                "b": [{"k": 1, "v": "x"}, {"k": 3, "v": "z"}],
            },
        )
    )
    assert out == [
        {"a.id": 1, "a.k": 1, "b.k": 1, "b.v": "x"},
        {"a.id": 2, "a.k": 2, "b.k": None, "b.v": None},
        {"a.id": None, "a.k": None, "b.k": 3, "b.v": "z"},
    ]


def test_chain_conflate_on_second_alias(mq):
    out = assert_ok(
        mq(
            "SELECT a.id, b.edge_id, c.geo FROM a "
            "CONFLATE INTERSECTING b UPON a.req = b.req "
            "CONFLATE INTERSECTING c UPON b.req = c.req"
        )
    )
    assert out == [
        {"a.id": 1, "b.edge_id": "e1", "c.geo": "us"},
        {"a.id": 2, "b.edge_id": "e2", "c.geo": "eu"},
        {"a.id": 4, "b.edge_id": "e1", "c.geo": "us"},
    ]


def test_chain_three_way_left(mq):
    out = assert_ok(
        mq(
            "SELECT a.id, b.edge_id, c.geo FROM a "
            "CONFLATE PRESERVING LEFT b UPON a.req = b.req "
            "CONFLATE PRESERVING LEFT c UPON a.req = c.req"
        )
    )
    assert out == [
        {"a.id": 1, "b.edge_id": "e1", "c.geo": "us"},
        {"a.id": 2, "b.edge_id": "e2", "c.geo": "eu"},
        {"a.id": 3, "b.edge_id": None, "c.geo": "us"},
        {"a.id": 4, "b.edge_id": "e1", "c.geo": "us"},
        {"a.id": 5, "b.edge_id": None, "c.geo": None},
    ]


def test_where_on_anchor_with_inner_conflation(mq):
    out = assert_ok(
        mq(
            'SELECT a.id, b.status FROM a WHERE a.service = "api" AND a.host = "h1" '
            "CONFLATE INTERSECTING b UPON a.req = b.req"
        )
    )
    assert out == [{"a.id": 1, "b.status": 200}, {"a.id": 4, "b.status": 200}]


def test_default_aggregate_names_qualified(mq):
    out = assert_ok(
        mq(
            "SELECT b.status, count(*), sum(a.bytes), MAX(a.id) FROM a "
            "CONFLATE INTERSECTING b UPON a.req = b.req GROUP BY b.status"
        )
    )
    assert out == [
        {"b.status": 200, "COUNT(*)": 2, "SUM(a.bytes)": 50, "MAX(a.id)": 4},
        {"b.status": 502, "COUNT(*)": 1, "SUM(a.bytes)": None, "MAX(a.id)": 2},
    ]


def test_global_aggregates_after_conflation(mq):
    out = assert_ok(
        mq(
            "SELECT COUNT(*) AS n, COUNT(b.edge_id) AS matched, UNIQUE(a.host) AS hosts FROM a "
            "CONFLATE PRESERVING LEFT b UPON a.req = b.req"
        )
    )
    assert out == [{"n": 5, "matched": 3, "hosts": ["h1", "h2", "h3"]}]


def test_group_by_field_from_conflated_alias(mq):
    out = assert_ok(
        mq(
            "SELECT c.geo, COUNT(*) AS n FROM a "
            "CONFLATE PRESERVING LEFT c UPON a.req = c.req GROUP BY c.geo"
        )
    )
    assert out == [
        {"c.geo": "us", "n": 3},
        {"c.geo": "eu", "n": 1},
        {"c.geo": None, "n": 1},
    ]


def test_group_by_null_group_from_left_join(mq):
    out = assert_ok(
        mq(
            "SELECT b.status, COUNT(*) AS n FROM a "
            "CONFLATE PRESERVING LEFT b UPON a.req = b.req GROUP BY b.status"
        )
    )
    assert out == [
        {"b.status": 200, "n": 2},
        {"b.status": 502, "n": 1},
        {"b.status": None, "n": 2},
    ]


# ---------------------------------------------------------------- CLI behavior


def test_log_file_is_logs_alias(files):
    res = run_cli(
        [
            "--log-file", str(files["a"]),
            "--source", f"b={files['b']}",
            "--query",
            "SELECT logs.id, b.edge_id FROM logs CONFLATE INTERSECTING b UPON logs.req = b.req",
        ]
    )
    assert assert_ok(res) == [
        {"logs.id": 1, "b.edge_id": "e1"},
        {"logs.id": 2, "b.edge_id": "e2"},
        {"logs.id": 4, "b.edge_id": "e1"},
    ]


def test_source_single_alias_without_conflate(files):
    res = run_cli(["--source", f"b={files['b']}", "--query", "SELECT * FROM b"])
    assert assert_ok(res) == [json.loads(line) for line in B_LINES]


def test_source_logs_alias_part1_style_query(files):
    res = run_cli(
        ["--source", f"logs={files['b']}", "--query", "SELECT edge_id FROM logs WHERE status >= 500"]
    )
    assert assert_ok(res) == [{"edge_id": "e2"}, {"edge_id": "e4"}]


def test_output_file_with_conflation(mq, tmp_path):
    out_path = tmp_path / "out.json"
    res = mq(
        "SELECT a.id, b.edge_id FROM a CONFLATE INTERSECTING b UPON a.req = b.req",
        extra=["--output", str(out_path)],
    )
    assert res.returncode == 0, res.stderr
    assert json.loads(out_path.read_text(encoding="utf-8")) == [
        {"a.id": 1, "b.edge_id": "e1"},
        {"a.id": 2, "b.edge_id": "e2"},
        {"a.id": 4, "b.edge_id": "e1"},
    ]


def test_conflicting_source_bindings(files):
    res = run_cli(
        [
            "--source", f"a={files['a']}",
            "--source", f"a={files['b']}",
            "--query", "SELECT a.id FROM a",
        ]
    )
    semantic_error(res)


def test_conflicting_log_file_and_logs_source(files):
    res = run_cli(
        [
            "--log-file", str(files["a"]),
            "--source", f"logs={files['b']}",
            "--query", "SELECT * FROM logs",
        ]
    )
    semantic_error(res)


def test_missing_source_file_errors(files, tmp_path):
    res = run_cli(
        [
            "--source", f"a={files['a']}",
            "--source", f"b={tmp_path / 'nope.ndjson'}",
            "--query", "SELECT a.id FROM a CONFLATE b UPON a.req = b.req",
        ]
    )
    assert_error(res)


def test_invalid_json_in_conflated_source(files, tmp_path):
    bad = tmp_path / "bad.ndjson"
    bad.write_text('{"req":"r1"}\nnot json\n', encoding="utf-8")
    res = run_cli(
        [
            "--source", f"a={files['a']}",
            "--source", f"b={bad}",
            "--query", "SELECT a.id FROM a CONFLATE b UPON a.req = b.req",
        ]
    )
    assert_error(res)


def test_non_object_line_in_source(files, tmp_path):
    bad = tmp_path / "bad.ndjson"
    bad.write_text('{"req":"r1"}\n[1,2]\n', encoding="utf-8")
    res = run_cli(
        [
            "--source", f"a={files['a']}",
            "--source", f"b={bad}",
            "--query", "SELECT a.id FROM a CONFLATE b UPON a.req = b.req",
        ]
    )
    assert_error(res)


def test_unknown_flag_errors(files):
    res = run_cli(["--source", f"a={files['a']}", "--bogus", "x", "--query", "SELECT * FROM a"])
    assert res.returncode != 0
    assert res.stdout.strip() == ""


# ---------------------------------------------------------------- errors


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM a CONFLATE b UPON a.req = b.req",
        "SELECT a.id AS x, b.status AS x FROM a CONFLATE b UPON a.req = b.req",
        "SELECT a.id, a.id FROM a CONFLATE b UPON a.req = b.req",
        "SELECT a.service, COUNT(*) FROM a CONFLATE b UPON a.req = b.req GROUP BY a.service, a.service",
        "SELECT a.service, b.status FROM a CONFLATE b UPON a.req = b.req GROUP BY a.service",
        "SELECT a.service, COUNT(*) AS a.service FROM a CONFLATE b UPON a.req = b.req GROUP BY a.service",
    ],
)
def test_semantic_errors(mq, sql):
    assert_error(mq(sql))


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM a CONFLATE b UPON a.req = b.req",
        "SELECT a.id AS x, b.status AS x FROM a CONFLATE b UPON a.req = b.req",
        "SELECT a.service, COUNT(*) FROM a CONFLATE b UPON a.req = b.req GROUP BY a.service, a.service",
    ],
)
def test_semantic_errors_code(mq, sql):
    semantic_error(mq(sql))


@pytest.mark.parametrize(
    "sql",
    [
        # unknown aliases
        "SELECT x.id FROM x",
        "SELECT a.id FROM a CONFLATE z UPON a.req = z.req",
        # unqualified references with CONFLATE
        "SELECT id FROM a CONFLATE b UPON a.req = b.req",
        "SELECT a.id FROM a CONFLATE b UPON req = b.req",
        "SELECT COUNT(bytes) FROM a CONFLATE b UPON a.req = b.req",
        "SELECT a.service, COUNT(*) FROM a CONFLATE b UPON a.req = b.req GROUP BY service",
        # UPON sides must reference different aliases
        "SELECT a.id FROM a CONFLATE b UPON a.req = a.req",
        "SELECT a.id FROM a CONFLATE b UPON b.req = b.req",
        # UPON is AND-only equality
        "SELECT a.id FROM a CONFLATE b UPON a.req = b.req OR a.id = b.status",
        "SELECT a.id FROM a CONFLATE b UPON a.req != b.req",
        'SELECT a.id FROM a CONFLATE b UPON a.req = "r1"',
        # missing UPON / malformed
        "SELECT a.id FROM a CONFLATE b",
        "SELECT a.id FROM a CONFLATE UPON a.req = b.req",
        "SELECT a.id FROM a CONFLATE PRESERVING b UPON a.req = b.req",
        "SELECT a.id FROM a CONFLATE PRESERVING MIDDLE b UPON a.req = b.req",
        "SELECT a.id FROM a CONFLATE b UPON",
        # self conflation of the same alias
        "SELECT a.id FROM a CONFLATE a UPON a.req = a.req",
    ],
)
def test_invalid_conflation_queries(mq, sql):
    assert_error(mq(sql))
