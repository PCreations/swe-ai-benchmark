"""Checkpoint 4: environment grammars (EBNF), tool-call extraction, new filters."""
import hashlib

import pytest

from helpers import TS_RE, assert_error, asst, clone, create, doc, qs, step

LOWER = " | ".join(f'"{c}"' for c in "abcdefghijklmnopqrstuvwxyz")
DIGITS = " | ".join(f'"{c}"' for c in "0123456789")

# <call NAME>ARGS</call>  -- double-quoted terminals, non-ASCII terminal "é"
G_XML = (
    'TOOL_CALL = "<call ", TOOL_NAME, ">", TOOL_ARGS, "</call>";\n'
    'TOOL_NAME = NAME_CHAR, { NAME_CHAR };\n'
    f'NAME_CHAR = {LOWER} | "_";\n'
    'TOOL_ARGS = { ARG_CHAR };\n'
    f'ARG_CHAR = NAME_CHAR | {DIGITS} | "=" | " " | "," | "&" | "é";\n'
)

# [[NAME|ARGS]]  -- single-quoted terminals
G_BRACKET = (
    "TOOL_CALL = '[[', TOOL_NAME, '|', TOOL_ARGS, ']]';\n"
    "TOOL_NAME = NC, { NC };\n"
    "NC = " + LOWER.replace('"', "'") + ";\n"
    "TOOL_ARGS = { AC };\n"
    "AC = NC | ' ' | '=' | " + DIGITS.replace('"', "'") + ";\n"
)

# Grammar from the specification's example 1.
G_SPEC = ("TOOL_CALL = '<tool ', TOOL_NAME, ' args=\"', TOOL_ARGS, '\"/>'; "
          "TOOL_NAME = letter , { letter | digit | '_' }; "
          "TOOL_ARGS = { ? any char except '\"' ? };")


# ------------------------------------------------------------ helpers

def upload(client, env, grammar, activate=None, notes=None):
    body = {"grammar": grammar}
    if activate is not None:
        body["activate"] = activate
    if notes is not None:
        body["notes"] = notes
    return client.post(f"/environments/{env}/versions", body)


def upload_ok(client, env, grammar, activate=None, notes=None):
    r = upload(client, env, grammar, activate, notes)
    assert r.status == 201, (r.status, r.json)
    return r.json


def get(client, tid):
    r = client.get(f"/trajectories/{tid}")
    assert r.status == 200, (r.status, r.json)
    return r.json


def search(client, **params):
    r = client.get("/trajectories?" + qs(**params))
    assert r.status == 200, (r.status, r.json)
    return r.json["items"]


def ids(items):
    return {it["id"] for it in items}


def span_of(content, piece, occurrence=0):
    b = content.encode("utf-8")
    p = piece.encode("utf-8")
    start = -1
    for _ in range(occurrence + 1):
        start = b.index(p, start + 1)
    return {"start": start, "end": start + len(p)}


def tc(step_index, name, args_raw, content, piece, occurrence=0):
    return {"step_index": step_index, "name": name, "args_raw": args_raw,
            "span": span_of(content, piece, occurrence)}


def ifm(rev):
    return {"If-Match": f'W/"{rev}"', "Content-Type": "application/json"}


def traj_with(*assistant_contents, env="env"):
    """[user, asst(c0), env, asst(c1), env, ...]; assistant never last."""
    t = [step("user", "<call user_side>x=1</call> question")]
    for i, c in enumerate(assistant_contents):
        t.append(asst(10 * (i + 1), 0.1 * (i + 1), 1, c))
        t.append(step("environment", "<call env_side>y=2</call>"))
    return t


# ------------------------------------------------------------ upload endpoint

def test_upload_without_activate_returns_metadata(client):
    env = "p4-upload-basic"
    r = upload(client, env, G_XML, notes="xml tags")
    assert r.status == 201, (r.status, r.json)
    assert r.content_type.replace(" ", "").lower().startswith("application/json")
    b = r.json
    gbytes = G_XML.encode("utf-8")
    assert set(b) == {"environment", "version", "active", "created_at",
                      "grammar_sha256", "grammar_len"}
    assert b["environment"] == env
    assert b["version"] == 1
    assert b["active"] is False
    assert TS_RE.match(b["created_at"])
    assert b["grammar_sha256"] == hashlib.sha256(gbytes).hexdigest()
    # grammar contains a non-ASCII char: length is in UTF-8 bytes
    assert b["grammar_len"] == len(gbytes) and len(gbytes) != len(G_XML)


def test_upload_activate_true_marks_active(client):
    b = upload_ok(client, "p4-upload-active", G_XML, activate=True)
    assert b["version"] == 1 and b["active"] is True


def test_versions_increment_and_list(client):
    env = "p4-list"
    v1 = upload_ok(client, env, G_XML, activate=True, notes="first")
    v2 = upload_ok(client, env, G_BRACKET, activate=False)
    v3 = upload_ok(client, env, G_XML, notes="third")
    assert (v1["version"], v2["version"], v3["version"]) == (1, 2, 3)
    assert v3["active"] is False
    r = client.get(f"/environments/{env}/versions")
    assert r.status == 200, (r.status, r.json)
    b = r.json
    assert b["environment"] == env
    assert b["active_version"] == 1
    assert [it["version"] for it in b["items"]] == [3, 2, 1]
    by_v = {it["version"]: it for it in b["items"]}
    assert by_v[1]["active"] is True and by_v[2]["active"] is False and by_v[3]["active"] is False
    assert by_v[1]["notes"] == "first" and by_v[2]["notes"] is None and by_v[3]["notes"] == "third"
    for it in b["items"]:
        assert TS_RE.match(it["created_at"])
    assert by_v[1]["created_at"] == v1["created_at"]


def test_list_no_active_version_is_null(client):
    env = "p4-list-inactive"
    upload_ok(client, env, G_XML)
    b = client.get(f"/environments/{env}/versions").json
    assert b["active_version"] is None
    assert [(it["version"], it["active"]) for it in b["items"]] == [(1, False)]


def test_activation_moves_active_flag(client):
    env = "p4-list-move"
    upload_ok(client, env, G_XML, activate=True)
    upload_ok(client, env, G_BRACKET, activate=True)
    b = client.get(f"/environments/{env}/versions").json
    assert b["active_version"] == 2
    assert {it["version"]: it["active"] for it in b["items"]} == {1: False, 2: True}


def test_versions_are_per_environment_and_case_sensitive(client):
    upload_ok(client, "p4-Case", G_XML)
    upload_ok(client, "p4-Case", G_XML)
    b = upload_ok(client, "p4-case", G_XML)
    assert b["version"] == 1 and b["environment"] == "p4-case"
    assert client.get("/environments/p4-CASE/versions").status == 404


def test_list_unknown_environment_404(client):
    assert_error(client.get("/environments/p4-never-uploaded/versions"), 404, "NOT_FOUND")


@pytest.mark.parametrize("grammar", [
    # missing TOOL_ARGS
    'TOOL_CALL = "<", TOOL_NAME, ">"; TOOL_NAME = "a", { "a" };',
    # missing TOOL_NAME
    'TOOL_CALL = "<", TOOL_ARGS, ">"; TOOL_ARGS = { "a" };',
    # missing TOOL_CALL
    'TOOL_NAME = "a"; TOOL_ARGS = { "a" };',
    # wrong case of required rule name
    'tool_call = "<", TOOL_NAME, "|", TOOL_ARGS, ">"; TOOL_NAME = "a"; TOOL_ARGS = { "a" };',
    # syntactically broken EBNF: unterminated terminal / missing ';'
    'TOOL_CALL = "<call , TOOL_NAME, TOOL_ARGS; TOOL_NAME = "a"; TOOL_ARGS = "b";',
    'TOOL_CALL = "<", TOOL_NAME, "|", TOOL_ARGS, ">" TOOL_NAME = "a"; TOOL_ARGS = "b"',
    # unbalanced brackets
    'TOOL_CALL = "<", TOOL_NAME, "|", TOOL_ARGS, ">"; TOOL_NAME = { "a" ; TOOL_ARGS = "b";',
    "this is not a grammar at all",
])
def test_invalid_grammar_422(client, grammar):
    env = "p4-badgrammar"
    assert_error(upload(client, env, grammar, activate=True), 422, "INVALID_GRAMMAR")


def test_invalid_grammar_creates_no_version(client):
    env = "p4-badgrammar-noversion"
    r = upload(client, env, "TOOL_CALL = ;;;", activate=True)
    assert_error(r, 422, "INVALID_GRAMMAR")
    assert_error(client.get(f"/environments/{env}/versions"), 404, "NOT_FOUND")
    b = upload_ok(client, env, G_XML)
    assert b["version"] == 1


@pytest.mark.parametrize("body", [
    {},
    {"grammar": ""},
    {"grammar": 123},
    {"grammar": None},
    {"grammar": G_XML, "notes": "n" * 501},
    {"grammar": G_XML, "notes": 5},
    {"grammar": G_XML, "activate": "yes"},
    {"grammar": "x" * 200_001},
], ids=["missing", "empty", "int", "null", "notes-long", "notes-int",
        "activate-str", "grammar-too-big"])
def test_upload_invalid_input_400(client, body):
    env = "p4-badinput"
    r = client.post(f"/environments/{env}/versions", body)
    assert_error(r, 400, "INVALID_INPUT")
    assert_error(client.get(f"/environments/{env}/versions"), 404, "NOT_FOUND")


def test_upload_notes_max_500_ok(client):
    b = upload_ok(client, "p4-notes500", G_XML, notes="n" * 500)
    assert b["version"] == 1


def test_upload_body_not_json_object_400(client):
    r = client.post("/environments/p4-badinput2/versions", raw=b"[1,2]",
                    headers={"Content-Type": "application/json"})
    assert_error(r, 400, "INVALID_INPUT")
    r = client.post("/environments/p4-badinput2/versions", raw=b"{not json",
                    headers={"Content-Type": "application/json"})
    assert_error(r, 400, "INVALID_INPUT")


def test_upload_unsupported_media_type_415(client):
    r = client.post("/environments/p4-media/versions", raw=b'{"grammar": "x"}',
                    headers={"Content-Type": "text/plain"})
    assert_error(r, 415, "UNSUPPORTED_MEDIA_TYPE")


def test_upload_payload_too_large_413(client):
    raw = b'{"grammar": "' + b"a" * (5 * 1024 * 1024 + 10) + b'"}'
    r = client.post("/environments/p4-huge/versions", raw=raw,
                    headers={"Content-Type": "application/json"})
    assert_error(r, 413, "PAYLOAD_TOO_LARGE")


# ------------------------------------------------------------ no grammar

def test_trajectory_without_grammar_has_null_version_and_no_tools(client):
    env = "p4-nogrammar"
    t = traj_with("<call search>q=1</call>")
    c = create(client, doc("p4_nogrammar", environment=env, trajectory=t))
    g = get(client, c["id"])
    assert g["environment_version"] is None
    assert g["derived"]["tool_calls"] == []
    assert g["derived"]["tool_call_count"] == 0
    assert g["derived"]["steps"] == len(t)
    [it] = search(client, task="p4_nogrammar")
    assert it["environment_version"] is None
    assert it["tool_call_count"] == 0


def test_inactive_upload_does_not_parse(client):
    env = "p4-inactive-only"
    upload_ok(client, env, G_XML, activate=False)
    c = create(client, doc("p4_inactive_only", environment=env,
                           trajectory=traj_with("<call search>q=1</call>")))
    g = get(client, c["id"])
    assert g["environment_version"] is None
    assert g["derived"]["tool_call_count"] == 0 and g["derived"]["tool_calls"] == []


# ------------------------------------------------------------ extraction on create

def test_create_parses_with_active_version(client):
    env = "p4-create-parse"
    upload_ok(client, env, G_XML, activate=True)
    c0 = "héllo → <call search_wiki>q=euler, lang=en</call> and <call calc>2 & 3</call>"
    c1 = "nothing here <call>broken</call> <call Upper>x</call>"
    c2 = "<call ping></call>tail ü <call search_wiki>  spaced  </call>"
    t = traj_with(c0, c1, c2)
    original = clone(t)
    c = create(client, doc("p4_create_parse", environment=env, trajectory=t))
    g = get(client, c["id"])
    assert g["environment_version"] == 1
    # steps: 0 user, 1 asst(c0), 2 env, 3 asst(c1), 4 env, 5 asst(c2), 6 env
    expected = [
        tc(1, "search_wiki", "q=euler, lang=en", c0,
           "<call search_wiki>q=euler, lang=en</call>"),
        tc(1, "calc", "2 & 3", c0, "<call calc>2 & 3</call>"),
        tc(5, "ping", "", c2, "<call ping></call>"),
        tc(5, "search_wiki", "  spaced  ", c2, "<call search_wiki>  spaced  </call>"),
    ]
    assert g["derived"]["tool_calls"] == expected
    assert g["derived"]["tool_call_count"] == 4
    # non-ASCII before the call: byte offsets differ from char offsets
    assert expected[0]["span"]["start"] == len("héllo → ".encode("utf-8")) == 11
    # content is not mutated
    assert g["record"]["trajectory"] == original
    [it] = search(client, task="p4_create_parse")
    assert it["environment_version"] == 1 and it["tool_call_count"] == 4


def test_non_ascii_inside_args_exact(client):
    env = "p4-unicode-args"
    upload_ok(client, env, G_XML, activate=True)
    content = "ééé<call note>café é=1</call>"
    c = create(client, doc("p4_unicode_args", environment=env, trajectory=traj_with(content)))
    g = get(client, c["id"])
    assert g["derived"]["tool_calls"] == [
        {"step_index": 1, "name": "note", "args_raw": "café é=1",
         "span": {"start": 6, "end": 6 + len("<call note>café é=1</call>".encode("utf-8"))}}]


def test_spec_example_grammar(client):
    env = "p4-spec-grammar"
    b = upload_ok(client, env, G_SPEC, activate=True, notes="XML-like inline tags")
    assert b["active"] is True and b["grammar_len"] == len(G_SPEC.encode("utf-8"))
    content = 'Let me check <tool search_wiki args="q=Euler characteristic"/> now'
    c = create(client, doc("p4_spec_grammar", environment=env, trajectory=traj_with(content)))
    g = get(client, c["id"])
    assert g["environment_version"] == 1
    assert g["derived"]["tool_calls"] == [
        tc(1, "search_wiki", "q=Euler characteristic", content,
           '<tool search_wiki args="q=Euler characteristic"/>')]
    assert g["derived"]["tool_call_count"] == 1


def test_parsing_is_reproducible(client):
    env = "p4-repro"
    upload_ok(client, env, G_XML, activate=True)
    content = "a <call x>1</call> b <call y>2</call>"
    t = traj_with(content, content)
    c1 = create(client, doc("p4_repro", environment=env, trajectory=t))
    c2 = create(client, doc("p4_repro", environment=env, trajectory=clone(t)))
    d1 = get(client, c1["id"])["derived"]
    d2 = get(client, c2["id"])["derived"]
    assert d1 == d2
    assert d1 == get(client, c1["id"])["derived"]
    assert [(x["step_index"], x["name"]) for x in d1["tool_calls"]] == \
        [(1, "x"), (1, "y"), (3, "x"), (3, "y")]


# ------------------------------------------------------------ activation re-parse

def test_activation_reparses_existing_trajectories(client):
    env = "p4-reparse"
    xml = "<call alpha>a=1</call> [[beta|b=2]]"
    t = traj_with(xml)
    c = create(client, doc("p4_reparse", environment=env, trajectory=t))
    other = create(client, doc("p4_reparse", environment="p4-reparse-other",
                               trajectory=traj_with(xml)))
    assert get(client, c["id"])["environment_version"] is None

    upload_ok(client, env, G_XML, activate=True)
    g = get(client, c["id"])
    assert g["environment_version"] == 1
    assert g["derived"]["tool_calls"] == [tc(1, "alpha", "a=1", xml, "<call alpha>a=1</call>")]
    assert g["rev"] == 1  # reparse is derived only

    # upload without activation: nothing changes
    upload_ok(client, env, G_BRACKET, activate=False)
    g = get(client, c["id"])
    assert g["environment_version"] == 1
    assert g["derived"]["tool_calls"] == [tc(1, "alpha", "a=1", xml, "<call alpha>a=1</call>")]

    # activate a new version (v3, bracket syntax): full overwrite
    upload_ok(client, env, G_BRACKET, activate=True)
    g = get(client, c["id"])
    assert g["environment_version"] == 3
    assert g["derived"]["tool_calls"] == [tc(1, "beta", "b=2", xml, "[[beta|b=2]]")]
    assert g["derived"]["tool_call_count"] == 1
    assert g["record"]["trajectory"] == t

    # trajectory in a different environment untouched
    go = get(client, other["id"])
    assert go["environment_version"] is None and go["derived"]["tool_call_count"] == 0


def test_activation_case_sensitive_environment(client):
    t = traj_with("<call one>1</call>")
    lower = create(client, doc("p4_case_env", environment="p4-envcase", trajectory=t))
    upper = create(client, doc("p4_case_env", environment="P4-ENVCASE", trajectory=clone(t)))
    upload_ok(client, "p4-envcase", G_XML, activate=True)
    assert get(client, lower["id"])["environment_version"] == 1
    assert get(client, lower["id"])["derived"]["tool_call_count"] == 1
    gu = get(client, upper["id"])
    assert gu["environment_version"] is None and gu["derived"]["tool_call_count"] == 0


def test_activation_reparses_in_progress_and_forks(client):
    env = "p4-reparse-all"
    d = doc("p4_reparse_all", environment=env, trajectory=traj_with("[[go|x=1]]"))
    d["status"] = "in_progress"
    ip = create(client, d)
    fk = client.post(f"/trajectories/{ip['id']}/fork", {"up_to_step": 1, "status": "in_progress"}, headers=ifm(1))
    assert fk.status == 201, (fk.status, fk.json)
    upload_ok(client, env, G_BRACKET, activate=True)
    for tid in (ip["id"], fk.json["id"]):
        g = get(client, tid)
        assert g["environment_version"] == 1
        assert [x["name"] for x in g["derived"]["tool_calls"]] == ["go"]


# ------------------------------------------------------------ append / fork

def test_append_reparses(client):
    env = "p4-append"
    upload_ok(client, env, G_XML, activate=True)
    first = "<call open>f=a</call>"
    d = doc("p4_append", environment=env, trajectory=[
        step("user", "q"), asst(10, 0.1, 1, first), step("environment", "ok")])
    d["status"] = "in_progress"
    c = create(client, d)
    g = get(client, c["id"])
    assert g["environment_version"] == 1 and g["derived"]["tool_call_count"] == 1
    second = "x <call read>n=2</call> <call close></call>"
    r = client.post(f"/trajectories/{c['id']}/steps",
                    {"steps": [asst(20, 0.2, 1, second), step("environment", "<call nope>z</call>")]},
                    headers=ifm(1))
    assert r.status == 200, (r.status, r.json)
    g = get(client, c["id"])
    assert g["environment_version"] == 1
    assert g["derived"]["tool_calls"] == [
        tc(1, "open", "f=a", first, first),
        tc(3, "read", "n=2", second, "<call read>n=2</call>"),
        tc(3, "close", "", second, "<call close></call>"),
    ]
    assert g["derived"]["tool_call_count"] == 3
    [it] = search(client, task="p4_append")
    assert it["tool_call_count"] == 3


def test_append_without_grammar_stays_null(client):
    env = "p4-append-nogrammar"
    d = doc("p4_append_ng", environment=env)
    d["status"] = "in_progress"
    c = create(client, d)
    r = client.post(f"/trajectories/{c['id']}/steps",
                    {"steps": [asst(20, 0.6, 1, "<call a>b</call>")]}, headers=ifm(1))
    assert r.status == 200, (r.status, r.json)
    g = get(client, c["id"])
    assert g["environment_version"] is None and g["derived"]["tool_call_count"] == 0


def test_fork_parses_child_with_active_version(client):
    env = "p4-fork"
    upload_ok(client, env, G_XML, activate=True)
    a = "<call first>1</call>"
    parent = create(client, doc("p4_fork", environment=env, trajectory=traj_with(a)))
    new = "go <call second>2</call>"
    r = client.post(f"/trajectories/{parent['id']}/fork",
                    {"up_to_step": 1, "status": "in_progress",
                     "append": [asst(50, 0.9, 1, new)]}, headers=ifm(1))
    assert r.status == 201, (r.status, r.json)
    g = get(client, r.json["id"])
    assert g["environment_version"] == 1
    assert g["derived"]["tool_calls"] == [
        tc(1, "first", "1", a, a),
        tc(2, "second", "2", new, "<call second>2</call>"),
    ]
    assert g["derived"]["tool_call_count"] == 2
    # parent unchanged
    assert get(client, parent["id"])["derived"]["tool_call_count"] == 1


# ------------------------------------------------------------ search filters

@pytest.fixture(scope="module")
def filter_data(server):
    client = server["client"]
    env = "p4-filters"
    task = "p4_filters"
    out = {}
    out["none"] = create(client, doc(task, environment=env,
                                     trajectory=traj_with("no tools")))["id"]
    out["search"] = create(client, doc(task, environment=env,
                                       trajectory=traj_with("<call search>q</call>")))["id"]
    out["calc"] = create(client, doc(task, environment=env, model="m2",
                                     trajectory=traj_with("<call calc>1</call>",
                                                          "<call search>z</call>")))["id"]
    out["otherenv"] = create(client, doc(task, environment="p4-filters-other",
                                         trajectory=traj_with("<call search>q</call>")))["id"]
    upload_ok(client, env, G_XML, activate=True)
    return task, out


def test_filter_has_tools(client, filter_data):
    task, ids_ = filter_data
    assert ids(search(client, task=task, has_tools="true")) == {ids_["search"], ids_["calc"]}
    assert ids(search(client, task=task, has_tools="false")) == {ids_["none"], ids_["otherenv"]}


def test_filter_tool_name(client, filter_data):
    task, ids_ = filter_data
    assert ids(search(client, task=task, tool_name="search")) == {ids_["search"], ids_["calc"]}
    assert ids(search(client, task=task, tool_name="calc")) == {ids_["calc"]}
    assert ids(search(client, task=task, tool_name="Calc")) == set()
    assert ids(search(client, task=task, tool_name="sea")) == set()


def test_filter_env_version(client, filter_data):
    task, ids_ = filter_data
    assert ids(search(client, task=task, env_version="1")) == \
        {ids_["none"], ids_["search"], ids_["calc"]}
    assert ids(search(client, task=task, env_version="2")) == set()


def test_filters_combine(client, filter_data):
    task, ids_ = filter_data
    assert ids(search(client, task=task, has_tools="true", model="m2")) == {ids_["calc"]}
    assert ids(search(client, task=task, tool_name="search", model="m")) == {ids_["search"]}
    assert ids(search(client, task=task, environment="p4-filters", has_tools="false")) == \
        {ids_["none"]}
    assert ids(search(client, task=task, tool_name="calc", has_tools="false")) == set()


def test_search_items_include_new_fields(client, filter_data):
    task, ids_ = filter_data
    by_id = {it["id"]: it for it in search(client, task=task)}
    assert by_id[ids_["none"]]["environment_version"] == 1
    assert by_id[ids_["none"]]["tool_call_count"] == 0
    assert by_id[ids_["search"]]["tool_call_count"] == 1
    assert by_id[ids_["calc"]]["tool_call_count"] == 2
    assert by_id[ids_["otherenv"]]["environment_version"] is None
    assert by_id[ids_["otherenv"]]["tool_call_count"] == 0
