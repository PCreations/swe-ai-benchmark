import json
import shutil
import subprocess
from pathlib import Path

import pytest

from scb_atdd import sandbox, upstream, workspace
from scb_atdd.telemetry import BudgetExceeded, UsageLedger, redact

REPO = Path(__file__).resolve().parents[2]
PROBLEMS = REPO / "upstream" / "scb-problems"


# ------------------------------------------------------------- fake problem

@pytest.fixture
def problem(tmp_path) -> Path:
    p = tmp_path / "corpus" / "toy"
    (p / "tests").mkdir(parents=True)
    (p / "solutions" / "checkpoint_1").mkdir(parents=True)
    (p / "files").mkdir()
    (p / "config.yaml").write_text(
        "name: toy\nentry_file: toy\ndifficulty: Easy\nstatic_assets:\n  files:\n    path: files\n"
        "checkpoints:\n  checkpoint_2: {order: 2}\n  checkpoint_1: {order: 1}\n  checkpoint_3: {order: 3}\n")
    for i in (1, 2, 3):
        (p / f"checkpoint_{i}.md").write_text(f"spec {i}")
        (p / "tests" / f"test_checkpoint_{i}.py").write_text(f"def test_{i}(): assert HIDDEN_{i}\n" + "# pad\n" * 30)
    (p / "tests" / "conftest.py").write_text("HIDDEN_CONFTEST = 1\n")
    (p / "solutions" / "checkpoint_1" / "toy.py").write_text("REFERENCE = 'secret solution'\n")
    (p / "files" / "data.txt").write_text("public asset")
    return p


def test_problem_metadata_and_checkpoint_order(problem):
    info = upstream.load_problem(problem)
    assert info.checkpoints == ("checkpoint_1", "checkpoint_2", "checkpoint_3")
    assert info.static_assets == {"files": (problem / "files", Path("files"))} and info.entry_file == "toy"


def test_hidden_files_cover_tests_solutions_and_future_specs(problem):
    info = upstream.load_problem(problem)
    names = {f.relative_to(problem).as_posix() for f in upstream.hidden_files(info, "checkpoint_2")}
    assert {"tests/conftest.py", "tests/test_checkpoint_1.py", "solutions/checkpoint_1/toy.py",
            "checkpoint_3.md"} <= names
    assert "checkpoint_1.md" not in names and "checkpoint_2.md" not in names
    assert "files/data.txt" not in names
    with pytest.raises(KeyError):
        upstream.hidden_files(info, "checkpoint_9")


def test_leak_detection_finds_renamed_hidden_content(problem, tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    shutil.copy(problem / "files" / "data.txt", ws / "data.txt")  # allowed public asset
    shutil.copy(problem / "tests" / "test_checkpoint_3.py", ws / "innocent_name.py")
    info = upstream.load_problem(problem)
    leaks = sandbox.find_leaked_content(ws, upstream.hidden_files(info, "checkpoint_1"))
    assert leaks == ["innocent_name.py == test_checkpoint_3.py"]


def test_leak_detection_ignores_public_duplicates_and_tiny_files(problem, tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    big_public = "public data " * 20
    (problem / "files" / "big.txt").write_text(big_public)
    (problem / "tests" / "data.txt").write_text(big_public)  # hidden copy of a public asset
    (problem / "solutions" / "checkpoint_1" / "requirements.txt").write_text("pyyaml\n")
    (ws / "copy_of_public.txt").write_text(big_public)
    (ws / "requirements.txt").write_text("pyyaml\n")
    info = upstream.load_problem(problem)
    hidden = upstream.hidden_files(info, "checkpoint_1")
    assert sandbox.find_leaked_content(ws, hidden, public=[problem / "files"]) == []
    assert sandbox.find_leaked_content(ws, hidden) == ["copy_of_public.txt == data.txt"]


@pytest.mark.skipif(not PROBLEMS.exists(), reason="pinned upstream not cloned")
def test_real_corpus_counts_and_hidden_material():
    problems = upstream.list_problems(PROBLEMS)
    assert len(problems) == 36 and sum(len(p.checkpoints) for p in problems) == 196
    fb = next(p for p in problems if p.name == "file_backup")
    hidden = {f.relative_to(fb.path).parts[0] for f in upstream.hidden_files(fb, "checkpoint_1")}
    assert {"tests", "solution", "solutions", "checkpoint_2.md"} <= hidden


# ------------------------------------------------------------- pins

def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def test_verify_pins(tmp_path):
    up = tmp_path / "upstream"
    repo = up / "toy-runner"
    repo.mkdir(parents=True)
    _git("init", "-q", cwd=repo)
    (repo / "a").write_text("1")
    _git("add", "a", cwd=repo)
    _git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x", cwd=repo)
    head = upstream.git_head(repo)
    lock = tmp_path / "lock.yaml"
    lock.write_text(f"runner: {{name: toy-runner, url: u, commit: {head}}}\n")
    assert upstream.verify_pins(up, lock) == []
    (repo / "a").write_text("2")
    assert "modifications" in upstream.verify_pins(up, lock)[0]
    lock.write_text("runner: {name: toy-runner, url: u, commit: deadbeef}\n")
    assert "pinned" in upstream.verify_pins(up, lock)[0]
    lock.write_text("runner: {name: missing, url: u, commit: deadbeef}\n")
    assert "not cloned" in upstream.verify_pins(up, lock)[0]


@pytest.mark.skipif(not PROBLEMS.exists(), reason="pinned upstream not cloned")
def test_repository_upstream_matches_lock():
    assert upstream.verify_pins(REPO / "upstream", REPO / "configs" / "upstream.lock.yaml") == []


# ------------------------------------------------------------- sandbox settings

def _policy(tmp_path, ws=None):
    project, home = tmp_path / "project", tmp_path / "home"
    project.mkdir(exist_ok=True)
    ws = ws or tmp_path / "work" / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return sandbox.SandboxPolicy(
        workspace=ws, protected_paths=sandbox.default_protected_paths(project, home),
        tools=("Bash", "Read", "Edit", "Write", "Glob", "Grep"), disallowed_tools=("WebFetch", "WebSearch"),
        network_allowed_domains=("pypi.org",),
    ), project, home


def test_settings_protect_project_and_credentials_in_both_layers(tmp_path):
    policy, project, home = _policy(tmp_path)
    s = sandbox.build_settings(policy)
    deny_read = s["sandbox"]["filesystem"]["denyRead"]
    perms = s["permissions"]
    for p in (project, home / ".claude", home / ".ssh"):
        rule = "/" + str(p.resolve())
        assert rule in deny_read
        assert f"Read({rule}/**)" in perms["deny"] and f"Edit({rule}/**)" in perms["deny"]
    assert {"WebFetch", "WebSearch"} <= set(perms["deny"])
    assert "Read(./**)" in perms["allow"] and "Read" not in perms["allow"]
    assert perms["defaultMode"] == "dontAsk"
    sb = s["sandbox"]
    assert sb["enabled"] and sb["failIfUnavailable"] and sb["allowUnsandboxedCommands"] is False
    assert sb["filesystem"]["allowWrite"] == ["/" + str(policy.workspace.resolve())]
    assert sb["network"]["allowedDomains"] == ["pypi.org"]
    assert s["disableAllHooks"] is True
    assert "bypassPermissions" not in json.dumps(s)


def test_settings_identical_for_both_arms_except_workspace(tmp_path):
    a, _, _ = _policy(tmp_path, tmp_path / "work" / "a")
    b, _, _ = _policy(tmp_path, tmp_path / "work" / "b")
    sa, sb = sandbox.build_settings(a), sandbox.build_settings(b)
    sa["sandbox"]["filesystem"].pop("allowWrite")
    sb["sandbox"]["filesystem"].pop("allowWrite")
    assert sa == sb


def test_verify_isolation(tmp_path):
    policy, project, _ = _policy(tmp_path)
    assert sandbox.verify_isolation(policy) == []
    inside, *_ = _policy(tmp_path, project / "ws")
    assert "inside protected" in sandbox.verify_isolation(inside)[0]
    (policy.workspace / "link").symlink_to(project)
    assert any("symlink" in p for p in sandbox.verify_isolation(policy))
    (policy.workspace / "link").unlink()
    assert "settings file" in sandbox.verify_isolation(policy, policy.workspace / "s.json")[0]


def test_other_arm_workspace_can_be_protected(tmp_path):
    """A's workspace is a protected path for B (and vice versa) via extra_deny_read."""
    a = tmp_path / "work" / "a"
    a.mkdir(parents=True)
    protected = sandbox.default_protected_paths(tmp_path / "p", tmp_path / "h", extra=[a])
    b_policy = sandbox.SandboxPolicy(tmp_path / "work" / "b", protected, ("Read",), ("WebFetch", "WebSearch"), ())
    (tmp_path / "work" / "b").mkdir()
    assert "/" + str(a.resolve()) in sandbox.build_settings(b_policy)["sandbox"]["filesystem"]["denyRead"]


# ------------------------------------------------------------- workspace digests

def test_digest_ignores_upstream_snapshot_globs_and_is_deterministic(tmp_path):
    ws = tmp_path / "ws"
    (ws / "pkg").mkdir(parents=True)
    (ws / "pkg" / "a.py").write_text("a")
    d1 = workspace.tree_digest(ws)
    for junk in (".evaluation_tests/test_x.py", "pkg/__pycache__/a.pyc", ".venv/lib/x", ".claude/settings.json"):
        (ws / junk).parent.mkdir(parents=True, exist_ok=True)
        (ws / junk).write_text("junk")
    assert workspace.tree_digest(ws) == d1
    (ws / "pkg" / "a.py").write_text("b")
    assert workspace.tree_digest(ws) != d1


def test_tree_changes():
    assert workspace.tree_changes({"a": "1", "b": "1", "c": "1"}, {"a": "1", "b": "2", "d": "1"}) == [
        "M b", "D c", "A d"]


# ------------------------------------------------------------- telemetry

def test_redaction():
    text = ('key sk-ant-api03-ABCDEFGHIJKLMNOP Authorization: Bearer abc.def.ghi123 '
            '"accessToken": "tok_123456789" user@example.org "api_key=abcdefgh1234"')
    out = redact(text)
    for secret in ("ABCDEFGHIJKLMNOP", "abc.def.ghi123", "tok_123456789", "user@example.org", "abcdefgh1234"):
        assert secret not in out


def test_ledger_persists_and_enforces_caps(tmp_path):
    day = ["2026-11-02"]
    path = tmp_path / "ledger.json"
    led = UsageLedger(path, max_total_calls=10, max_total_usd=1.0, daily_call_limit=2, today=lambda: day[0])
    led.reserve(); led.settle(status="success", estimated_usd=0.4)
    led.reserve(); led.settle(status="quota_exhausted", estimated_usd=None)
    with pytest.raises(BudgetExceeded, match="daily"):
        led.reserve()
    day[0] = "2026-11-03"
    reloaded = UsageLedger(path, max_total_calls=10, max_total_usd=1.0, daily_call_limit=2, today=lambda: day[0])
    assert reloaded.state.total_calls == 2 and reloaded.state.calls_by_status == {"success": 1, "quota_exhausted": 1}
    reloaded.reserve(); reloaded.settle(status="success", estimated_usd=0.7)
    with pytest.raises(BudgetExceeded, match="usd"):
        reloaded.reserve()


def test_outward_symlinks_like_venv_python_are_allowed(tmp_path):
    policy, _, _ = _policy(tmp_path)
    (policy.workspace / ".venv" / "bin").mkdir(parents=True)
    (policy.workspace / ".venv" / "bin" / "python").symlink_to("/usr/bin/env")
    assert sandbox.verify_isolation(policy) == []


def test_host_secret_files_and_sockets_are_protected(tmp_path):
    token_dir = tmp_path / "other" / ".claude" / "remote"
    token_dir.mkdir(parents=True)
    (token_dir / ".session_ingress_token").write_text("secret")
    sock_dir = tmp_path / "socks"
    sock_dir.mkdir()
    (sock_dir / "1.sock").write_text("")
    ca = tmp_path / "ca.crt"
    ca.write_text("public")
    homes = tmp_path / "homes"
    (homes / "alice" / ".ssh").mkdir(parents=True)
    env = {"CLAUDE_SESSION_INGRESS_TOKEN_FILE": str(token_dir / ".session_ingress_token"),
           "CLAUDE_CODE_MESSAGING_SOCKET": str(sock_dir / "1.sock"), "SSL_CERT_FILE": str(ca),
           "SOME_TOKEN_VALUE": "not-a-path"}
    paths = set(sandbox.host_secret_paths(env, homes_root=homes))
    assert {token_dir / ".session_ingress_token", token_dir, sock_dir / "1.sock", sock_dir,
            homes / "alice" / ".ssh"} <= paths
    assert ca not in paths  # public CA bundles stay readable (pip needs them)
    prot = sandbox.default_protected_paths(tmp_path / "p", tmp_path / "h", env=env)
    s = sandbox.build_settings(sandbox.SandboxPolicy(tmp_path / "ws", prot, ("Read",), ("WebFetch", "WebSearch"), ()))
    assert "/" + str(token_dir.resolve()) in s["sandbox"]["filesystem"]["denyRead"]
    assert f"Read(/{token_dir.resolve()}/**)" in s["permissions"]["deny"]


def test_redact_jsonl_keeps_json_valid():
    from scb_atdd.telemetry import redact_jsonl
    raw = json.dumps({"result": "x\n@pytest.fixture\nkey sk-ant-api03-ABCDEFGHIJKLMNOP me@example.com"}) + "\nplain a@b.com\n"
    out = redact_jsonl(raw)
    obj = json.loads(out.splitlines()[0])
    assert "@pytest.fixture" in obj["result"] and "ABCDEFGHIJKLMNOP" not in obj["result"]
    assert "me@example.com" not in obj["result"] and "a@b.com" not in out


def test_temp_roots_never_include_the_invocations_own_tmp(tmp_path):
    base = tmp_path / "tmproot"
    (base / "claude-501" / "-Users-x-other-project").mkdir(parents=True)
    (base / "scb-old").mkdir()
    mine = base / "scb-mine"
    mine.mkdir()
    roots = sandbox.temp_roots({"TMPDIR": str(base)}, keep=mine, tmp_dirs=[base])
    assert (base / "claude-501").resolve() in roots and (base / "scb-old").resolve() in roots
    assert mine.resolve() not in roots and base.resolve() not in roots  # ancestor of own tmp excluded
