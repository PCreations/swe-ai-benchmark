import math
import statistics

TOL = 0.0021


def _durations_null(body):
    d = body["duration"]
    for key in ("average", "median", "max", "min", "stddev"):
        assert key in d and d[key] is None, key


def test_stats_empty_on_start(fresh_server):
    status, hdrs, body = fresh_server.stats()
    assert status == 200
    assert "application/json" in (hdrs.get("Content-Type") or "")
    assert body["ran"] == 0
    _durations_null(body)


def test_failed_requests_not_counted(fresh_server):
    status, _, _ = fresh_server.execute({"command": ""})
    assert 400 <= status < 500
    status, _, _ = fresh_server.request("POST", "/v1/execute", raw="{bad")
    assert 400 <= status < 500
    status, _, body = fresh_server.stats()
    assert status == 200
    assert body["ran"] == 0
    _durations_null(body)


def test_stats_aggregate_runs(fresh_server):
    durations = []
    for cmd in ("true", "sleep 0.2", "exit 4"):
        status, _, body = fresh_server.execute({"command": cmd})
        assert status == 201
        durations.append(body["duration"])
    status, _, body = fresh_server.stats()
    assert status == 200
    assert body["ran"] == 3
    d = body["duration"]
    for key in ("average", "median", "max", "min", "stddev"):
        v = d[key]
        assert isinstance(v, (int, float)) and not isinstance(v, bool), key
        assert round(v, 3) == v, key
    assert abs(d["max"] - max(durations)) <= TOL
    assert abs(d["min"] - min(durations)) <= TOL
    assert abs(d["median"] - statistics.median(durations)) <= TOL
    assert abs(d["average"] - statistics.mean(durations)) <= TOL
    pop = statistics.pstdev(durations)
    samp = statistics.stdev(durations)
    assert pop - TOL <= d["stddev"] <= samp + TOL
    assert d["min"] <= d["median"] <= d["max"]


def test_timed_out_runs_counted(fresh_server):
    status, _, body = fresh_server.execute({"command": "sleep 5", "timeout": 0.5}, timeout=30)
    assert status == 201 and body["timed_out"] is True
    status, _, stats = fresh_server.stats()
    assert stats["ran"] == 1
    assert abs(stats["duration"]["max"] - body["duration"]) <= TOL
    assert abs(stats["duration"]["min"] - body["duration"]) <= TOL


def test_ran_increments(fresh_server):
    # Distinct commands: identical requests are served from the cache
    # (checkpoint 5) and are not counted as runs.
    for i in range(1, 4):
        status, _, _ = fresh_server.execute({"command": f"echo x{i}"})
        assert status == 201
        _, _, stats = fresh_server.stats()
        assert stats["ran"] == i
