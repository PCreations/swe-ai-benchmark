"""Checkpoint 5: in-memory caching of execution results.

Re-execution is detected deterministically via a counter file outside the
execution's working directory (in pytest's tmp_path): every real run appends a
line to it, a cache hit does not.
"""
import shlex

import pytest

TOL = 0.0021


def _counter_cmd(counter):
    c = shlex.quote(str(counter))
    # prints the number of real executions so far
    return f"echo run >> {c}; cat {c} | wc -l | tr -d ' '"


def _runs(counter):
    if not counter.exists():
        return 0
    return len(counter.read_text().splitlines())


def _ok(srv, body):
    status, hdrs, resp = srv.execute(body)
    assert status == 201, (status, resp)
    assert "application/json" in (hdrs.get("Content-Type") or "")
    assert isinstance(resp, dict)
    return resp


# ---------- basic hit / miss ----------

def test_first_request_is_miss_second_is_hit(server, tmp_path):
    counter = tmp_path / "count"
    req = {"command": _counter_cmd(counter), "timeout": 5}
    first = _ok(server, req)
    assert first["cached"] is False
    assert first["stdout"] == "1\n"
    assert first["exit_code"] == 0

    second = _ok(server, req)
    assert second["cached"] is True
    assert _runs(counter) == 1
    for key in ("stdout", "stderr", "exit_code", "timed_out"):
        assert second[key] == first[key], key
    # `files` is omitted when nothing is tracked (checkpoint 3 behavior)
    assert second.get("files") == first.get("files")
    assert abs(second["duration"] - first["duration"]) <= TOL


def test_cached_ids_are_unique(server, tmp_path):
    counter = tmp_path / "count"
    req = {"command": _counter_cmd(counter)}
    ids = {_ok(server, req)["id"] for _ in range(3)}
    assert len(ids) == 3
    assert _runs(counter) == 1


def test_spec_example_hello_from_cache(fresh_server):
    req = {"command": "echo 'hello from cache'", "timeout": 5}
    a = _ok(fresh_server, req)
    b = _ok(fresh_server, req)
    assert a["cached"] is False and b["cached"] is True
    assert a["stdout"] == b["stdout"] == "hello from cache\n"
    assert a["id"] != b["id"]
    # no `track`: `files` is omitted (checkpoint 3) or empty
    assert b.get("files", {}) == {}


def test_cached_field_present_on_simple_response(server, tmp_path):
    body = _ok(server, {"command": f"echo {shlex.quote(str(tmp_path))}"})
    assert body["cached"] is False
    # `files` is not required here: it is omitted when `track` is absent (checkpoint 3)
    for key in ("id", "stdout", "stderr", "exit_code", "duration", "timed_out"):
        assert key in body, key


# ---------- cache key sensitivity ----------

@pytest.mark.parametrize(
    "variant",
    [
        {"files": {"input.txt": "version 2"}},
        {"env": {"FOO": "other"}},
        {"stdin": "different stdin"},
        {"track": ["*.md"]},
    ],
    ids=["files", "env", "stdin", "track"],
)
def test_different_request_is_miss(server, tmp_path, variant):
    counter = tmp_path / "count"
    base = {
        "command": _counter_cmd(counter) + "; cat input.txt; echo $FOO",
        "files": {"input.txt": "version 1"},
        "env": {"FOO": "bar"},
        "stdin": "same",
        "track": ["*.txt"],
    }
    a = _ok(server, base)
    assert a["cached"] is False
    changed = dict(base, **variant)
    b = _ok(server, changed)
    assert b["cached"] is False
    assert _runs(counter) == 2


def test_different_files_example(fresh_server):
    a = _ok(fresh_server, {"command": "cat input.txt", "files": {"input.txt": "version 1"}})
    b = _ok(fresh_server, {"command": "cat input.txt", "files": {"input.txt": "version 2"}})
    assert a["cached"] is False and a["stdout"] == "version 1"
    assert b["cached"] is False and b["stdout"] == "version 2"
    c = _ok(fresh_server, {"command": "cat input.txt", "files": {"input.txt": "version 1"}})
    assert c["cached"] is True and c["stdout"] == "version 1"


def test_different_command_is_miss(server, tmp_path):
    counter = tmp_path / "count"
    a = _ok(server, {"command": _counter_cmd(counter)})
    b = _ok(server, {"command": _counter_cmd(counter) + "; true"})
    assert a["cached"] is False and b["cached"] is False
    assert b["stdout"] == "2\n"
    assert _runs(counter) == 2


# ---------- force ----------

def test_force_bypasses_and_updates_cache(server, tmp_path):
    counter = tmp_path / "count"
    cmd = _counter_cmd(counter) + " > n.txt && cat n.txt"
    req = {"command": cmd, "track": ["*.txt"]}

    a = _ok(server, req)
    assert a["cached"] is False
    assert a["stdout"] == "1\n" and a["files"] == {"n.txt": "1\n"}

    b = _ok(server, req)
    assert b["cached"] is True
    assert b["stdout"] == "1\n" and b["files"] == {"n.txt": "1\n"}

    c = _ok(server, dict(req, force=True))
    assert c["cached"] is False
    assert c["stdout"] == "2\n" and c["files"] == {"n.txt": "2\n"}
    assert _runs(counter) == 2

    # subsequent non-forced identical request returns the refreshed result
    d = _ok(server, req)
    assert d["cached"] is True
    assert d["stdout"] == "2\n" and d["files"] == {"n.txt": "2\n"}
    assert _runs(counter) == 2
    assert len({a["id"], b["id"], c["id"], d["id"]}) == 4


def test_force_on_first_request_runs(server, tmp_path):
    counter = tmp_path / "count"
    req = {"command": _counter_cmd(counter), "force": True}
    a = _ok(server, req)
    assert a["cached"] is False and a["stdout"] == "1\n"
    b = _ok(server, req)
    assert b["cached"] is False and b["stdout"] == "2\n"
    assert _runs(counter) == 2


def test_force_false_uses_cache(server, tmp_path):
    counter = tmp_path / "count"
    req = {"command": _counter_cmd(counter)}
    a = _ok(server, req)
    b = _ok(server, dict(req, force=False))
    assert a["cached"] is False
    assert b["cached"] is True and b["stdout"] == "1\n"
    assert _runs(counter) == 1


@pytest.mark.parametrize("bad", ["yes", 1, [], {}])
def test_invalid_force_rejected(server, bad):
    status, hdrs, body = server.execute({"command": "echo invalid-force", "force": bad})
    assert 400 <= status < 500, (status, body)
    assert "application/json" in (hdrs.get("Content-Type") or "")
    assert isinstance(body, dict) and isinstance(body.get("error"), str)


# ---------- chains ----------

def test_chain_cache_hit(server, tmp_path):
    counter = tmp_path / "count"
    c = shlex.quote(str(counter))
    req = {
        "command": [
            {"cmd": f"echo run >> {c}; echo 'step 1' > out.txt"},
            {"cmd": "echo 'step 2' >> out.txt"},
        ],
        "track": ["*.txt"],
    }
    a = _ok(server, req)
    assert a["cached"] is False
    assert a["files"] == {"out.txt": "step 1\nstep 2\n"}
    assert len(a["commands"]) == 2
    for item in a["commands"]:
        assert "cached" not in item

    b = _ok(server, req)
    assert b["cached"] is True
    assert b["id"] != a["id"]
    assert b["files"] == a["files"]
    assert b["exit_code"] == a["exit_code"] == 0
    assert b["timed_out"] is False
    assert [x["cmd"] for x in b["commands"]] == [x["cmd"] for x in a["commands"]]
    for x, y in zip(a["commands"], b["commands"]):
        for key in ("stdout", "stderr", "exit_code", "timed_out"):
            assert x[key] == y[key], key
    assert _runs(counter) == 1


def test_chain_force_reruns(server, tmp_path):
    counter = tmp_path / "count"
    req = {"command": [{"cmd": _counter_cmd(counter)}, {"cmd": "true"}]}
    a = _ok(server, req)
    b = _ok(server, dict(req, force=True))
    assert a["cached"] is False and b["cached"] is False
    assert a["commands"][0]["stdout"] == "1\n"
    assert b["commands"][0]["stdout"] == "2\n"
    assert _runs(counter) == 2


# ---------- stats ----------

def test_cache_stats_null_on_start(fresh_server):
    status, _, stats = fresh_server.stats()
    assert status == 200
    cache = stats["cache"]
    for key in ("hits", "misses", "hit_rate"):
        assert key in cache and cache[key] is None, key


def test_cache_stats_counts(fresh_server, tmp_path):
    c1 = tmp_path / "c1"
    c2 = tmp_path / "c2"
    r1 = {"command": _counter_cmd(c1)}
    r2 = {"command": _counter_cmd(c2)}
    _ok(fresh_server, r1)          # miss
    _ok(fresh_server, r1)          # hit
    _ok(fresh_server, r2)          # miss
    _ok(fresh_server, r1)          # hit
    _ok(fresh_server, r2)          # hit
    _, _, stats = fresh_server.stats()
    cache = stats["cache"]
    assert cache["hits"] == 3
    assert cache["misses"] == 2
    assert abs(cache["hit_rate"] - 0.6) <= 0.0011
    assert round(cache["hit_rate"], 3) == cache["hit_rate"]
    assert stats["ran"] == 2


def test_cache_hit_rate_rounded(fresh_server, tmp_path):
    req = {"command": _counter_cmd(tmp_path / "c")}
    _ok(fresh_server, req)
    _ok(fresh_server, req)
    _ok(fresh_server, {"command": _counter_cmd(tmp_path / "d")})
    _, _, stats = fresh_server.stats()
    assert stats["cache"]["hits"] == 1
    assert stats["cache"]["misses"] == 2
    assert stats["cache"]["hit_rate"] == 0.333


def test_cached_not_counted_in_run_stats(fresh_server, tmp_path):
    req = {"command": [{"cmd": _counter_cmd(tmp_path / "c")}, {"cmd": "true"}, {"cmd": "true"}]}
    a = _ok(fresh_server, req)
    _, _, before = fresh_server.stats()
    for _ in range(3):
        assert _ok(fresh_server, req)["cached"] is True
    _, _, after = fresh_server.stats()
    assert after["ran"] == before["ran"] == 1
    assert after["duration"] == before["duration"]
    assert after["commands"] == before["commands"]
    assert after["commands"]["total"] == 3
    assert after["commands"]["ran"] == 3
    assert abs(after["duration"]["max"] - a["duration"]) <= TOL
    assert after["cache"]["hits"] == 3
    assert after["cache"]["misses"] == 1


def test_rejected_requests_not_counted_in_cache_stats(fresh_server):
    status, _, _ = fresh_server.execute({"command": ""})
    assert 400 <= status < 500
    status, _, _ = fresh_server.request("POST", "/v1/execute", raw="{bad")
    assert 400 <= status < 500
    _, _, stats = fresh_server.stats()
    for key in ("hits", "misses", "hit_rate"):
        assert stats["cache"][key] is None, key


def test_forced_run_counted_in_ran(fresh_server, tmp_path):
    req = {"command": _counter_cmd(tmp_path / "c")}
    _ok(fresh_server, req)
    _ok(fresh_server, dict(req, force=True))
    _, _, stats = fresh_server.stats()
    assert stats["ran"] == 2
    assert stats["cache"]["hits"] == 0
