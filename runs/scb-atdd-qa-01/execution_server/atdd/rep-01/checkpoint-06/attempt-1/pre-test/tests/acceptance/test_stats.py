import statistics

TOL = 0.0015


def _is_json(hdrs):
    return "application/json" in (hdrs.get("Content-Type") or "")


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def test_stats_empty(fresh_client):
    status, hdrs, body = fresh_client.stats()
    assert status == 200
    assert _is_json(hdrs)
    assert body["ran"] == 0
    assert body["duration"] == {
        "average": None,
        "median": None,
        "max": None,
        "min": None,
        "stddev": None,
    }


def test_stats_after_runs(fresh_client):
    durations = []
    for cmd in ["true", "sleep 0.3", "printf x"]:
        status, _, body = fresh_client.execute({"command": cmd})
        assert status == 201
        durations.append(body["duration"])

    status, hdrs, body = fresh_client.stats()
    assert status == 200
    assert _is_json(hdrs)
    assert body["ran"] == 3
    d = body["duration"]
    for key in ["average", "median", "max", "min", "stddev"]:
        assert _is_num(d[key]), key
        assert round(d[key], 3) == d[key], key
    assert abs(d["max"] - max(durations)) <= TOL
    assert abs(d["min"] - min(durations)) <= TOL
    assert abs(d["median"] - statistics.median(durations)) <= TOL
    assert abs(d["average"] - statistics.mean(durations)) <= TOL
    assert d["min"] <= d["median"] <= d["max"]
    assert d["min"] <= d["average"] <= d["max"]
    assert 0 <= d["stddev"] <= (d["max"] - d["min"]) + TOL
    assert d["stddev"] > 0  # sleep 0.3 makes durations differ


def test_stats_count_timeouts_but_not_errors(fresh_client):
    status, _, _ = fresh_client.execute({"command": "sleep 5", "timeout": 0.5})
    assert status == 201
    status, _, _ = fresh_client.execute({"command": ""})
    assert 400 <= status < 500
    status, _, _ = fresh_client.request("POST", "/v1/execute", raw="{bad")
    assert 400 <= status < 500

    status, _, body = fresh_client.stats()
    assert status == 200
    assert body["ran"] == 1
    assert body["duration"]["min"] == body["duration"]["max"]
    assert body["duration"]["min"] >= 0.4


def test_stats_counts_nonzero_exit_runs(fresh_client):
    # Distinct commands: identical requests would be served from the cache
    # (checkpoint 5), and cached executions are not counted in "ran".
    for code in (1, 2):
        status, _, _ = fresh_client.execute({"command": f"exit {code}"})
        assert status == 201
    status, _, body = fresh_client.stats()
    assert body["ran"] == 2
