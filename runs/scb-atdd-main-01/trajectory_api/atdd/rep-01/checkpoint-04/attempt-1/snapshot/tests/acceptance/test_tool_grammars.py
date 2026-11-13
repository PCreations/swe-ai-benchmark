"""Part 4: environment grammars (EBNF) and derived tool-call extraction."""
import hashlib
import json
import urllib.parse

import pytest

from conftest import make_doc, step
from test_create_and_get import TS_Z, assert_error, assert_json

ENV = "local-sim"

_LOWER = " | ".join('"%s"' % c for c in "abcdefghijklmnopqrstuvwxyz")
_UPPER = " | ".join('"%s"' % c for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ")
_DIGIT = " | ".join('"%s"' % c for c in "0123456789")
_COMMON = "letter = %s | %s;\ndigit = %s;\n" % (_LOWER, _UPPER, _DIGIT)

# Grammar A: [[name:args]]  -- args never contain ']' so matching is unambiguous.
GRAMMAR_BRACKETS = (
    'TOOL_CALL = "[[", TOOL_NAME, ":", TOOL_ARGS, "]]";\n'
    'TOOL_NAME = letter, { letter | digit | "_" };\n'
    'TOOL_ARGS = { letter | digit | " " | "=" | "," | "_" | "-" | "." };\n'
    + _COMMON
)

# Grammar B: <tool name args="..."/>  -- args never contain a double quote.
GRAMMAR_XML = (
    'TOOL_CALL = "<tool ", TOOL_NAME, " args=", \'"\', TOOL_ARGS, \'"\', "/>";\n'
    'TOOL_NAME = letter, { letter | digit | "_" };\n'
    'TOOL_ARGS = { letter | digit | " " | "=" | "," | "_" | "-" | "." | ":" };\n'
    + _COMMON
)


# ---------------------------------------------------------------- helpers

def upload(client, grammar, activate=None, notes=None, env=ENV):
    body = {"grammar": grammar}
    if activate is not None:
        body["activate"] = activate
    if notes is not None:
        body["notes"] = notes
    return client.post("/environments/%s/versions" % urllib.parse.quote(env, safe=""), body)


def upload_ok(client, grammar, activate=None, notes=None, env=ENV):
    r = upload(client, grammar, activate=activate, notes=notes, env=env)
    assert r.status == 201, (r.status, r.body)
    return r.json()


def create(client, trajectory, status="finalized", **kw):
    r = client.post("/trajectories", make_doc(status=status, trajectory=trajectory, **kw))
    assert r.status == 201, r.body
    return r.json()["id"]


def get(client, tid):
    r = client.get("/trajectories/" + tid)
    assert r.status == 200, r.body
    return r.json()


def search(client, **params):
    r = client.get("/trajectories?" + urllib.parse.urlencode(params))
    assert r.status == 200, r.body
    return r.json()["items"]


def ids(items):
    return {it["id"] for it in items}


def bspan(content, sub, occurrence=0):
    """Byte span (UTF-8) of the nth occurrence of sub within content."""
    idx = -1
    for _ in range(occurrence + 1):
        idx = content.index(sub, idx + 1)
    start = len(content[:idx].encode("utf-8"))
    return {"start": start, "end": start + len(sub.encode("utf-8"))}


def call(step_index, name, args, content, text, occurrence=0):
    return {"step_index": step_index, "name": name, "args_raw": args,
            "span": bspan(content, text, occurrence)}


A_STEP2 = "Let me look: [[search_wiki:q=Euler characteristic]] done"
A_STEP4 = "Two calls [[calc:1,2]] and [[fetch_url:id=7]]"


def tool_steps():
    return [
        step("system", "You are helpful. [[nope:system]]"),
        step("user", "Please use [[calc:9]] maybe"),
        step("assistant", A_STEP2, 12, 20, 0.0025),
        step("environment", "result [[calc:3]]"),
        step("assistant", A_STEP4, 3, 28, 0.0039),
    ]


def expected_tool_calls():
    return [
        call(2, "search_wiki", "q=Euler characteristic", A_STEP2,
             "[[search_wiki:q=Euler characteristic]]"),
        call(4, "calc", "1,2", A_STEP4, "[[calc:1,2]]"),
        call(4, "fetch_url", "id=7", A_STEP4, "[[fetch_url:id=7]]"),
    ]


# ---------------------------------------------------------------- upload

def test_upload_activate_response(client):
    r = upload(client, GRAMMAR_BRACKETS, activate=True, notes="bracket tags")
    assert r.status == 201, r.body
    assert_json(r)
    b = r.json()
    assert b["environment"] == ENV
    assert b["version"] == 1
    assert b["active"] is True
    assert TS_Z.match(b["created_at"])
    raw = GRAMMAR_BRACKETS.encode("utf-8")
    assert b["grammar_sha256"] == hashlib.sha256(raw).hexdigest()
    assert b["grammar_len"] == len(raw)


def test_upload_versions_increment_and_default_inactive(client):
    b1 = upload_ok(client, GRAMMAR_BRACKETS)
    assert b1["version"] == 1
    assert b1["active"] is False
    b2 = upload_ok(client, GRAMMAR_XML, activate=False)
    assert b2["version"] == 2
    assert b2["active"] is False
    b3 = upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    assert b3["version"] == 3
    assert b3["active"] is True


def test_versions_are_per_environment(client):
    assert upload_ok(client, GRAMMAR_BRACKETS, env="env-a")["version"] == 1
    assert upload_ok(client, GRAMMAR_BRACKETS, env="env-a")["version"] == 2
    b = upload_ok(client, GRAMMAR_BRACKETS, env="env-b")
    assert b["version"] == 1
    assert b["environment"] == "env-b"


def test_grammar_len_counts_utf8_bytes(client):
    g = GRAMMAR_BRACKETS + 'extra = "é€";\n'
    b = upload_ok(client, g)
    raw = g.encode("utf-8")
    assert b["grammar_len"] == len(raw)
    assert b["grammar_sha256"] == hashlib.sha256(raw).hexdigest()


def test_notes_at_max_length_accepted(client):
    upload_ok(client, GRAMMAR_BRACKETS, notes="n" * 500)


# ---------------------------------------------------------------- upload errors

def test_upload_missing_grammar(client):
    r = client.post("/environments/%s/versions" % ENV, {"activate": True})
    assert_error(r, 400, "INVALID_INPUT")


def test_upload_empty_grammar(client):
    assert_error(upload(client, ""), 400, "INVALID_INPUT")


def test_upload_grammar_not_string(client):
    r = client.post("/environments/%s/versions" % ENV, {"grammar": 42})
    assert_error(r, 400, "INVALID_INPUT")


def test_upload_grammar_too_large(client):
    g = GRAMMAR_BRACKETS + "pad = " + " | ".join(['"x"'] * 50000) + ";\n"
    assert len(g.encode("utf-8")) > 200000
    assert_error(upload(client, g), 400, "INVALID_INPUT")


def test_upload_notes_too_long(client):
    assert_error(upload(client, GRAMMAR_BRACKETS, notes="n" * 501), 400, "INVALID_INPUT")


def test_upload_requires_json_content_type(client):
    r = client.post("/environments/%s/versions" % ENV,
                    raw=json.dumps({"grammar": GRAMMAR_BRACKETS}).encode(),
                    headers={"Content-Type": "text/plain"})
    assert_error(r, 415, "UNSUPPORTED_MEDIA_TYPE")


def test_upload_payload_too_large(client):
    body = json.dumps({"grammar": GRAMMAR_BRACKETS, "notes": "x" * (5 * 1024 * 1024 + 10)})
    r = client.post("/environments/%s/versions" % ENV, raw=body.encode(),
                    headers={"Content-Type": "application/json"})
    assert_error(r, 413, "PAYLOAD_TOO_LARGE")


@pytest.mark.parametrize("grammar", [
    "this is ((( not ebnf",
    'TOOL_CALL = "[[", TOOL_NAME, "]]"',  # missing terminating ';'
    'TOOL_CALL = "[[, TOOL_NAME;',  # unterminated terminal
])
def test_upload_unparseable_grammar(client, grammar):
    assert_error(upload(client, grammar), 422, "INVALID_GRAMMAR")


@pytest.mark.parametrize("missing", ["TOOL_CALL", "TOOL_NAME", "TOOL_ARGS"])
def test_upload_grammar_missing_required_rule(client, missing):
    lines = [ln for ln in GRAMMAR_BRACKETS.splitlines() if not ln.startswith(missing + " =")]
    g = "\n".join(lines) + "\n"
    if missing == "TOOL_CALL":
        g += 'OTHER = "[[", TOOL_NAME, ":", TOOL_ARGS, "]]";\n'
    elif missing == "TOOL_NAME":
        g = g.replace("TOOL_NAME", "NAME") + 'NAME = letter, { letter };\n'
    else:
        g = g.replace("TOOL_ARGS", "ARGS") + 'ARGS = { letter };\n'
    assert_error(upload(client, g), 422, "INVALID_GRAMMAR")


def test_rule_names_are_case_sensitive(client):
    g = GRAMMAR_BRACKETS.replace("TOOL_ARGS", "tool_args")
    assert_error(upload(client, g), 422, "INVALID_GRAMMAR")


# ---------------------------------------------------------------- list versions

def test_list_versions_unknown_environment(client):
    assert_error(client.get("/environments/never-uploaded/versions"), 404, "NOT_FOUND")


def test_list_versions(client):
    upload_ok(client, GRAMMAR_BRACKETS, activate=True, notes="first")
    upload_ok(client, GRAMMAR_XML)
    r = client.get("/environments/%s/versions" % ENV)
    assert r.status == 200, r.body
    assert_json(r)
    b = r.json()
    assert b["environment"] == ENV
    assert b["active_version"] == 1
    items = b["items"]
    assert [it["version"] for it in items] == [2, 1]
    assert items[0]["active"] is False
    assert items[0]["notes"] is None
    assert items[1]["active"] is True
    assert items[1]["notes"] == "first"
    for it in items:
        assert TS_Z.match(it["created_at"])


def test_list_versions_no_active(client):
    upload_ok(client, GRAMMAR_BRACKETS)
    b = client.get("/environments/%s/versions" % ENV).json()
    assert b["active_version"] is None
    assert [it["active"] for it in b["items"]] == [False]


def test_list_versions_activation_moves(client):
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    upload_ok(client, GRAMMAR_XML, activate=True)
    b = client.get("/environments/%s/versions" % ENV).json()
    assert b["active_version"] == 2
    assert {it["version"]: it["active"] for it in b["items"]} == {2: True, 1: False}


def test_environment_names_case_sensitive(client):
    upload_ok(client, GRAMMAR_BRACKETS, activate=True, env="Local-Sim")
    assert_error(client.get("/environments/local-sim/versions"), 404, "NOT_FOUND")
    tid = create(client, tool_steps())
    b = get(client, tid)
    assert b["environment_version"] is None
    assert b["derived"]["tool_calls"] == []


def test_failed_upload_does_not_create_environment(client):
    assert_error(upload(client, "garbage ((("), 422, "INVALID_GRAMMAR")
    assert_error(client.get("/environments/%s/versions" % ENV), 404, "NOT_FOUND")


# ---------------------------------------------------------------- read shape

def test_no_grammar_yields_null_version_and_no_calls(client):
    tid = create(client, tool_steps())
    b = get(client, tid)
    assert "environment_version" in b
    assert b["environment_version"] is None
    assert b["derived"]["tool_calls"] == []
    assert b["derived"]["tool_call_count"] == 0
    # existing derived fields still present
    assert b["derived"]["steps"] == 5
    assert b["derived"]["final_output_tokens"] == 28


def test_inactive_grammar_does_not_parse(client):
    upload_ok(client, GRAMMAR_BRACKETS, activate=False)
    tid = create(client, tool_steps())
    b = get(client, tid)
    assert b["environment_version"] is None
    assert b["derived"]["tool_call_count"] == 0


def test_create_parses_with_active_grammar(client):
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    tid = create(client, tool_steps())
    b = get(client, tid)
    assert b["environment_version"] == 1
    assert b["derived"]["tool_calls"] == expected_tool_calls()
    assert b["derived"]["tool_call_count"] == 3


def test_content_not_mutated(client):
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    steps = tool_steps()
    tid = create(client, steps)
    b = get(client, tid)
    assert [s["content"] for s in b["record"]["trajectory"]] == [s["content"] for s in steps]


def test_activation_reparses_existing_trajectories(client):
    tid = create(client, tool_steps())
    assert get(client, tid)["environment_version"] is None
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    b = get(client, tid)
    assert b["environment_version"] == 1
    assert b["derived"]["tool_calls"] == expected_tool_calls()
    assert b["derived"]["tool_call_count"] == 3


def test_activation_only_affects_named_environment(client):
    other = create(client, tool_steps(), environment="other-env")
    mine = create(client, tool_steps())
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    o = get(client, other)
    assert o["environment_version"] is None
    assert o["derived"]["tool_calls"] == []
    assert get(client, mine)["environment_version"] == 1


def test_upload_without_activation_does_not_reparse(client):
    content = "A [[calc:1]] and <tool lookup args=\"k=v\"/>"
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    tid = create(client, [step("assistant", content, 1, 1, 0.1)])
    upload_ok(client, GRAMMAR_XML, activate=False)
    b = get(client, tid)
    assert b["environment_version"] == 1
    assert b["derived"]["tool_calls"] == [call(0, "calc", "1", content, "[[calc:1]]")]
    # new trajectories still use the active version (1)
    tid2 = create(client, [step("assistant", content, 1, 1, 0.1)])
    assert get(client, tid2)["environment_version"] == 1


def test_activating_new_version_reparses_with_new_grammar(client):
    content = "A [[calc:1]] and <tool lookup args=\"k=v\"/>"
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    tid = create(client, [step("assistant", content, 1, 1, 0.1)])
    tid_fin = create(client, [step("assistant", content, 1, 1, 0.1)], status="in_progress")
    upload_ok(client, GRAMMAR_XML, activate=False)
    upload_ok(client, GRAMMAR_XML, activate=True)
    expected = [call(0, "lookup", "k=v", content, '<tool lookup args="k=v"/>')]
    for t in (tid, tid_fin):
        b = get(client, t)
        assert b["environment_version"] == 3
        assert b["derived"]["tool_calls"] == expected
        assert b["derived"]["tool_call_count"] == 1


def test_byte_offsets_utf8(client):
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    content = "héllo € \U0001F600 [[calc:x=1]] ü [[go:a b]]"
    tid = create(client, [step("assistant", content, 1, 1, 0.1)])
    tc = get(client, tid)["derived"]["tool_calls"]
    # "h" + "é"(2) + "llo " + "€"(3) + " " + "😀"(4) + " " = 1+2+4+3+1+4+1 = 16
    assert tc[0]["span"] == {"start": 16, "end": 16 + len("[[calc:x=1]]")}
    assert tc == [
        call(0, "calc", "x=1", content, "[[calc:x=1]]"),
        call(0, "go", "a b", content, "[[go:a b]]"),
    ]


def test_args_raw_is_exact_untrimmed(client):
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    content = "[[run:  spaced  args ]]"
    tid = create(client, [step("assistant", content, 1, 1, 0.1)])
    tc = get(client, tid)["derived"]["tool_calls"]
    assert tc == [{"step_index": 0, "name": "run", "args_raw": "  spaced  args ",
                   "span": {"start": 0, "end": len(content)}}]


def test_empty_args_allowed_by_grammar(client):
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    content = "x[[ping:]]y"
    tid = create(client, [step("assistant", content, 1, 1, 0.1)])
    assert get(client, tid)["derived"]["tool_calls"] == [
        {"step_index": 0, "name": "ping", "args_raw": "", "span": {"start": 1, "end": 10}}]


def test_structural_parse_rejects_malformed_calls(client):
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    # name must start with a letter; args may not contain '!'; unterminated call
    content = "[[1abc:x]] [[ok:y!]] [[good_1:z]] [[open:q"
    tid = create(client, [step("assistant", content, 1, 1, 0.1)])
    b = get(client, tid)
    assert b["derived"]["tool_calls"] == [call(0, "good_1", "z", content, "[[good_1:z]]")]
    assert b["derived"]["tool_call_count"] == 1


def test_step_without_matches_yields_zero(client):
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    tid = create(client, [step("assistant", "no tools here [[ :", 1, 1, 0.1)])
    b = get(client, tid)
    assert b["environment_version"] == 1
    assert b["derived"]["tool_calls"] == []
    assert b["derived"]["tool_call_count"] == 0


def test_non_assistant_steps_never_parsed(client):
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    tid = create(client, [
        step("system", "[[a:1]]"),
        step("user", "[[b:2]]"),
        step("environment", "[[c:3]]"),
    ])
    b = get(client, tid)
    assert b["environment_version"] == 1
    assert b["derived"]["tool_calls"] == []
    assert b["derived"]["tool_call_count"] == 0


def test_repeated_identical_calls_ordered_by_offset(client):
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    content = "[[b:1]][[a:1]] [[b:1]]"
    tid = create(client, [step("assistant", content, 1, 1, 0.1)])
    tc = get(client, tid)["derived"]["tool_calls"]
    assert tc == [
        call(0, "b", "1", content, "[[b:1]]", 0),
        call(0, "a", "1", content, "[[a:1]]"),
        call(0, "b", "1", content, "[[b:1]]", 1),
    ]


def test_parsing_is_reproducible(client):
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    t1 = create(client, tool_steps())
    t2 = create(client, tool_steps())
    a = get(client, t1)["derived"]
    b = get(client, t2)["derived"]
    assert json.dumps(a["tool_calls"], sort_keys=True) == json.dumps(b["tool_calls"], sort_keys=True)
    # reading twice gives identical results
    assert get(client, t1)["derived"]["tool_calls"] == a["tool_calls"]


# ---------------------------------------------------------------- append / finalize / fork

def im(rev):
    return {"If-Match": 'W/"%d"' % rev}


def test_append_reparses_with_trajectory_version(client):
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    tid = create(client, [step("assistant", "[[first:1]]", 1, 1, 0.1)], status="in_progress")
    upload_ok(client, GRAMMAR_XML, activate=False)  # not active: no effect
    content = "[[second:2]] <tool third args=\"3\"/>"
    r = client.post("/trajectories/%s/steps" % tid,
                    {"steps": [step("user", "[[u:0]]"), step("assistant", content, 1, 2, 0.2)]},
                    headers=im(1))
    assert r.status == 200, r.body
    b = get(client, tid)
    assert b["environment_version"] == 1
    assert b["derived"]["tool_calls"] == [
        call(0, "first", "1", "[[first:1]]", "[[first:1]]"),
        call(2, "second", "2", content, "[[second:2]]"),
    ]
    assert b["derived"]["tool_call_count"] == 2


def test_append_without_grammar_stays_null(client):
    tid = create(client, [step("assistant", "[[a:1]]", 1, 1, 0.1)], status="in_progress")
    r = client.post("/trajectories/%s/steps" % tid,
                    {"steps": [step("assistant", "[[b:2]]", 1, 2, 0.2)]}, headers=im(1))
    assert r.status == 200, r.body
    b = get(client, tid)
    assert b["environment_version"] is None
    assert b["derived"]["tool_calls"] == []
    assert b["derived"]["tool_call_count"] == 0


def test_append_after_activation_includes_new_steps(client):
    tid = create(client, [step("assistant", "[[a:1]]", 1, 1, 0.1)], status="in_progress")
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    r = client.post("/trajectories/%s/steps" % tid,
                    {"steps": [step("assistant", "x [[b:2]]", 1, 2, 0.2)]}, headers=im(1))
    assert r.status == 200, r.body
    b = get(client, tid)
    assert b["environment_version"] == 1
    assert b["derived"]["tool_calls"] == [
        call(0, "a", "1", "[[a:1]]", "[[a:1]]"),
        call(1, "b", "2", "x [[b:2]]", "[[b:2]]"),
    ]


def test_finalize_keeps_tool_calls(client):
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    # A trailing non-assistant step is required for finalization (Part 2 rule).
    tid = create(client, [step("assistant", "[[a:1]]", 1, 1, 0.1), step("environment", "ok")],
                 status="in_progress")
    r = client.post("/trajectories/%s/finalize" % tid, None, headers=im(1))
    assert r.status == 200, r.body
    b = get(client, tid)
    assert b["status"] == "finalized"
    assert b["environment_version"] == 1
    assert b["derived"]["tool_call_count"] == 1


def test_fork_parses_with_active_version(client):
    pid = create(client, tool_steps(), status="in_progress")  # parsed with nothing
    upload_ok(client, GRAMMAR_XML, activate=True)  # parent reparsed: no XML calls
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)  # v2 active
    content = 'New [[branch_tool:k=1]] <tool x args="y"/>'
    r = client.post("/trajectories/%s/fork" % pid, {
        "up_to_step": 2,
        "append": [step("assistant", content, 18, 64, 0.0072)],
    }, headers=im(1))
    assert r.status == 201, r.body
    cid = r.json()["id"]
    b = get(client, cid)
    assert b["environment_version"] == 2
    assert b["derived"]["tool_calls"] == [
        call(2, "search_wiki", "q=Euler characteristic", A_STEP2,
             "[[search_wiki:q=Euler characteristic]]"),
        call(3, "branch_tool", "k=1", content, "[[branch_tool:k=1]]"),
    ]
    assert b["derived"]["tool_call_count"] == 2


def test_fork_without_grammar_null(client):
    pid = create(client, tool_steps(), status="in_progress")
    r = client.post("/trajectories/%s/fork" % pid, {"up_to_step": 4}, headers=im(1))
    assert r.status == 201, r.body
    b = get(client, r.json()["id"])
    assert b["environment_version"] is None
    assert b["derived"]["tool_calls"] == []


# ---------------------------------------------------------------- search

def test_search_items_include_version_and_count(client):
    t_none = create(client, tool_steps(), environment="other-env",
                    date="2025-10-10T00:00:00Z")
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    t_tools = create(client, tool_steps(), date="2025-10-12T00:00:00Z")
    items = {it["id"]: it for it in search(client)}
    assert items[t_tools]["environment_version"] == 1
    assert items[t_tools]["tool_call_count"] == 3
    assert items[t_none]["environment_version"] is None
    assert items[t_none]["tool_call_count"] == 0


def _seed_search(client):
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    a = create(client, [step("assistant", "[[search_wiki:q]]", 1, 1, 0.1)],
               date="2025-10-01T00:00:00Z")
    b = create(client, [step("assistant", "[[calc:1]] [[Search_Wiki:x]]", 1, 1, 0.1)],
               date="2025-10-02T00:00:00Z", task="other_task")
    c = create(client, [step("assistant", "no tools", 1, 1, 0.1)],
               date="2025-10-03T00:00:00Z")
    d = create(client, [step("user", "[[search_wiki:q]]")], date="2025-10-04T00:00:00Z")
    e = create(client, [step("assistant", "[[search_wiki:q]]", 1, 1, 0.1)],
               environment="other-env", date="2025-10-05T00:00:00Z")
    return a, b, c, d, e


def test_search_has_tools(client):
    a, b, c, d, e = _seed_search(client)
    assert ids(search(client, has_tools="true")) == {a, b}
    assert ids(search(client, has_tools="false")) == {c, d, e}


def test_search_tool_name_exact(client):
    a, b, c, d, e = _seed_search(client)
    assert ids(search(client, tool_name="search_wiki")) == {a}
    assert ids(search(client, tool_name="Search_Wiki")) == {b}
    assert ids(search(client, tool_name="calc")) == {b}
    assert ids(search(client, tool_name="search")) == set()


def test_search_env_version(client):
    a, b, c, d, e = _seed_search(client)
    assert ids(search(client, env_version="1")) == {a, b, c, d}
    assert ids(search(client, env_version="2")) == set()
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    assert ids(search(client, env_version="2")) == {a, b, c, d}
    assert ids(search(client, env_version="1")) == set()


def test_search_filters_combine(client):
    a, b, c, d, e = _seed_search(client)
    assert ids(search(client, environment=ENV, has_tools="true",
                      tool_name="search_wiki")) == {a}
    assert ids(search(client, task="other_task", has_tools="true")) == {b}
    assert ids(search(client, task="other_task", has_tools="false")) == set()
    assert ids(search(client, environment="other-env", has_tools="false")) == {e}
    assert ids(search(client, env_version="1", has_tools="false")) == {c, d}


def test_search_example_shape(client):
    upload_ok(client, GRAMMAR_BRACKETS, activate=True)
    tid = create(client, [
        step("system", "You are helpful."),
        step("user", "What is 2+2?"),
        step("assistant", "Look up: [[search_wiki:q=Euler characteristic]]", 12, 20, 0.0025),
        step("environment", "graded: correct"),
        step("assistant", "Final answer: 4", 3, 28, 0.0039),
    ])
    items = search(client, environment=ENV, has_tools="true", tool_name="search_wiki")
    assert len(items) == 1
    it = items[0]
    assert it["id"] == tid
    assert it["steps"] == 5
    assert it["final_output_tokens"] == 28
    assert it["final_cost"] == 0.0039
    assert it["environment_version"] == 1
    assert it["tool_call_count"] == 1
