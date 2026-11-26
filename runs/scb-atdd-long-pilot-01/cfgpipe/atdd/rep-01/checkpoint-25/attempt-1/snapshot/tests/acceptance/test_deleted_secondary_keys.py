"""Acceptance tests for the "deleted secondary keys" incident checkpoint.

In watch mode, a secondary-store key reported `missing` after it gave a
parameter its value makes that parameter fall back to its base value (what
it would hold without the secondary store), become left out, or keep its
value with one warning.

Driven only through `python cfgpipe.py`, against the fake HTTP stores of the
earlier checkpoints (127.0.0.1, ephemeral port).

Determinism: a step sequencer serves a scripted list of steps, each being
either one primary watch answer or one secondary batch-read table.  A step is
considered processed only when the program itself issues its next request of
the same kind (next watch cursor / next batch-read call), so the interleaving
of the two stores is fixed by the program's own progress, not by timing.  Once
every step is processed the pending watch request is answered 500 (fatal), so
mixed runs end on their own; secondary-only runs are stopped by the test.
"""
import json
import subprocess
import sys
import threading
import time

import pytest

from test_watch_secondary import (
    PROGRAM,
    FakeStores,
    _env,
    _schema_file,
    ev,
    key_of,
    lines,
    split_output,
)

JSON = ["--error-format", "json"]
HOLD = 40  # max seconds a watch request is held waiting for its step


class Sequencer(FakeStores):
    def __init__(self):
        super().__init__()
        self.steps = []
        self.stage = 0
        self.cond = threading.Condition()
        self.table = None
        self.first_idx = None
        self.batch_idx = 0
        self.p_cursor = {}  # step index -> watch cursor

    def script(self, steps):
        self.steps = list(steps)
        c = 0
        for i, (kind, _) in enumerate(self.steps):
            if kind == "p":
                self.p_cursor[i] = c
                c += 1
        self.table = {k: ("ok", v) for k, v in self.secondary.items()}

    def done(self):
        with self.cond:
            return self.stage >= len(self.steps)

    def _enter_stage(self, idx):
        # called under cond when a batch call with index idx arrives
        while self.stage < len(self.steps):
            kind, payload = self.steps[self.stage]
            if kind != "s":
                return
            if self.first_idx is None:
                self.table = payload
                self.first_idx = idx
                return
            if idx > self.first_idx:
                self.stage += 1
                self.first_idx = None
                self.cond.notify_all()
                continue
            return

    def _post(self, path, body):
        if path == "/v1/secondary/batch-read":
            with self.cond:
                idx = self.batch_idx
                self.batch_idx += 1
                self._enter_stage(idx)
                self.batch_script = [self.table]
                self.batch_calls = 0
        return super()._post(path, body)

    def _get(self, path, query):
        if path != "/v1/primary/watch":
            return super()._get(path, query)
        try:
            cursor = int(query.get("cursor", [""])[0])
        except ValueError:
            return 400, json.dumps({"error": "bad cursor"})
        deadline = time.monotonic() + HOLD
        with self.cond:
            while (self.stage < len(self.steps) and self.steps[self.stage][0] == "p"
                   and self.p_cursor[self.stage] < cursor):
                self.stage += 1
                self.cond.notify_all()
            # a new stage may be an 's' step; it starts on the next batch call
            while True:
                if self.stage >= len(self.steps):
                    return 500, json.dumps({"error": "script exhausted"})
                kind, payload = self.steps[self.stage]
                if kind == "p" and self.p_cursor[self.stage] == cursor:
                    return 200, json.dumps({"cursor": cursor + 1, "events": payload})
                left = deadline - time.monotonic()
                if left <= 0:
                    return 500, json.dumps({"error": "hold timeout"})
                self.cond.wait(timeout=min(left, 0.2))


@pytest.fixture
def seq():
    s = Sequencer()
    try:
        yield s
    finally:
        with s.cond:
            s.stage = len(s.steps)
            s.cond.notify_all()
        s.close()


def P(key, value, version):
    return ("p", [{"key": key, "value": value, "version": version}])


def S(**table):
    out = {}
    for k, v in table.items():
        out[k] = ("missing",) if v is None else (("error", "boom") if v is ERR else ("ok", v))
    return ("s", out)


ERR = object()


def drive(tmp_path, seq, schema, steps, primary=False, extra=(), env=None):
    """Run cfgpipe --watch through the scripted steps; return
    (config, runtime event keys, stderr json objects)."""
    seq.script(steps)
    flags = ["--secondary-store", seq.url, "--secondary-store-poll-interval", "1s"]
    # Checkpoint 25: --store-timeout (default 5s) bounds watch requests too;
    # the sequencer holds a primary watch request across several secondary
    # steps, so allow it longer than the default.
    flags += ["--store-timeout", "1m"]
    if primary:
        flags += ["--primary-store", seq.url]
    flags += list(extra) + ["--watch"] + JSON
    path = _schema_file(tmp_path, schema)
    proc = subprocess.Popen(
        [sys.executable, str(PROGRAM), *flags, str(path)],
        cwd=str(tmp_path), env=_env(env), stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out, err = [], []
    t1 = threading.Thread(target=lambda: out.extend(proc.stdout), daemon=True)
    t2 = threading.Thread(target=lambda: err.extend(proc.stderr), daemon=True)
    t1.start()
    t2.start()
    deadline = time.monotonic() + 48
    while time.monotonic() < deadline and not seq.done() and proc.poll() is None:
        time.sleep(0.05)
    finished = seq.done()
    if primary and finished:
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            pass
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=8)
    t1.join(timeout=8)
    t2.join(timeout=8)
    stdout, stderr = "".join(out), "".join(err)
    assert finished, f"stopped at step {seq.stage}/{len(seq.steps)}; stderr={stderr!r}"
    seed, config, runtime = split_output(lines(stdout))
    objs = [json.loads(l) for l in stderr.splitlines() if l.strip()]
    return config, runtime, objs


def keys(runtime, baselines):
    """Event keys, tolerating only a redundant initial baseline event
    (previous "" and current the seeded value) as a path's very first event."""
    seen = set()
    out = []
    for e in runtime:
        first = e["path"] not in seen
        seen.add(e["path"])
        if first and e["previous"] == "" and baselines.get(e["path"]) == e["current"]:
            continue
        out.append(key_of(e))
    return out


def E(path, typ, prev, cur):
    return key_of(ev(path, typ, prev, cur))


def warnings(objs, path=None):
    return [o for o in objs if "warning" in o and (path is None or path in o["warning"])]


# ================================================================ §2 incident


POOL = {"pool": {"type": "integer", "default": "10", "secondary-store": "pool"}}


def test_incident_deleted_key_falls_back_to_default(tmp_path, seq):
    seq.secondary["pool"] = "50"
    config, runtime, objs = drive(tmp_path, seq, POOL, [
        S(pool=None), S(pool=None), S(pool=None)])
    assert config == {"pool": 50}
    assert keys(runtime, {"pool": "50"}) == [E("pool", "integer", "50", "10")]
    assert warnings(objs) == []


def test_deleted_then_reappears_differing(tmp_path, seq):
    seq.secondary["pool"] = "50"
    config, runtime, _ = drive(tmp_path, seq, POOL, [
        S(pool=None), S(pool="070"), S(pool="70"), S(pool=None)])
    assert keys(runtime, {"pool": "50"}) == [
        E("pool", "integer", "50", "10"),
        E("pool", "integer", "10", "70"),
        E("pool", "integer", "70", "10"),
    ]


def test_reappears_with_base_representation_no_event(tmp_path, seq):
    seq.secondary["pool"] = "50"
    config, runtime, _ = drive(tmp_path, seq, POOL, [
        S(pool=None), S(pool="+10"), S(pool=None), S(pool="20")])
    # +10 has the base representation: no event, but the secondary value is
    # current again; its deletion then changes nothing visible either.
    assert keys(runtime, {"pool": "50"}) == [
        E("pool", "integer", "50", "10"),
        E("pool", "integer", "10", "20"),
    ]


def test_same_representation_base_nothing_written(tmp_path, seq):
    schema = {"pool": {"type": "integer", "default": "50", "secondary-store": "pool"}}
    seq.secondary["pool"] = "050"
    config, runtime, objs = drive(tmp_path, seq, schema, [
        S(pool=None), S(pool=None)])
    assert config == {"pool": 50}
    assert keys(runtime, {"pool": "50"}) == []
    assert warnings(objs) == []


def test_runtime_secondary_value_becomes_current_then_deleted(tmp_path, seq):
    # key missing at seed time -> default; a later ok value is current
    seq.secondary.clear()
    config, runtime, _ = drive(tmp_path, seq, POOL, [
        S(pool=None), S(pool="30"), S(pool=None), S(pool=None)])
    assert config == {"pool": 10}
    assert keys(runtime, {"pool": "10"}) == [
        E("pool", "integer", "10", "30"),
        E("pool", "integer", "30", "10"),
    ]


def test_missing_since_seed_changes_nothing(tmp_path, seq):
    schema = {"g": {"name": {"type": "string", "secondary-store": "name",
                             "required": False}},
              "pool": {"type": "integer", "default": "10", "secondary-store": "pool"}}
    config, runtime, objs = drive(tmp_path, seq, schema, [
        S(name=None, pool=None), S(name=None, pool=None)])
    assert config == {"g": {}, "pool": 10}
    assert keys(runtime, {"pool": "10"}) == []
    assert warnings(objs) == []


def test_error_status_is_not_deletion(tmp_path, seq):
    seq.secondary["pool"] = "50"
    config, runtime, _ = drive(tmp_path, seq, POOL, [
        S(pool=ERR), S(pool=ERR), S(pool="50"), S(pool=None)])
    assert keys(runtime, {"pool": "50"}) == [E("pool", "integer", "50", "10")]


def test_rejected_observation_does_not_make_current(tmp_path, seq):
    schema = {"pool": {"type": "integer", "default": "10", "max": "100",
                       "secondary-store": "pool", "required": False}}
    seq.secondary["pool"] = "50"
    config, runtime, _ = drive(tmp_path, seq, schema, [
        S(pool=None), S(pool="abc"), S(pool="500"), S(pool=None), S(pool="60")])
    assert keys(runtime, {"pool": "50"}) == [
        E("pool", "integer", "50", "10"),
        E("pool", "integer", "10", "60"),
    ]


def test_falls_back_to_env_source(tmp_path, seq):
    schema = {"pool": {"type": "integer", "default": "10", "env": "CFGPIPE_DSK_POOL",
                       "secondary-store": "pool"}}
    seq.secondary["pool"] = "50"
    config, runtime, _ = drive(tmp_path, seq, schema, [S(pool=None)],
                               env={"CFGPIPE_DSK_POOL": "25"})
    assert config == {"pool": 50}
    assert keys(runtime, {"pool": "50"}) == [E("pool", "integer", "50", "25")]


# ================================================================ no base value


def test_optional_without_base_becomes_left_out_and_returns(tmp_path, seq):
    schema = {"g": {"region": {"type": "string", "secondary-store": "region",
                               "required": False}}}
    seq.secondary["region"] = "eu"
    config, runtime, objs = drive(tmp_path, seq, schema, [
        S(region=None), S(region=None), S(region="us")])
    assert config == {"g": {"region": "eu"}}
    assert keys(runtime, {"g.region": "eu"}) == [
        E("g.region", "string", "eu", ""),
        E("g.region", "string", "", "us"),
    ]
    assert warnings(objs) == []


def test_optional_left_out_returns_with_same_value_has_event(tmp_path, seq):
    schema = {"region": {"type": "string", "secondary-store": "region",
                         "required": False}}
    seq.secondary["region"] = "eu"
    config, runtime, _ = drive(tmp_path, seq, schema, [S(region=None), S(region="eu")])
    assert keys(runtime, {"region": "eu"}) == [
        E("region", "string", "eu", ""),
        E("region", "string", "", "eu"),
    ]


def test_required_without_base_keeps_value_one_warning(tmp_path, seq):
    schema = {"svc": {"region": {"type": "string", "secondary-store": "region"}}}
    seq.secondary["region"] = "eu"
    config, runtime, objs = drive(tmp_path, seq, schema, [
        S(region=None), S(region=None), S(region=None)])
    assert config == {"svc": {"region": "eu"}}
    assert keys(runtime, {"svc.region": "eu"}) == []
    assert len(warnings(objs)) == 1, objs
    assert len(warnings(objs, "svc.region")) == 1, objs


def test_required_kept_value_then_reappears(tmp_path, seq):
    schema = {"region": {"type": "string", "secondary-store": "region"}}
    seq.secondary["region"] = "eu"
    config, runtime, objs = drive(tmp_path, seq, schema, [
        S(region=None), S(region="eu"), S(region="us")])
    assert keys(runtime, {"region": "eu"}) == [E("region", "string", "eu", "us")]
    assert len(warnings(objs, "region")) == 1, objs


def test_required_warning_text_format(tmp_path, seq):
    schema = {"svc": {"region": {"type": "string", "secondary-store": "region"}}}
    seq.secondary["region"] = "eu"
    seq.script([S(region=None), S(region=None)])
    path = _schema_file(tmp_path, schema)
    proc = subprocess.Popen(
        [sys.executable, str(PROGRAM), "--secondary-store", seq.url,
         "--secondary-store-poll-interval", "1s", "--watch", str(path)],
        cwd=str(tmp_path), env=_env(None), stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline and not seq.done() and proc.poll() is None:
        time.sleep(0.05)
    finished = seq.done()
    if proc.poll() is None:
        proc.terminate()
    try:
        out, err = proc.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate(timeout=10)
    assert finished, err
    warn = [l for l in err.splitlines() if "warning" in l and "svc.region" in l]
    assert len(warn) == 1, err


# ================================================================ §4 interpolated defaults


def test_interpolated_default_expanded_at_fallback(tmp_path, seq):
    schema = {"host": {"type": "string", "default": "h0", "secondary-store": "host"},
              "dsn": {"type": "string", "default": "pg://${host}", "secondary-store": "dsn"}}
    seq.secondary.update({"host": "h1", "dsn": "pg://pinned"})
    config, runtime, _ = drive(tmp_path, seq, schema, [
        S(host="h2", dsn="pg://pinned"),
        S(host="h2", dsn=None),
        S(host="h3", dsn=None),
    ])
    assert config == {"host": "h1", "dsn": "pg://pinned"}
    assert keys(runtime, {"host": "h1", "dsn": "pg://pinned"}) == [
        E("host", "string", "h1", "h2"),
        E("dsn", "string", "pg://pinned", "pg://h2"),
        E("host", "string", "h2", "h3"),
        E("dsn", "string", "pg://h2", "pg://h3"),
    ]


def test_interpolated_default_no_base_then_derived(tmp_path, seq):
    schema = {"s": {"type": "string", "default": "d", "secondary-store": "s"},
              "n": {"type": "integer", "default": "${s}0", "secondary-store": "n",
                    "required": False}}
    seq.secondary.update({"s": "x", "n": "5"})
    config, runtime, objs = drive(tmp_path, seq, schema, [
        S(s="x", n=None),
        S(s="4", n=None),
    ])
    assert config == {"s": "x", "n": 5}
    assert keys(runtime, {"s": "x", "n": "5"}) == [
        E("n", "integer", "5", ""),
        E("s", "string", "x", "4"),
        E("n", "integer", "", "40"),
    ]
    assert warnings(objs) == [], objs


def test_interpolated_default_constraint_violation_no_base(tmp_path, seq):
    schema = {"s": {"type": "string", "default": "9", "secondary-store": "s"},
              "n": {"type": "integer", "default": "${s}", "max": "5",
                    "secondary-store": "n", "required": False}}
    seq.secondary.update({"s": "9", "n": "3"})
    config, runtime, objs = drive(tmp_path, seq, schema, [
        S(s="9", n=None),
        S(s="2", n=None),
    ])
    assert keys(runtime, {"s": "9", "n": "3"}) == [
        E("n", "integer", "3", ""),
        E("s", "string", "9", "2"),
        E("n", "integer", "", "2"),
    ]
    assert warnings(objs) == [], objs


def test_interpolated_default_reference_left_out_no_base(tmp_path, seq):
    schema = {"r": {"type": "string", "secondary-store": "r", "required": False},
              "z": {"type": "string", "default": "${r}-a", "secondary-store": "z",
                    "required": False}}
    seq.secondary.update({"z": "pinned"})
    config, runtime, objs = drive(tmp_path, seq, schema, [
        S(z=None),
        S(z=None, r="eu"),
    ])
    assert config == {"z": "pinned"}
    assert keys(runtime, {"z": "pinned"}) == [
        E("z", "string", "pinned", ""),
        E("r", "string", "", "eu"),
        E("z", "string", "", "eu-a"),
    ]
    assert warnings(objs) == [], objs


# ================================================================ §5 left-out dependents


def test_optional_dependents_chain_left_out_and_back(tmp_path, seq):
    schema = {"region": {"type": "string", "secondary-store": "region", "required": False},
              "zone": {"type": "string", "default": "${region}-a", "required": False},
              "az": {"type": "string", "default": "${zone}1", "required": False},
              "k": {"type": "string", "default": "k"}}
    seq.secondary["region"] = "eu"
    config, runtime, objs = drive(tmp_path, seq, schema, [
        S(region=None), S(region="us")])
    assert config == {"region": "eu", "zone": "eu-a", "az": "eu-a1", "k": "k"}
    assert keys(runtime, {"region": "eu", "zone": "eu-a", "az": "eu-a1", "k": "k"}) == [
        E("region", "string", "eu", ""),
        E("zone", "string", "eu-a", ""),
        E("az", "string", "eu-a1", ""),
        E("region", "string", "", "us"),
        E("zone", "string", "", "us-a"),
        E("az", "string", "", "us-a1"),
    ]
    assert warnings(objs) == []


def test_required_dependent_of_left_out_keeps_value_silently(tmp_path, seq):
    schema = {"region": {"type": "string", "secondary-store": "region", "required": False},
              "zone": {"type": "string", "default": "${region}-a"}}
    seq.secondary["region"] = "eu"
    config, runtime, objs = drive(tmp_path, seq, schema, [
        S(region=None), S(region="us")])
    assert config == {"region": "eu", "zone": "eu-a"}
    assert keys(runtime, {"region": "eu", "zone": "eu-a"}) == [
        E("region", "string", "eu", ""),
        E("region", "string", "", "us"),
        E("zone", "string", "eu-a", "us-a"),
    ]
    assert warnings(objs) == [], objs


def test_dependent_with_two_references_waits_for_all(tmp_path, seq):
    schema = {"r": {"type": "string", "secondary-store": "r", "required": False},
              "t": {"type": "string", "secondary-store": "t", "required": False},
              "label": {"type": "string", "default": "${r}/${t}", "required": False}}
    seq.secondary.update({"r": "eu", "t": "gold"})
    config, runtime, _ = drive(tmp_path, seq, schema, [
        S(r=None, t="gold"),
        S(r=None, t=None),
        S(r="us", t=None),
        S(r="us", t="silver"),
    ])
    assert config == {"r": "eu", "t": "gold", "label": "eu/gold"}
    assert keys(runtime, {"r": "eu", "t": "gold", "label": "eu/gold"}) == [
        E("r", "string", "eu", ""),
        E("label", "string", "eu/gold", ""),
        E("t", "string", "gold", ""),
        E("r", "string", "", "us"),
        E("t", "string", "", "silver"),
        E("label", "string", "", "us/silver"),
    ]


# ================================================================ shared keys


def test_shared_key_each_parameter_falls_back_in_document_order(tmp_path, seq):
    schema = {"b": {"type": "string", "default": "bb", "secondary-store": "k"},
              "a": {"type": "integer", "default": "1", "secondary-store": "k"},
              "c": {"type": "string", "default": "7", "secondary-store": "k"}}
    seq.secondary["k"] = "7"
    config, runtime, _ = drive(tmp_path, seq, schema, [S(k=None), S(k=None)])
    assert config == {"b": "7", "a": 7, "c": "7"}
    assert keys(runtime, {"b": "7", "a": "7", "c": "7"}) == [
        E("b", "string", "7", "bb"),
        E("a", "integer", "7", "1"),
    ]


# ================================================================ primary store interplay


def test_primary_update_while_current_applied_to_base(tmp_path, seq):
    schema = {"host": {"type": "string", "default": "localhost",
                       "primary-store": "app/host", "secondary-store": "host"}}
    seq.primary["app/host"] = ("db1", 10)
    seq.secondary["host"] = "pinned"
    config, runtime, _ = drive(tmp_path, seq, schema, [
        P("app/host", "old", 9),
        P("app/host", "db2", 11),
        P("app/host", "db1b", 11),
        S(host=None),
    ], primary=True)
    assert config == {"host": "pinned"}
    assert keys(runtime, {"host": "pinned"}) == [E("host", "string", "pinned", "db2")]


def test_primary_stale_update_while_current_ignored(tmp_path, seq):
    schema = {"host": {"type": "string", "default": "localhost",
                       "primary-store": "app/host", "secondary-store": "host"}}
    seq.primary["app/host"] = ("db1", 10)
    seq.secondary["host"] = "pinned"
    config, runtime, _ = drive(tmp_path, seq, schema, [
        P("app/host", "old", 9),
        P("app/host", "same", 10),
        S(host=None),
    ], primary=True)
    assert keys(runtime, {"host": "pinned"}) == [E("host", "string", "pinned", "db1")]


def test_primary_invalid_update_while_current_not_applied(tmp_path, seq):
    schema = {"n": {"type": "integer", "default": "1", "max": "100",
                    "primary-store": "k/n", "secondary-store": "n"}}
    seq.primary["k/n"] = ("5", 3)
    seq.secondary["n"] = "50"
    config, runtime, _ = drive(tmp_path, seq, schema, [
        P("k/n", "abc", 4),
        P("k/n", "500", 5),
        S(n=None),
    ], primary=True)
    assert config == {"n": 50}
    assert keys(runtime, {"n": "50"}) == [E("n", "integer", "50", "5")]


def test_primary_absent_at_seed_version_to_beat_zero(tmp_path, seq):
    schema = {"host": {"type": "string", "default": "localhost",
                       "primary-store": "app/host", "secondary-store": "host"}}
    seq.secondary["host"] = "pinned"
    config, runtime, _ = drive(tmp_path, seq, schema, [
        P("app/host", "v1", 1),
        S(host=None),
    ], primary=True)
    assert keys(runtime, {"host": "pinned"}) == [E("host", "string", "pinned", "v1")]


def test_primary_update_while_absent_writes_event(tmp_path, seq):
    schema = {"host": {"type": "string", "default": "localhost",
                       "primary-store": "app/host", "secondary-store": "host"}}
    seq.primary["app/host"] = ("db1", 10)
    seq.secondary["host"] = "pinned"
    config, runtime, _ = drive(tmp_path, seq, schema, [
        S(host=None),
        P("app/host", "db2", 11),
        S(host="db2"),
        P("app/host", "db3", 12),
        S(host=None),
    ], primary=True)
    assert keys(runtime, {"host": "pinned"}) == [
        E("host", "string", "pinned", "db1"),
        E("host", "string", "db1", "db2"),
        E("host", "string", "db2", "db3"),
    ]


def test_primary_update_on_left_out_parameter_previous_empty(tmp_path, seq):
    schema = {"region": {"type": "string", "primary-store": "app/region",
                         "secondary-store": "region", "required": False}}
    seq.secondary["region"] = "eu"
    config, runtime, _ = drive(tmp_path, seq, schema, [
        S(region=None),
        P("app/region", "us", 1),
        S(region="eu"),
    ], primary=True)
    assert config == {"region": "eu"}
    assert keys(runtime, {"region": "eu"}) == [
        E("region", "string", "eu", ""),
        E("region", "string", "", "us"),
        E("region", "string", "us", "eu"),
    ]


# ================================================================ §6 situation


SITUATION = {
    "host": {"type": "string", "default": "localhost", "primary-store": "app/host",
             "secondary-store": "host"},
    "dsn": {"type": "string", "default": "pg://${host}", "secondary-store": "dsn"},
    "region": {"type": "string", "secondary-store": "region", "required": False},
    "zone": {"type": "string", "default": "${region}-a", "required": False},
}
SEEDED = {"host": "db1", "dsn": "pg://pinned", "region": "eu", "zone": "eu-a"}


def _situation_steps():
    return [
        S(region="eu", dsn="pg://pinned", host="cache"),
        P("app/host", "old", 9),
        P("app/host", "db2", 11),
        S(region="eu", dsn="pg://pinned", host=None),
        S(region="eu", dsn="pg://pinned", host="db2"),
        S(region="eu", dsn="pg://pinned", host=None),
        S(region="eu", dsn=None, host=None),
        P("app/host", "db3", 12),
        S(region=None, dsn=None, host=None),
        S(region="us", dsn=None, host=None),
    ]


def test_situation_table(tmp_path, seq):
    seq.primary["app/host"] = ("db1", 10)
    seq.secondary.update({"region": "eu", "dsn": "pg://pinned"})
    config, runtime, objs = drive(tmp_path, seq, SITUATION, _situation_steps(),
                                  primary=True)
    assert config == SEEDED
    assert keys(runtime, SEEDED) == [
        E("host", "string", "db1", "cache"),
        E("host", "string", "cache", "db2"),
        E("dsn", "string", "pg://pinned", "pg://db2"),
        E("host", "string", "db2", "db3"),
        E("dsn", "string", "pg://db2", "pg://db3"),
        E("region", "string", "eu", ""),
        E("zone", "string", "eu-a", ""),
        E("region", "string", "", "us"),
        E("zone", "string", "", "us-a"),
    ]
    assert warnings(objs) == [], objs


def test_situation_required_region_keeps_value(tmp_path, seq):
    schema = json.loads(json.dumps(SITUATION))
    del schema["region"]["required"]
    seq.primary["app/host"] = ("db1", 10)
    seq.secondary.update({"region": "eu", "dsn": "pg://pinned"})
    config, runtime, objs = drive(tmp_path, seq, schema, [
        S(region=None, dsn="pg://pinned"),
        S(region=None, dsn="pg://pinned"),
    ], primary=True)
    assert config == SEEDED
    assert keys(runtime, SEEDED) == []
    assert len(warnings(objs)) == 1, objs
    assert len(warnings(objs, "region")) == 1, objs
