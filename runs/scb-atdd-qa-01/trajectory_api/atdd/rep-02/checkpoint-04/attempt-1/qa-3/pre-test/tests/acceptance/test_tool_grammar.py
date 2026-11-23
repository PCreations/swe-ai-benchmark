"""Acceptance tests for Part 4: environment grammars and tool-call extraction."""
import hashlib
import json
import re

from conftest import asst, make_doc, null_step

TS_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")

_LETTERS = " | ".join(f'"{c}"' for c in
                      "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
_DIGITS = " | ".join(f'"{c}"' for c in "0123456789")
_COMMON = f"letter = {_LETTERS};\ndigit = {_DIGITS};\n"

# Grammar A: <tool NAME args="ARGS"/>   (pure ISO EBNF, no special sequences)
GRAMMAR_A = (
    "TOOL_CALL = \"<tool \", TOOL_NAME, \" args=\", '\"', TOOL_ARGS, '\"', \"/>\";\n"
    "TOOL_NAME = letter, { letter | digit | \"_\" };\n"
    "TOOL_ARGS = { letter | digit | \" \" | \"=\" | \"_\" | \",\" | \":\" };\n"
    + _COMMON
)

# Grammar B: [[NAME|ARGS]]
GRAMMAR_B = (
    "TOOL_CALL = \"[[\", TOOL_NAME, \"|\", TOOL_ARGS, \"]]\";\n"
    "TOOL_NAME = letter, { letter | digit | \"_\" };\n"
    "TOOL_ARGS = { letter | digit | \" \" | \"=\" | \"_\" | \",\" | \":\" };\n"
    + _COMMON
)

SPEC_GRAMMAR = ("TOOL_CALL = '<tool ', TOOL_NAME, ' args=\"', TOOL_ARGS, '\"/>'; "
                "TOOL_NAME = letter , { letter | digit | '_' }; "
                "TOOL_ARGS = { ? any char except '\"' ? };")

ENV = "local-sim"


def tag(name, args):
    return f'<tool {name} args="{args}"/>'


def blen(s):
    return len(s.encode("utf-8"))


def upload(server, env, grammar, activate=None, notes=None, expect=201):
    body = {"grammar": grammar}
    if activate is not None:
        body["activate"] = activate
    if notes is not None:
        body["notes"] = notes
    r = server.post(f"/environments/{env}/versions", body)
    if expect is not None:
        assert r.status == expect, (r.status, r.raw)
    return r


def get(server, rid):
    r = server.get(f"/trajectories/{rid}")
    assert r.status == 200, (r.status, r.raw)
    return r.json


def assert_err(r, status, code):
    assert r.status == status, (r.status, r.raw)
    assert r.content_type.lower().startswith("application/json")
    err = r.json["error"]
    assert err["code"] == code, err
    assert isinstance(err.get("message"), str)
    assert "field_path" in err
    return err


def doc_with(steps, **kw):
    return make_doc(trajectory=steps, **kw)


def search(server, **params):
    r = server.get("/trajectories", params=params)
    assert r.status == 200, (r.status, r.raw)
    return r.json["items"]


def tc(step_index, name, args, start, end):
    return {"step_index": step_index, "name": name, "args_raw": args,
            "span": {"start": start, "end": end}}


# ------------------------------------------------------------- upload/list

def test_upload_first_version_response(server):
    r = upload(server, ENV, GRAMMAR_A, activate=True, notes="XML-like inline tags")
    assert r.content_type.lower().startswith("application/json")
    b = r.json
    assert b["environment"] == ENV
    assert b["version"] == 1
    assert b["active"] is True
    assert TS_Z.match(b["created_at"])
    assert b["grammar_sha256"] == hashlib.sha256(GRAMMAR_A.encode("utf-8")).hexdigest()
    assert b["grammar_len"] == blen(GRAMMAR_A)


def test_upload_defaults_to_inactive_and_versions_increment(server):
    r1 = upload(server, ENV, GRAMMAR_A)
    assert r1.json["version"] == 1
    assert r1.json["active"] is False
    r2 = upload(server, ENV, GRAMMAR_B, activate=False)
    assert r2.json["version"] == 2
    assert r2.json["active"] is False
    r3 = upload(server, ENV, GRAMMAR_A, activate=True)
    assert r3.json["version"] == 3
    assert r3.json["active"] is True


def test_versions_are_per_environment_and_case_sensitive(server):
    upload(server, ENV, GRAMMAR_A, activate=True)
    upload(server, ENV, GRAMMAR_B)
    r = upload(server, "Local-Sim", GRAMMAR_B, activate=True)
    assert r.json["version"] == 1
    assert r.json["environment"] == "Local-Sim"
    lst = server.get("/environments/Local-Sim/versions")
    assert lst.status == 200
    assert lst.json["active_version"] == 1
    assert [i["version"] for i in lst.json["items"]] == [1]


def test_list_versions(server):
    upload(server, ENV, GRAMMAR_A, activate=True, notes="first")
    upload(server, ENV, GRAMMAR_B, activate=False)
    r = server.get(f"/environments/{ENV}/versions")
    assert r.status == 200, (r.status, r.raw)
    b = r.json
    assert b["environment"] == ENV
    assert b["active_version"] == 1
    items = b["items"]
    assert [i["version"] for i in items] == [2, 1]
    assert items[0]["active"] is False
    assert items[0]["notes"] is None
    assert items[1]["active"] is True
    assert items[1]["notes"] == "first"
    for i in items:
        assert TS_Z.match(i["created_at"])


def test_list_versions_without_active(server):
    upload(server, ENV, GRAMMAR_A)
    r = server.get(f"/environments/{ENV}/versions")
    assert r.status == 200
    assert r.json["active_version"] is None
    assert r.json["items"][0]["active"] is False


def test_list_versions_unknown_env_404(server):
    assert_err(server.get("/environments/nope/versions"), 404, "NOT_FOUND")


def test_activating_new_version_deactivates_old(server):
    upload(server, ENV, GRAMMAR_A, activate=True)
    upload(server, ENV, GRAMMAR_B, activate=True)
    b = server.get(f"/environments/{ENV}/versions").json
    assert b["active_version"] == 2
    assert {i["version"]: i["active"] for i in b["items"]} == {2: True, 1: False}


# ------------------------------------------------------------- upload errors

def test_upload_non_json_415(server):
    r = server.post(f"/environments/{ENV}/versions", b"grammar=x",
                    headers={"Content-Type": "text/plain"})
    assert_err(r, 415, "UNSUPPORTED_MEDIA_TYPE")


def test_upload_missing_grammar_400(server):
    r = server.post(f"/environments/{ENV}/versions", {"activate": True})
    assert_err(r, 400, "INVALID_INPUT")


def test_upload_empty_grammar_400(server):
    assert_err(upload(server, ENV, "", expect=None), 400, "INVALID_INPUT")


def test_upload_oversized_grammar_400(server):
    big = GRAMMAR_A + "(*" + "x" * 200_001 + "*)"
    assert_err(upload(server, ENV, big, expect=None), 400, "INVALID_INPUT")


def test_upload_oversized_notes_400(server):
    assert_err(upload(server, ENV, GRAMMAR_A, notes="n" * 501, expect=None),
               400, "INVALID_INPUT")


def test_upload_body_over_5mb_413(server):
    body = json.dumps({"grammar": "x" * (5 * 1024 * 1024 + 10)}).encode()
    r = server.post(f"/environments/{ENV}/versions", body,
                    headers={"Content-Type": "application/json"})
    assert_err(r, 413, "PAYLOAD_TOO_LARGE")


def test_upload_unparseable_grammar_422(server):
    r = upload(server, ENV, "this is = not ;; valid ebnf \"unterminated", expect=None)
    assert_err(r, 422, "INVALID_GRAMMAR")


def test_upload_missing_required_rule_422(server):
    g = ("TOOL_CALL = \"<\", TOOL_NAME, \">\";\n"
         "TOOL_NAME = letter, { letter };\n" + _COMMON)
    assert_err(upload(server, ENV, g, expect=None), 422, "INVALID_GRAMMAR")


def test_invalid_upload_does_not_create_version(server):
    upload(server, ENV, "garbage ===", expect=None)
    assert_err(server.get(f"/environments/{ENV}/versions"), 404, "NOT_FOUND")
    assert upload(server, ENV, GRAMMAR_A).json["version"] == 1


# ------------------------------------------------------------- parsing

def test_no_grammar_fields_present_and_empty(server):
    c = server.create(make_doc())
    b = get(server, c["id"])
    assert b["environment_version"] is None
    assert b["derived"]["tool_calls"] == []
    assert b["derived"]["tool_call_count"] == 0
    item = search(server)[0]
    assert item["environment_version"] is None
    assert item["tool_call_count"] == 0


def test_spec_example_grammar_extracts_tool_call(server):
    r = upload(server, ENV, SPEC_GRAMMAR, activate=True, notes="XML-like inline tags")
    assert r.json["grammar_len"] == blen(SPEC_GRAMMAR)
    content = "Let me search" + tag("search_wiki", "q=Euler characteristic")
    steps = [null_step("system", "sys"), null_step("user", "q"),
             asst(content, 1, 5, 0.001), null_step("environment", "ok"),
             asst("done", 2, 28, 0.0039)]
    c = server.create(doc_with(steps))
    b = get(server, c["id"])
    assert b["environment_version"] == 1
    assert b["derived"]["tool_calls"] == [
        tc(2, "search_wiki", "q=Euler characteristic", 13, 13 + len(tag("search_wiki", "q=Euler characteristic")))]
    assert b["derived"]["tool_call_count"] == 1
    assert b["derived"]["steps"] == 5


def test_create_after_activation_parses(server):
    upload(server, ENV, GRAMMAR_A, activate=True)
    content = "Let me search" + tag("search_wiki", "q=Euler characteristic")
    steps = [null_step("user", "q"), asst(content, 1, 5, 0.001)]
    c = server.create(doc_with(steps))
    b = get(server, c["id"])
    assert b["environment_version"] == 1
    assert b["derived"]["tool_calls"] == [
        tc(1, "search_wiki", "q=Euler characteristic", 13, 13 + len(tag("search_wiki", "q=Euler characteristic")))]
    assert b["derived"]["tool_call_count"] == 1
    # content not mutated
    assert b["record"]["trajectory"][1]["content"] == content


def test_activation_reparses_existing_trajectories(server):
    content = "pre " + tag("calc", "x=1")
    c = server.create(doc_with([null_step("user", "q"), asst(content, 1, 2, 0.1)]))
    assert get(server, c["id"])["environment_version"] is None
    upload(server, ENV, GRAMMAR_A, activate=True)
    b = get(server, c["id"])
    assert b["environment_version"] == 1
    assert b["derived"]["tool_calls"] == [tc(1, "calc", "x=1", 4, 4 + len(tag("calc", "x=1")))]
    assert b["derived"]["tool_call_count"] == 1


def test_upload_without_activation_does_not_reparse(server):
    c = server.create(doc_with([null_step("user", "q"),
                                asst("[[calc|x=1]] " + tag("calc", "y=2"), 1, 2, 0.1)]))
    upload(server, ENV, GRAMMAR_B, activate=False)
    b = get(server, c["id"])
    assert b["environment_version"] is None
    assert b["derived"]["tool_calls"] == []
    upload(server, ENV, GRAMMAR_A, activate=True)  # version 2
    b = get(server, c["id"])
    assert b["environment_version"] == 2
    assert [t["args_raw"] for t in b["derived"]["tool_calls"]] == ["y=2"]
    upload(server, ENV, GRAMMAR_B, activate=False)  # version 3
    b2 = get(server, c["id"])
    assert b2["environment_version"] == 2
    assert b2["derived"] == b["derived"]


def test_reactivation_switches_grammar(server):
    content = "[[lookup|k=v]] then " + tag("calc", "y=2")
    c = server.create(doc_with([null_step("user", "q"), asst(content, 1, 2, 0.1)]))
    upload(server, ENV, GRAMMAR_A, activate=True)
    assert [t["name"] for t in get(server, c["id"])["derived"]["tool_calls"]] == ["calc"]
    upload(server, ENV, GRAMMAR_B, activate=True)
    b = get(server, c["id"])
    assert b["environment_version"] == 2
    assert b["derived"]["tool_calls"] == [tc(1, "lookup", "k=v", 0, 14)]
    assert b["derived"]["tool_call_count"] == 1


def test_other_environments_unaffected(server):
    content = tag("calc", "x=1")
    other = server.create(doc_with([null_step("user", "q"), asst(content, 1, 2, 0.1)],
                                   environment="other-env"))
    upload(server, ENV, GRAMMAR_A, activate=True)
    b = get(server, other["id"])
    assert b["environment_version"] is None
    assert b["derived"]["tool_calls"] == []
    assert b["derived"]["tool_call_count"] == 0


def test_non_assistant_steps_not_parsed(server):
    upload(server, ENV, GRAMMAR_A, activate=True)
    t = tag("calc", "x=1")
    steps = [null_step("system", t), null_step("user", t),
             asst("no tools here", 1, 2, 0.1), null_step("environment", t)]
    c = server.create(doc_with(steps))
    b = get(server, c["id"])
    assert b["environment_version"] == 1
    assert b["derived"]["tool_calls"] == []
    assert b["derived"]["tool_call_count"] == 0


def test_multiple_calls_ordering_across_steps(server):
    upload(server, ENV, GRAMMAR_A, activate=True)
    t1, t2, t3 = tag("alpha", "a=1"), tag("beta", "b=2"), tag("gamma", "")
    s1 = t1 + " and " + t2
    s3 = "x" + t3
    steps = [null_step("user", "q"), asst(s1, 1, 2, 0.1),
             null_step("environment", "e"), asst(s3, 2, 3, 0.2)]
    c = server.create(doc_with(steps))
    b = get(server, c["id"])
    off2 = len(t1) + 5
    assert b["derived"]["tool_calls"] == [
        tc(1, "alpha", "a=1", 0, len(t1)),
        tc(1, "beta", "b=2", off2, off2 + len(t2)),
        tc(3, "gamma", "", 1, 1 + len(t3)),
    ]
    assert b["derived"]["tool_call_count"] == 3


def test_args_raw_not_trimmed(server):
    upload(server, ENV, GRAMMAR_A, activate=True)
    t = tag("calc", "  a = 1 , b ")
    c = server.create(doc_with([null_step("user", "q"), asst(t, 1, 2, 0.1)]))
    calls = get(server, c["id"])["derived"]["tool_calls"]
    assert calls == [tc(1, "calc", "  a = 1 , b ", 0, len(t))]


def test_spans_are_utf8_byte_offsets(server):
    upload(server, ENV, GRAMMAR_A, activate=True)
    prefix = "héllo 世界 🚀 "
    t = tag("calc", "x=1")
    content = prefix + t + " fin"
    c = server.create(doc_with([null_step("user", "q"), asst(content, 1, 2, 0.1)]))
    calls = get(server, c["id"])["derived"]["tool_calls"]
    start = blen(prefix)
    assert start != len(prefix)
    assert calls == [tc(1, "calc", "x=1", start, start + blen(t))]


def test_malformed_tool_call_yields_zero(server):
    upload(server, ENV, GRAMMAR_A, activate=True)
    contents = ['<tool calc args="x=1"', '<tool 9bad args="x"/>', '<tool calc args="x$y"/>']
    steps = [null_step("user", "q")] + [asst(s, 1, 2 + i, 0.1) for i, s in enumerate(contents)]
    c = server.create(doc_with(steps))
    b = get(server, c["id"])
    assert b["environment_version"] == 1
    assert b["derived"]["tool_calls"] == []
    assert b["derived"]["tool_call_count"] == 0


def test_parse_results_deterministic(server):
    upload(server, ENV, GRAMMAR_A, activate=True)
    content = tag("a", "1") + tag("b", "2") + " " + tag("c", "3")
    ids = [server.create(doc_with([null_step("user", "q"), asst(content, 1, 2, 0.1)]))["id"]
           for _ in range(2)]
    d0 = get(server, ids[0])["derived"]
    assert get(server, ids[0])["derived"] == d0
    assert get(server, ids[1])["derived"] == d0
    assert [t["name"] for t in d0["tool_calls"]] == ["a", "b", "c"]


# ------------------------------------------------------------- append / fork

def test_append_reparses_with_current_version(server):
    upload(server, ENV, GRAMMAR_A, activate=True)
    c = server.create(doc_with([null_step("user", "q"), asst("thinking", 1, 2, 0.1)],
                               status="in_progress"))
    assert get(server, c["id"])["derived"]["tool_call_count"] == 0
    upload(server, ENV, GRAMMAR_B, activate=False)  # v2, not active
    new = tag("calc", "x=1") + " [[lookup|k=v]]"
    r = server.post(f"/trajectories/{c['id']}/steps",
                    {"steps": [null_step("environment", tag("env", "z")),
                               asst(new, 2, 3, 0.2)]},
                    headers={"If-Match": 'W/"1"'})
    assert r.status == 200, (r.status, r.raw)
    b = get(server, c["id"])
    assert b["environment_version"] == 1
    assert b["derived"]["tool_calls"] == [tc(3, "calc", "x=1", 0, len(tag("calc", "x=1")))]
    assert b["derived"]["tool_call_count"] == 1
    # finalize keeps derived tool data
    f = server.post(f"/trajectories/{c['id']}/finalize", {}, headers={"If-Match": 'W/"2"'})
    assert f.status == 200, (f.status, f.raw)
    b2 = get(server, c["id"])
    assert b2["environment_version"] == 1
    assert b2["derived"]["tool_calls"] == b["derived"]["tool_calls"]


def test_fork_parses_with_active_version(server):
    upload(server, ENV, GRAMMAR_A, activate=True)
    p = server.create(doc_with([null_step("user", "q"), asst(tag("p", "1"), 1, 2, 0.1)],
                               status="in_progress"))
    r = server.post(f"/trajectories/{p['id']}/fork",
                    {"up_to_step": 1, "append": [asst("again " + tag("q", "2"), 2, 3, 0.2)]},
                    headers={"If-Match": 'W/"1"'})
    assert r.status == 201, (r.status, r.raw)
    b = get(server, r.json["id"])
    assert b["environment_version"] == 1
    assert b["derived"]["tool_calls"] == [
        tc(1, "p", "1", 0, len(tag("p", "1"))),
        tc(2, "q", "2", 6, 6 + len(tag("q", "2"))),
    ]
    assert b["derived"]["tool_call_count"] == 2


def test_fork_into_env_without_grammar(server):
    upload(server, ENV, GRAMMAR_A, activate=True)
    p = server.create(doc_with([null_step("user", "q"), asst(tag("p", "1"), 1, 2, 0.1)],
                               status="in_progress"))
    r = server.post(f"/trajectories/{p['id']}/fork",
                    {"up_to_step": 1, "environment": "bare-env"},
                    headers={"If-Match": 'W/"1"'})
    assert r.status == 201, (r.status, r.raw)
    b = get(server, r.json["id"])
    assert b["environment_version"] is None
    assert b["derived"]["tool_calls"] == []
    assert b["derived"]["tool_call_count"] == 0


# ------------------------------------------------------------- search

def _seed_search(server):
    with_wiki = server.create(doc_with(
        [null_step("user", "q"), asst(tag("search_wiki", "q=x"), 1, 2, 0.1)],
        date="2025-10-12T00:00:00Z"))
    with_calc = server.create(doc_with(
        [null_step("user", "q"), asst(tag("calc", "1") + tag("calc", "2"), 1, 2, 0.1)],
        date="2025-10-11T00:00:00Z", task="other_task"))
    no_tools = server.create(doc_with(
        [null_step("user", "q"), asst("plain", 1, 2, 0.1)], date="2025-10-10T00:00:00Z"))
    other_env = server.create(doc_with(
        [null_step("user", "q"), asst(tag("search_wiki", "q=x"), 1, 2, 0.1)],
        date="2025-10-09T00:00:00Z", environment="other-env"))
    upload(server, ENV, GRAMMAR_A, activate=True)
    return with_wiki["id"], with_calc["id"], no_tools["id"], other_env["id"]


def ids(items):
    return [i["id"] for i in items]


def test_search_items_include_version_and_count(server):
    wiki, calc, none_, other = _seed_search(server)
    items = {i["id"]: i for i in search(server)}
    assert items[wiki]["environment_version"] == 1
    assert items[wiki]["tool_call_count"] == 1
    assert items[calc]["tool_call_count"] == 2
    assert items[none_]["tool_call_count"] == 0
    assert items[none_]["environment_version"] == 1
    assert items[other]["environment_version"] is None
    assert items[other]["tool_call_count"] == 0


def test_search_has_tools(server):
    wiki, calc, none_, other = _seed_search(server)
    assert ids(search(server, has_tools="true")) == [wiki, calc]
    assert ids(search(server, has_tools="false")) == [none_, other]


def test_search_tool_name(server):
    wiki, calc, none_, other = _seed_search(server)
    assert ids(search(server, tool_name="search_wiki")) == [wiki]
    assert ids(search(server, tool_name="calc")) == [calc]
    assert ids(search(server, tool_name="Calc")) == []
    assert ids(search(server, environment=ENV, has_tools="true",
                      tool_name="search_wiki")) == [wiki]


def test_search_env_version(server):
    wiki, calc, none_, other = _seed_search(server)
    assert ids(search(server, env_version="1")) == [wiki, calc, none_]
    assert ids(search(server, env_version="2")) == []
    upload(server, ENV, GRAMMAR_B, activate=True)
    assert ids(search(server, env_version="1")) == []
    assert ids(search(server, env_version="2")) == [wiki, calc, none_]
    # grammar B does not match the <tool .../> syntax
    assert ids(search(server, has_tools="true")) == []


def test_search_filters_combine_with_existing(server):
    wiki, calc, none_, other = _seed_search(server)
    assert ids(search(server, task="other_task", has_tools="true")) == [calc]
    assert ids(search(server, task="cot_math_gsm8k", has_tools="true")) == [wiki]
    assert ids(search(server, task="cot_math_gsm8k", env_version="1",
                      has_tools="false")) == [none_]
