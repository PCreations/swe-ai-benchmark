"""Acceptance tests for Part 4: environment grammars and tool-call extraction."""
import copy
import hashlib
import json
import urllib.parse

import pytest

from traj_helpers import ZTS_RE, asst, assert_error, simple_doc, step

LOWER = " | ".join('"%s"' % c for c in "abcdefghijklmnopqrstuvwxyz")
DIGIT = " | ".join('"%s"' % c for c in "0123456789")

# Grammar A: [[name|args]]
GRAMMAR_A = (
    'TOOL_CALL = "[[", TOOL_NAME, "|", TOOL_ARGS, "]]" ;\n'
    'TOOL_NAME = lower, { lower | digit | "_" } ;\n'
    'TOOL_ARGS = { lower | digit | " " | "=" | "," | "é" } ;\n'
    "lower = " + LOWER + " ;\n"
    "digit = " + DIGIT + " ;\n"
)

# Grammar B: <call name>args</call>
GRAMMAR_B = (
    'TOOL_CALL = "<call ", TOOL_NAME, ">", TOOL_ARGS, "</call>" ;\n'
    'TOOL_NAME = lower, { lower | digit | "_" } ;\n'
    'TOOL_ARGS = { lower | digit | " " | "=" } ;\n'
    "lower = " + LOWER + " ;\n"
    "digit = " + DIGIT + " ;\n"
)


def im(rev):
    return {"If-Match": 'W/"%d"' % rev}


def env_path(name):
    return "/environments/%s/versions" % urllib.parse.quote(name, safe="")


def upload(server, env, grammar, activate=None, notes=None):
    body = {"grammar": grammar}
    if activate is not None:
        body["activate"] = activate
    if notes is not None:
        body["notes"] = notes
    r = server.post(env_path(env), body)
    assert r.status == 201, r.raw
    return r.json


def create(server, env, task, trajectory, status=None):
    doc = simple_doc(task, environment=env, trajectory=copy.deepcopy(trajectory))
    if status is not None:
        doc["status"] = status
    r = server.post("/trajectories", doc)
    assert r.status == 201, r.raw
    return r.json


def get(server, id_):
    r = server.get("/trajectories/" + id_)
    assert r.status == 200, r.raw
    return r.json


def search(server, **params):
    r = server.get("/trajectories?" + urllib.parse.urlencode(params))
    assert r.status == 200, r.raw
    return r.json


def call(content, step_index, text, name, args, occurrence=0):
    """Expected tool call entry for the `occurrence`-th match of `text` in content."""
    b = content.encode("utf-8")
    t = text.encode("utf-8")
    start = -1
    for _ in range(occurrence + 1):
        start = b.find(t, start + 1)
        assert start >= 0
    return {"step_index": step_index, "name": name, "args_raw": args,
            "span": {"start": start, "end": start + len(t)}}


def ids_of(items):
    return sorted(it["id"] for it in items)


# ---------------------------------------------------------------- upload / list

def test_upload_activate_response_shape(server):
    r = server.post(env_path("p4-shape"), {"grammar": GRAMMAR_A, "activate": True,
                                            "notes": "bracket tags"})
    assert r.status == 201, r.raw
    assert r.content_type.lower().startswith("application/json")
    b = r.json
    gb = GRAMMAR_A.encode("utf-8")
    assert b["environment"] == "p4-shape"
    assert b["version"] == 1
    assert b["active"] is True
    assert ZTS_RE.match(b["created_at"]), b["created_at"]
    assert b["grammar_sha256"] == hashlib.sha256(gb).hexdigest()
    assert b["grammar_len"] == len(gb)
    assert len(gb) != len(GRAMMAR_A)  # contains a multi-byte char


def test_upload_default_not_active_and_versions_increase(server):
    env = "p4-versions"
    a = upload(server, env, GRAMMAR_A)
    assert a["version"] == 1 and a["active"] is False
    b = upload(server, env, GRAMMAR_B, activate=True, notes="second")
    assert b["version"] == 2 and b["active"] is True
    c = upload(server, env, GRAMMAR_A, activate=False)
    assert c["version"] == 3 and c["active"] is False
    r = server.get(env_path(env))
    assert r.status == 200, r.raw
    j = r.json
    assert j["environment"] == env
    assert j["active_version"] == 2
    by_v = {it["version"]: it for it in j["items"]}
    assert sorted(by_v) == [1, 2, 3]
    assert len(j["items"]) == 3
    assert [by_v[v]["active"] for v in (1, 2, 3)] == [False, True, False]
    assert by_v[1]["notes"] is None
    assert by_v[2]["notes"] == "second"
    for it in j["items"]:
        assert ZTS_RE.match(it["created_at"]), it


def test_list_no_active_version_is_null(server):
    env = "p4-list-null"
    upload(server, env, GRAMMAR_A)
    j = server.get(env_path(env)).json
    assert j["active_version"] is None
    assert [it["version"] for it in j["items"]] == [1]
    assert j["items"][0]["active"] is False


def test_versions_are_per_environment_and_case_sensitive(server):
    a = upload(server, "p4-Case", GRAMMAR_A, activate=True)
    b = upload(server, "p4-case", GRAMMAR_A, activate=True)
    c = upload(server, "p4-case", GRAMMAR_B, activate=True)
    assert (a["version"], b["version"], c["version"]) == (1, 1, 2)
    assert server.get(env_path("p4-Case")).json["active_version"] == 1
    assert server.get(env_path("p4-case")).json["active_version"] == 2


def test_list_unknown_environment_404(server):
    assert_error(server.get(env_path("p4-never-uploaded")), 404, "NOT_FOUND")


# ---------------------------------------------------------------- upload errors

@pytest.mark.parametrize("body", [
    {},
    {"grammar": ""},
    {"grammar": 123},
    {"grammar": None},
    {"grammar": GRAMMAR_A, "notes": "x" * 501},
    {"grammar": GRAMMAR_A, "activate": "yes"},
])
def test_upload_invalid_input(server, body):
    r = server.post(env_path("p4-bad-input"), body)
    assert_error(r, 400, "INVALID_INPUT")


def test_upload_grammar_too_large(server):
    pad = "(* " + "x" * 200001 + " *)\n"
    r = server.post(env_path("p4-too-big"), {"grammar": GRAMMAR_A + pad})
    assert_error(r, 400, "INVALID_INPUT")


def test_upload_notes_at_limit_ok(server):
    b = upload(server, "p4-notes-500", GRAMMAR_A, notes="n" * 500)
    assert b["version"] == 1


def test_upload_requires_json(server):
    r = server.post(env_path("p4-ctype"), raw=json.dumps({"grammar": GRAMMAR_A}).encode(),
                    headers={"Content-Type": "text/plain"})
    assert_error(r, 415, "UNSUPPORTED_MEDIA_TYPE")


def test_upload_payload_too_large(server):
    raw = b'{"grammar": "' + b"a" * (5 * 1024 * 1024 + 10) + b'"}'
    r = server.post(env_path("p4-huge"), raw=raw, headers={"Content-Type": "application/json"})
    assert_error(r, 413, "PAYLOAD_TOO_LARGE")


@pytest.mark.parametrize("grammar", [
    "this is not ebnf at all",
    'TOOL_CALL = "abc ;',
    'TOOL_CALL = = ; ;',
    # missing TOOL_ARGS
    'TOOL_CALL = "[[", TOOL_NAME, "]]" ; TOOL_NAME = "a", { "a" } ;',
    # missing TOOL_NAME
    'TOOL_CALL = "[[", TOOL_ARGS, "]]" ; TOOL_ARGS = { "a" } ;',
    # names are exact / case-sensitive
    GRAMMAR_A.replace("TOOL_CALL", "tool_call"),
])
def test_upload_invalid_grammar(server, grammar):
    env = "p4-bad-grammar"
    r = server.post(env_path(env), {"grammar": grammar, "activate": True})
    assert_error(r, 422, "INVALID_GRAMMAR")


def test_invalid_grammar_does_not_create_version(server):
    env = "p4-bad-then-good"
    r = server.post(env_path(env), {"grammar": "nonsense ===", "activate": True})
    assert_error(r, 422, "INVALID_GRAMMAR")
    assert_error(server.get(env_path(env)), 404, "NOT_FOUND")
    assert upload(server, env, GRAMMAR_A)["version"] == 1


# ---------------------------------------------------------------- no grammar

def test_trajectory_without_grammar_has_null_version(server):
    env = "p4-no-grammar"
    c = create(server, env, "p4_nogrammar", [step("user", "q"), asst("[[calc|1]]")])
    j = get(server, c["id"])
    assert j["environment_version"] is None
    assert j["derived"]["tool_calls"] == []
    assert j["derived"]["tool_call_count"] == 0
    items = search(server, task="p4_nogrammar")["items"]
    assert len(items) == 1
    assert items[0]["environment_version"] is None
    assert items[0]["tool_call_count"] == 0


# ---------------------------------------------------------------- parsing on create

TRAJ = [
    step("system", "You are helpful."),
    step("user", "please run [[calc|1,2]] for me"),
    asst("No tools here."),
    asst("é中 look [[search_wiki|q=euler]] then [[calc|1,2]] done"),
    step("environment", "[[env_tool|x]]"),
    asst("[[a1|]][[b_2|x=é]]"),
]


def expected_traj_calls():
    s3 = TRAJ[3]["content"]
    s5 = TRAJ[5]["content"]
    return [
        call(s3, 3, "[[search_wiki|q=euler]]", "search_wiki", "q=euler"),
        call(s3, 3, "[[calc|1,2]]", "calc", "1,2"),
        call(s5, 5, "[[a1|]]", "a1", ""),
        call(s5, 5, "[[b_2|x=é]]", "b_2", "x=é"),
    ]


def test_create_parses_with_active_grammar(server):
    env = "p4-create"
    upload(server, env, GRAMMAR_A, activate=True)
    c = create(server, env, "p4_create", TRAJ)
    j = get(server, c["id"])
    assert j["environment_version"] == 1
    assert j["derived"]["tool_calls"] == expected_traj_calls()
    assert j["derived"]["tool_call_count"] == 4
    assert j["derived"]["steps"] == len(TRAJ)
    # Content is not mutated.
    assert j["record"]["trajectory"] == TRAJ
    items = search(server, task="p4_create")["items"]
    assert len(items) == 1
    assert items[0]["environment_version"] == 1
    assert items[0]["tool_call_count"] == 4


def test_byte_offsets_utf8(server):
    env = "p4-bytes"
    upload(server, env, GRAMMAR_A, activate=True)
    content = "éé中[[calc|1]]"
    c = create(server, env, "p4_bytes", [asst(content)])
    tc = get(server, c["id"])["derived"]["tool_calls"]
    # 2 x 2 bytes + 3 bytes = 7 bytes prefix; "[[calc|1]]" is 10 bytes.
    assert tc == [{"step_index": 0, "name": "calc", "args_raw": "1",
                   "span": {"start": 7, "end": 17}}]


def test_args_raw_not_trimmed(server):
    env = "p4-notrim"
    upload(server, env, GRAMMAR_A, activate=True)
    content = "x [[calc|  a = 1 ,  ]] y"
    c = create(server, env, "p4_notrim", [asst(content)])
    tc = get(server, c["id"])["derived"]["tool_calls"]
    assert tc == [call(content, 0, "[[calc|  a = 1 ,  ]]", "calc", "  a = 1 ,  ")]


def test_unparseable_content_yields_zero_calls(server):
    env = "p4-unparseable"
    upload(server, env, GRAMMAR_A, activate=True)
    traj = [
        asst("[[calc|1,2"),            # unterminated
        asst("[[|x]]"),                # empty name not allowed
        asst("[[Calc|x]]"),            # uppercase not in grammar
        asst("[[calc|X]]"),            # args char not in grammar
        asst("calc|1 ]] [["),
        asst(" "),                     # whitespace only (empty content is rejected by Part 1)
    ]
    c = create(server, env, "p4_unparseable", traj)
    j = get(server, c["id"])
    assert j["environment_version"] == 1
    assert j["derived"]["tool_calls"] == []
    assert j["derived"]["tool_call_count"] == 0


def test_non_assistant_steps_never_parsed(server):
    env = "p4-roles"
    upload(server, env, GRAMMAR_A, activate=True)
    traj = [
        step("system", "[[sys|1]]"),
        step("user", "[[usr|1]]"),
        step("environment", "[[envt|1]]"),
        asst("plain"),
    ]
    c = create(server, env, "p4_roles", traj)
    j = get(server, c["id"])
    assert j["environment_version"] == 1
    assert j["derived"]["tool_calls"] == []


def test_same_content_same_results(server):
    env = "p4-determinism"
    upload(server, env, GRAMMAR_A, activate=True)
    a = create(server, env, "p4_det_a", TRAJ)
    b = create(server, env, "p4_det_b", TRAJ)
    ja, jb = get(server, a["id"]), get(server, b["id"])
    assert ja["derived"]["tool_calls"] == jb["derived"]["tool_calls"] == expected_traj_calls()
    assert get(server, a["id"])["derived"]["tool_calls"] == ja["derived"]["tool_calls"]


def test_upload_without_activation_does_not_parse(server):
    env = "p4-inactive"
    upload(server, env, GRAMMAR_A, activate=False)
    c = create(server, env, "p4_inactive", TRAJ)
    j = get(server, c["id"])
    assert j["environment_version"] is None
    assert j["derived"]["tool_calls"] == []
    assert j["derived"]["tool_call_count"] == 0


# ---------------------------------------------------------------- activation re-parse

MIXED = [
    step("user", "go"),
    asst("first [[calc|1]] and <call lookup>k=v</call>"),
    asst("<call calc>2</call>"),
]


def test_activation_reparses_existing_trajectories(server):
    env = "p4-reparse"
    t1 = create(server, env, "p4_reparse_1", MIXED)
    t2 = create(server, env, "p4_reparse_2", MIXED, status="in_progress")
    other = create(server, "p4-reparse-other", "p4_reparse_other", MIXED)
    for t in (t1, t2):
        assert get(server, t["id"])["environment_version"] is None

    upload(server, env, GRAMMAR_A, activate=True)
    s1 = MIXED[1]["content"]
    exp_a = [call(s1, 1, "[[calc|1]]", "calc", "1")]
    for t in (t1, t2):
        j = get(server, t["id"])
        assert j["environment_version"] == 1
        assert j["derived"]["tool_calls"] == exp_a
        assert j["derived"]["tool_call_count"] == 1
        assert j["record"]["trajectory"] == MIXED
    # Different environment untouched.
    jo = get(server, other["id"])
    assert jo["environment_version"] is None
    assert jo["derived"]["tool_calls"] == []

    # Non-activated upload: no re-parse.
    upload(server, env, GRAMMAR_B, activate=False)
    for t in (t1, t2):
        j = get(server, t["id"])
        assert j["environment_version"] == 1
        assert j["derived"]["tool_calls"] == exp_a
    # New trajectories still use the active version (1).
    t3 = create(server, env, "p4_reparse_3", MIXED)
    assert get(server, t3["id"])["environment_version"] == 1
    assert get(server, t3["id"])["derived"]["tool_calls"] == exp_a

    # Activate a new version with grammar B: everything re-parsed.
    v3 = upload(server, env, GRAMMAR_B, activate=True)
    assert v3["version"] == 3
    s2 = MIXED[2]["content"]
    exp_b = [call(s1, 1, "<call lookup>k=v</call>", "lookup", "k=v"),
             call(s2, 2, "<call calc>2</call>", "calc", "2")]
    for t in (t1, t2, t3):
        j = get(server, t["id"])
        assert j["environment_version"] == 3
        assert j["derived"]["tool_calls"] == exp_b
        assert j["derived"]["tool_call_count"] == 2
    lst = server.get(env_path(env)).json
    assert lst["active_version"] == 3
    assert {it["version"]: it["active"] for it in lst["items"]} == {1: False, 2: False, 3: True}


# ---------------------------------------------------------------- append / finalize / fork

def test_append_reparses(server):
    env = "p4-append"
    upload(server, env, GRAMMAR_A, activate=True)
    base = [step("user", "go"), asst("[[calc|1]]", 1, 5, 0.1)]
    c = create(server, env, "p4_append", base, status="in_progress")
    assert get(server, c["id"])["derived"]["tool_call_count"] == 1
    new = [step("environment", "[[nope|1]]"), asst("ok [[search|q=x]]", 1, 9, 0.2)]
    r = server.post("/trajectories/%s/steps" % c["id"], {"steps": new}, headers=im(1))
    assert r.status == 200, r.raw
    j = get(server, c["id"])
    assert j["environment_version"] == 1
    assert j["derived"]["tool_calls"] == [
        call(base[1]["content"], 1, "[[calc|1]]", "calc", "1"),
        call(new[1]["content"], 3, "[[search|q=x]]", "search", "q=x"),
    ]
    assert j["derived"]["tool_call_count"] == 2
    # Finalize keeps derived tool data.
    r = server.post("/trajectories/%s/finalize" % c["id"], {}, headers=im(2))
    assert r.status == 200, r.raw
    j2 = get(server, c["id"])
    assert j2["status"] == "finalized"
    assert j2["environment_version"] == 1
    assert j2["derived"]["tool_calls"] == j["derived"]["tool_calls"]
    assert j2["derived"]["tool_call_count"] == 2


def test_append_without_grammar_stays_null(server):
    env = "p4-append-nogrammar"
    c = create(server, env, "p4_append_ng", [step("user", "go"), asst("x", 1, 5, 0.1)],
               status="in_progress")
    r = server.post("/trajectories/%s/steps" % c["id"],
                    {"steps": [asst("[[calc|1]]", 1, 6, 0.2)]}, headers=im(1))
    assert r.status == 200, r.raw
    j = get(server, c["id"])
    assert j["environment_version"] is None
    assert j["derived"]["tool_calls"] == []
    assert j["derived"]["tool_call_count"] == 0


def test_fork_parses_child(server):
    env = "p4-fork"
    upload(server, env, GRAMMAR_A, activate=True)
    parent = create(server, env, "p4_fork", TRAJ)
    app = [asst("retry [[calc|9]]", 1, 3, 0.01)]
    r = server.post("/trajectories/%s/fork" % parent["id"],
                    {"up_to_step": 3, "append": app}, headers=im(1))
    assert r.status == 201, r.raw
    j = get(server, r.json["id"])
    assert j["environment_version"] == 1
    exp = expected_traj_calls()[:2] + [call(app[0]["content"], 4, "[[calc|9]]", "calc", "9")]
    assert j["derived"]["tool_calls"] == exp
    assert j["derived"]["tool_call_count"] == 3


def test_fork_without_grammar_null(server):
    env = "p4-fork-nogrammar"
    parent = create(server, env, "p4_fork_ng", TRAJ)
    r = server.post("/trajectories/%s/fork" % parent["id"], {"up_to_step": 3}, headers=im(1))
    assert r.status == 201, r.raw
    j = get(server, r.json["id"])
    assert j["environment_version"] is None
    assert j["derived"]["tool_calls"] == []
    assert j["derived"]["tool_call_count"] == 0


# ---------------------------------------------------------------- search filters

def test_search_tool_filters(server):
    env = "p4-search"
    upload(server, env, GRAMMAR_A, activate=True)
    with_calc = create(server, env, "p4_search", [asst("[[calc|1]]")])["id"]
    with_wiki = create(server, env, "p4_search", [asst("[[wiki|q]] [[calc_x|2]]")])["id"]
    none = create(server, env, "p4_search", [asst("no tools")])["id"]
    other_task = create(server, env, "p4_search_other", [asst("[[calc|1]]")])["id"]

    def s(**kw):
        return ids_of(search(server, environment=env, task="p4_search", **kw)["items"])

    assert s() == sorted([with_calc, with_wiki, none])
    assert s(has_tools="true") == sorted([with_calc, with_wiki])
    assert s(has_tools="false") == [none]
    assert s(tool_name="calc") == [with_calc]
    assert s(tool_name="calc_x") == [with_wiki]
    assert s(tool_name="cal") == []
    assert s(tool_name="CALC") == []
    assert s(tool_name="wiki", has_tools="true") == [with_wiki]
    assert s(tool_name="wiki", has_tools="false") == []
    assert s(env_version="1") == sorted([with_calc, with_wiki, none])
    assert s(env_version="2") == []
    assert ids_of(search(server, environment=env, tool_name="calc")["items"]) == \
        sorted([with_calc, other_task])
    items = search(server, environment=env, task="p4_search", tool_name="wiki")["items"]
    assert items[0]["tool_call_count"] == 2
    assert items[0]["environment_version"] == 1


def test_search_env_version_after_reactivation(server):
    env = "p4-search-ver"
    upload(server, env, GRAMMAR_A, activate=True)
    t = create(server, env, "p4_search_ver", MIXED)["id"]
    assert ids_of(search(server, environment=env, env_version="1")["items"]) == [t]
    upload(server, env, GRAMMAR_B, activate=True)
    assert search(server, environment=env, env_version="1")["items"] == []
    assert ids_of(search(server, environment=env, env_version="2")["items"]) == [t]
    assert ids_of(search(server, environment=env, tool_name="lookup")["items"]) == [t]


@pytest.mark.parametrize("params", [{"has_tools": "maybe"}, {"env_version": "abc"}])
def test_search_invalid_tool_filters(server, params):
    r = server.get("/trajectories?" + urllib.parse.urlencode(params))
    assert_error(r, 400, "INVALID_QUERY")


# ---------------------------------------------------------------- spec example grammar

SPEC_GRAMMAR = ("TOOL_CALL = '<tool ', TOOL_NAME, ' args=\"', TOOL_ARGS, '\"/>'; "
                "TOOL_NAME = letter , { letter | digit | '_' }; "
                "TOOL_ARGS = { ? any char except '\"' ? };")


def test_spec_example_grammar(fresh_server):
    server = fresh_server
    r = server.post(env_path("local-sim"), {"grammar": SPEC_GRAMMAR, "activate": True,
                                             "notes": "XML-like inline tags"})
    assert r.status == 201, r.raw
    assert r.json["version"] == 1 and r.json["active"] is True
    assert r.json["grammar_len"] == len(SPEC_GRAMMAR.encode("utf-8"))
    content = 'Let me check <tool search_wiki args="q=Euler characteristic"/> now.'
    c = create(server, "local-sim", "cot_math_gsm8k",
               [step("user", "q"), step("environment", "e"), asst(content)])
    j = get(server, c["id"])
    assert j["environment_version"] == 1
    assert j["derived"]["tool_calls"] == [
        call(content, 2, '<tool search_wiki args="q=Euler characteristic"/>',
             "search_wiki", "q=Euler characteristic")]
    assert j["derived"]["tool_call_count"] == 1
    items = search(server, environment="local-sim", has_tools="true",
                   tool_name="search_wiki")["items"]
    assert [it["id"] for it in items] == [c["id"]]
    assert items[0]["tool_call_count"] == 1
    assert items[0]["environment_version"] == 1
