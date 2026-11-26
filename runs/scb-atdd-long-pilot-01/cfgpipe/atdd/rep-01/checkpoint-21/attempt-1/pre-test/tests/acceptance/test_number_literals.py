"""Acceptance tests for cfgpipe: number and boolean literals.

Shortest float representation, extended integer/float/boolean spellings,
constraint comparison by the new representation, and fixed precision
(--float-precision / declaration field `precision`).

Driven only through `python cfgpipe.py`.
"""
import json
import re

import pytest

from test_complete_errors import JSON, P, invoke, jerr, run, schema_file, terr  # noqa: F401
from test_watch_secondary import fake, lines, primary, split_output  # noqa: F401
from test_watch_secondary import run as run_watch


def ok(proc):
    assert proc.returncode == 0, f"exit={proc.returncode} stderr={proc.stderr!r}"
    data = json.loads(proc.stdout)
    assert isinstance(data, dict)
    return data


def raw_leaf(text, name):
    """Raw JSON text of the scalar member `name` (first occurrence)."""
    m = re.search(r'"%s"\s*:\s*([^,}\s]+)' % re.escape(name), text)
    assert m, f"member {name!r} not found in {text!r}"
    return m.group(1)


def farg(tmp_path, raw, flags=(), extra=None):
    decl = {"type": "float", "arg": "f"}
    decl.update(extra or {})
    return run(tmp_path, {"f": decl}, flags=flags, args=[f"--f={raw}"])


def fenv(tmp_path, ptype, raw, flags=(), extra=None):
    decl = {"type": ptype, "env": P + "V"}
    decl.update(extra or {})
    return run(tmp_path, {"v": decl}, flags=flags, env={P + "V": raw})


# ================================================================ §2 representation

REPR = [
    ("0.750000", "0.75"),
    ("7.5e-1", "0.75"),
    ("3", "3.0"),
    ("3.", "3.0"),
    ("0.1", "0.1"),
    ("-0", "0.0"),
    ("-0.0", "0.0"),
    ("1e23", "100000000000000000000000.0"),
    ("1e-7", "0.0000001"),
    ("-1.5e-3", "-0.0015"),
    ("0.30000000000000004", "0.30000000000000004"),
    ("123456789012345678", "123456789012345680.0"),
    ("2.5E+2", "250.0"),
]


@pytest.mark.parametrize("raw,text", REPR)
def test_json_float_shortest_form(tmp_path, raw, text):
    proc = farg(tmp_path, raw)
    data = ok(proc)
    assert isinstance(data["f"], float)
    assert data["f"] == float(text)
    assert raw_leaf(proc.stdout, "f") == text


@pytest.mark.parametrize("raw,text", REPR)
def test_env_format_float_shortest_form(tmp_path, raw, text):
    proc = farg(tmp_path, raw, flags=["--format", "env"])
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == f"F={text}\n"


def test_flat_float_raw_text(tmp_path):
    schema = {"g": {"f": {"type": "float", "default": "7.5e-1"},
                    "z": {"type": "float", "default": "-0"}}}
    proc = run(tmp_path, schema, flags=["--format", "flat"])
    assert proc.returncode == 0, proc.stderr
    assert raw_leaf(proc.stdout, "g.f") == "0.75"
    assert raw_leaf(proc.stdout, "g.z") == "0.0"
    assert json.loads(proc.stdout) == {"g.f": 0.75, "g.z": 0.0}


def test_explain_uses_shortest_form(tmp_path):
    schema = {"f": {"type": "float", "default": "1.50", "env": P + "F"}}
    proc = run(tmp_path, schema, flags=["--explain"], env={P + "F": "2e0"})
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["f"]["value"] == "2.0"
    assert report["f"]["values"] == {"default": "1.5", "env": "2.0"}


def test_interpolation_uses_shortest_form(tmp_path):
    schema = {"f": {"type": "float", "default": "1e-7"},
              "z": {"type": "float", "default": "-0.0"},
              "s": {"type": "string", "default": "${f}|${z}"}}
    assert ok(run(tmp_path, schema)) == {"f": 1e-7, "z": 0.0, "s": "0.0000001|0.0"}


def test_constraint_message_uses_shortest_form(tmp_path):
    proc = fenv(tmp_path, "float", "1.25E1", flags=JSON, extra={"max": "9.5"})
    err = jerr(proc, "CONSTRAINT", {"path", "source", "constraint", "type", "value"})
    assert err["constraint"] == "max" and err["value"] == "1.25E1"
    assert "12.5" in err["message"]
    assert "12.500000" not in err["message"]


def test_watch_seed_and_config_line_shortest_form(tmp_path):
    schema = {"f": {"type": "float", "default": "7.5e-1"},
              "z": {"type": "float", "default": "-0"}}
    proc = run_watch(tmp_path, schema, flags=["--watch"])
    assert proc.returncode == 0, proc.stderr
    objs = lines(proc.stdout)
    seed, config, runtime = split_output(objs)
    assert sorted((e["path"], e["current"]) for e in seed) == [("f", "0.75"), ("z", "0.0")]
    assert config == {"f": 0.75, "z": 0.0}
    config_line = [ln for ln in proc.stdout.splitlines()
                   if ln.strip() and "current" not in ln][0]
    assert raw_leaf(config_line, "f") == "0.75"
    assert raw_leaf(config_line, "z") == "0.0"
    assert runtime == []


# ================================================================ §3 integer input


@pytest.mark.parametrize("raw,value", [
    ("+5", 5), ("1_000", 1000), ("-0_7", -7), ("1_2_3", 123), ("+0", 0),
    ("-0", 0), ("007", 7), ("12_345_678_901_234_567_890", 12345678901234567890),
])
def test_integer_accepted(tmp_path, raw, value):
    proc = fenv(tmp_path, "integer", raw)
    assert ok(proc) == {"v": value}
    assert raw_leaf(proc.stdout, "v") == str(value)


@pytest.mark.parametrize("raw", [
    "_1", "1_", "1__0", "1e3", "1.0", "0x10", "+", "-", "+-1", "--1", "_",
    " 1", "1 ", "1 000", "+_1", "1_000_", "١٢",
])
def test_integer_rejected(tmp_path, raw):
    err = jerr(fenv(tmp_path, "integer", raw, flags=JSON), "PARSE",
               {"path", "source", "type", "value"})
    assert (err["path"], err["source"], err["type"], err["value"]) == ("v", "env", "integer", raw)


def test_integer_underscore_env_format(tmp_path):
    proc = fenv(tmp_path, "integer", "-1_500", flags=["--format", "env"])
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == "V=-1500\n"


# ================================================================ §3 float input


@pytest.mark.parametrize("raw,value", [
    ("+1.5", 1.5), (".5", 0.5), ("5.", 5.0), ("1e3", 1000.0), ("2.5E-2", 0.025),
    ("-.5e+1", -5.0), ("1E+2", 100.0), ("-5", -5.0), ("+.25", 0.25), ("00.5", 0.5),
    ("5.e1", 50.0),
])
def test_float_accepted(tmp_path, raw, value):
    data = ok(fenv(tmp_path, "float", raw))
    assert data == {"v": value}
    assert isinstance(data["v"], float)


@pytest.mark.parametrize("raw", [
    ".", "e5", "1e", "1_0.5", "inf", "nan", "Infinity", "-inf", "NaN", "0x1p3",
    "1e999", "-1e999", "+", "-", "1e+", "1e-", ".e1", "1.5.", "1..5", " 1.5", "1.5 ",
    "1,5", "1e1.5", "++1", "1_000", "1d3",
])
def test_float_rejected(tmp_path, raw):
    err = jerr(fenv(tmp_path, "float", raw, flags=JSON), "PARSE",
               {"path", "source", "type", "value"})
    assert (err["path"], err["source"], err["type"], err["value"]) == ("v", "env", "float", raw)


def test_float_rejected_text_format(tmp_path):
    terr(fenv(tmp_path, "float", "nan"), "PARSE", "v", "env", "nan")


# ================================================================ §3 boolean input


@pytest.mark.parametrize("raw,value", [
    ("true", True), ("yes", True), ("on", True), ("1", True),
    ("false", False), ("no", False), ("off", False), ("0", False),
    ("TRUE", True), ("Yes", True), ("YES", True), ("On", True), ("oN", True),
    ("FALSE", False), ("nO", False), ("NO", False), ("OFF", False), ("oFf", False),
])
def test_boolean_accepted(tmp_path, raw, value):
    proc = fenv(tmp_path, "boolean", raw)
    assert ok(proc) == {"v": value}


@pytest.mark.parametrize("raw,text", [("ON", "true"), ("Off", "false"), ("1", "true"), ("no", "false")])
def test_boolean_env_format_and_interpolation(tmp_path, raw, text):
    schema = {"b": {"type": "boolean", "env": P + "B"},
              "s": {"type": "string", "default": "<${b}>"}}
    proc = run(tmp_path, schema, flags=["--format", "env"], env={P + "B": raw})
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == f"B={text}\nS=<{text}>\n"


@pytest.mark.parametrize("raw", ["y", "t", "2", "enabled", "n", "f", " true", "true ", "01", "-1", "+1"])
def test_boolean_rejected(tmp_path, raw):
    err = jerr(fenv(tmp_path, "boolean", raw, flags=JSON), "PARSE",
               {"path", "source", "type", "value"})
    assert (err["type"], err["value"]) == ("boolean", raw)


# ================================================================ §3 unchanged types


@pytest.mark.parametrize("ptype,raw", [("port", "+80"), ("port", "8_0"), ("size", "1_000"),
                                        ("size", "+1"), ("duration", "+5s")])
def test_other_types_unchanged(tmp_path, ptype, raw):
    err = jerr(fenv(tmp_path, ptype, raw, flags=JSON), "PARSE",
               {"path", "source", "type", "value"})
    assert (err["type"], err["value"]) == (ptype, raw)


# ================================================================ §3 arg switch candidates

SWITCH = {"verbose": {"type": "boolean", "default": "true", "arg": "verbose"},
          "tags": {"type": "list", "default": "", "arg": "tag"}}


@pytest.mark.parametrize("word,value", [
    ("off", False), ("0", False), ("no", False), ("OFF", False), ("No", False),
    ("false", False), ("on", True), ("1", True), ("yes", True), ("YES", True),
])
def test_switch_consumes_boolean_literal(tmp_path, word, value):
    schema = {"verbose": dict(SWITCH["verbose"], default="false" if value else "true")}
    data = ok(run(tmp_path, schema, flags=["--strict-args"], args=["--verbose", word]))
    assert data == {"verbose": value}


def test_switch_literal_consumed_under_strict_args(tmp_path):
    proc = run(tmp_path, SWITCH, flags=JSON + ["--strict-args"],
               args=["--verbose", "off", "--tag", "a"])
    assert ok(proc) == {"verbose": False, "tags": ["a"]}


@pytest.mark.parametrize("word", ["y", "enabled", "2"])
def test_switch_does_not_consume_non_literal(tmp_path, word):
    schema = {"verbose": dict(SWITCH["verbose"], default="false")}
    assert ok(run(tmp_path, schema, args=["--verbose", word])) == {"verbose": True}
    err = jerr(run(tmp_path, schema, flags=JSON + ["--strict-args"], args=["--verbose", word]),
               "USAGE", {"flag"})
    assert err["flag"] == word


# ================================================================ §4 constraints


@pytest.mark.parametrize("ptype,choices,raw,expected", [
    ("float", ["0.50"], "5e-1", 0.5),
    ("float", ["1e3", "2"], "1000", 1000.0),
    ("float", ["-0"], "0", 0.0),
    ("float", [".25"], "+0.250", 0.25),
    ("integer", ["1_000"], "+1000", 1000),
    ("integer", ["+7"], "0_7", 7),
    ("boolean", ["on"], "YES", True),
    ("boolean", ["0"], "off", False),
])
def test_choices_by_new_representation(tmp_path, ptype, choices, raw, expected):
    assert ok(fenv(tmp_path, ptype, raw, extra={"choices": choices})) == {"v": expected}


@pytest.mark.parametrize("ptype,choices,raw", [
    ("float", ["0.50"], "5e-2"),
    ("integer", ["1_000"], "100"),
    ("boolean", ["on"], "no"),
])
def test_choices_violation_new_spellings(tmp_path, ptype, choices, raw):
    err = jerr(fenv(tmp_path, ptype, raw, flags=JSON, extra={"choices": choices}),
               "CONSTRAINT", {"path", "source", "constraint", "type", "value"})
    assert err["constraint"] == "choices" and err["value"] == raw


@pytest.mark.parametrize("bounds,raw,expected", [
    ({"max": "1e3"}, "1000", 1000.0),
    ({"max": "1e3"}, "999.99", 999.99),
    ({"min": "-.5e+1"}, "-5", -5.0),
    ({"min": "2.5E-2", "max": "+1."}, ".5", 0.5),
    ({"min": "-1e-7"}, "-0", 0.0),
])
def test_float_bounds_new_spellings_satisfied(tmp_path, bounds, raw, expected):
    assert ok(fenv(tmp_path, "float", raw, extra=bounds)) == {"v": expected}


@pytest.mark.parametrize("bounds,raw,constraint,shown", [
    ({"max": "1e3"}, "1000.5", "max", "1000.5"),
    ({"max": "1e3"}, "1.0000000000001e3", "max", "1000.0000000001"),
    ({"min": "-.5e+1"}, "-5.5", "min", "-5.5"),
    ({"min": "1e-7"}, "0", "min", "0.0"),
])
def test_float_bounds_new_spellings_violated(tmp_path, bounds, raw, constraint, shown):
    err = jerr(fenv(tmp_path, "float", raw, flags=JSON, extra=bounds),
               "CONSTRAINT", {"path", "source", "constraint", "type", "value"})
    assert err["constraint"] == constraint and err["value"] == raw
    assert shown in err["message"]


@pytest.mark.parametrize("bounds,raw,ok_", [
    ({"min": "1_0"}, "10", True), ({"max": "+1_0"}, "11", False), ({"min": "-1_0"}, "-10", True),
])
def test_integer_bounds_new_spellings(tmp_path, bounds, raw, ok_):
    proc = fenv(tmp_path, "integer", raw, flags=JSON, extra=bounds)
    if ok_:
        assert ok(proc) == {"v": int(raw)}
    else:
        jerr(proc, "CONSTRAINT", {"path", "source", "constraint", "type", "value"})


@pytest.mark.parametrize("decl,field", [
    ({"type": "float", "max": "inf"}, "max"),
    ({"type": "float", "min": "1e999"}, "min"),
    ({"type": "float", "choices": ["nan"]}, "choices"),
    ({"type": "integer", "max": "1__0"}, "max"),
    ({"type": "boolean", "choices": ["y"]}, "choices"),
])
def test_schema_bounds_and_choices_must_parse(tmp_path, decl, field):
    decl = dict(decl, default="0")
    err = jerr(run(tmp_path, {"a": decl}, flags=JSON), "SCHEMA",
               {"path", "field", "value"} if field == "choices" else {"path", "field"})
    assert err["path"] == "a" and err["field"] == field


# ================================================================ §6 spec example

EXAMPLE = {
    "rate": {"type": "float", "env": P + "RATE", "max": "1e0"},
    "price": {"type": "float", "default": "19.999", "precision": 2},
    "limit": {"type": "integer", "env": P + "LIMIT"},
    "debug": {"type": "boolean", "env": P + "DEBUG"},
    "label": {"type": "string", "default": "${rate}/${price}"},
}
EX_ENV = {P + "RATE": "2.5E-1", P + "DEBUG": "ON", P + "LIMIT": "1_500"}


def test_example_json(tmp_path):
    proc = run(tmp_path, EXAMPLE, env=EX_ENV)
    data = ok(proc)
    assert data == {"rate": 0.25, "price": 20.0, "limit": 1500, "debug": True,
                    "label": "0.25/20.00"}
    assert list(data) == ["rate", "price", "limit", "debug", "label"]
    assert raw_leaf(proc.stdout, "rate") == "0.25"
    assert raw_leaf(proc.stdout, "price") == "20.00"
    assert raw_leaf(proc.stdout, "limit") == "1500"
    assert raw_leaf(proc.stdout, "debug") == "true"


def test_example_env_format(tmp_path):
    proc = run(tmp_path, EXAMPLE, flags=["--format", "env"], env=EX_ENV)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == (
        "DEBUG=true\n"
        "LABEL=0.25/20.00\n"
        "LIMIT=1500\n"
        "PRICE=20.00\n"
        "RATE=0.25\n"
    )


def test_example_float_precision_flag(tmp_path):
    proc = run(tmp_path, EXAMPLE, flags=["--float-precision", "1"], env=EX_ENV)
    data = ok(proc)
    assert raw_leaf(proc.stdout, "rate") == "0.2"
    assert raw_leaf(proc.stdout, "price") == "20.00"
    assert data["label"] == "0.2/20.00"


def test_example_rate_over_max(tmp_path):
    env = dict(EX_ENV, **{P + "RATE": "1.5"})
    err = jerr(run(tmp_path, EXAMPLE, flags=JSON, env=env), "CONSTRAINT",
               {"path", "source", "constraint", "type", "value"})
    assert (err["path"], err["constraint"], err["value"]) == ("rate", "max", "1.5")


def test_example_rate_nan(tmp_path):
    env = dict(EX_ENV, **{P + "RATE": "nan"})
    err = jerr(run(tmp_path, EXAMPLE, flags=JSON, env=env), "PARSE",
               {"path", "source", "type", "value"})
    assert (err["path"], err["type"], err["value"]) == ("rate", "float", "nan")


# ================================================================ §5 fixed precision


@pytest.mark.parametrize("n,raw,text", [
    ("2", "0.5", "0.50"),
    ("2", "1.239", "1.24"),
    ("2", "-0.001", "0.00"),
    ("2", "-0.005", "-0.01"),
    ("2", "0.125", "0.12"),
    ("2", "0.375", "0.38"),
    ("2", "2.675", "2.67"),
    ("2", "1.005", "1.00"),
    ("1", "0.25", "0.2"),
    ("1", "0.35", "0.3"),
    ("1", "0.45", "0.5"),
    ("1", "3", "3.0"),
    ("3", "1e-7", "0.000"),
    ("3", "-1e3", "-1000.000"),
    ("6", "1.5", "1.500000"),
    ("6", "0.0000001", "0.000000"),
    ("6", "0.0000005", "0.000000"),
    ("15", "0.1", "0.100000000000000"),
    ("1", "1e23", "99999999999999991611392.0"),
])
def test_float_precision_flag_rounding(tmp_path, n, raw, text):
    proc = farg(tmp_path, raw, flags=["--float-precision", n])
    data = ok(proc)
    assert raw_leaf(proc.stdout, "f") == text
    assert data["f"] == float(text)


@pytest.mark.parametrize("n,raw,text", [("2", "0.5", "0.50"), ("1", "0.25", "0.2"), ("2", "-0.001", "0.00")])
def test_precision_field_rounding(tmp_path, n, raw, text):
    proc = farg(tmp_path, raw, extra={"precision": int(n)})
    ok(proc)
    assert raw_leaf(proc.stdout, "f") == text


def test_precision_field_wins_over_flag(tmp_path):
    schema = {"a": {"type": "float", "default": "1.23456", "precision": 3},
              "b": {"type": "float", "default": "1.23456"},
              "c": {"type": "float", "default": "1.23456", "precision": 1}}
    proc = run(tmp_path, schema, flags=["--float-precision", "2"])
    ok(proc)
    assert raw_leaf(proc.stdout, "a") == "1.235"
    assert raw_leaf(proc.stdout, "b") == "1.23"
    assert raw_leaf(proc.stdout, "c") == "1.2"


def test_precision_field_without_flag_others_shortest(tmp_path):
    schema = {"a": {"type": "float", "default": "0.5", "precision": 4},
              "b": {"type": "float", "default": "0.50"}}
    proc = run(tmp_path, schema)
    ok(proc)
    assert raw_leaf(proc.stdout, "a") == "0.5000"
    assert raw_leaf(proc.stdout, "b") == "0.5"


def test_precision_in_env_and_flat_formats(tmp_path):
    schema = {"g": {"f": {"type": "float", "default": "0.5"}}}
    env_out = run(tmp_path, schema, flags=["--float-precision", "3", "--format", "env"])
    assert env_out.returncode == 0, env_out.stderr
    assert env_out.stdout == "G_F=0.500\n"
    flat = run(tmp_path, schema, flags=["--format", "flat", "--float-precision", "3"])
    assert flat.returncode == 0, flat.stderr
    assert raw_leaf(flat.stdout, "g.f") == "0.500"


def test_precision_in_explain(tmp_path):
    schema = {"f": {"type": "float", "default": "1.239", "env": P + "F", "precision": 2}}
    proc = run(tmp_path, schema, flags=["--explain"], env={P + "F": "5e-1"})
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["f"]["value"] == "0.50"
    assert report["f"]["values"] == {"default": "1.24", "env": "0.50"}


def test_precision_applies_to_every_source(tmp_path):
    f = tmp_path / "v.txt"
    f.write_text("1.239\n")
    schema = {"d": {"type": "float", "default": "1.239"},
              "e": {"type": "float", "env": P + "E"},
              "f": {"type": "float", "file": str(f)},
              "a": {"type": "float", "arg": "a"}}
    proc = run(tmp_path, schema, flags=["--float-precision", "2"],
               args=["--a=1.239"], env={P + "E": "1.239"})
    ok(proc)
    for name in "defa":
        assert raw_leaf(proc.stdout, name) == "1.24", name


def test_precision_interpolated_default(tmp_path):
    schema = {"n": {"type": "integer", "default": "1"},
              "f": {"type": "float", "default": "${n}.25", "precision": 1},
              "s": {"type": "string", "default": "[${f}]"}}
    proc = run(tmp_path, schema)
    data = ok(proc)
    assert raw_leaf(proc.stdout, "f") == "1.2"
    assert data["s"] == "[1.2]"


def test_precision_other_types_unaffected(tmp_path):
    schema = {"i": {"type": "integer", "default": "1_5"},
              "s": {"type": "string", "default": "1.239"},
              "d": {"type": "duration", "default": "90s"},
              "b": {"type": "boolean", "default": "on"}}
    proc = run(tmp_path, schema, flags=["--float-precision", "2"])
    assert ok(proc) == {"i": 15, "s": "1.239", "d": "1m30s", "b": True}
    assert raw_leaf(proc.stdout, "i") == "15"


def test_precision_rounded_max(tmp_path):
    accepted = fenv(tmp_path, "float", "0.14", extra={"max": "0.1", "precision": 1})
    assert ok(accepted) == {"v": 0.1}
    assert raw_leaf(accepted.stdout, "v") == "0.1"
    proc = fenv(tmp_path, "float", "0.16", flags=JSON, extra={"max": "0.1", "precision": 1})
    err = jerr(proc, "CONSTRAINT", {"path", "source", "constraint", "type", "value"})
    assert err["constraint"] == "max" and err["value"] == "0.16"


def test_precision_flag_rounds_bounds(tmp_path):
    proc = fenv(tmp_path, "float", "0.96", flags=["--float-precision", "1"], extra={"min": "1.04"})
    assert ok(proc) == {"v": 1.0}
    assert raw_leaf(proc.stdout, "v") == "1.0"


def test_precision_rounded_choices(tmp_path):
    proc = fenv(tmp_path, "float", "0.08", extra={"choices": ["0.12", "0.5"], "precision": 1})
    assert ok(proc) == {"v": 0.1}
    bad = fenv(tmp_path, "float", "0.16", flags=JSON,
               extra={"choices": ["0.12", "0.5"], "precision": 1})
    err = jerr(bad, "CONSTRAINT", {"path", "source", "constraint", "type", "value"})
    assert err["constraint"] == "choices"


def test_precision_with_watch_runtime_values(tmp_path, fake):
    schema = {"f": {"type": "float", "default": "1", "primary-store": "k/f"},
              "s": {"type": "string", "default": "<${f}>"}}
    fake.watch_script[0] = [{"key": "k/f", "value": "2.5", "version": 1}]
    fake.watch_script[1] = [{"key": "k/f", "value": "2.504", "version": 2}]
    fake.watch_script[2] = [{"key": "k/f", "value": "3.14159", "version": 3}]
    proc = run_watch(tmp_path, schema,
                     flags=primary(fake.url) + ["--watch", "--float-precision", "2"])
    assert proc.returncode != 0
    seed, config, runtime = split_output(lines(proc.stdout))
    assert ("f", "1.00") in [(e["path"], e["current"]) for e in seed]
    assert config == {"f": 1.0, "s": "<1.00>"}
    config_line = [ln for ln in proc.stdout.splitlines()
                   if ln.strip() and "current" not in ln][0]
    assert raw_leaf(config_line, "f") == "1.00"
    got = [(e["path"], e["previous"], e["current"]) for e in runtime]
    assert got == [
        ("f", "1.00", "2.50"),
        ("s", "<1.00>", "<2.50>"),
        ("f", "2.50", "3.14"),
        ("s", "<2.50>", "<3.14>"),
    ]


# ================================================================ §5 errors


@pytest.mark.parametrize("value", ["0", "16", "abc", "2.5", "-1", "", "1e1", "100"])
def test_float_precision_flag_invalid(tmp_path, value):
    schema = {"f": {"type": "float", "default": "1"}}
    err = jerr(run(tmp_path, schema, flags=JSON + ["--float-precision", value]),
               "USAGE", {"flag", "value"})
    assert err["flag"] == "--float-precision" and err["value"] == value


def test_float_precision_flag_invalid_text(tmp_path):
    schema = {"f": {"type": "float", "default": "1"}}
    proc = run(tmp_path, schema, flags=["--float-precision", "99"])
    terr(proc, "USAGE", "--float-precision", "99")
    assert proc.stdout == ""


def test_float_precision_flag_without_value(tmp_path):
    err = jerr(invoke(tmp_path, JSON + ["--float-precision"]), "USAGE", {"flag"})
    assert err["flag"] == "--float-precision"


@pytest.mark.parametrize("n", ["1", "15"])
def test_float_precision_flag_bounds_accepted(tmp_path, n):
    proc = run(tmp_path, {"f": {"type": "float", "default": "2"}}, flags=["--float-precision", n])
    ok(proc)
    assert raw_leaf(proc.stdout, "f") == "2." + "0" * int(n)


@pytest.mark.parametrize("decl", [
    {"type": "float", "default": "1", "precision": "2"},
    {"type": "float", "default": "1", "precision": True},
    {"type": "float", "default": "1", "precision": 0},
    {"type": "float", "default": "1", "precision": 16},
    {"type": "float", "default": "1", "precision": -1},
    {"type": "float", "default": "1", "precision": 2.5},
    {"type": "float", "default": "1", "precision": None},
    {"type": "float", "default": "1", "precision": [2]},
    {"type": "integer", "default": "1", "precision": 2},
    {"type": "string", "default": "1", "precision": 2},
    {"type": "duration", "default": "1s", "precision": 2},
], ids=["string", "bool", "zero", "sixteen", "negative", "fraction", "null", "list",
        "on-integer", "on-string", "on-duration"])
def test_precision_field_invalid(tmp_path, decl):
    schema = {"g": {"a": decl}}
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field"})
    assert err["path"] == "g.a" and err["field"] == "precision"


def test_precision_field_invalid_text(tmp_path):
    schema = {"a": {"type": "integer", "default": "1", "precision": 2}}
    terr(run(tmp_path, schema), "SCHEMA", "a", "precision")


@pytest.mark.parametrize("value", [2, "2", True])
def test_group_with_precision_annotation(tmp_path, value):
    schema = {"g": {"precision": value, "x": {"type": "float", "default": "1"}}}
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field"})
    assert err["path"] == "g" and err["field"] == "precision"


def test_precision_schema_error_before_flag_application(tmp_path):
    schema = {"a": {"type": "float", "default": "1", "precision": 0}}
    err = jerr(run(tmp_path, schema, flags=JSON + ["--float-precision", "2"]), "SCHEMA",
               {"path", "field"})
    assert err["field"] == "precision"
