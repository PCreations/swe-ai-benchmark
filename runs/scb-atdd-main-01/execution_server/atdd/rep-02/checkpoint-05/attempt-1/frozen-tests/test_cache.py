"""Acceptance tests for checkpoint 5: in-memory execution result caching."""

import pytest

from test_execute import UUID4, _is_3dp, assert_error, assert_run_shape
from test_chains import assert_chain_shape

# Output differs on every real run (16 random bytes), so identical stdout
# across two responses proves the second one was served from the cache.
RAND = "od -An -N16 -tx1 /dev/urandom"


def _ok(r):
    assert r.status == 201, (r.status, r.payload)
    assert "application/json" in r.content_type
    return r.json()


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


# ---------- basic hit / miss ----------


def test_miss_then_hit_spec_example(fresh_client):
    body = {"command": "echo 'hello from cache'", "timeout": 5}
    b1 = _ok(fresh_client.execute(body))
    assert_run_shape(b1)
    assert b1["cached"] is False
    assert b1["stdout"] == "hello from cache\n"
    b2 = _ok(fresh_client.execute(body))
    assert_run_shape(b2)
    assert b2["cached"] is True
    assert b2["stdout"] == "hello from cache\n"
    assert b2["stderr"] == b1["stderr"]
    assert b2["exit_code"] == 0
    assert b2["timed_out"] is False


def test_cached_result_is_not_rerun(fresh_client):
    body = {"command": RAND}
    b1 = _ok(fresh_client.execute(body))
    b2 = _ok(fresh_client.execute(body))
    b3 = _ok(fresh_client.execute(body))
    assert b1["cached"] is False
    assert b2["cached"] is True and b3["cached"] is True
    assert b1["stdout"].strip() != ""
    assert b2["stdout"] == b1["stdout"] == b3["stdout"]
    assert b2["duration"] == b1["duration"]
    assert b2["exit_code"] == b1["exit_code"]
    assert b2["timed_out"] == b1["timed_out"]


def test_cache_hit_id_is_unique(fresh_client):
    body = {"command": "echo id-check"}
    ids = [_ok(fresh_client.execute(body))["id"] for _ in range(3)]
    assert len(set(ids)) == 3
    for i in ids:
        assert UUID4.match(i.lower())


def test_cached_field_present_on_simple_run(client):
    b = _ok(client.execute({"command": RAND, "env": {"UNIQUE_CACHE_FIELD": "1"}}))
    assert b["cached"] is False


def test_nonzero_exit_is_cached(fresh_client):
    body = {"command": RAND + "; exit 3"}
    b1 = _ok(fresh_client.execute(body))
    b2 = _ok(fresh_client.execute(body))
    assert b1["exit_code"] == 3 and b1["cached"] is False
    assert b2["exit_code"] == 3 and b2["cached"] is True
    assert b2["stdout"] == b1["stdout"]


def test_stderr_is_cached(fresh_client):
    body = {"command": RAND + " 1>&2"}
    b1 = _ok(fresh_client.execute(body))
    b2 = _ok(fresh_client.execute(body))
    assert b1["stderr"].strip() != ""
    assert b2["cached"] is True
    assert b2["stderr"] == b1["stderr"]


# ---------- request differences cause misses ----------


def test_different_files_is_miss_spec_example(fresh_client):
    b1 = _ok(fresh_client.execute({"command": "cat input.txt", "files": {"input.txt": "version 1"}}))
    assert b1["cached"] is False
    assert b1["stdout"] == "version 1"
    b2 = _ok(fresh_client.execute({"command": "cat input.txt", "files": {"input.txt": "version 2"}}))
    assert b2["cached"] is False
    assert b2["stdout"] == "version 2"


def test_different_file_name_is_miss(fresh_client):
    b1 = _ok(fresh_client.execute({"command": "ls", "files": {"a.txt": "x"}}))
    b2 = _ok(fresh_client.execute({"command": "ls", "files": {"b.txt": "x"}}))
    assert b1["cached"] is False and b2["cached"] is False
    assert "b.txt" in b2["stdout"]


def test_different_command_is_miss(fresh_client):
    assert _ok(fresh_client.execute({"command": "echo one"}))["cached"] is False
    b = _ok(fresh_client.execute({"command": "echo two"}))
    assert b["cached"] is False
    assert b["stdout"] == "two\n"


def test_different_env_is_miss(fresh_client):
    cmd = 'printf "%s" "$V"'
    b1 = _ok(fresh_client.execute({"command": cmd, "env": {"V": "a"}}))
    b2 = _ok(fresh_client.execute({"command": cmd, "env": {"V": "b"}}))
    assert b1["cached"] is False and b2["cached"] is False
    assert b2["stdout"] == "b"


def test_different_stdin_is_miss(fresh_client):
    b1 = _ok(fresh_client.execute({"command": "cat", "stdin": "first"}))
    b2 = _ok(fresh_client.execute({"command": "cat", "stdin": "second"}))
    assert b1["cached"] is False and b2["cached"] is False
    assert b2["stdout"] == "second"


def test_different_timeout_is_miss(fresh_client):
    b1 = _ok(fresh_client.execute({"command": RAND, "timeout": 5}))
    b2 = _ok(fresh_client.execute({"command": RAND, "timeout": 6}))
    assert b1["cached"] is False and b2["cached"] is False


def test_different_track_is_miss(fresh_client):
    cmd = "printf x > a.txt; printf y > b.log"
    b1 = _ok(fresh_client.execute({"command": cmd, "track": ["*.txt"]}))
    b2 = _ok(fresh_client.execute({"command": cmd, "track": ["*.log"]}))
    assert b1["cached"] is False and b2["cached"] is False
    assert b1["files"] == {"a.txt": "x"}
    assert b2["files"] == {"b.log": "y"}


def test_track_vs_no_track_is_miss(fresh_client):
    cmd = "printf x > a.txt"
    b1 = _ok(fresh_client.execute({"command": cmd}))
    assert "files" not in b1 or b1["files"] == {}
    b2 = _ok(fresh_client.execute({"command": cmd, "track": ["*.txt"]}))
    assert b2["cached"] is False
    assert b2["files"] == {"a.txt": "x"}


def test_string_vs_chain_is_miss(fresh_client):
    b1 = _ok(fresh_client.execute({"command": "echo same"}))
    assert b1["cached"] is False
    b2 = _ok(fresh_client.execute({"command": [{"cmd": "echo same"}]}))
    assert_chain_shape(b2)
    assert b2["cached"] is False
    assert b2["commands"][0]["stdout"] == "same\n"


def test_different_continue_on_error_is_miss(fresh_client):
    chain = [{"cmd": "exit 1"}, {"cmd": RAND}]
    b1 = _ok(fresh_client.execute({"command": chain, "continue_on_error": False}))
    b2 = _ok(fresh_client.execute({"command": chain, "continue_on_error": True}))
    assert b1["cached"] is False and b2["cached"] is False
    assert len(b2["commands"]) == 2


def test_different_required_flag_is_miss(fresh_client):
    b1 = _ok(fresh_client.execute({"command": [{"cmd": "exit 1"}, {"cmd": "echo r"}]}))
    b2 = _ok(
        fresh_client.execute({"command": [{"cmd": "exit 1"}, {"cmd": "echo r", "required": True}]})
    )
    assert b1["cached"] is False and b2["cached"] is False
    assert len(b2["commands"]) == 2
    assert b2["commands"][1]["stdout"] == "r\n"


# ---------- tracked files ----------


def test_tracked_files_returned_from_cache(fresh_client):
    body = {"command": RAND + " > stamp.txt && cat stamp.txt", "track": ["*.txt"]}
    b1 = _ok(fresh_client.execute(body))
    b2 = _ok(fresh_client.execute(body))
    assert b1["cached"] is False and b2["cached"] is True
    assert b1["files"]["stamp.txt"] == b1["stdout"]
    assert b2["files"] == b1["files"]
    assert b2["stdout"] == b1["stdout"]


# ---------- force ----------


def test_force_bypasses_and_updates_cache(fresh_client):
    body = {"command": RAND + " > timestamp.txt && cat timestamp.txt", "track": ["*.txt"]}
    b1 = _ok(fresh_client.execute(body))
    b2 = _ok(fresh_client.execute(body))
    assert b1["cached"] is False and b2["cached"] is True
    assert b2["stdout"] == b1["stdout"]

    b3 = _ok(fresh_client.execute(dict(body, force=True)))
    assert b3["cached"] is False
    assert b3["stdout"] != b1["stdout"]
    assert b3["files"]["timestamp.txt"] == b3["stdout"]

    b4 = _ok(fresh_client.execute(body))
    assert b4["cached"] is True
    assert b4["stdout"] == b3["stdout"]
    assert b4["files"] == b3["files"]


def test_force_on_first_request_runs(fresh_client):
    b = _ok(fresh_client.execute({"command": "echo forced", "force": True}))
    assert b["cached"] is False
    assert b["stdout"] == "forced\n"


def test_force_always_reruns(fresh_client):
    body = {"command": RAND, "force": True}
    b1 = _ok(fresh_client.execute(body))
    b2 = _ok(fresh_client.execute(body))
    assert b1["cached"] is False and b2["cached"] is False
    assert b1["stdout"] != b2["stdout"]


def test_force_false_explicit_uses_cache(fresh_client):
    b1 = _ok(fresh_client.execute({"command": RAND}))
    b2 = _ok(fresh_client.execute({"command": RAND, "force": False}))
    assert b2["cached"] is True
    assert b2["stdout"] == b1["stdout"]


@pytest.mark.parametrize("force", ["true", 1, 0, [], {}], ids=["str", "one", "zero", "list", "dict"])
def test_invalid_force_rejected(client, force):
    assert_error(client.execute({"command": "echo hi", "force": force}))


def test_invalid_force_not_counted(fresh_client):
    assert_error(fresh_client.execute({"command": "echo hi", "force": "yes"}))
    s = fresh_client.stats().json()
    assert s["ran"] == 0
    assert s["cache"]["hit_rate"] is None


# ---------- chains ----------


def test_chain_cache_spec_example(fresh_client):
    body = {
        "command": [{"cmd": "echo 'step 1' > out.txt"}, {"cmd": "echo 'step 2' >> out.txt"}],
        "track": ["*.txt"],
    }
    b1 = _ok(fresh_client.execute(body))
    assert_chain_shape(b1)
    assert b1["cached"] is False
    assert b1["files"] == {"out.txt": "step 1\nstep 2\n"}
    b2 = _ok(fresh_client.execute(body))
    assert_chain_shape(b2)
    assert b2["cached"] is True
    assert b2["id"] != b1["id"]
    assert b2["commands"] == b1["commands"]
    assert b2["files"] == b1["files"]
    assert b2["exit_code"] == b1["exit_code"]
    assert b2["duration"] == b1["duration"]
    assert b2["timed_out"] == b1["timed_out"]
    for c in b2["commands"]:
        assert "cached" not in c


def test_chain_cached_not_rerun(fresh_client):
    body = {"command": [{"cmd": RAND}, {"cmd": RAND}]}
    b1 = _ok(fresh_client.execute(body))
    b2 = _ok(fresh_client.execute(body))
    assert b2["cached"] is True
    assert [c["stdout"] for c in b2["commands"]] == [c["stdout"] for c in b1["commands"]]


def test_chain_force_reruns(fresh_client):
    body = {"command": [{"cmd": RAND}]}
    b1 = _ok(fresh_client.execute(body))
    b2 = _ok(fresh_client.execute(dict(body, force=True)))
    assert b2["cached"] is False
    assert b2["commands"][0]["stdout"] != b1["commands"][0]["stdout"]
    b3 = _ok(fresh_client.execute(body))
    assert b3["cached"] is True
    assert b3["commands"][0]["stdout"] == b2["commands"][0]["stdout"]


# ---------- stats ----------


def test_stats_cache_empty(fresh_client):
    r = fresh_client.stats()
    assert r.status == 200
    s = r.json()
    assert "cache" in s
    c = s["cache"]
    assert {"hits", "misses", "hit_rate"} <= set(c)
    assert c["hit_rate"] is None
    assert c["hits"] in (None, 0)
    assert c["misses"] in (None, 0)


def test_stats_cache_counts(fresh_client):
    a = {"command": "echo a"}
    b = {"command": "echo b"}
    _ok(fresh_client.execute(a))  # miss
    _ok(fresh_client.execute(a))  # hit
    _ok(fresh_client.execute(b))  # miss
    s = fresh_client.stats().json()
    c = s["cache"]
    assert c["hits"] == 1
    assert c["misses"] == 2
    assert _num(c["hit_rate"]) and _is_3dp(c["hit_rate"])
    assert abs(c["hit_rate"] - 1 / 3) <= 0.0015


def test_stats_cache_hit_rate_values(fresh_client):
    body = {"command": "echo x"}
    for _ in range(4):
        _ok(fresh_client.execute(body))
    c = fresh_client.stats().json()["cache"]
    assert c["hits"] == 3
    assert c["misses"] == 1
    assert c["hit_rate"] == 0.75


def test_stats_cached_not_counted_in_ran(fresh_client):
    body = {"command": "sleep 0.2"}
    b1 = _ok(fresh_client.execute(body))
    _ok(fresh_client.execute(body))
    _ok(fresh_client.execute(body))
    s = fresh_client.stats().json()
    assert s["ran"] == 1
    assert s["commands"]["total"] == 1
    assert s["commands"]["ran"] == 1
    assert abs(s["duration"]["average"] - b1["duration"]) <= 0.0015
    assert abs(s["duration"]["max"] - b1["duration"]) <= 0.0015


def test_stats_cached_chain_not_counted(fresh_client):
    body = {"command": [{"cmd": "echo a"}, {"cmd": "exit 1"}, {"cmd": "echo skipped"}]}
    _ok(fresh_client.execute(body))
    _ok(fresh_client.execute(body))
    s = fresh_client.stats().json()
    assert s["ran"] == 1
    assert s["commands"]["total"] == 3
    assert s["commands"]["ran"] == 2
    assert s["cache"]["hits"] == 1
    assert s["cache"]["misses"] == 1
    assert s["cache"]["hit_rate"] == 0.5


def test_stats_all_hits_after_one_miss_duration_stats(fresh_client):
    _ok(fresh_client.execute({"command": "true"}))
    _ok(fresh_client.execute({"command": "true"}))
    s = fresh_client.stats().json()
    d = s["duration"]
    assert d["min"] == d["max"]
    assert s["ran"] == 1


def test_stats_invalid_request_not_counted_in_cache(fresh_client):
    _ok(fresh_client.execute({"command": "echo ok"}))
    assert_error(fresh_client.execute({"command": ""}))
    assert_error(fresh_client.request("POST", "/v1/execute", raw="{bad"))
    c = fresh_client.stats().json()["cache"]
    assert c["hits"] == 0
    assert c["misses"] == 1
    assert c["hit_rate"] == 0.0
