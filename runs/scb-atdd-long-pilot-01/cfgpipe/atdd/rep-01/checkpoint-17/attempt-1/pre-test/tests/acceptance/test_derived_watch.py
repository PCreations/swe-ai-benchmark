"""Acceptance tests for cfgpipe checkpoint 14: derived parameters
(interpolated defaults) are recomputed in watch mode, and optional parameters
whose interpolated default references a left-out parameter are left out.

Driven only through `python cfgpipe.py`. Store-backed tests reuse the fake
HTTP stores of earlier checkpoints (127.0.0.1, ephemeral port).

Determinism: primary-only tests script the watch endpoint by cursor and end
with a fatal 500 once the script is exhausted, so all output is final. The
mixed primary/secondary scenario gates every scripted step on the program's
own stdout (a step is only served once the previous expected line has been
written), so the interleaving is fixed.
"""
import json
import subprocess
import sys
import threading
import time

import pytest

from test_watch_secondary import (  # noqa: F401  (fixture re-exported)
    P,
    PROGRAM,
    FakeStores,
    _env,
    _schema_file,
    ev,
    fake,
    key_of,
    lines,
    run,
    split_output,
)

JSON = ["--error-format", "json"]


def primary(url):
    return ["--primary-store", url]


def stderr_objs(stderr):
    out = []
    for l in stderr.splitlines():
        if l.strip():
            out.append(json.loads(l))
    return out


def warnings_naming(stderr, path):
    return [o for o in stderr_objs(stderr)
            if "warning" in o and path in o["warning"]]


def all_warnings(stderr):
    return [o for o in stderr_objs(stderr) if "warning" in o]


def runtime_of(proc):
    assert proc.returncode != 0, "watch script exhaustion must be fatal"
    seed, config, runtime = split_output(lines(proc.stdout))
    return seed, config, [key_of(e) for e in runtime]


def E(path, typ, prev, cur):
    return key_of(ev(path, typ, prev, cur))


# ================================================================ §2 incident


INCIDENT = {
    "db": {"host": {"type": "string", "default": "localhost",
                    "primary-store": "app/host"}},
    "dsn": {"type": "string", "default": "pg://${db.host}/main"},
}


def test_incident_dsn_recomputed(tmp_path, fake):
    fake.primary["app/host"] = ("db1", 10)
    fake.watch_script[0] = [{"key": "app/host", "value": "db2", "version": 11}]
    proc = run(tmp_path, INCIDENT, flags=primary(fake.url) + ["--watch"])
    seed, config, runtime = runtime_of(proc)
    assert config == {"db": {"host": "db1"}, "dsn": "pg://db1/main"}
    assert runtime == [
        E("db.host", "string", "db1", "db2"),
        E("dsn", "string", "pg://db1/main", "pg://db2/main"),
    ]


def test_incident_raw_lines(tmp_path, fake):
    fake.primary["app/host"] = ("db1", 10)
    fake.watch_script[0] = [{"key": "app/host", "value": "db2", "version": 11}]
    proc = run(tmp_path, INCIDENT, flags=primary(fake.url) + ["--watch"])
    assert proc.returncode != 0
    raw = [l for l in proc.stdout.split("\n") if l != ""]
    assert [json.loads(l) for l in raw[-2:]] == [
        {"path": "db.host", "type": "string", "previous": "db1", "current": "db2"},
        {"path": "dsn", "type": "string", "previous": "pg://db1/main",
         "current": "pg://db2/main"},
    ]


def test_repeated_changes_recompute_each_time(tmp_path, fake):
    fake.primary["app/host"] = ("db1", 10)
    fake.watch_script[0] = [{"key": "app/host", "value": "db2", "version": 11}]
    fake.watch_script[1] = [{"key": "app/host", "value": "db2", "version": 12}]
    fake.watch_script[2] = [{"key": "app/host", "value": "db3", "version": 13}]
    proc = run(tmp_path, INCIDENT, flags=primary(fake.url) + ["--watch"])
    _, _, runtime = runtime_of(proc)
    assert runtime == [
        E("db.host", "string", "db1", "db2"),
        E("dsn", "string", "pg://db1/main", "pg://db2/main"),
        E("db.host", "string", "db2", "db3"),
        E("dsn", "string", "pg://db2/main", "pg://db3/main"),
    ]


def test_stale_update_no_recompute(tmp_path, fake):
    fake.primary["app/host"] = ("db1", 10)
    fake.watch_script[0] = [{"key": "app/host", "value": "old", "version": 9}]
    proc = run(tmp_path, INCIDENT, flags=primary(fake.url) + ["--watch"])
    _, _, runtime = runtime_of(proc)
    assert runtime == []


def test_rejected_update_no_recompute(tmp_path, fake):
    schema = {"n": {"type": "integer", "default": "1", "primary-store": "k/n"},
              "d": {"type": "string", "default": "v${n}"}}
    fake.watch_script[0] = [{"key": "k/n", "value": "garbage", "version": 2}]
    fake.watch_script[1] = [{"key": "k/n", "value": "+07", "version": 3}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"] + JSON)
    _, config, runtime = runtime_of(proc)
    assert config == {"n": 1, "d": "v1"}
    assert runtime == [E("n", "integer", "1", "7"), E("d", "string", "v1", "v7")]


# ================================================================ representation


def test_reference_uses_new_string_representation(tmp_path, fake):
    schema = {"p": {"type": "port", "default": "80", "primary-store": "k/p"},
              "f": {"type": "float", "default": "1", "primary-store": "k/f"},
              "u": {"type": "string", "default": "${p}|${f}"}}
    fake.watch_script[0] = [{"key": "k/p", "value": "0443", "version": 1}]
    fake.watch_script[1] = [{"key": "k/f", "value": "2.5", "version": 1}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    _, config, runtime = runtime_of(proc)
    assert config == {"p": "80", "f": 1.0, "u": "80|1.000000"}
    assert runtime == [
        E("p", "port", "80", "443"),
        E("u", "string", "80|1.000000", "443|1.000000"),
        E("f", "float", "1.000000", "2.500000"),
        E("u", "string", "443|1.000000", "443|2.500000"),
    ]


def test_dependent_parsed_for_its_type(tmp_path, fake):
    schema = {"n": {"type": "string", "default": "9", "primary-store": "k/n"},
              "t": {"type": "duration", "default": "${n}0s"}}
    fake.watch_script[0] = [{"key": "k/n", "value": "12", "version": 1}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    _, config, runtime = runtime_of(proc)
    assert config == {"n": "9", "t": "1m30s"}
    assert runtime == [E("n", "string", "9", "12"), E("t", "duration", "1m30s", "2m")]


def test_unchanged_representation_no_event(tmp_path, fake):
    schema = {"n": {"type": "string", "default": "5", "primary-store": "k/n"},
              "i": {"type": "integer", "default": "${n}"}}
    fake.watch_script[0] = [{"key": "k/n", "value": "005", "version": 1}]
    fake.watch_script[1] = [{"key": "k/n", "value": "6", "version": 2}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"] + JSON)
    _, _, runtime = runtime_of(proc)
    assert runtime == [
        E("n", "string", "5", "005"),
        E("n", "string", "005", "6"),
        E("i", "integer", "5", "6"),
    ]
    assert all_warnings(proc.stderr) == []


# ================================================================ chains and order


def test_chain_events_in_document_order(tmp_path, fake):
    # c references b which references a; c comes first in the document
    schema = {"c": {"type": "string", "default": "${b}-c"},
              "a": {"type": "string", "default": "a0", "primary-store": "k/a"},
              "b": {"type": "string", "default": "${a}-b"},
              "z": {"type": "string", "default": "z"}}
    fake.watch_script[0] = [{"key": "k/a", "value": "a1", "version": 1}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    _, config, runtime = runtime_of(proc)
    assert config == {"c": "a0-b-c", "a": "a0", "b": "a0-b", "z": "z"}
    assert runtime == [
        E("a", "string", "a0", "a1"),
        E("c", "string", "a0-b-c", "a1-b-c"),
        E("b", "string", "a0-b", "a1-b"),
    ]


def test_only_dependents_of_changed_param(tmp_path, fake):
    schema = {"a": {"type": "string", "default": "a0", "primary-store": "k/a"},
              "b": {"type": "string", "default": "b0", "primary-store": "k/b"},
              "da": {"type": "string", "default": "${a}!"},
              "db": {"type": "string", "default": "${b}!"},
              "dab": {"type": "string", "default": "${a}${b}"}}
    fake.watch_script[0] = [{"key": "k/b", "value": "b1", "version": 1}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    _, _, runtime = runtime_of(proc)
    assert runtime == [
        E("b", "string", "b0", "b1"),
        E("db", "string", "b0!", "b1!"),
        E("dab", "string", "a0b0", "a0b1"),
    ]


def test_dependent_events_directly_follow_trigger(tmp_path, fake):
    schema = {"a": {"type": "string", "default": "a0", "primary-store": "k/a"},
              "b": {"type": "string", "default": "b0", "primary-store": "k/b"},
              "da": {"type": "string", "default": "${a}!"},
              "db": {"type": "string", "default": "${b}!"}}
    fake.watch_script[0] = [{"key": "k/a", "value": "a1", "version": 1},
                            {"key": "k/b", "value": "b1", "version": 1}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    _, _, runtime = runtime_of(proc)
    assert len(runtime) == 4, runtime
    ia = runtime.index(E("a", "string", "a0", "a1"))
    ib = runtime.index(E("b", "string", "b0", "b1"))
    assert runtime[ia + 1] == E("da", "string", "a0!", "a1!")
    assert runtime[ib + 1] == E("db", "string", "b0!", "b1!")


def test_diamond_dependent_single_event(tmp_path, fake):
    schema = {"a": {"type": "string", "default": "x", "primary-store": "k/a"},
              "l": {"type": "string", "default": "${a}L"},
              "r": {"type": "string", "default": "${a}R"},
              "top": {"type": "string", "default": "${l}+${r}"}}
    fake.watch_script[0] = [{"key": "k/a", "value": "y", "version": 1}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    _, _, runtime = runtime_of(proc)
    assert runtime == [
        E("a", "string", "x", "y"),
        E("l", "string", "xL", "yL"),
        E("r", "string", "xR", "yR"),
        E("top", "string", "xL+xR", "yL+yR"),
    ]


def test_dependent_in_group_composed_path(tmp_path, fake):
    schema = {"g": {"h": {"type": "string", "default": "h0", "primary-store": "k/h"},
                    "inner": {"url": {"type": "string", "default": "x://${g.h}"}}}}
    fake.watch_script[0] = [{"key": "k/h", "value": "h1", "version": 1}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    _, _, runtime = runtime_of(proc)
    assert runtime == [E("g.h", "string", "h0", "h1"),
                       E("g.inner.url", "string", "x://h0", "x://h1")]


# ================================================================ not derived


def test_default_losing_at_seed_never_touched(tmp_path, fake):
    schema = {"a": {"type": "string", "default": "a0", "primary-store": "k/a"},
              "e": {"type": "string", "default": "${a}-e", "env": P + "E"},
              "plain": {"type": "string", "default": "${a}-p"}}
    fake.watch_script[0] = [{"key": "k/a", "value": "a1", "version": 1}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"],
               env={P + "E": "fixed"})
    _, config, runtime = runtime_of(proc)
    assert config == {"a": "a0", "e": "fixed", "plain": "a0-p"}
    assert runtime == [E("a", "string", "a0", "a1"), E("plain", "string", "a0-p", "a1-p")]


def test_derived_stops_after_own_store_event(tmp_path, fake):
    schema = {"a": {"type": "string", "default": "a0", "primary-store": "k/a"},
              "d": {"type": "string", "default": "${a}-d", "primary-store": "k/d"},
              "dd": {"type": "string", "default": "${d}+"}}
    fake.watch_script[0] = [{"key": "k/a", "value": "a1", "version": 1}]
    fake.watch_script[1] = [{"key": "k/d", "value": "own", "version": 1}]
    fake.watch_script[2] = [{"key": "k/a", "value": "a2", "version": 2}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    _, config, runtime = runtime_of(proc)
    assert config == {"a": "a0", "d": "a0-d", "dd": "a0-d+"}
    assert runtime == [
        E("a", "string", "a0", "a1"),
        E("d", "string", "a0-d", "a1-d"),
        E("dd", "string", "a0-d+", "a1-d+"),
        E("d", "string", "a1-d", "own"),
        E("dd", "string", "a1-d+", "own+"),
        E("a", "string", "a1", "a2"),
    ]


def test_store_winner_at_seed_not_derived(tmp_path, fake):
    fake.primary["k/a"] = ("a0", 1)
    fake.primary["k/d"] = ("stored", 1)
    schema = {"a": {"type": "string", "default": "x", "primary-store": "k/a"},
              "d": {"type": "string", "default": "${a}-d", "primary-store": "k/d"}}
    fake.watch_script[0] = [{"key": "k/a", "value": "a1", "version": 2}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    _, config, runtime = runtime_of(proc)
    assert config == {"a": "a0", "d": "stored"}
    assert runtime == [E("a", "string", "a0", "a1")]


# ================================================================ skipped recompute


def test_constraint_violation_skipped_with_warning(tmp_path, fake):
    schema = {"n": {"type": "string", "default": "30", "primary-store": "k/n"},
              "w": {"type": "duration", "default": "${n}s", "max": "1m"},
              "ww": {"type": "string", "default": "<${w}>"}}
    fake.watch_script[0] = [{"key": "k/n", "value": "90", "version": 1}]
    fake.watch_script[1] = [{"key": "k/n", "value": "45", "version": 2}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"] + JSON)
    _, config, runtime = runtime_of(proc)
    assert config == {"n": "30", "w": "30s", "ww": "<30s>"}
    assert runtime == [
        E("n", "string", "30", "90"),
        E("n", "string", "90", "45"),
        E("w", "duration", "30s", "45s"),
        E("ww", "string", "<30s>", "<45s>"),
    ]
    assert len(warnings_naming(proc.stderr, "w")) == 1, proc.stderr
    assert len(all_warnings(proc.stderr)) == 1, proc.stderr


def test_parse_failure_skipped_with_warning_text_format(tmp_path, fake):
    schema = {"g": {"n": {"type": "string", "default": "1", "primary-store": "k/n"},
                    "cnt": {"type": "integer", "default": "${g.n}0"}}}
    fake.watch_script[0] = [{"key": "k/n", "value": "x", "version": 1}]
    fake.watch_script[1] = [{"key": "k/n", "value": "2", "version": 2}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    _, config, runtime = runtime_of(proc)
    assert config == {"g": {"n": "1", "cnt": 10}}
    assert runtime == [
        E("g.n", "string", "1", "x"),
        E("g.n", "string", "x", "2"),
        E("g.cnt", "integer", "10", "20"),
    ]
    warn = [l for l in proc.stderr.splitlines() if "warning" in l and "g.cnt" in l]
    assert len(warn) == 1, proc.stderr


def test_skipped_dependent_feeds_kept_value_downstream(tmp_path, fake):
    schema = {"n": {"type": "string", "default": "1", "primary-store": "k/n"},
              "m": {"type": "string", "default": "m0", "primary-store": "k/m"},
              "i": {"type": "integer", "default": "${n}", "max": "50"},
              "s": {"type": "string", "default": "${i}/${n}/${m}"}}
    fake.watch_script[0] = [{"key": "k/n", "value": "99", "version": 1}]
    fake.watch_script[1] = [{"key": "k/m", "value": "m1", "version": 1}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"] + JSON)
    _, _, runtime = runtime_of(proc)
    assert runtime == [
        E("n", "string", "1", "99"),
        E("s", "string", "1/1/m0", "1/99/m0"),
        E("m", "string", "m0", "m1"),
        E("s", "string", "1/99/m0", "1/99/m1"),
    ]
    assert len(warnings_naming(proc.stderr, "i")) == 1, proc.stderr


def test_skip_keeps_monitoring(tmp_path, fake):
    schema = {"n": {"type": "string", "default": "1", "primary-store": "k/n"},
              "i": {"type": "integer", "default": "${n}"}}
    fake.watch_script[0] = [{"key": "k/n", "value": "a", "version": 1}]
    fake.watch_script[1] = [{"key": "k/n", "value": "b", "version": 2}]
    fake.watch_script[2] = [{"key": "k/n", "value": "3", "version": 3}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"] + JSON)
    _, _, runtime = runtime_of(proc)
    assert runtime == [
        E("n", "string", "1", "a"),
        E("n", "string", "a", "b"),
        E("n", "string", "b", "3"),
        E("i", "integer", "1", "3"),
    ]
    assert len(warnings_naming(proc.stderr, "i")) == 2, proc.stderr
    cursors = [q.get("cursor") for q in fake.watch_requests()]
    assert ["3"] in cursors


# ================================================================ §4 left out


def test_optional_referencing_left_out_reference_left_out(tmp_path):
    schema = {"zone": {"type": "string", "default": "${region}-a", "required": False},
              "region": {"type": "string", "env": P + "REGION", "required": False},
              "k": {"type": "string", "default": "k"}}
    proc = run(tmp_path, schema)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"k": "k"}


def test_left_out_via_optional_flag(tmp_path):
    schema = {"zone": {"type": "string", "default": "${region}-a"},
              "region": {"type": "string", "env": P + "REGION", "required": False}}
    proc = run(tmp_path, schema, flags=["--optional", "zone"])
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {}


def test_left_out_via_allow_unresolved(tmp_path):
    schema = {"region": {"type": "string", "env": P + "REGION"},
              "zone": {"type": "string", "default": "${region}-a"},
              "k": {"type": "integer", "default": "1"}}
    proc = run(tmp_path, schema, flags=["--allow-unresolved"])
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"k": 1}


def test_left_out_propagates_to_optional_referencers(tmp_path):
    schema = {"region": {"type": "string", "env": P + "REGION", "required": False},
              "zone": {"type": "string", "default": "${region}-a", "required": False},
              "az": {"type": "string", "default": "${zone}1", "required": False},
              "k": {"type": "string", "default": "k"}}
    proc = run(tmp_path, schema)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"k": "k"}


def test_required_referencer_of_left_out_optional_derived_unresolved(tmp_path):
    schema = {"region": {"type": "string", "env": P + "REGION", "required": False},
              "zone": {"type": "string", "default": "${region}-a", "required": False},
              "az": {"type": "string", "default": "${zone}1"}}
    proc = run(tmp_path, schema, flags=JSON)
    assert proc.returncode == 4, proc.stderr
    assert proc.stdout.strip() == ""
    errs = [o for o in stderr_objs(proc.stderr) if "code" in o]
    assert len(errs) == 1 and errs[0]["code"] == "UNRESOLVED", proc.stderr
    assert "az" in errs[0]["paths"]


def test_required_referencer_still_unresolved(tmp_path):
    schema = {"zone": {"type": "string", "default": "${region}-a"},
              "region": {"type": "string", "env": P + "REGION", "required": False}}
    proc = run(tmp_path, schema, flags=JSON + ["--require", "zone"])
    assert proc.returncode == 4
    errs = [o for o in stderr_objs(proc.stderr) if "code" in o]
    assert errs[0]["code"] == "UNRESOLVED" and errs[0]["paths"] == ["zone", "region"]


def test_left_out_derived_resolves_when_reference_present(tmp_path):
    schema = {"zone": {"type": "string", "default": "${region}-a", "required": False},
              "region": {"type": "string", "env": P + "REGION", "required": False}}
    proc = run(tmp_path, schema, env={P + "REGION": "eu"})
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"zone": "eu-a", "region": "eu"}


def test_left_out_derived_explain(tmp_path):
    schema = {"zone": {"type": "string", "default": "${region}-a", "required": False},
              "region": {"type": "string", "env": P + "REGION", "required": False}}
    proc = run(tmp_path, schema, flags=["--explain"])
    assert proc.returncode == 0, proc.stderr
    rep = json.loads(proc.stdout)
    z = rep["zone"]
    assert z["source"] is None and z["value"] is None
    assert z["provided"] == [] and z["values"] == {}
    assert z["type"] == "string"


def test_left_out_derived_flat_and_prune(tmp_path):
    schema = {"region": {"type": "string", "env": P + "REGION", "required": False},
              "g": {"zone": {"type": "string", "default": "${region}-a",
                             "required": False}},
              "k": {"type": "string", "default": "k"}}
    proc = run(tmp_path, schema, flags=["--prune-empty-groups"])
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"k": "k"}


def test_watch_left_out_derived_no_seed_event_then_first_value(tmp_path, fake):
    schema = {"zone": {"type": "string", "default": "${region}-a", "required": False},
              "region": {"type": "string", "primary-store": "k/r", "required": False},
              "k": {"type": "string", "default": "k"}}
    fake.watch_script[0] = [{"key": "k/r", "value": "eu", "version": 1}]
    fake.watch_script[1] = [{"key": "k/r", "value": "us", "version": 2}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    seed, config, runtime = runtime_of(proc)
    assert [key_of(e) for e in seed] == [E("k", "string", "", "k")]
    assert config == {"k": "k"}
    assert runtime == [
        E("region", "string", "", "eu"),
        E("zone", "string", "", "eu-a"),
        E("region", "string", "eu", "us"),
        E("zone", "string", "eu-a", "us-a"),
    ]


def test_watch_left_out_chain_first_values(tmp_path, fake):
    schema = {"az": {"type": "string", "default": "${zone}1", "required": False},
              "zone": {"type": "string", "default": "${region}-a", "required": False},
              "region": {"type": "string", "primary-store": "k/r", "required": False}}
    fake.watch_script[0] = [{"key": "k/r", "value": "eu", "version": 1}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    seed, config, runtime = runtime_of(proc)
    assert seed == [] and config == {}
    assert runtime == [
        E("region", "string", "", "eu"),
        E("az", "string", "", "eu-a1"),
        E("zone", "string", "", "eu-a"),
    ]


def test_watch_partial_references_no_value_no_warning(tmp_path, fake):
    schema = {"label": {"type": "string", "default": "${r}/${t}", "required": False},
              "r": {"type": "string", "primary-store": "k/r", "required": False},
              "t": {"type": "string", "primary-store": "k/t", "required": False}}
    fake.watch_script[0] = [{"key": "k/r", "value": "eu", "version": 1}]
    fake.watch_script[1] = [{"key": "k/t", "value": "gold", "version": 1}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"] + JSON)
    _, _, runtime = runtime_of(proc)
    assert runtime == [
        E("r", "string", "", "eu"),
        E("t", "string", "", "gold"),
        E("label", "string", "", "eu/gold"),
    ]
    assert all_warnings(proc.stderr) == []


def test_watch_left_out_first_value_invalid_stays_left_out(tmp_path, fake):
    schema = {"n": {"type": "string", "primary-store": "k/n", "required": False},
              "i": {"type": "integer", "default": "${n}", "required": False}}
    fake.watch_script[0] = [{"key": "k/n", "value": "abc", "version": 1}]
    fake.watch_script[1] = [{"key": "k/n", "value": "7", "version": 2}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"] + JSON)
    _, _, runtime = runtime_of(proc)
    assert runtime == [
        E("n", "string", "", "abc"),
        E("n", "string", "abc", "7"),
        E("i", "integer", "", "7"),
    ]
    assert len(warnings_naming(proc.stderr, "i")) == 1, proc.stderr


# ================================================================ §5 situation


class GatedStores(FakeStores):
    """Watch cursors and secondary batch answers depend on the program's own
    output so far, which fixes the interleaving of the two stores."""

    def __init__(self):
        super().__init__()
        self.gates = {}  # cursor -> callable
        self.batch_fn = lambda: {}
        self.seen = lambda pred: False

    def _get(self, path, query):
        if path == "/v1/primary/watch":
            try:
                cursor = int(query.get("cursor", [""])[0])
            except ValueError:
                cursor = None
            gate = self.gates.get(cursor)
            if gate is not None:
                deadline = time.monotonic() + 25
                while not gate():
                    if time.monotonic() > deadline:
                        return 500, json.dumps({"error": "gate timeout"})
                    time.sleep(0.05)
        return super()._get(path, query)

    def _post(self, path, body):
        if path == "/v1/secondary/batch-read":
            self.batch_script = [self.batch_fn()]
        return super()._post(path, body)


class LiveRun:
    def __init__(self, tmp_path, schema, flags, env):
        path = _schema_file(tmp_path, schema)
        self.proc = subprocess.Popen(
            [sys.executable, str(PROGRAM), *flags, str(path)],
            cwd=str(tmp_path), env=_env(env), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.out = []
        self.err = []
        self.lock = threading.Lock()
        self.t1 = threading.Thread(target=self._pump, args=(self.proc.stdout, self.out),
                                   daemon=True)
        self.t2 = threading.Thread(target=self._pump, args=(self.proc.stderr, self.err),
                                   daemon=True)
        self.t1.start()
        self.t2.start()

    def _pump(self, stream, sink):
        for line in stream:
            with self.lock:
                sink.append(line)

    def has_event(self, path, current):
        with self.lock:
            snapshot = list(self.out)
        for l in snapshot:
            try:
                o = json.loads(l)
            except ValueError:
                continue
            if isinstance(o, dict) and o.get("path") == path and o.get("current") == current:
                return True
        return False

    def finish(self, timeout=45):
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=10)
        self.t1.join(timeout=10)
        self.t2.join(timeout=10)
        return "".join(self.out), "".join(self.err)


SITUATION = {
    "label": {"type": "string", "default": "${region}/${tier}/${unit}"},
    "region": {"type": "string", "primary-store": "app/region"},
    "tier": {"type": "string", "secondary-store": "tier"},
    "wait": {"type": "duration", "default": "${count}${unit}", "max": "1m"},
    "count": {"type": "string", "primary-store": "app/count"},
    "unit": {"type": "string", "default": "s"},
    "tag": {"type": "string", "default": "${unit}", "env": "TAG"},
}


@pytest.fixture
def gated():
    s = GatedStores()
    try:
        yield s
    finally:
        s.close()


def test_situation_table(tmp_path, gated):
    flags = ["--primary-store", gated.url, "--secondary-store", gated.url,
             "--secondary-store-poll-interval", "1s", "--allow-unresolved",
             "--watch"] + JSON
    live = {}

    def seen(path, current):
        return "run" in live and live["run"].has_event(path, current)

    gated.batch_fn = lambda: ({"tier": ("ok", "gold")} if seen("region", "eu") else {})
    gated.gates = {
        1: lambda: seen("label", "eu/gold/s"),
        2: lambda: seen("wait", "30s"),
        3: lambda: seen("count", "90"),
        4: lambda: seen("count", "x"),
        5: lambda: seen("wait", "45s"),
        6: lambda: seen("label", "us/gold/s"),
    }
    gated.watch_script[0] = [{"key": "app/region", "value": "eu", "version": 1}]
    gated.watch_script[1] = [{"key": "app/count", "value": "30", "version": 1}]
    gated.watch_script[2] = [{"key": "app/count", "value": "90", "version": 2}]
    gated.watch_script[3] = [{"key": "app/count", "value": "x", "version": 3}]
    gated.watch_script[4] = [{"key": "app/count", "value": "45", "version": 4}]
    gated.watch_script[5] = [{"key": "app/region", "value": "us", "version": 2}]
    # cursor 6 is gated on the last expected line, then not scripted -> 500 -> fatal
    live["run"] = LiveRun(tmp_path, SITUATION, flags, {"TAG": "t"})
    out, err = live["run"].finish()
    seed, config, runtime = split_output(lines(out))
    assert sorted(key_of(e) for e in seed) == sorted([
        E("unit", "string", "", "s"), E("tag", "string", "", "t")]), err
    assert config == {"unit": "s", "tag": "t"}
    assert [key_of(e) for e in runtime] == [
        E("region", "string", "", "eu"),
        E("tier", "string", "", "gold"),
        E("label", "string", "", "eu/gold/s"),
        E("count", "string", "", "30"),
        E("wait", "duration", "", "30s"),
        E("count", "string", "30", "90"),
        E("count", "string", "90", "x"),
        E("count", "string", "x", "45"),
        E("wait", "duration", "30s", "45s"),
        E("region", "string", "eu", "us"),
        E("label", "string", "eu/gold/s", "us/gold/s"),
    ], err
    objs = stderr_objs(err)
    warns = [o for o in objs if "warning" in o]
    assert len(warns) == 2, err
    assert all("wait" in o["warning"] for o in warns), err
    assert not any("label" in o["warning"] for o in warns), err
