"""Acceptance tests for cfgpipe checkpoint 17: types `size`, `url`,
`hostport` and the `schemes` constraint for `url` parameters.

Driven only through `python cfgpipe.py`.
"""
import json
import re

import pytest

from test_complete_errors import JSON, P, jerr, run, terr
from test_watch_secondary import (  # noqa: F401
    assert_same_events,
    ev,
    fake,
    key_of,
    lines,
    split_output,
)
from test_watch_secondary import fails as fails_watch


def ok(proc):
    assert proc.returncode == 0, f"exit={proc.returncode} stderr={proc.stderr!r}"
    return json.loads(proc.stdout)


def raw_leaf(stdout, name):
    m = re.search(r'"%s"\s*:\s*([^,}\s]+)' % re.escape(name), stdout)
    assert m, f"leaf {name!r} not found in {stdout!r}"
    return m.group(1)


def primary(url):
    return ["--primary-store", url]


# ================================================================ §7 example

EX_SCHEMA = {
    "cache": {"type": "size", "env": P + "CACHE", "min": "1MiB", "max": "1GiB"},
    "api": {"type": "url", "env": P + "API", "schemes": ["https"]},
    "db": {"type": "hostport", "default": "DB:5432"},
    "dsn": {"type": "url", "default": "http://${db}/${cache}"},
}
EX_ENV = {P + "CACHE": "0.5GiB", P + "API": "HTTPS://Api.Example.com:443/v1"}
EX_OUT = {"cache": 536870912, "api": "https://api.example.com/v1",
          "db": "db:5432", "dsn": "http://db:5432/536870912"}


def test_example_json(tmp_path):
    proc = run(tmp_path, EX_SCHEMA, env=EX_ENV)
    assert ok(proc) == EX_OUT
    assert raw_leaf(proc.stdout, "cache") == "536870912"


def test_example_key_order_and_raw_values(tmp_path):
    # Whitespace of the default JSON output is defined by earlier checkpoints;
    # check key order and the raw JSON text of each value.
    proc = run(tmp_path, EX_SCHEMA, env=EX_ENV)
    assert proc.returncode == 0, proc.stderr
    pairs = json.loads(proc.stdout, object_pairs_hook=list)
    assert pairs == list(EX_OUT.items())
    assert raw_leaf(proc.stdout, "cache") == "536870912"
    assert raw_leaf(proc.stdout, "api") == '"https://api.example.com/v1"'
    assert raw_leaf(proc.stdout, "db") == '"db:5432"'



def test_example_env_format(tmp_path):
    proc = run(tmp_path, EX_SCHEMA, flags=["--format", "env"], env=EX_ENV)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == (
        "API=https://api.example.com/v1\n"
        "CACHE=536870912\n"
        "DB=db:5432\n"
        "DSN=http://db:5432/536870912\n")


def test_example_flat_format(tmp_path):
    proc = run(tmp_path, EX_SCHEMA, flags=["--format", "flat"], env=EX_ENV)
    assert ok(proc) == EX_OUT
    assert raw_leaf(proc.stdout, "cache") == "536870912"


def test_example_cache_over_max(tmp_path):
    env = dict(EX_ENV, **{P + "CACHE": "2GB"})
    err = jerr(run(tmp_path, EX_SCHEMA, flags=JSON, env=env), "CONSTRAINT",
               {"path", "source", "constraint", "type", "value"})
    assert err["path"] == "cache" and err["source"] == "env"
    assert err["constraint"] == "max" and err["type"] == "size"
    assert err["value"] == "2GB"


def test_example_api_wrong_scheme(tmp_path):
    env = dict(EX_ENV, **{P + "API": "http://api.example.com/"})
    err = jerr(run(tmp_path, EX_SCHEMA, flags=JSON, env=env), "CONSTRAINT",
               {"path", "source", "constraint", "type", "value"})
    assert err["path"] == "api" and err["source"] == "env"
    assert err["constraint"] == "schemes" and err["type"] == "url"
    assert err["value"] == "http://api.example.com/"


def test_example_api_credentials_parse_error(tmp_path):
    env = dict(EX_ENV, **{P + "API": "https://user@api.example.com/"})
    err = jerr(run(tmp_path, EX_SCHEMA, flags=JSON, env=env), "PARSE",
               {"path", "source", "type", "value"})
    assert err["path"] == "api" and err["source"] == "env"
    assert err["type"] == "url" and err["value"] == "https://user@api.example.com/"


def test_example_api_wrong_scheme_text(tmp_path):
    env = dict(EX_ENV, **{P + "API": "http://api.example.com/"})
    terr(run(tmp_path, EX_SCHEMA, env=env), "CONSTRAINT", "api", "env", "schemes", "url")


# ================================================================ size


@pytest.mark.parametrize("raw,n", [
    ("0", 0),
    ("7", 7),
    ("007B", 7),
    ("1B", 1),
    ("1.0B", 1),
    ("1KB", 1000),
    ("1.5KB", 1500),
    ("1.50KB", 1500),
    ("0.001KB", 1),
    ("0.5KiB", 512),
    ("1KiB", 1024),
    ("2MB", 2000000),
    ("1MiB", 1048576),
    ("1.5MiB", 1572864),
    ("3GB", 3000000000),
    ("1GiB", 1073741824),
    ("0.5GiB", 536870912),
    ("0.25GiB", 268435456),
])
def test_size_values(tmp_path, raw, n):
    schema = {"s": {"type": "size", "env": P + "S"}}
    proc = run(tmp_path, schema, env={P + "S": raw})
    assert ok(proc) == {"s": n}
    assert raw_leaf(proc.stdout, "s") == str(n)


def test_size_huge_exact(tmp_path):
    schema = {"s": {"type": "size", "default": "123456789012345678901GiB"}}
    proc = run(tmp_path, schema)
    n = 123456789012345678901 * 1024 ** 3
    assert ok(proc) == {"s": n}
    assert raw_leaf(proc.stdout, "s") == str(n)


@pytest.mark.parametrize("raw", [
    "1.5B", "0.0001KB", ".5KB", "1.", "1kb", "1 KB", "-1", "+1", "1e3",
    "KB", "1TB", "1kB", "1KIB", "1Kib", "1.5", "0.3KiB", "1,5KB", "1K", "B",
    "1..5KB", " 1KB", "1KB ", "0x10",
])
def test_size_parse_failures(tmp_path, raw):
    schema = {"g": {"s": {"type": "size", "env": P + "S"}}}
    err = jerr(run(tmp_path, schema, flags=JSON, env={P + "S": raw}), "PARSE",
               {"path", "source", "type", "value"})
    assert err["path"] == "g.s" and err["source"] == "env"
    assert err["type"] == "size" and err["value"] == raw


def test_size_parse_failure_text(tmp_path):
    schema = {"s": {"type": "size", "default": "1kb"}}
    terr(run(tmp_path, schema), "PARSE", "s", "default", "size", "1kb")


def test_size_min_max_within(tmp_path):
    schema = {"s": {"type": "size", "env": P + "S", "min": "1KiB", "max": "1MB"}}
    for raw, n in [("1024", 1024), ("1KiB", 1024), ("1MB", 1000000), ("0.5MB", 500000)]:
        assert ok(run(tmp_path, schema, env={P + "S": raw})) == {"s": n}


@pytest.mark.parametrize("raw,constraint", [
    ("1023", "min"), ("1KB", "min"), ("1000001", "max"), ("1MiB", "max"),
])
def test_size_min_max_violations(tmp_path, raw, constraint):
    schema = {"s": {"type": "size", "env": P + "S", "min": "1KiB", "max": "1MB"}}
    err = jerr(run(tmp_path, schema, flags=JSON, env={P + "S": raw}), "CONSTRAINT",
               {"path", "source", "constraint", "type", "value"})
    assert err["constraint"] == constraint and err["value"] == raw
    assert err["type"] == "size"


@pytest.mark.parametrize("bounds,field", [
    ({"min": "1kb"}, "min"),
    ({"max": "-1"}, "max"),
    ({"min": "1.5B"}, "min"),
    ({"min": "2GB", "max": "1GiB"}, "min"),
])
def test_size_bad_bounds_schema_error(tmp_path, bounds, field):
    schema = {"a": dict({"type": "size", "default": "1"}, **bounds)}
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field"})
    assert err["path"] == "a" and err["field"] == field


def test_size_bounds_numeric_not_textual(tmp_path):
    # "1GB" < "1GiB" numerically; equal-sized bounds are fine.
    schema = {"s": {"type": "size", "default": "1000000000", "min": "1GB", "max": "1000MB"}}
    assert ok(run(tmp_path, schema)) == {"s": 1000000000}


# ================================================================ url


@pytest.mark.parametrize("raw,norm", [
    ("HTTP://Example.COM:80/Path?Q=1#Top", "http://example.com/Path?Q=1#Top"),
    ("https://h:8443", "https://h:8443"),
    ("https://h:443", "https://h"),
    ("https://H:443/A", "https://h/A"),
    ("http://h:443", "http://h:443"),
    ("https://h:80/x", "https://h:80/x"),
    ("hTtPs://A-B.c", "https://a-b.c"),
    ("http://localhost:9090", "http://localhost:9090"),
    ("http://10.0.0.1:8080/", "http://10.0.0.1:8080/"),
    ("http://h?X=Y", "http://h?X=Y"),
    ("http://h#Frag", "http://h#Frag"),
    ("http://h:65535/", "http://h:65535/"),
    ("http://h:1", "http://h:1"),
    ("http://H/a/../B?c=@:%20", "http://h/a/../B?c=@:%20"),
    ("http://h/Path//With:Colon", "http://h/Path//With:Colon"),
])
def test_url_normalization(tmp_path, raw, norm):
    schema = {"u": {"type": "url", "env": P + "U"}}
    assert ok(run(tmp_path, schema, env={P + "U": raw})) == {"u": norm}


@pytest.mark.parametrize("raw", [
    "ftp://h", "http//h", "http:/h", "http://", "h", "example.com",
    "http://user@h", "https://user:pw@h/", "http://[::1]", "http://[::1]:80/",
    "http://h:0", "http://h:65536", "http://h:080", "http://h:", "http://h:abc",
    "http://h:80x", "http://h_x", "http://h x", "httpx://h", "ws://h", " http://h",
    "http://h:-1",
])
def test_url_parse_failures(tmp_path, raw):
    schema = {"g": {"u": {"type": "url", "env": P + "U"}}}
    err = jerr(run(tmp_path, schema, flags=JSON, env={P + "U": raw}), "PARSE",
               {"path", "source", "type", "value"})
    assert err["path"] == "g.u" and err["type"] == "url" and err["value"] == raw


@pytest.mark.parametrize("bound", ["min", "max"])
def test_url_min_max_schema_error(tmp_path, bound):
    schema = {"a": {"type": "url", "default": "http://h", bound: "http://a"}}
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field"})
    assert err["path"] == "a" and err["field"] == bound


# ================================================================ hostport


@pytest.mark.parametrize("raw,norm", [
    ("DB.Internal:5432", "db.internal:5432"),
    ("h:1", "h:1"),
    ("h:65535", "h:65535"),
    ("H:80", "h:80"),
    ("H:443", "h:443"),
    ("10.0.0.1:8080", "10.0.0.1:8080"),
    ("My-Host:22", "my-host:22"),
])
def test_hostport_normalization(tmp_path, raw, norm):
    schema = {"h": {"type": "hostport", "arg": "h"}}
    proc = run(tmp_path, schema, args=[f"--h={raw}"])
    assert ok(proc) == {"h": norm}


@pytest.mark.parametrize("raw", [
    "h", ":80", "h:", "h:0", "h:065", "h:65536", "h:80/", "user@h:80",
    "[::1]:80", "http://h:80", "h:-1", "h_x:80", "h:8 0", "h:80:90",
])
def test_hostport_parse_failures(tmp_path, raw):
    schema = {"hp": {"type": "hostport", "arg": "hp"}}
    err = jerr(run(tmp_path, schema, flags=JSON, args=[f"--hp={raw}"]), "PARSE",
               {"path", "source", "type", "value"})
    assert err["path"] == "hp" and err["source"] == "arg"
    assert err["type"] == "hostport" and err["value"] == raw


@pytest.mark.parametrize("bound", ["min", "max"])
def test_hostport_min_max_schema_error(tmp_path, bound):
    schema = {"a": {"type": "hostport", "default": "h:1", bound: "h:1"}}
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field"})
    assert err["path"] == "a" and err["field"] == bound


# ================================================================ schemes


@pytest.mark.parametrize("schemes,raw,norm", [
    (["https"], "HTTPS://X", "https://x"),
    (["http"], "Http://X:80", "http://x"),
    (["http", "https"], "http://x", "http://x"),
    (["https", "http"], "https://x", "https://x"),
])
def test_schemes_accepts(tmp_path, schemes, raw, norm):
    schema = {"u": {"type": "url", "env": P + "U", "schemes": schemes}}
    assert ok(run(tmp_path, schema, env={P + "U": raw})) == {"u": norm}


def test_schemes_violation_members(tmp_path):
    schema = {"svc": {"u": {"type": "url", "default": "HTTPS://h", "schemes": ["http"]}}}
    err = jerr(run(tmp_path, schema, flags=JSON), "CONSTRAINT",
               {"path", "source", "constraint", "type", "value"})
    assert err["path"] == "svc.u" and err["source"] == "default"
    assert err["constraint"] == "schemes" and err["type"] == "url"
    assert err["value"] == "HTTPS://h"


@pytest.mark.parametrize("schemes", [
    [], ["ftp"], ["HTTPS"], ["https", "ftp"], "https", [1], [None], 5, True, None,
])
def test_schemes_invalid_schema_error(tmp_path, schemes):
    schema = {"a": {"type": "url", "default": "https://h", "schemes": schemes}}
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field"})
    assert err["path"] == "a" and err["field"] == "schemes"


@pytest.mark.parametrize("ptype,default", [
    ("string", "https://h"), ("hostport", "h:1"), ("size", "1"), ("integer", "1"),
])
def test_schemes_on_other_type_schema_error(tmp_path, ptype, default):
    schema = {"g": {"a": {"type": ptype, "default": default, "schemes": ["https"]}}}
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field"})
    assert err["path"] == "g.a" and err["field"] == "schemes"


def test_schemes_on_group_schema_error(tmp_path):
    schema = {"g": {"schemes": ["https"], "u": {"type": "url", "default": "https://h"}}}
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field"})
    assert err["path"] == "g" and err["field"] == "schemes"


def test_group_member_named_schemes_is_allowed(tmp_path):
    schema = {"g": {"schemes": {"type": "string", "default": "x"}}}
    assert ok(run(tmp_path, schema)) == {"g": {"schemes": "x"}}


def test_choices_checked_before_schemes(tmp_path):
    schema = {"u": {"type": "url", "default": "http://b", "choices": ["http://a"],
                    "schemes": ["https"]}}
    err = jerr(run(tmp_path, schema, flags=JSON), "CONSTRAINT",
               {"path", "source", "constraint", "type", "value"})
    assert err["constraint"] == "choices"


def test_choice_passes_then_schemes_fails(tmp_path):
    schema = {"u": {"type": "url", "default": "http://a", "choices": ["HTTP://A:80"],
                    "schemes": ["https"]}}
    err = jerr(run(tmp_path, schema, flags=JSON), "CONSTRAINT",
               {"path", "source", "constraint", "type", "value"})
    assert err["constraint"] == "schemes"


# ================================================================ choices


def test_size_choices_compared_by_bytes(tmp_path):
    schema = {"s": {"type": "size", "env": P + "S", "choices": ["1KB", "1KiB"]}}
    assert ok(run(tmp_path, schema, env={P + "S": "1000"})) == {"s": 1000}
    assert ok(run(tmp_path, schema, env={P + "S": "1024B"})) == {"s": 1024}
    err = jerr(run(tmp_path, schema, flags=JSON, env={P + "S": "1MB"}), "CONSTRAINT",
               {"path", "source", "constraint", "type", "value"})
    assert err["constraint"] == "choices" and err["value"] == "1MB"


def test_url_choices_compared_normalized(tmp_path):
    schema = {"u": {"type": "url", "env": P + "U", "choices": ["HTTPS://Api.X:443/v1"]}}
    assert ok(run(tmp_path, schema, env={P + "U": "https://api.x/v1"})) == {"u": "https://api.x/v1"}
    err = jerr(run(tmp_path, schema, flags=JSON, env={P + "U": "https://api.x/V1"}),
               "CONSTRAINT", {"path", "source", "constraint", "type", "value"})
    assert err["constraint"] == "choices"


def test_hostport_choices_compared_normalized(tmp_path):
    schema = {"h": {"type": "hostport", "default": "db:5432", "choices": ["DB:5432"]}}
    assert ok(run(tmp_path, schema)) == {"h": "db:5432"}


@pytest.mark.parametrize("ptype,default,bad", [
    ("size", "1", "1kb"), ("url", "http://h", "ftp://h"), ("hostport", "h:1", "h"),
])
def test_choice_element_must_parse(tmp_path, ptype, default, bad):
    schema = {"a": {"type": ptype, "default": default, "choices": [default, bad]}}
    err = jerr(run(tmp_path, schema, flags=JSON), "SCHEMA", {"path", "field", "value"})
    assert err["path"] == "a" and err["field"] == "choices" and err["value"] == bad


# ================================================================ interpolation


def test_reference_contributes_string_representation(tmp_path):
    schema = {
        "size": {"type": "size", "default": "2KiB"},
        "hp": {"type": "hostport", "default": "H.X:81"},
        "u": {"type": "url", "default": "HTTPS://Y:443/p"},
        "s": {"type": "string", "default": "${size}|${hp}|${u}"},
    }
    assert ok(run(tmp_path, schema)) == {
        "size": 2048, "hp": "h.x:81", "u": "https://y/p",
        "s": "2048|h.x:81|https://y/p"}


def test_interpolated_size_default_parsed(tmp_path):
    schema = {"n": {"type": "string", "default": "3"},
              "s": {"type": "size", "default": "${n}KiB"}}
    assert ok(run(tmp_path, schema)) == {"n": "3", "s": 3072}


def test_interpolated_url_default_normalized(tmp_path):
    schema = {"host": {"type": "string", "default": "EX.COM"},
              "u": {"type": "url", "default": "HTTP://${host}:80/A"}}
    assert ok(run(tmp_path, schema)) == {"host": "EX.COM", "u": "http://ex.com/A"}


def test_interpolated_default_parse_error_value_expanded(tmp_path):
    schema = {"host": {"type": "string", "default": "u@h"},
              "u": {"type": "url", "default": "http://${host}/"}}
    err = jerr(run(tmp_path, schema, flags=JSON), "PARSE", {"path", "source", "type", "value"})
    assert err["path"] == "u" and err["source"] == "default"
    assert err["type"] == "url" and err["value"] == "http://u@h/"


# ================================================================ explain


def test_explain_uses_string_representation(tmp_path):
    schema = {"s": {"type": "size", "default": "1KB", "env": P + "S"},
              "u": {"type": "url", "default": "HTTPS://A:443"},
              "h": {"type": "hostport", "default": "A:1"}}
    proc = run(tmp_path, schema, flags=["--explain"], env={P + "S": "0.5KiB"})
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["s"]["type"] == "size"
    assert report["s"]["source"] == "env"
    assert report["s"]["value"] == "512"
    assert report["s"]["values"] == {"default": "1000", "env": "512"}
    assert report["u"]["type"] == "url" and report["u"]["value"] == "https://a"
    assert report["h"]["type"] == "hostport" and report["h"]["value"] == "a:1"


# ================================================================ other sources


def test_size_from_file_trimmed(tmp_path):
    f = tmp_path / "size.txt"
    f.write_text("  64MiB \n")
    schema = {"s": {"type": "size", "file": str(f)}}
    assert ok(run(tmp_path, schema)) == {"s": 67108864}


def test_url_from_primary_store(tmp_path, fake):
    fake.primary["app/u"] = ("HTTP://Store.Example:80/x", 1)
    schema = {"u": {"type": "url", "primary-store": "app/u"}}
    assert ok(run(tmp_path, schema, flags=primary(fake.url))) == {"u": "http://store.example/x"}


# ================================================================ watch


def test_watch_seed_events_and_config(tmp_path):
    proc = run(tmp_path, EX_SCHEMA, flags=["--watch"], env=EX_ENV)
    assert proc.returncode == 0, proc.stderr
    seed, config, runtime = split_output(lines(proc.stdout))
    assert_same_events(seed, [
        ev("cache", "size", "", "536870912"),
        ev("api", "url", "", "https://api.example.com/v1"),
        ev("db", "hostport", "", "db:5432"),
        ev("dsn", "url", "", "http://db:5432/536870912"),
    ])
    assert config == EX_OUT
    assert runtime == []


def test_watch_size_runtime_events(tmp_path, fake):
    fake.primary["k/s"] = ("1KB", 1)
    fake.watch_script[0] = [{"key": "k/s", "value": "1000", "version": 2}]   # same bytes
    fake.watch_script[1] = [{"key": "k/s", "value": "1kb", "version": 3}]    # unparsable
    fake.watch_script[2] = [{"key": "k/s", "value": "2KiB", "version": 4}]
    schema = {"s": {"type": "size", "primary-store": "k/s"}}
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    fails_watch(proc)
    seed, config, runtime = split_output(lines(proc.stdout))
    assert [key_of(e) for e in seed] == [key_of(ev("s", "size", "", "1000"))]
    assert config == {"s": 1000}
    assert [key_of(e) for e in runtime] == [key_of(ev("s", "size", "1000", "2048"))]


def test_watch_size_runtime_max_violation_skipped(tmp_path, fake):
    fake.primary["k/s"] = ("1KB", 1)
    fake.watch_script[0] = [{"key": "k/s", "value": "1MiB", "version": 2}]
    fake.watch_script[1] = [{"key": "k/s", "value": "2KB", "version": 3}]
    schema = {"s": {"type": "size", "primary-store": "k/s", "max": "1MB"}}
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    fails_watch(proc)
    _, _, runtime = split_output(lines(proc.stdout))
    assert [key_of(e) for e in runtime] == [key_of(ev("s", "size", "1000", "2000"))]


def test_watch_url_runtime_schemes_violation_skipped(tmp_path, fake):
    fake.primary["k/u"] = ("https://a", 1)
    fake.watch_script[0] = [{"key": "k/u", "value": "http://b", "version": 2}]     # schemes
    fake.watch_script[1] = [{"key": "k/u", "value": "https://u@b", "version": 3}]  # parse
    fake.watch_script[2] = [{"key": "k/u", "value": "HTTPS://A:443", "version": 4}]  # same
    fake.watch_script[3] = [{"key": "k/u", "value": "HTTPS://C:443/P", "version": 5}]
    schema = {"u": {"type": "url", "primary-store": "k/u", "schemes": ["https"]}}
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    fails_watch(proc)
    seed, config, runtime = split_output(lines(proc.stdout))
    assert [key_of(e) for e in seed] == [key_of(ev("u", "url", "", "https://a"))]
    assert config == {"u": "https://a"}
    assert [key_of(e) for e in runtime] == [key_of(ev("u", "url", "https://a", "https://c/P"))]


def test_watch_hostport_runtime_event(tmp_path, fake):
    fake.primary["k/h"] = ("DB:5432", 1)
    fake.watch_script[0] = [{"key": "k/h", "value": "db:99999", "version": 2}]
    fake.watch_script[1] = [{"key": "k/h", "value": "Replica:5432", "version": 3}]
    schema = {"h": {"type": "hostport", "primary-store": "k/h"}}
    proc = run(tmp_path, schema, flags=primary(fake.url) + ["--watch"])
    fails_watch(proc)
    seed, config, runtime = split_output(lines(proc.stdout))
    assert [key_of(e) for e in seed] == [key_of(ev("h", "hostport", "", "db:5432"))]
    assert config == {"h": "db:5432"}
    assert [key_of(e) for e in runtime] == [
        key_of(ev("h", "hostport", "db:5432", "replica:5432"))]


def test_watch_seed_parse_error_is_fatal(tmp_path):
    schema = {"h": {"type": "hostport", "default": "nohost"}}
    err = jerr(run(tmp_path, schema, flags=JSON + ["--watch"]), "PARSE",
               {"path", "source", "type", "value"})
    assert err["type"] == "hostport" and err["value"] == "nohost"
