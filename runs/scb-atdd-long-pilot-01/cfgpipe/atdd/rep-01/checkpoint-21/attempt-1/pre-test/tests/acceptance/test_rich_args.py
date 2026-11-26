"""Acceptance tests for cfgpipe checkpoint 18: richer argument matching.

Separate-token values, boolean switches (with optional true/false value and
--no-N), `--` terminator, list/map accumulation, missing-value USAGE errors,
`arg-aliases` and `--strict-args`. Driven only through `python cfgpipe.py`.
"""
import json

import pytest

from test_complete_errors import (
    JSON,
    P,
    invoke,
    jerr,
    run,
    schema_file,
)


UNREACHABLE = "http://127.0.0.1:1"


def ok(proc):
    assert proc.returncode == 0, f"exit={proc.returncode} stderr={proc.stderr!r}"
    data = json.loads(proc.stdout)
    assert isinstance(data, dict)
    return data


EXAMPLE = {
    "port": {"type": "integer", "default": "80", "arg": "port", "arg-aliases": ["p"]},
    "verbose": {"type": "boolean", "default": "false", "arg": "verbose"},
    "color": {"type": "boolean", "default": "true", "arg": "color"},
    "tags": {"type": "list", "default": "", "arg": "tag"},
}


def ex(tmp_path, *args, flags=()):
    return run(tmp_path, EXAMPLE, flags=flags, args=list(args))


# ================================================================ spec examples


def test_example_mixed_forms(tmp_path):
    data = ok(ex(tmp_path, "--port", "1", "-p", "2", "--verbose", "--tag", "a", "-tag=b"))
    assert data == {"port": 2, "verbose": True, "color": True, "tags": ["a", "b"]}


def test_example_switch_value_and_negation(tmp_path):
    data = ok(ex(tmp_path, "--verbose", "FALSE", "--no-color"))
    assert data["verbose"] is False and data["color"] is False


def test_example_ignored_tokens(tmp_path):
    data = ok(ex(tmp_path, "--verbose", "maybe", "--no-port", "--colour"))
    assert data == {"port": 80, "verbose": True, "color": True, "tags": []}


def test_example_strict_args_rejects_ignored(tmp_path):
    proc = ex(tmp_path, "--verbose", "maybe", "--no-port", "--colour",
              flags=JSON + ["--strict-args"])
    err = jerr(proc, "USAGE", {"flag"})
    assert err["flag"] == "maybe"


def test_example_double_dash_ends_matching(tmp_path):
    data = ok(ex(tmp_path, "--tag", "a", "--", "--tag", "b", "--port"))
    assert data["tags"] == ["a"] and data["port"] == 80


def test_example_missing_value(tmp_path):
    err = jerr(ex(tmp_path, "--tag", "a", "--port", flags=JSON), "USAGE", {"flag"})
    assert err["flag"] == "--port"
    assert "port" in err["message"]


def test_example_value_consumed_whatever_it_looks_like(tmp_path):
    proc = ex(tmp_path, "--port", "--verbose", flags=JSON)
    err = jerr(proc, "PARSE", {"path", "source", "type", "value"})
    assert err["path"] == "port" and err["source"] == "arg"
    assert err["value"] == "--verbose"


# ================================================================ separate values


def test_separate_value_single_dash(tmp_path):
    schema = {"port": {"type": "integer", "arg": "port"}}
    assert ok(run(tmp_path, schema, args=["-port", "8001"])) == {"port": 8001}


def test_separate_negative_value(tmp_path):
    schema = {"offset": {"type": "integer", "arg": "offset"}}
    assert ok(run(tmp_path, schema, args=["--offset", "-5"])) == {"offset": -5}


def test_separate_value_may_be_double_dash(tmp_path):
    # a non-switch name consumes the next candidate, but `--` ends matching first
    schema = {"s": {"type": "string", "default": "d", "arg": "s"}}
    err = jerr(run(tmp_path, schema, flags=JSON, args=["--s", "--"]), "USAGE", {"flag"})
    assert err["flag"] == "--s"


def test_separate_value_with_equals_kept_verbatim(tmp_path):
    schema = {"url": {"type": "string", "arg": "url"}}
    assert ok(run(tmp_path, schema, args=["--url", "a=b"])) == {"url": "a=b"}


def test_equals_empty_value(tmp_path):
    schema = {"s": {"type": "string", "default": "d", "arg": "s"}}
    assert ok(run(tmp_path, schema, args=["--s="])) == {"s": ""}


def test_consumed_value_not_reinterpreted(tmp_path):
    schema = {"a": {"type": "string", "default": "x", "arg": "a"},
              "b": {"type": "string", "default": "y", "arg": "b"}}
    data = ok(run(tmp_path, schema, args=["--a", "--b", "--b", "z"]))
    assert data == {"a": "--b", "b": "z"}


def test_bare_tokens_ignored(tmp_path):
    schema = {"a": {"type": "string", "default": "x", "arg": "a"}}
    assert ok(run(tmp_path, schema, args=["a", "stray", "--unknown", "-"])) == {"a": "x"}


def test_unknown_name_does_not_consume(tmp_path):
    schema = {"a": {"type": "string", "default": "x", "arg": "a"}}
    data = ok(run(tmp_path, schema, args=["--other", "--a", "v"]))
    assert data == {"a": "v"}


def test_last_occurrence_wins_earlier_not_parsed(tmp_path):
    schema = {"port": {"type": "integer", "arg": "port"}}
    data = ok(run(tmp_path, schema, args=["--port", "xyz", "--port=5"]))
    assert data == {"port": 5}


def test_last_value_reported_in_parse_error(tmp_path):
    schema = {"port": {"type": "integer", "arg": "port"}}
    proc = run(tmp_path, schema, flags=JSON, args=["--port", "1", "-port", "bad"])
    err = jerr(proc, "PARSE", {"path", "source", "type", "value"})
    assert (err["path"], err["source"], err["value"]) == ("port", "arg", "bad")


def test_shared_arg_name_each_gets_occurrences(tmp_path):
    schema = {"a": {"type": "string", "arg": "x"},
              "b": {"type": "integer", "arg": "x"}}
    assert ok(run(tmp_path, schema, args=["--x", "7"])) == {"a": "7", "b": 7}


# ================================================================ switches


@pytest.mark.parametrize("args,expected", [
    (["--verbose"], True),
    (["-verbose"], True),
    (["--verbose", "true"], True),
    (["--verbose", "false"], False),
    (["--verbose", "False"], False),
    (["--verbose", "TRUE"], True),
    (["--no-verbose"], False),
    (["-no-verbose"], False),
    (["--verbose=false"], False),
    (["--verbose=yes"], True),
    (["--verbose", "--no-verbose"], False),
    (["--no-verbose", "--verbose"], True),
    (["--no-verbose", "true"], False),
], ids=lambda v: " ".join(v) if isinstance(v, list) else str(v))
def test_switch_forms(tmp_path, args, expected):
    schema = {"verbose": {"type": "boolean", "default": "false", "arg": "verbose"}}
    if expected is False:
        schema["verbose"]["default"] = "true"
    assert ok(run(tmp_path, schema, args=args)) == {"verbose": expected}


def test_switch_does_not_consume_other_words(tmp_path):
    schema = {"v": {"type": "boolean", "default": "false", "arg": "v"},
              "n": {"type": "string", "default": "d", "arg": "n"}}
    data = ok(run(tmp_path, schema, args=["--v", "enabled", "--v", "--n", "x"]))
    assert data == {"v": True, "n": "x"}


def test_no_form_does_not_consume_value(tmp_path):
    schema = {"v": {"type": "boolean", "default": "true", "arg": "v"},
              "w": {"type": "boolean", "default": "true", "arg": "w"}}
    data = ok(run(tmp_path, schema, args=["--no-v", "false", "--w", "false"]))
    assert data == {"v": False, "w": False}


def test_switch_at_end_without_value(tmp_path):
    schema = {"v": {"type": "boolean", "default": "false", "arg": "v"}}
    assert ok(run(tmp_path, schema, args=["--v"])) == {"v": True}


def test_no_equals_is_not_negation(tmp_path):
    schema = {"v": {"type": "boolean", "default": "true", "arg": "v"}}
    assert ok(run(tmp_path, schema, args=["--no-v=x"])) == {"v": True}


def test_no_form_for_non_switch_ignored(tmp_path):
    schema = {"port": {"type": "integer", "default": "1", "arg": "port"}}
    assert ok(run(tmp_path, schema, args=["--no-port", "5"])) == {"port": 1}


def test_name_shared_with_non_boolean_is_not_switch(tmp_path):
    schema = {"a": {"type": "boolean", "default": "false", "arg": "x"},
              "b": {"type": "string", "default": "d", "arg": "x"}}
    data = ok(run(tmp_path, schema, args=["--x", "on"]))
    assert data == {"a": True, "b": "on"}
    # --no-x is not a negation since x is not a switch
    data = ok(run(tmp_path, schema, args=["--no-x"]))
    assert data == {"a": False, "b": "d"}


def test_name_shared_with_non_boolean_missing_value(tmp_path):
    schema = {"a": {"type": "boolean", "default": "false", "arg": "x"},
              "b": {"type": "string", "default": "d", "arg": "x"}}
    err = jerr(run(tmp_path, schema, flags=JSON, args=["-x"]), "USAGE", {"flag"})
    assert err["flag"] == "-x"


def test_shared_switch_name_all_boolean(tmp_path):
    schema = {"a": {"type": "boolean", "default": "false", "arg": "x"},
              "b": {"type": "boolean", "default": "true", "arg": "x"}}
    assert ok(run(tmp_path, schema, args=["--x"])) == {"a": True, "b": True}
    assert ok(run(tmp_path, schema, args=["--no-x"])) == {"a": False, "b": False}


def test_switch_invalid_equals_value_is_parse_error(tmp_path):
    schema = {"v": {"type": "boolean", "default": "false", "arg": "v"}}
    proc = run(tmp_path, schema, flags=JSON, args=["--v=maybe"])
    err = jerr(proc, "PARSE", {"path", "source", "type", "value"})
    assert (err["path"], err["source"], err["value"]) == ("v", "arg", "maybe")


def test_explicit_arg_named_no_prefix_wins(tmp_path):
    schema = {"v": {"type": "boolean", "default": "true", "arg": "v"},
              "nv": {"type": "string", "default": "d", "arg": "no-v"}}
    data = ok(run(tmp_path, schema, args=["--no-v", "val"]))
    assert data == {"v": True, "nv": "val"}


# ================================================================ double dash


def test_double_dash_ends_everything(tmp_path):
    schema = {"a": {"type": "string", "default": "x", "arg": "a"}}
    assert ok(run(tmp_path, schema, args=["--", "--a=1"])) == {"a": "x"}


def test_double_dash_after_value(tmp_path):
    schema = {"a": {"type": "string", "default": "x", "arg": "a"}}
    assert ok(run(tmp_path, schema, args=["--a=1", "--", "--a=2"])) == {"a": "1"}


def test_double_dash_switch_value_not_consumed(tmp_path):
    schema = {"v": {"type": "boolean", "default": "true", "arg": "v"}}
    assert ok(run(tmp_path, schema, args=["--v", "--", "false"])) == {"v": True}


# ================================================================ list / map


def test_list_accumulates(tmp_path):
    schema = {"tags": {"type": "list", "arg": "tag"}}
    data = ok(run(tmp_path, schema, args=["--tag", "a", "--tag", "b,c"]))
    assert data == {"tags": ["a", "b", "c"]}


def test_list_accumulates_mixed_forms(tmp_path):
    schema = {"tags": {"type": "list", "default": "z", "arg": "tag"}}
    data = ok(run(tmp_path, schema, args=["-tag=x", "--tag", "y", "--tag=w"]))
    assert data == {"tags": ["x", "y", "w"]}


def test_list_single_occurrence(tmp_path):
    schema = {"tags": {"type": "list", "default": "z", "arg": "tag"}}
    assert ok(run(tmp_path, schema, args=["--tag=a,b"])) == {"tags": ["a", "b"]}


def test_map_accumulates(tmp_path):
    schema = {"m": {"type": "map", "arg": "m"}}
    data = ok(run(tmp_path, schema, args=["--m", "a:1", "--m=b:2,c:3"]))
    assert data == {"m": {"a": "1", "b": "2", "c": "3"}}


def test_map_parse_error_value_is_joined(tmp_path):
    schema = {"m": {"type": "map", "arg": "m"}}
    proc = run(tmp_path, schema, flags=JSON, args=["--m", "a:1", "--m", "bad"])
    err = jerr(proc, "PARSE", {"path", "source", "type", "value"})
    assert (err["path"], err["source"], err["value"]) == ("m", "arg", "a:1,bad")


def test_list_explain_value_is_joined(tmp_path):
    schema = {"tags": {"type": "list", "arg": "tag"}}
    proc = run(tmp_path, schema, flags=["--explain"], args=["--tag", "a", "--tag", "b"])
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["tags"]["source"] == "arg"
    assert report["tags"]["values"]["arg"] == "a,b"


# ================================================================ missing value


def test_missing_value_single_dash_flag_as_written(tmp_path):
    schema = {"port": {"type": "integer", "arg": "port"}}
    err = jerr(run(tmp_path, schema, flags=JSON, args=["-port"]), "USAGE", {"flag"})
    assert err["flag"] == "-port"
    assert "port" in err["message"]


def test_missing_value_text_format(tmp_path):
    schema = {"port": {"type": "integer", "default": "1", "arg": "port"}}
    proc = run(tmp_path, schema, args=["--port"])
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert "--port" in proc.stderr


def test_missing_value_before_sources_read(tmp_path):
    schema = {"port": {"type": "integer", "arg": "port"},
              "bad": {"type": "integer", "env": P + "BAD"}}
    proc = run(tmp_path, schema, flags=JSON, args=["--port"], env={P + "BAD": "nope"})
    err = jerr(proc, "USAGE", {"flag"})
    assert err["flag"] == "--port"


def test_missing_value_before_store_contacted(tmp_path):
    schema = {"port": {"type": "integer", "arg": "port"},
              "k": {"type": "string", "primary-store": "app/k"}}
    proc = run(tmp_path, schema, flags=JSON + ["--primary-store", UNREACHABLE],
               args=["--port"])
    err = jerr(proc, "USAGE", {"flag"})
    assert err["flag"] == "--port"


def test_schema_error_before_missing_value(tmp_path):
    schema = {"port": {"type": "integer", "arg": "port"},
              "x": {"type": "quaternion"}}
    proc = run(tmp_path, schema, flags=JSON, args=["--port"])
    assert proc.returncode == 3, proc.stderr


def test_print_priority_does_not_examine_candidates(tmp_path):
    schema = {"port": {"type": "integer", "arg": "port"}}
    proc = run(tmp_path, schema, flags=["--print-priority"], args=["--port"])
    assert proc.returncode == 0, proc.stderr
    assert "port" in json.loads(proc.stdout)


def test_missing_value_after_equals_form_is_not_missing(tmp_path):
    schema = {"port": {"type": "integer", "default": "1", "arg": "port"}}
    assert ok(run(tmp_path, schema, args=["--port=2"])) == {"port": 2}


# ================================================================ arg-aliases


def test_alias_all_forms(tmp_path):
    schema = {"port": {"type": "integer", "arg": "port", "arg-aliases": ["p", "listen"]}}
    assert ok(run(tmp_path, schema, args=["-p", "3"])) == {"port": 3}
    assert ok(run(tmp_path, schema, args=["--listen=4"])) == {"port": 4}
    assert ok(run(tmp_path, schema, args=["--p=1", "--port", "2", "--listen", "5"])) == {"port": 5}
    assert ok(run(tmp_path, schema, args=["--listen", "5", "-p=6"])) == {"port": 6}


def test_alias_switch_and_negation(tmp_path):
    schema = {"v": {"type": "boolean", "default": "false", "arg": "verbose",
                    "arg-aliases": ["V"]}}
    assert ok(run(tmp_path, schema, args=["-V"])) == {"v": True}
    assert ok(run(tmp_path, schema, args=["--verbose", "--no-V"])) == {"v": False}
    assert ok(run(tmp_path, schema, args=["--V", "false"])) == {"v": False}


def test_alias_list_accumulates_across_names(tmp_path):
    schema = {"tags": {"type": "list", "arg": "tag", "arg-aliases": ["t"]}}
    data = ok(run(tmp_path, schema, args=["--tag", "a", "-t", "b", "--tag=c"]))
    assert data == {"tags": ["a", "b", "c"]}


def test_alias_missing_value(tmp_path):
    schema = {"port": {"type": "integer", "arg": "port", "arg-aliases": ["p"]}}
    err = jerr(run(tmp_path, schema, flags=JSON, args=["-p"]), "USAGE", {"flag"})
    assert err["flag"] == "-p"
    assert "p" in err["message"]


def test_alias_empty_array(tmp_path):
    schema = {"port": {"type": "integer", "arg": "port", "arg-aliases": []}}
    assert ok(run(tmp_path, schema, args=["--port", "9"])) == {"port": 9}


def test_alias_explain_source_is_arg(tmp_path):
    schema = {"port": {"type": "integer", "default": "1", "arg": "port",
                       "arg-aliases": ["p"]}}
    proc = run(tmp_path, schema, flags=["--explain"], args=["-p", "7"])
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["port"]["source"] == "arg"
    assert report["port"]["value"] == "7"
    assert report["port"]["values"] == {"default": "1", "arg": "7"}


def test_alias_parse_error_source_arg(tmp_path):
    schema = {"port": {"type": "integer", "arg": "port", "arg-aliases": ["p"]}}
    proc = run(tmp_path, schema, flags=JSON, args=["-p", "zz"])
    err = jerr(proc, "PARSE", {"path", "source", "type", "value"})
    assert (err["source"], err["value"]) == ("arg", "zz")


@pytest.mark.parametrize("aliases", ["p", ["p", 1], {"p": 1}, [["p"]], None, True],
                         ids=["string", "mixed", "object", "nested", "null", "bool"])
def test_alias_not_array_of_strings(tmp_path, aliases):
    schema = {"g": {"port": {"type": "integer", "default": "1", "arg": "port",
                             "arg-aliases": aliases}}}
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field"})
    assert err["path"] == "g.port" and err["field"] == "arg-aliases"


def test_alias_without_arg(tmp_path):
    schema = {"port": {"type": "integer", "default": "1", "arg-aliases": ["p"]}}
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field"})
    assert err["path"] == "port" and err["field"] == "arg-aliases"


def test_group_with_non_object_arg_aliases(tmp_path):
    schema = {"g": {"arg-aliases": ["p"],
                    "x": {"type": "string", "default": "a"}}}
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field"})
    assert err["path"] == "g" and err["field"] == "arg-aliases"


# ================================================================ --strict-args


def test_strict_args_all_valid(tmp_path):
    data = ok(ex(tmp_path, "--port", "1", "-p=2", "--verbose", "true", "--no-color",
                 "--tag", "a", "--", "junk", "--whatever", flags=["--strict-args"]))
    assert data == {"port": 2, "verbose": True, "color": False, "tags": ["a"]}


def test_strict_args_no_candidates(tmp_path):
    assert ok(ex(tmp_path, flags=["--strict-args"]))["port"] == 80


@pytest.mark.parametrize("args,flag", [
    (["stray"], "stray"),
    (["--colour"], "--colour"),
    (["--port", "1", "-x=1"], "-x=1"),
    (["--no-port"], "--no-port"),
    (["--no-color=x"], "--no-color=x"),
    (["--verbose", "y"], "y"),
    (["--tag", "a", "b", "c"], "b"),
    (["-"], "-"),
], ids=["bare", "unknown", "unknown-eq", "no-nonswitch", "no-eq", "switch-word",
        "first-ignored", "single-dash"])
def test_strict_args_rejects(tmp_path, args, flag):
    err = jerr(ex(tmp_path, *args, flags=JSON + ["--strict-args"]), "USAGE", {"flag"})
    assert err["flag"] == flag


def test_strict_args_text_format(tmp_path):
    proc = ex(tmp_path, "oops", flags=["--strict-args"])
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert "oops" in proc.stderr


def test_strict_args_before_sources_read(tmp_path):
    schema = {"bad": {"type": "integer", "env": P + "BAD"}}
    proc = run(tmp_path, schema, flags=JSON + ["--strict-args"], args=["zzz"],
               env={P + "BAD": "nope"})
    err = jerr(proc, "USAGE", {"flag"})
    assert err["flag"] == "zzz"


def test_strict_args_before_store_contacted(tmp_path):
    schema = {"k": {"type": "string", "primary-store": "app/k"}}
    proc = run(tmp_path, schema,
               flags=JSON + ["--strict-args", "--primary-store", UNREACHABLE],
               args=["zzz"])
    err = jerr(proc, "USAGE", {"flag"})
    assert err["flag"] == "zzz"


def test_strict_args_with_explain(tmp_path):
    proc = ex(tmp_path, "--port", "5", flags=["--strict-args", "--explain"])
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["port"]["source"] == "arg"
    proc = ex(tmp_path, "junk", flags=JSON + ["--strict-args", "--explain"])
    assert jerr(proc, "USAGE", {"flag"})["flag"] == "junk"


def test_strict_args_with_format_env(tmp_path):
    schema = {"port": {"type": "integer", "default": "1", "arg": "port"}}
    proc = run(tmp_path, schema, flags=["--strict-args", "--format", "env"],
               args=["--port", "3"])
    assert proc.returncode == 0, proc.stderr
    assert "3" in proc.stdout


def test_strict_args_with_print_priority(tmp_path):
    schema = {"port": {"type": "integer", "arg": "port"}}
    proc = run(tmp_path, schema, flags=["--strict-args", "--print-priority"],
               args=["junk"])
    assert proc.returncode == 0, proc.stderr


def test_without_strict_args_junk_ignored(tmp_path):
    data = ok(ex(tmp_path, "stray", "--colour", "-x=1"))
    assert data == {"port": 80, "verbose": False, "color": True, "tags": []}

