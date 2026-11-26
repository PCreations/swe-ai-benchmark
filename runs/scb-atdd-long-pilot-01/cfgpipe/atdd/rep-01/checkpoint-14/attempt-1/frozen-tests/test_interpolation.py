"""Acceptance tests for cfgpipe checkpoint 13: value interpolation in
`default` (`${composed.path}` placeholders, `$${` escapes).

Driven only through `python cfgpipe.py`. Store-backed tests reuse the fake
HTTP stores of earlier checkpoints (127.0.0.1, ephemeral port).
"""
import json

import pytest

from test_watch_secondary import (  # noqa: F401  (fixture re-exported)
    P,
    assert_same_events,
    ev,
    fake,
    lines,
    run,
    split_output,
)

JSON = ["--error-format", "json"]
EXIT = {"SCHEMA": 3, "UNRESOLVED": 4, "PARSE": 4, "CONSTRAINT": 4}


# ---------------------------------------------------------------- helpers


def ok(proc):
    assert proc.returncode == 0, f"exit={proc.returncode} stderr={proc.stderr!r}"
    return json.loads(proc.stdout)


def json_err(proc, code):
    assert proc.returncode == EXIT[code], (
        f"exit={proc.returncode} expected {EXIT[code]} stderr={proc.stderr!r}")
    assert proc.stdout.strip() == "", f"stdout must be empty: {proc.stdout!r}"
    objs = [json.loads(l) for l in proc.stderr.splitlines() if l.strip()]
    errors = [o for o in objs if "code" in o]
    assert len(errors) == 1, proc.stderr
    err = errors[0]
    assert err["code"] == code, err
    return err


def text_err(proc, exit_code):
    assert proc.returncode == exit_code, (
        f"exit={proc.returncode} expected {exit_code} stderr={proc.stderr!r}")
    assert proc.stdout.strip() == "", f"stdout must be empty: {proc.stdout!r}"
    assert proc.stderr.strip() != ""
    return proc.stderr


def example_schema():
    return {
        "server": {
            "host": {"type": "string", "default": "localhost", "env": P + "APP_HOST"},
            "port": {"type": "integer", "default": "08080"},
        },
        "url": {"type": "string", "default": "http://${server.host}:${server.port}/",
                "env": P + "APP_URL"},
        "timeout": {"type": "duration", "default": "${retries}0s"},
        "retries": {"type": "integer", "default": "9"},
        "hint": {"type": "string", "default": "set $${HOME} or $HOME"},
        "region": {"type": "string", "env": P + "REGION", "required": False},
    }


EX_ENV = {P + "APP_HOST": "example.org"}
EX_OUT = ('{"server": {"host": "example.org", "port": 8080}, '
          '"url": "http://example.org:8080/", "timeout": "1m30s", '
          '"retries": 9, "hint": "set ${HOME} or $HOME"}')


# ---------------------------------------------------------------- spec examples


def test_example_output(tmp_path):
    proc = run(tmp_path, example_schema(), env=EX_ENV)
    assert ok(proc) == json.loads(EX_OUT)
    assert list(json.loads(proc.stdout).keys()) == [
        "server", "url", "timeout", "retries", "hint"]


def test_example_without_env_uses_default_host(tmp_path):
    out = ok(run(tmp_path, example_schema()))
    assert out["url"] == "http://localhost:8080/"


def test_example_env_value_is_literal(tmp_path):
    env = dict(EX_ENV, **{P + "APP_URL": "${server.host}"})
    out = ok(run(tmp_path, example_schema(), env=env))
    assert out["url"] == "${server.host}"


@pytest.mark.parametrize("ref", ["server", "server.hosts"])
def test_example_bad_reference(tmp_path, ref):
    schema = example_schema()
    schema["url"]["default"] = "${" + ref + "}"
    err = json_err(run(tmp_path, schema, flags=JSON, env=EX_ENV), "SCHEMA")
    assert "url" in err["message"] and ref in err["message"], err


def test_example_cycle(tmp_path):
    schema = example_schema()
    schema["retries"]["default"] = "${timeout}"
    err = json_err(run(tmp_path, schema, flags=JSON, env=EX_ENV), "SCHEMA")
    assert "timeout" in err["message"] and "retries" in err["message"], err


def test_example_left_out_reference(tmp_path):
    schema = example_schema()
    schema["zone"] = {"type": "string", "default": "${region}-a"}
    err = json_err(run(tmp_path, schema, flags=JSON, env=EX_ENV), "UNRESOLVED")
    assert err["paths"] == ["zone", "region"], err
    assert "zone" in err["message"] and "region" in err["message"], err


def test_example_parse_error(tmp_path):
    schema = example_schema()
    schema["timeout"]["default"] = "${server.host}s"
    err = json_err(run(tmp_path, schema, flags=JSON, env=EX_ENV), "PARSE")
    assert err["path"] == "timeout" and err["source"] == "default", err


# ---------------------------------------------------------------- lexing / escapes


@pytest.mark.parametrize("default, expected", [
    ("$${x}", "${x}"),                 # escape only: non-interpolated
    ("$${", "${"),                     # escape without closing brace
    ("$${x", "${x"),
    ("a$b}c$", "a$b}c$"),              # lone $ and } are literal
    ("$$", "$$"),
    ("$$$${", "$$${"),
    ("{$}", "{$}"),
])
def test_non_interpolated_defaults(tmp_path, default, expected):
    out = ok(run(tmp_path, {"s": {"type": "string", "default": default}}))
    assert out == {"s": expected}


@pytest.mark.parametrize("default, expected", [
    ("${v}", "V"),
    ("${v}}", "V}"),
    ("$${v}", "${v}"),
    ("$$${v}", "$${v}"),               # literal $, then escape, then 'v}'
    ("$${v}${v}", "${v}V"),
    ("$${${v}", "${V"),
    ("[${v}|${v}]", "[V|V]"),
    ("$${v} $ } ${v}", "${v} $ } V"),
])
def test_interpolated_lexing(tmp_path, default, expected):
    schema = {"v": {"type": "string", "default": "V"},
              "s": {"type": "string", "default": default}}
    assert ok(run(tmp_path, schema)) == {"v": "V", "s": expected}


def test_placeholder_ends_at_first_closing_brace(tmp_path):
    schema = {"a": {"type": "string", "default": "A"},
              "s": {"type": "string", "default": "${a}b}"}}
    assert ok(run(tmp_path, schema))["s"] == "Ab}"


def test_reference_is_not_trimmed(tmp_path):
    schema = {"a": {"type": "string", "default": "A"},
              "s": {"type": "string", "default": "${ a }"}}
    err = json_err(run(tmp_path, schema, flags=JSON), "SCHEMA")
    assert "s" in err["message"]


# ---------------------------------------------------------------- schema errors


def test_unterminated_placeholder(tmp_path):
    schema = {"aa": {"type": "string", "default": "x"},
              "grp": {"bad_one": {"type": "string", "default": "pre ${aa"}}}
    err = json_err(run(tmp_path, schema, flags=JSON), "SCHEMA")
    assert "grp.bad_one" in err["message"], err


def test_unterminated_after_valid_placeholder(tmp_path):
    schema = {"aa": {"type": "string", "default": "x"},
              "bad_two": {"type": "string", "default": "${aa}${"}}
    err = text_err(run(tmp_path, schema), 3)
    assert "bad_two" in err


def test_unknown_reference_text_format(tmp_path):
    schema = {"bad_ref_x": {"type": "string", "default": "${no_such_param}"}}
    err = text_err(run(tmp_path, schema), 3)
    assert "bad_ref_x" in err and "no_such_param" in err


def test_empty_reference(tmp_path):
    schema = {"empty_ref_p": {"type": "string", "default": "a${}b"}}
    err = json_err(run(tmp_path, schema, flags=JSON), "SCHEMA")
    assert "empty_ref_p" in err["message"], err


def test_group_reference_nested(tmp_path):
    schema = {"db": {"conn": {"host": {"type": "string", "default": "h"}}},
              "dsn": {"type": "string", "default": "${db.conn}"}}
    err = json_err(run(tmp_path, schema, flags=JSON), "SCHEMA")
    assert "dsn" in err["message"] and "db.conn" in err["message"], err


def test_reference_by_leaf_name_only_is_invalid(tmp_path):
    schema = {"db": {"host": {"type": "string", "default": "h"}},
              "dsn": {"type": "string", "default": "${host}"}}
    err = json_err(run(tmp_path, schema, flags=JSON), "SCHEMA")
    assert "dsn" in err["message"] and "host" in err["message"], err


def test_self_reference_cycle(tmp_path):
    schema = {"selfy": {"type": "string", "default": "x${selfy}"}}
    err = json_err(run(tmp_path, schema, flags=JSON), "SCHEMA")
    assert "selfy" in err["message"], err


def test_three_cycle_names_every_member(tmp_path):
    schema = {
        "start": {"type": "string", "default": "${cyc.alpha}"},
        "cyc": {
            "alpha": {"type": "string", "default": "${cyc.beta}"},
            "beta": {"type": "string", "default": "${gamma_p}"},
        },
        "gamma_p": {"type": "string", "default": "${cyc.alpha}"},
    }
    err = json_err(run(tmp_path, schema, flags=JSON), "SCHEMA")
    for p in ("cyc.alpha", "cyc.beta", "gamma_p"):
        assert p in err["message"], err


def test_cycle_detected_even_if_other_source_wins(tmp_path):
    schema = {"aaa": {"type": "string", "default": "${bbb}", "env": P + "AAA"},
              "bbb": {"type": "string", "default": "${aaa}", "env": P + "BBB"}}
    env = {P + "AAA": "1", P + "BBB": "2"}
    err = json_err(run(tmp_path, schema, flags=JSON, env=env), "SCHEMA")
    assert "aaa" in err["message"] and "bbb" in err["message"], err


def test_unknown_reference_even_if_other_source_wins(tmp_path):
    schema = {"winner_p": {"type": "string", "default": "${missing_q}",
                           "env": P + "W"}}
    err = json_err(run(tmp_path, schema, flags=JSON, env={P + "W": "x"}), "SCHEMA")
    assert "winner_p" in err["message"] and "missing_q" in err["message"]


def test_unterminated_even_if_arg_wins(tmp_path):
    schema = {"argy": {"type": "string", "default": "${", "arg": "argy"}}
    err = json_err(run(tmp_path, schema, flags=JSON, args=["--argy=v"]), "SCHEMA")
    assert "argy" in err["message"]


@pytest.mark.parametrize("default", ["${nope_z}", "${", "${loop_p}"])
def test_schema_errors_under_print_priority(tmp_path, default):
    schema = {"loop_p": {"type": "string", "default": default}}
    err = json_err(run(tmp_path, schema, flags=JSON + ["--print-priority"]), "SCHEMA")
    assert "loop_p" in err["message"]


def test_schema_error_before_store_contact(tmp_path, fake):
    fake.primary["k/a"] = ("v", 1)
    schema = {"a": {"type": "string", "primary-store": "k/a"},
              "b": {"type": "string", "default": "${zzz}"}}
    err = json_err(run(tmp_path, schema, flags=JSON + ["--primary-store", fake.url]),
                   "SCHEMA")
    assert "b" in err["message"] and "zzz" in err["message"]
    assert fake.all_requests() == []


def test_schema_error_wins_over_unresolved(tmp_path):
    schema = {"req_p": {"type": "string", "env": P + "REQ"},
              "bad_p": {"type": "string", "default": "${ghost}"}}
    json_err(run(tmp_path, schema, flags=JSON), "SCHEMA")


# ---------------------------------------------------------------- literal elsewhere


def test_file_and_arg_values_are_literal(tmp_path):
    f = tmp_path / "val"
    f.write_text("${b}")
    schema = {"b": {"type": "string", "default": "B"},
              "f": {"type": "string", "file": str(f)},
              "a": {"type": "string", "arg": "a"},
              "e": {"type": "string", "env": P + "E"}}
    out = ok(run(tmp_path, schema, args=["--a=${b}$${b}"], env={P + "E": "$${b}"}))
    assert out == {"b": "B", "f": "${b}", "a": "${b}$${b}", "e": "$${b}"}


def test_primary_store_value_is_literal(tmp_path, fake):
    fake.primary["k/s"] = ("${b}", 1)
    schema = {"b": {"type": "string", "default": "B"},
              "s": {"type": "string", "primary-store": "k/s"}}
    out = ok(run(tmp_path, schema, flags=["--primary-store", fake.url]))
    assert out == {"b": "B", "s": "${b}"}


def test_choices_are_literal(tmp_path):
    schema = {"b": {"type": "string", "default": "B"},
              "c": {"type": "string", "env": P + "C", "choices": ["${b}", "B"]}}
    assert ok(run(tmp_path, schema, env={P + "C": "${b}"}))["c"] == "${b}"


def test_choices_checked_against_expanded_value(tmp_path):
    schema = {"b": {"type": "string", "default": "B"},
              "c": {"type": "string", "default": "${b}", "choices": ["${b}"]}}
    err = json_err(run(tmp_path, schema, flags=JSON), "CONSTRAINT")
    assert err["path"] == "c" and err["source"] == "default"


def test_choices_accept_expanded_value(tmp_path):
    schema = {"b": {"type": "string", "default": "B"},
              "c": {"type": "string", "default": "${b}", "choices": ["B"]}}
    assert ok(run(tmp_path, schema)) == {"b": "B", "c": "B"}


# ---------------------------------------------------------------- expansion


def test_forward_and_chained_references(tmp_path):
    schema = {
        "first": {"type": "string", "default": "<${grp.second}>"},
        "grp": {"second": {"type": "string", "default": "${third}-${third}"}},
        "third": {"type": "integer", "default": "+007"},
    }
    proc = run(tmp_path, schema)
    assert ok(proc) == {"first": "<7-7>", "grp": {"second": "7-7"}, "third": 7}
    assert list(json.loads(proc.stdout)) == ["first", "grp", "third"]


@pytest.mark.parametrize("rtype, raw, rendered", [
    ("float", "1.5", "1.500000"),
    ("integer", "-0012", "-12"),
    ("boolean", "yes", "true"),
    ("boolean", "OFF", "false"),
    ("port", "0443", "443"),
    ("duration", "90s", "1m30s"),
    ("map", "b:2,a:1", "a:1,b:2"),
    ("list", "x,y,z", "x,y,z"),
    ("redacted", "s3cret", "<masked>"),
    ("pattern", "^a+$", "^a+$"),
    ("string", "", ""),
])
def test_reference_uses_string_representation(tmp_path, rtype, raw, rendered):
    schema = {"ref": {"type": rtype, "env": P + "REF"},
              "out": {"type": "string", "default": "[${ref}]"}}
    out = ok(run(tmp_path, schema, env={P + "REF": raw}))
    assert out["out"] == "[" + rendered + "]"


def test_port_reference_rendering(tmp_path):
    # rendering of port might differ from integer; compare with change-event form
    schema = {"ref": {"type": "port", "default": "0443"},
              "out": {"type": "string", "default": "${ref}"}}
    proc = run(tmp_path, schema, flags=["--watch"])
    assert proc.returncode == 0, proc.stderr
    seed, config, _ = split_output(lines(proc.stdout))
    by_path = {e["path"]: e["current"] for e in seed}
    assert by_path["out"] == by_path["ref"]
    assert config["out"] == by_path["ref"]


def test_expanded_text_parsed_for_declared_type(tmp_path):
    schema = {
        "n": {"type": "integer", "default": "4"},
        "i": {"type": "integer", "default": "${n}${n}"},
        "f": {"type": "float", "default": "${n}.25"},
        "b": {"type": "boolean", "default": "${flag}"},
        "flag": {"type": "string", "default": "on"},
        "d": {"type": "duration", "default": "${n}h${n}m"},
        "m": {"type": "map", "default": "k:${n},j:${flag}"},
        "l": {"type": "list", "default": "${n},${flag}"},
    }
    proc = run(tmp_path, schema)
    out = ok(proc)
    assert out["i"] == 44
    assert out["f"] == 4.25
    assert out["b"] is True
    assert out["d"] == "4h4m"
    assert out["m"] == {"k": "4", "j": "on"}
    assert out["l"] == ["4", "on"]
    assert '"f": 4.250000' in proc.stdout


def test_referenced_value_from_primary_store(tmp_path, fake):
    fake.primary["k/h"] = ("store-host", 3)
    schema = {"host": {"type": "string", "default": "d", "primary-store": "k/h"},
              "url": {"type": "string", "default": "http://${host}"}}
    out = ok(run(tmp_path, schema, flags=["--primary-store", fake.url]))
    assert out == {"host": "store-host", "url": "http://store-host"}


def test_referenced_value_from_arg(tmp_path):
    schema = {"n": {"type": "integer", "default": "1", "arg": "n"},
              "s": {"type": "string", "default": "n=${n}"}}
    assert ok(run(tmp_path, schema, args=["--n=0042"]))["s"] == "n=42"


def test_redacted_parameter_with_interpolated_default(tmp_path):
    schema = {"user": {"type": "string", "default": "bob"},
              "secret": {"type": "redacted", "default": "pw-${user}"},
              "shown": {"type": "string", "default": "${secret}"}}
    out = ok(run(tmp_path, schema))
    assert out == {"user": "bob", "secret": "<masked>", "shown": "<masked>"}


def test_interpolated_default_counts_as_provided(tmp_path):
    schema = {"a": {"type": "string", "default": "x"},
              "b": {"type": "string", "default": "${a}"}}
    assert ok(run(tmp_path, schema)) == {"a": "x", "b": "x"}


def test_not_expanded_when_other_source_wins(tmp_path):
    schema = {
        "host": {"type": "string", "default": "h"},
        "region": {"type": "string", "env": P + "REGION", "required": False},
        "t": {"type": "duration", "default": "${host}s", "env": P + "T"},
        "z": {"type": "string", "default": "${region}", "env": P + "Z"},
        "n": {"type": "integer", "default": "${host}", "max": "5", "arg": "n"},
    }
    out = ok(run(tmp_path, schema, args=["--n=3"],
                 env={P + "T": "5s", P + "Z": "zz"}))
    assert out == {"host": "h", "t": "5s", "z": "zz", "n": 3}


def test_constraint_on_expanded_value(tmp_path):
    schema = {"base": {"type": "integer", "default": "50"},
              "limit": {"type": "integer", "default": "${base}0", "max": "100"}}
    err = json_err(run(tmp_path, schema, flags=JSON), "CONSTRAINT")
    assert err["path"] == "limit" and err["source"] == "default"
    assert err["constraint"] == "max"
    assert "limit" in err["message"] and "500" in err["message"], err


def test_constraint_on_expanded_value_text(tmp_path):
    schema = {"base": {"type": "integer", "default": "50"},
              "limit": {"type": "integer", "default": "${base}0", "max": "100"}}
    err = text_err(run(tmp_path, schema), 4)
    assert "limit" in err and "500" in err


def test_min_max_fields_are_literal(tmp_path):
    schema = {"lo": {"type": "integer", "default": "1"},
              "n": {"type": "integer", "default": "3", "min": "${lo}"}}
    proc = run(tmp_path, schema)
    assert proc.returncode == 3, proc.stderr


def test_parse_error_text_format(tmp_path):
    schema = {"w": {"type": "string", "default": "abc"},
              "cnt": {"type": "integer", "default": "1${w}"}}
    err = text_err(run(tmp_path, schema), 4)
    assert "cnt" in err and "default" in err


def test_parse_error_json_fields(tmp_path):
    schema = {"w": {"type": "string", "default": "abc"},
              "cnt": {"type": "integer", "default": "1${w}"}}
    err = json_err(run(tmp_path, schema, flags=JSON), "PARSE")
    assert err["path"] == "cnt" and err["source"] == "default"
    assert "cnt" in err["message"] and "default" in err["message"]


# ---------------------------------------------------------------- left-out references


def test_left_out_reference_optional_referencing(tmp_path):
    # checkpoint 14 §4: an optional referencing parameter is left out too
    schema = {"zone": {"type": "string", "default": "${grp.region}-a",
                       "required": False},
              "grp": {"region": {"type": "string", "env": P + "REGION",
                                 "required": False}}}
    assert ok(run(tmp_path, schema, flags=JSON)) == {"grp": {}}


def test_left_out_reference_with_allow_unresolved(tmp_path):
    # checkpoint 14 §4: --allow-unresolved makes zone optional -> left out
    schema = {"region": {"type": "string", "env": P + "REGION"},
              "zone": {"type": "string", "default": "${region}-a"}}
    assert ok(run(tmp_path, schema, flags=JSON + ["--allow-unresolved"])) == {}


def test_left_out_reference_text(tmp_path):
    schema = {"zone_q": {"type": "string", "default": "${region_q}-a"},
              "region_q": {"type": "string", "env": P + "REGION", "required": False}}
    err = text_err(run(tmp_path, schema), 4)
    assert "zone_q" in err and "region_q" in err


def test_resolved_reference_from_env(tmp_path):
    schema = {"zone": {"type": "string", "default": "${region}-a"},
              "region": {"type": "string", "env": P + "REGION", "required": False}}
    out = ok(run(tmp_path, schema, env={P + "REGION": "eu"}))
    assert out == {"zone": "eu-a", "region": "eu"}


def test_resolution_unresolved_reported_before_expansion_error(tmp_path):
    schema = {"zone": {"type": "string", "default": "${region}-a"},
              "region": {"type": "string", "env": P + "REGION", "required": False},
              "need": {"type": "string", "env": P + "NEED"}}
    err = json_err(run(tmp_path, schema, flags=JSON), "UNRESOLVED")
    assert err["paths"] == ["need"]


def test_resolution_parse_error_reported_before_expansion_error(tmp_path):
    schema = {"w": {"type": "string", "default": "abc"},
              "cnt": {"type": "integer", "default": "${w}"},
              "port": {"type": "integer", "env": P + "PORT"}}
    err = json_err(run(tmp_path, schema, flags=JSON, env={P + "PORT": "bad"}), "PARSE")
    assert err["path"] == "port" and err["source"] == "env"


def test_resolution_unresolved_reported_before_expansion_parse(tmp_path):
    schema = {"w": {"type": "string", "default": "abc"},
              "cnt": {"type": "integer", "default": "${w}"},
              "need": {"type": "string", "env": P + "NEED"}}
    err = json_err(run(tmp_path, schema, flags=JSON), "UNRESOLVED")
    assert err["paths"] == ["need"]


# ---------------------------------------------------------------- other outputs


SIMPLE = {
    "host": {"type": "string", "default": "h", "env": P + "HOST"},
    "port": {"type": "integer", "default": "0080"},
    "url": {"type": "string", "default": "${host}:${port}"},
}


def test_flat_output(tmp_path):
    proc = run(tmp_path, SIMPLE, flags=["--format", "flat"], env={P + "HOST": "e"})
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == '{"host":"e","port":80,"url":"e:80"}\n'


def test_env_output(tmp_path):
    proc = run(tmp_path, SIMPLE, flags=["--format", "env"], env={P + "HOST": "e"})
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == "HOST=e\nPORT=80\nURL=e:80\n"


def test_output_file(tmp_path):
    out = tmp_path / "out.json"
    proc = run(tmp_path, SIMPLE, flags=["--output", str(out)], env={P + "HOST": "e"})
    assert proc.returncode == 0, proc.stderr
    assert json.loads(out.read_text()) == {"host": "e", "port": 80, "url": "e:80"}


def test_watch_seed_events_and_config_line(tmp_path):
    schema = {"url": {"type": "string", "default": "${host}:${port}"},
              "host": {"type": "string", "default": "h"},
              "port": {"type": "integer", "default": "0080"}}
    proc = run(tmp_path, schema, flags=["--watch"])
    assert proc.returncode == 0, proc.stderr
    seed, config, runtime = split_output(lines(proc.stdout))
    assert_same_events(seed, [ev("url", "string", "", "h:80"),
                              ev("host", "string", "", "h"),
                              ev("port", "integer", "", "80")])
    assert config == {"url": "h:80", "host": "h", "port": 80}
    assert list(config) == ["url", "host", "port"]
    assert runtime == []


# ---------------------------------------------------------------- explain


def explain(proc):
    assert proc.returncode == 0, f"exit={proc.returncode} stderr={proc.stderr!r}"
    return json.loads(proc.stdout)


def test_explain_interpolated_default_wins(tmp_path):
    schema = {"n": {"type": "integer", "default": "007"},
              "t": {"type": "duration", "default": "${n}0s", "env": P + "T"}}
    rep = explain(run(tmp_path, schema, flags=["--explain"]))
    assert rep["t"] == {"type": "duration", "source": "default", "value": "1m10s",
                        "consulted": ["default", "env"], "provided": ["default"],
                        "values": {"default": "1m10s"}, "keys": {}}


def test_explain_interpolated_default_loses(tmp_path):
    schema = {"n": {"type": "integer", "default": "007"},
              "t": {"type": "duration", "default": "${n}0s $${x}", "env": P + "T"}}
    rep = explain(run(tmp_path, schema, flags=["--explain"], env={P + "T": "60s"}))
    assert rep["t"] == {"type": "duration", "source": "env", "value": "1m",
                        "consulted": ["default", "env"],
                        "provided": ["default", "env"],
                        "values": {"default": "${n}0s $${x}", "env": "1m"},
                        "keys": {}}


def test_explain_losing_default_with_left_out_reference(tmp_path):
    schema = {"region": {"type": "string", "env": P + "R", "required": False},
              "zone": {"type": "string", "default": "${region}-a", "arg": "zone"}}
    rep = explain(run(tmp_path, schema, flags=["--explain"], args=["--zone=z1"]))
    assert rep["zone"]["source"] == "arg"
    assert rep["zone"]["values"] == {"default": "${region}-a", "arg": "z1"}


def test_explain_redacted_losing_default_masked(tmp_path):
    schema = {"u": {"type": "string", "default": "bob"},
              "pw": {"type": "redacted", "default": "x${u}", "env": P + "PW"}}
    rep = explain(run(tmp_path, schema, flags=["--explain"], env={P + "PW": "s"}))
    assert rep["pw"]["values"] == {"default": "<masked>", "env": "<masked>"}
    assert rep["pw"]["value"] == "<masked>"


def test_explain_redacted_winning_default_masked(tmp_path):
    schema = {"u": {"type": "string", "default": "bob"},
              "pw": {"type": "redacted", "default": "x${u}"}}
    rep = explain(run(tmp_path, schema, flags=["--explain"]))
    assert rep["pw"]["source"] == "default"
    assert rep["pw"]["value"] == "<masked>"
    assert rep["pw"]["values"] == {"default": "<masked>"}


# ---------------------------------------------------------------- deprecation


def test_interpolated_default_no_deprecation_warning(tmp_path):
    schema = {"a": {"type": "string", "default": "x"},
              "old": {"type": "string", "default": "${a}y", "deprecated": "dep-int-qq"}}
    proc = run(tmp_path, schema)
    assert ok(proc) == {"a": "x", "old": "xy"}
    assert "dep-int-qq" not in proc.stderr
