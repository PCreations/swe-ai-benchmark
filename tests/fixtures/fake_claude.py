"""Fake `claude` executable for model-free tests.

Behaviour comes from a JSON scenario file whose path is baked into a generated
launcher script. Every `-p` call is appended to ``record_path`` (argv, env,
cwd, stdin) so tests can assert exactly what the wrapper sent.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

HELP = """Usage: claude [options] [command] [prompt]
  -p, --print  --output-format <format>  --model <model>
  --permission-mode <mode>  --settings <file-or-json>  --no-session-persistence
  --strict-mcp-config  --mcp-config <configs...>  --disable-slash-commands
  --tools <tools...>  --disallowedTools <tools...>  --effort <level>
  --restricted  --safe-mode  --verbose  --bare  --fallback-model <model>
"""


def _emit(lines):
    for line in lines:
        sys.stdout.write(line + "\n")
    sys.stdout.flush()


def _result(subtype="success", is_error=False, text="OK", usage=True, model="claude-test-model-1", **extra):
    res = {"type": "result", "subtype": subtype, "is_error": is_error, "result": text,
           "num_turns": 2, "duration_ms": 1234, "session_id": "00000000-0000-0000-0000-000000000000",
           "permission_denials": [], **extra}
    if usage:
        res["usage"] = {"input_tokens": 100, "output_tokens": 20, "cache_creation_input_tokens": 5,
                        "cache_read_input_tokens": 50}
        res["total_cost_usd"] = 0.0123
        res["modelUsage"] = {model: {"inputTokens": 100, "outputTokens": 20}}
    return json.dumps(res)


def _init(model="claude-test-model-1", api_key_source="none", session_id=None):
    return json.dumps({"type": "system", "subtype": "init", "model": model, "apiKeySource": api_key_source,
                       "tools": ["Bash", "Read"], "session_id": session_id or "11111111-2222-3333-4444-555555555555"})


def _assistant_tool(name, inp):
    return json.dumps({"type": "assistant", "message": {"id": "m1", "role": "assistant", "content": [
        {"type": "tool_use", "id": "t1", "name": name, "input": inp}]}})


def run_print(sc: dict, argv: list[str]) -> int:
    stdin = sys.stdin.read() if not sys.stdin.isatty() else ""
    rec = Path(sc["record_path"])
    call_index = len(rec.read_text().splitlines()) if rec.exists() else 0
    copy_dirs = sc.get("copy_dirs") or []
    if call_index < len(copy_dirs):  # play an agent that writes code: copy a tree into cwd
        import shutil
        shutil.copytree(copy_dirs[call_index], os.getcwd(), dirs_exist_ok=True)
    with rec.open("a") as fh:
        fh.write(json.dumps({"argv": argv, "env": dict(os.environ), "cwd": os.getcwd(), "stdin": stdin}) + "\n")
    if sc.get("write_tmp"):
        tmp = Path(os.environ["TMPDIR"])
        (tmp / "scratch.txt").write_text("agent scratch")
        with rec.open("a") as fh:
            fh.write(json.dumps({"tmp_mode": oct(tmp.stat().st_mode & 0o777), "tmp": str(tmp)}) + "\n")
    for rel, content in (sc.get("write_files") or {}).items():
        target = Path(os.getcwd()) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    mode = sc.get("mode", "success")
    model = sc.get("model", "claude-test-model-1")
    tool = _assistant_tool(*sc["tool_use"]) if sc.get("tool_use") else None
    resumed = argv[argv.index("--resume") + 1] if "--resume" in argv else None
    session = resumed or sc.get("session_id") or f"aaaaaaaa-0000-0000-0000-{call_index:012d}"
    pre = [_init(model, sc.get("api_key_source", "none"), session)] + ([tool] if tool else [])
    if mode == "success":
        if sc.get("cumulative_usage"):  # CLI that reports session totals on resume; this call = 1 request
            calls = sum(1 for line in rec.read_text().splitlines() if '"argv"' in line)
            per = {"input_tokens": 100, "cache_creation_input_tokens": 5, "cache_read_input_tokens": 50}
            req = json.dumps({"type": "assistant", "message": {"id": f"msg{call_index}", "content": [
                {"type": "text", "text": "done"}], "usage": {**per, "output_tokens": 1}}})
            res = json.loads(_result(model=model, text="OK"))
            res["usage"] = {k: v * calls for k, v in per.items()} | {"output_tokens": 20 * calls}
            res["total_cost_usd"], res["num_turns"] = 0.0123 * calls, 2 * calls
            _emit(pre + [req, json.dumps(res)])
            return 0
        _emit(pre + [_result(model=model, text=sc.get("text", "OK"))])
        return 0
    if mode == "extra_text":
        _emit(["Warning: something chatty", "banner line"] + pre + [_result(model=model), "trailing noise"])
        return 0
    if mode == "json_single":
        sys.stdout.write("note before\n" + json.dumps(json.loads(_result(model=model)), indent=2) + "\n")
        return 0
    if mode == "missing_fields":
        _emit(pre + [_result(usage=False)])
        return 0
    if mode == "malformed":
        _emit(["{not json", "still not json"])
        return 0
    if mode == "auth_error":
        _emit([_result(subtype="success", is_error=True, text="Not logged in · Please run /login", usage=False)])
        return 1
    if mode == "quota":
        _emit(pre + [_result(subtype="success", is_error=True, text="You've hit your session limit · resets 3pm")])
        return 1
    if mode == "credit":
        sys.stderr.write("Credit balance is too low\n")
        return 1
    if mode == "overloaded":
        _emit(pre + [_result(subtype="error_during_execution", is_error=True, text="API Error: 529 Overloaded")])
        return 1
    if mode == "max_turns":
        _emit(pre + [_result(subtype="error_max_turns", is_error=True, text="")])
        return 1
    if mode == "secret_in_output":
        _emit(pre + [_result(text="token sk-ant-api03-AAAAAAAAAAAAAAAAAAAA and me@example.com")])
        return 0
    if mode == "sleep":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        Path(sc["child_pid_path"]).write_text(str(child.pid))
        time.sleep(120)
        return 0
    raise SystemExit(f"unknown mode {mode}")


def main(scenario_path: str) -> int:
    sc = json.loads(Path(scenario_path).read_text())
    argv = sys.argv[1:]
    if argv[:1] == ["--version"]:
        print(f"{sc.get('version', '2.1.316')} (Claude Code)")
        return 0
    if argv[:1] == ["--help"]:
        print(HELP)
        return 0
    if argv[:2] == ["auth", "status"]:
        print(json.dumps(sc.get("auth", {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty",
                                          "email": "person@example.com", "orgId": "org-secret"})))
        return 0
    if "-p" in argv or "--print" in argv:
        return run_print(sc, argv)
    return 2
