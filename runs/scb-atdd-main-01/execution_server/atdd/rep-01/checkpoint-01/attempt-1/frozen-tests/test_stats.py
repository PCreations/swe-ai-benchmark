import statistics


def is_json(headers):
    return "application/json" in (headers.get("Content-Type") or "")


def test_stats_empty(server):
    status, headers, body = server.stats()
    assert status == 200
    assert is_json(headers)
    assert body["ran"] == 0
    d = body["duration"]
    for k in ("average", "median", "max", "min", "stddev"):
        assert k in d
        assert d[k] is None


def _rounded3(v):
    return abs(round(v, 3) - v) < 1e-9


def test_stats_after_runs(server):
    durations = []
    for cmd in ["echo a", "sleep 0.3", "true"]:
        status, _, body = server.execute({"command": cmd})
        assert status == 201
        durations.append(body["duration"])

    status, headers, body = server.stats()
    assert status == 200
    assert is_json(headers)
    assert body["ran"] == 3
    d = body["duration"]
    for k in ("average", "median", "max", "min", "stddev"):
        assert isinstance(d[k], (int, float)) and not isinstance(d[k], bool), (k, d)
        assert _rounded3(d[k]), (k, d[k])
    tol = 0.0021
    assert abs(d["max"] - max(durations)) <= tol
    assert abs(d["min"] - min(durations)) <= tol
    assert abs(d["median"] - statistics.median(durations)) <= tol
    assert abs(d["average"] - statistics.mean(durations)) <= tol
    assert d["min"] <= d["median"] <= d["max"]
    assert d["min"] <= d["average"] <= d["max"]
    assert d["stddev"] >= 0
    assert d["max"] >= 0.29


def test_stats_counts_timeouts(server):
    status, _, body = server.execute({"command": "sleep 5", "timeout": 0.5})
    assert status == 201 and body["timed_out"] is True
    status, _, body = server.execute({"command": "echo x"})
    assert status == 201
    status, _, body = server.stats()
    assert body["ran"] == 2
    assert body["duration"]["max"] >= 0.4


def test_stats_single_run(server):
    status, _, run = server.execute({"command": "echo one"})
    assert status == 201
    status, _, body = server.stats()
    assert status == 200
    assert body["ran"] == 1
    d = body["duration"]
    for k in ("average", "median", "max", "min"):
        assert abs(d[k] - run["duration"]) <= 0.0011, (k, d)
