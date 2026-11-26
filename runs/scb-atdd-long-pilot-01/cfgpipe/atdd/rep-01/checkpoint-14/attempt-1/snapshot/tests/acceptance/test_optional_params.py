"""Acceptance tests for cfgpipe: optional parameters (`required`,
`deprecated`, --allow-unresolved, --optional, --require,
--prune-empty-groups). Driven only through `python cfgpipe.py`.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from test_watch_secondary import (  # noqa: F401
    FakeStores, Watcher, ev, fake, key_of, lines, split_output, watchers,
    assert_same_events,
)

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "cfgpipe.py"
TIMEOUT = 30
P = "CFGPIPE_AT11_"


# ---------------------------------------------------------------- helpers


def _env(env):
    base = {k: v for k, v in os.environ.items() if not k.startswith(P)}
    if env:
        base.update(env)
    return base


def run(tmp_path, schema, flags=(), args=(), env=None):
    path = tmp_path / "schema.json"
    path.write_text(json.dumps(schema))
    return subprocess.run(
        [sys.executable, str(PROGRAM), *flags, str(path), *args],
        cwd=str(tmp_path), env=_env(env), capture_output=True, text=True,
        timeout=TIMEOUT, stdin=subprocess.DEVNULL,
    )


def run_raw(tmp_path, argv, env=None):
    return subprocess.run(
        [sys.executable, str(PROGRAM), *argv],
        cwd=str(tmp_path), env=_env(env), capture_output=True, text=True,
        timeout=TIMEOUT, stdin=subprocess.DEVNULL,
    )


def ok(proc):
    assert proc.returncode == 0, f"exit={proc.returncode} stderr={proc.stderr!r}"
    return json.loads(proc.stdout)


def fails(proc):
    assert proc.returncode != 0, f"expected failure, stdout={proc.stdout!r}"
    assert proc.stdout.strip() == "", f"stdout must be empty on failure: {proc.stdout!r}"
    assert proc.stderr.strip() != "", "expected an error message on stderr"
    return proc.stderr


def dep_lines(stderr, *parts):
    return [l for l in stderr.splitlines() if all(p in l for p in parts)]


def primary(url):
    return ["--primary-store", url]


def secondary(url):
    return ["--secondary-store", url]


EX_SCHEMA = {
    "name": {"type": "string", "default": "app", "env": P + "OLD_NAME",
             "deprecated": "use APP_NAME"},
    "db": {
        "user": {"type": "string", "env": P + "DB_USER", "required": False},
        "pass": {"type": "redacted", "env": P + "DB_PASS", "required": False},
    },
    "token": {"type": "string", "env": P + "TOKEN"},
}
EX_ENV = {P + "OLD_NAME": "svc", P + "TOKEN": "t"}


# ================================================================ spec examples


def test_example_default_run(tmp_path):
    proc = run(tmp_path, EX_SCHEMA, env=EX_ENV)
    assert ok(proc) == {"name": "svc", "db": {}, "token": "t"}
    assert len(dep_lines(proc.stderr, "name", "use APP_NAME")) == 1, proc.stderr
    assert len(dep_lines(proc.stderr, "use APP_NAME")) == 1, proc.stderr


def test_example_prune_empty_groups(tmp_path):
    proc = run(tmp_path, EX_SCHEMA, flags=["--prune-empty-groups"], env=EX_ENV)
    assert ok(proc) == {"name": "svc", "token": "t"}


def test_example_require_group(tmp_path):
    err = fails(run(tmp_path, EX_SCHEMA, flags=["--require", "db"], env=EX_ENV))
    assert "db.user" in err and "db.pass" in err, err


def test_example_allow_unresolved_with_require(tmp_path):
    err = fails(run(tmp_path, EX_SCHEMA,
                    flags=["--allow-unresolved", "--require", "db.user"], env=EX_ENV))
    assert "db.user" in err, err
    assert "db.pass" not in err, err


def test_example_optional_token(tmp_path):
    proc = run(tmp_path, EX_SCHEMA, flags=["--optional", "token"],
               env={P + "OLD_NAME": "svc"})
    assert ok(proc) == {"name": "svc", "db": {}}


# ================================================================ declaration fields


def test_required_true_explicit_still_fails(tmp_path):
    schema = {"zeta_req": {"type": "string", "env": P + "Z", "required": True}}
    err = fails(run(tmp_path, schema))
    assert "zeta_req" in err, err


def test_optional_resolved_value_is_output(tmp_path):
    schema = {"g": {"opt": {"type": "integer", "env": P + "O", "required": False}}}
    assert ok(run(tmp_path, schema, env={P + "O": "+07"})) == {"g": {"opt": 7}}


def test_optional_with_default_uses_default(tmp_path):
    schema = {"opt": {"type": "string", "default": "d", "required": False}}
    assert ok(run(tmp_path, schema)) == {"opt": "d"}


def test_all_left_out_root_written(tmp_path):
    schema = {"a": {"type": "string", "env": P + "A", "required": False}}
    assert ok(run(tmp_path, schema)) == {}
    assert ok(run(tmp_path, schema, flags=["--prune-empty-groups"])) == {}


@pytest.mark.parametrize("field,value", [
    ("required", "false"),
    ("required", 0),
    ("required", None),
    ("required", ["x"]),
    ("deprecated", 5),
    ("deprecated", True),
    ("deprecated", ["msg"]),
])
def test_field_wrong_type_is_schema_error(tmp_path, field, value):
    schema = {"grp_q": {"leaf_q": {"type": "string", "default": "x", field: value}}}
    err = fails(run(tmp_path, schema))
    assert "grp_q.leaf_q" in err, err


@pytest.mark.parametrize("field,value", [
    ("required", False),
    ("required", True),
    ("deprecated", "old"),
])
def test_group_with_field_is_schema_error(tmp_path, field, value):
    schema = {"grp_w": {field: value, "leaf": {"type": "string", "default": "x"}}}
    err = fails(run(tmp_path, schema))
    assert "grp_w" in err, err


def test_group_member_named_required_is_parameter(tmp_path):
    schema = {"g": {"required": {"type": "string", "default": "x"},
                    "deprecated": {"type": "string", "default": "y"}}}
    assert ok(run(tmp_path, schema)) == {"g": {"required": "x", "deprecated": "y"}}


# ================================================================ left-out semantics


def test_error_lists_required_only(tmp_path):
    schema = {
        "alpha_r": {"type": "string", "env": P + "A"},
        "g": {"beta_r": {"type": "string", "env": P + "B"},
              "gamma_o": {"type": "string", "env": P + "C", "required": False}},
    }
    err = fails(run(tmp_path, schema))
    assert "alpha_r" in err and "g.beta_r" in err, err
    assert "gamma_o" not in err, err


def test_optional_parse_failure_is_fatal(tmp_path):
    schema = {"num_o": {"type": "integer", "env": P + "N", "required": False}}
    err = fails(run(tmp_path, schema, env={P + "N": "abc"}))
    assert "num_o" in err, err


def test_optional_constraint_violation_is_fatal(tmp_path):
    schema = {"num_o": {"type": "integer", "env": P + "N", "required": False,
                        "min": "1", "max": "5"}}
    err = fails(run(tmp_path, schema, env={P + "N": "9"}))
    assert "num_o" in err, err


def test_optional_parse_failure_fatal_with_allow_unresolved(tmp_path):
    schema = {"num_o": {"type": "integer", "env": P + "N"}}
    fails(run(tmp_path, schema, flags=["--allow-unresolved"], env={P + "N": "x"}))


def test_optional_left_out_with_store_miss(tmp_path, fake):
    schema = {"s": {"type": "string", "primary-store": "k/s", "required": False},
              "t": {"type": "string", "secondary-store": "k_t", "required": False},
              "u": {"type": "string", "default": "u"}}
    proc = run(tmp_path, schema, flags=primary(fake.url) + secondary(fake.url))
    assert ok(proc) == {"u": "u"}


def test_flat_format_omits_left_out(tmp_path):
    proc = run(tmp_path, EX_SCHEMA, flags=["--format", "flat"], env=EX_ENV)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"name": "svc", "token": "t"}


def test_flat_format_unaffected_by_prune(tmp_path):
    proc = run(tmp_path, EX_SCHEMA, flags=["--format", "flat", "--prune-empty-groups"],
               env=EX_ENV)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"name": "svc", "token": "t"}


def test_env_format_omits_left_out(tmp_path):
    proc = run(tmp_path, EX_SCHEMA, flags=["--format", "env"], env=EX_ENV)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == "NAME=svc\nTOKEN=t\n"


def test_env_format_may_be_empty(tmp_path):
    schema = {"a": {"type": "string", "env": P + "A", "required": False}}
    proc = run(tmp_path, schema, flags=["--format", "env"])
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == ""


def test_output_file_with_left_out(tmp_path):
    proc = run(tmp_path, EX_SCHEMA,
               flags=["--output", "out.json", "--prune-empty-groups"], env=EX_ENV)
    assert proc.returncode == 0, proc.stderr
    assert json.loads((tmp_path / "out.json").read_text()) == {"name": "svc", "token": "t"}


NESTED = {
    "a": {"b": {"x": {"type": "string", "env": P + "X", "required": False}}},
    "c": {
        "d": {"y": {"type": "string", "env": P + "Y", "required": False}},
        "z": {"type": "string", "default": "zz"},
    },
    "e": {"f": {"w": {"type": "string", "env": P + "W", "required": False}}},
}


def test_nested_empty_groups_kept_without_prune(tmp_path):
    data = ok(run(tmp_path, NESTED, env={P + "W": "ww"}))
    assert data == {"a": {"b": {}}, "c": {"d": {}, "z": "zz"}, "e": {"f": {"w": "ww"}}}


def test_nested_empty_groups_pruned(tmp_path):
    data = ok(run(tmp_path, NESTED, flags=["--prune-empty-groups"], env={P + "W": "ww"}))
    assert data == {"c": {"z": "zz"}, "e": {"f": {"w": "ww"}}}


# ================================================================ selection flags


def test_allow_unresolved_makes_all_optional(tmp_path):
    schema = {"a": {"type": "string", "env": P + "A"},
              "g": {"b": {"type": "integer", "env": P + "B"},
                    "c": {"type": "string", "default": "c"}}}
    assert ok(run(tmp_path, schema, flags=["--allow-unresolved"])) == {"g": {"c": "c"}}


def test_require_overrides_required_false(tmp_path):
    schema = {"opt_x": {"type": "string", "env": P + "A", "required": False}}
    err = fails(run(tmp_path, schema, flags=["--require", "opt_x"]))
    assert "opt_x" in err, err


def test_optional_overrides_required_true(tmp_path):
    schema = {"r": {"type": "string", "env": P + "A", "required": True},
              "k": {"type": "string", "default": "k"}}
    assert ok(run(tmp_path, schema, flags=["--optional", "r"])) == {"k": "k"}


def test_require_beats_optional_same_path(tmp_path):
    schema = {"r_one": {"type": "string", "env": P + "A"}}
    err = fails(run(tmp_path, schema, flags=["--optional", "r_one", "--require", "r_one"]))
    assert "r_one" in err, err
    err = fails(run(tmp_path, schema, flags=["--require", "r_one", "--optional", "r_one"]))
    assert "r_one" in err, err


def test_require_child_inside_optional_group(tmp_path):
    schema = {"grp": {"m_one": {"type": "string", "env": P + "A"},
                      "m_two": {"type": "string", "env": P + "B"}}}
    err = fails(run(tmp_path, schema, flags=["--optional", "grp", "--require", "grp.m_two"]))
    assert "grp.m_two" in err, err
    assert "m_one" not in err, err


def test_optional_group_selects_nested_descendants(tmp_path):
    schema = {"top": {"mid": {"leaf_a": {"type": "string", "env": P + "A"}},
                      "leaf_b": {"type": "string", "env": P + "B"}},
              "keep": {"type": "string", "default": "k"}}
    assert ok(run(tmp_path, schema, flags=["--optional", "top"])) == \
        {"top": {"mid": {}}, "keep": "k"}


def test_optional_repeated_all_apply(tmp_path):
    schema = {"a": {"type": "string", "env": P + "A"},
              "b": {"type": "string", "env": P + "B"},
              "c": {"type": "string", "default": "c"}}
    assert ok(run(tmp_path, schema, flags=["--optional", "a", "--optional", "b"])) == {"c": "c"}


def test_require_repeated_all_apply(tmp_path):
    schema = {"r_aa": {"type": "string", "env": P + "A", "required": False},
              "r_bb": {"type": "string", "env": P + "B", "required": False}}
    err = fails(run(tmp_path, schema,
                    flags=["--allow-unresolved", "--require", "r_aa", "--require", "r_bb"]))
    assert "r_aa" in err and "r_bb" in err, err


def test_path_prefix_requires_dot_boundary(tmp_path):
    schema = {"db": {"u": {"type": "string", "env": P + "A"}},
              "dbx_leaf": {"type": "string", "env": P + "B"}}
    err = fails(run(tmp_path, schema, flags=["--optional", "db"]))
    assert "dbx_leaf" in err, err
    assert "db.u" not in err, err


@pytest.mark.parametrize("flag", ["--optional", "--require"])
@pytest.mark.parametrize("bad", ["no_such_qq", "db.us", "db.user.x", "d"])
def test_path_selecting_nothing_is_setup_error(tmp_path, fake, flag, bad):
    schema = {"db": {"user": {"type": "string", "primary-store": "k/u", "default": "u"}},
              "other_zz": {"type": "string", "default": "o"}}
    fake.primary["k/u"] = ("v", 1)
    err = fails(run(tmp_path, schema, flags=primary(fake.url) + [flag, bad]))
    assert bad in err, err
    assert fake.all_requests() == [], "must fail before contacting any store"


def test_unmatched_path_reported_after_schema_validation(tmp_path):
    schema = {"bad_leaf": {"type": "nosuchtype_qq", "default": "x"}}
    err = fails(run(tmp_path, schema, flags=["--optional", "missing_path_qq"]))
    assert "nosuchtype_qq" in err or "bad_leaf" in err, err


@pytest.mark.parametrize("flag", ["--optional", "--require"])
def test_flag_without_value(tmp_path, flag):
    fails(run_raw(tmp_path, [flag]))


def test_prune_unaffected_when_nothing_left_out(tmp_path):
    schema = {"g": {"a": {"type": "string", "default": "a"}}}
    assert ok(run(tmp_path, schema, flags=["--prune-empty-groups"])) == {"g": {"a": "a"}}


# ================================================================ print-priority


def test_print_priority_lists_all_params(tmp_path):
    base = run(tmp_path, EX_SCHEMA, flags=["--print-priority"], env=EX_ENV)
    assert base.returncode == 0, base.stderr
    expected = json.loads(base.stdout)
    for flags in (["--allow-unresolved"], ["--prune-empty-groups"],
                  ["--optional", "db", "--require", "token", "--prune-empty-groups"]):
        proc = run(tmp_path, EX_SCHEMA, flags=["--print-priority", *flags], env=EX_ENV)
        assert proc.returncode == 0, proc.stderr
        assert json.loads(proc.stdout) == expected
    flat = json.dumps(expected)
    assert "user" in flat and "pass" in flat


def test_print_priority_unmatched_path_errors(tmp_path):
    err = fails(run(tmp_path, EX_SCHEMA, flags=["--print-priority", "--optional", "zz_nope"],
                    env=EX_ENV))
    assert "zz_nope" in err, err


# ================================================================ deprecation


DEP = {"old_k": {"type": "string", "default": "d", "env": P + "OLD", "arg": "old",
                 "deprecated": "switch to new_k please"}}


def test_deprecated_from_default_no_warning(tmp_path):
    proc = run(tmp_path, DEP)
    assert ok(proc) == {"old_k": "d"}
    assert dep_lines(proc.stderr, "switch to new_k please") == []


def test_deprecated_from_arg_warns_once(tmp_path):
    proc = run(tmp_path, DEP, args=["--old=x"], env={P + "OLD": "y"})
    assert ok(proc) == {"old_k": "x"}
    assert len(dep_lines(proc.stderr, "switch to new_k please")) == 1, proc.stderr
    assert len(dep_lines(proc.stderr, "old_k", "switch to new_k please")) == 1


def test_deprecated_from_file_warns(tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("fv")
    schema = {"grp": {"dep_leaf": {"type": "string", "file": str(f), "deprecated": "gone soon"}}}
    proc = run(tmp_path, schema)
    assert ok(proc) == {"grp": {"dep_leaf": "fv"}}
    assert len(dep_lines(proc.stderr, "grp.dep_leaf", "gone soon")) == 1, proc.stderr


def test_deprecated_from_store_warns(tmp_path, fake):
    fake.primary["k/d"] = ("sv", 3)
    schema = {"dep_s": {"type": "string", "default": "d", "primary-store": "k/d",
                        "deprecated": "store-msg-qq"}}
    proc = run(tmp_path, schema, flags=primary(fake.url))
    assert ok(proc) == {"dep_s": "sv"}
    assert len(dep_lines(proc.stderr, "dep_s", "store-msg-qq")) == 1, proc.stderr


def test_deprecated_left_out_no_warning(tmp_path):
    schema = {"dep_o": {"type": "string", "env": P + "O", "required": False,
                        "deprecated": "left-msg-qq"},
              "k": {"type": "string", "default": "k"}}
    proc = run(tmp_path, schema)
    assert ok(proc) == {"k": "k"}
    assert "left-msg-qq" not in proc.stderr


def test_deprecated_does_not_change_stdout(tmp_path):
    plain = {"old_k": {k: v for k, v in DEP["old_k"].items() if k != "deprecated"}}
    a = run(tmp_path, plain, args=["--old=x"], flags=["--format", "env"])
    b = run(tmp_path, DEP, args=["--old=x"], flags=["--format", "env"])
    assert a.returncode == 0 and b.returncode == 0, b.stderr
    assert a.stdout == b.stdout == "OLD_K=x\n"


def test_deprecated_only_affected_params_warn(tmp_path):
    schema = {"a_dep": {"type": "string", "env": P + "A", "deprecated": "msg-a-qq"},
              "b_dep": {"type": "string", "default": "b", "deprecated": "msg-b-qq"},
              "c": {"type": "string", "env": P + "C"}}
    proc = run(tmp_path, schema, env={P + "A": "1", P + "C": "2"})
    assert ok(proc) == {"a_dep": "1", "b_dep": "b", "c": "2"}
    assert len(dep_lines(proc.stderr, "a_dep", "msg-a-qq")) == 1, proc.stderr
    assert "msg-b-qq" not in proc.stderr


# ================================================================ watch mode


def test_watch_left_out_no_seed_event_and_absent(tmp_path):
    schema = {"a": {"type": "string", "default": "x"},
              "g": {"o": {"type": "string", "env": P + "O", "required": False}}}
    proc = run(tmp_path, schema, flags=["--watch"])
    assert proc.returncode == 0, proc.stderr
    seed, config, runtime = split_output(lines(proc.stdout))
    assert [key_of(e) for e in seed] == [key_of(ev("a", "string", "", "x"))]
    assert config == {"a": "x", "g": {}}
    assert runtime == []


def test_watch_prune_config_line(tmp_path):
    schema = {"a": {"type": "string", "default": "x"},
              "g": {"o": {"type": "string", "env": P + "O", "required": False}}}
    proc = run(tmp_path, schema, flags=["--watch", "--prune-empty-groups"])
    assert proc.returncode == 0, proc.stderr
    _, config, _ = split_output(lines(proc.stdout))
    assert config == {"a": "x"}


def test_watch_deprecated_seed_warns_runtime_does_not(tmp_path, fake):
    fake.primary["k/h"] = ("h1", 10)
    fake.watch_script[0] = [{"key": "k/h", "value": "h2", "version": 11}]
    fake.watch_script[1] = [{"key": "k/h", "value": "h3", "version": 12}]
    schema = {"host_d": {"type": "string", "default": "d", "primary-store": "k/h",
                         "deprecated": "watch-dep-qq"}}
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    assert proc.returncode != 0  # script exhausted -> fatal
    _, config, runtime = split_output(lines(proc.stdout))
    assert config == {"host_d": "h1"}
    assert [key_of(e) for e in runtime] == [
        key_of(ev("host_d", "string", "h1", "h2")),
        key_of(ev("host_d", "string", "h2", "h3")),
    ]
    assert len(dep_lines(proc.stderr, "watch-dep-qq")) == 1, proc.stderr


def test_watch_primary_left_out_gets_first_value(tmp_path, fake):
    schema = {"g": {"n": {"type": "integer", "primary-store": "k/n", "required": False,
                          "min": "1", "max": "100", "deprecated": "dep-w-qq"}},
              "a": {"type": "string", "default": "x", "primary-store": "k/a"}}
    fake.watch_script[0] = [{"key": "k/n", "value": "garbage", "version": 2}]
    fake.watch_script[1] = [{"key": "k/n", "value": "500", "version": 3}]
    fake.watch_script[2] = [{"key": "k/n", "value": "+042", "version": 4}]
    fake.watch_script[3] = [{"key": "k/n", "value": "43", "version": 5}]
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    assert proc.returncode != 0  # script exhausted -> fatal
    seed, config, runtime = split_output(lines(proc.stdout))
    assert [key_of(e) for e in seed] == [key_of(ev("a", "string", "", "x"))]
    assert config == {"g": {}, "a": "x"}
    assert [key_of(e) for e in runtime] == [
        key_of(ev("g.n", "integer", "", "42")),
        key_of(ev("g.n", "integer", "42", "43")),
    ]
    reqs = fake.watch_requests()
    assert reqs and sorted(reqs[0].get("key", [])) == ["k/a", "k/n"], reqs
    assert "dep-w-qq" not in proc.stderr


def test_watch_secondary_left_out_gets_first_value(tmp_path, fake, watchers):
    schema = {"s": {"p": {"type": "integer", "secondary-store": "s_p", "required": False}},
              "h": {"type": "string", "default": "x", "secondary-store": "s_h"}}
    fake.batch_script = [
        {"s_h": ("ok", "x")},
        {"s_h": ("ok", "x"), "s_p": ("ok", "nope")},
        {"s_h": ("ok", "x"), "s_p": ("ok", "0042")},
        {"s_h": ("ok", "x"), "s_p": ("ok", "43")},
        {"s_h": ("ok", "x"), "s_p": ("ok", "43")},
    ]
    flags = secondary(fake.url) + ["--secondary-store-poll-interval", "1s",
                                   "--watch", "--prune-empty-groups"]
    w = Watcher(tmp_path, schema, flags)
    watchers.append(w)
    reached = w.wait_until(lambda: fake.batch_calls >= 6)
    out = w.stop()
    assert reached, f"only {fake.batch_calls} batch calls; stderr={''.join(w.err)!r}"
    seed, config, runtime = split_output(lines(out))
    assert [key_of(e) for e in seed] == [key_of(ev("h", "string", "", "x"))]
    assert config == {"h": "x"}
    p_events = [key_of(e) for e in runtime if e["path"] == "s.p"]
    assert p_events == [
        key_of(ev("s.p", "integer", "", "42")),
        key_of(ev("s.p", "integer", "42", "43")),
    ]
    for b in fake.batch_bodies():
        assert sorted(b["keys"]) == ["s_h", "s_p"]
