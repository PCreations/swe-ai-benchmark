"""Concurrency / throughput acceptance tests.

The mock server takes 1s per request. A sequential client would need ~25s
for 25 rows; a client using the configured rpm (300 = 5 req/s) should finish
in roughly 6s. Thresholds are deliberately generous to avoid flakiness.
"""

import time

from conftest import Reply, make_config


def test_requests_are_concurrent(server, runner):
    server.responder = lambda b, i: Reply("#### 5", delay=1.0)
    rows = [{"question": f"q{i}", "answer": "5"} for i in range(25)]
    cfg = make_config(server.url)
    cfg["task"]["rpm"] = 300
    start = time.monotonic()
    r = runner.run(cfg, rows)
    wall = time.monotonic() - start
    assert r.code == 0, r.stderr
    assert len(r.rows) == 25
    assert all(row["result"]["passed"] for row in r.rows)
    assert server.max_in_flight >= 3, server.max_in_flight
    assert wall < 16, wall
    s = r.summary
    assert s["total_api_calls"] == 25
    assert s["throughput_rpm"] >= 150, s


def test_rpm_cli_override_drives_concurrency(server, runner):
    server.responder = lambda b, i: Reply("#### 5", delay=1.0)
    rows = [{"question": f"q{i}", "answer": "5"} for i in range(20)]
    cfg = make_config(server.url)
    cfg["task"]["rpm"] = 6  # would be sequential-ish and slow
    start = time.monotonic()
    r = runner.run(cfg, rows, extra=["--rpm", "300"])
    wall = time.monotonic() - start
    assert r.code == 0, r.stderr
    assert server.max_in_flight >= 3, server.max_in_flight
    assert wall < 14, wall


def test_rejection_rows_processed_concurrently(server, runner):
    # each row: first attempt wrong, second right; 1s each
    server.responder = lambda b, i: Reply("#### 5" if i == 1 else "#### 0",
                                          delay=1.0)
    rows = [{"question": f"q{i}", "answer": "5"} for i in range(10)]
    cfg = make_config(server.url, scheme="rejection", n=3)
    cfg["task"]["rpm"] = 300
    start = time.monotonic()
    r = runner.run(cfg, rows)
    wall = time.monotonic() - start
    assert r.code == 0, r.stderr
    assert [row["result"]["attempts"] for row in r.rows] == [2] * 10
    assert r.summary["total_api_calls"] == 20
    assert server.max_in_flight >= 3, server.max_in_flight
    assert wall < 14, wall  # sequential would be ~20s
