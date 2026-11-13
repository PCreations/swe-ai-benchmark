"""Per-activity token breakdown (no model call): exact reconciliation, categories, prices."""

import json

import pytest

from scb_atdd import tokens as tk


def _assistant(mid, blocks, *, new, read, ts):
    return {"type": "assistant", "timestamp": ts,
            "message": {"id": mid, "content": blocks,
                        "usage": {"input_tokens": 0, "cache_creation_input_tokens": new,
                                  "cache_read_input_tokens": read, "output_tokens": 1}}}


def _result_event(tid, content, ts):
    return {"type": "user", "timestamp": ts,
            "message": {"content": [{"type": "tool_result", "tool_use_id": tid, "content": content}]}}


def stream(tmp_path):
    ev = [
        _assistant("m1", [{"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "a.py"}}],
                   new=1000, read=4000, ts="2026-11-12T00:00:02Z"),
        _result_event("t1", "x" * 4000, "2026-11-12T00:00:03Z"),
        {"type": "system", "subtype": "thinking_tokens", "estimated_tokens_delta": 100},
        _assistant("m2", [{"type": "thinking", "thinking": ""}], new=1500, read=5000, ts="2026-11-12T00:00:08Z"),
        _assistant("m2", [{"type": "tool_use", "id": "t2", "name": "Bash",
                           "input": {"command": ".venv/bin/python -m pytest -q tests/acceptance"}}],
                   new=1500, read=5000, ts="2026-11-12T00:00:09Z"),
        _result_event("t2", "1 failed", "2026-11-12T00:00:19Z"),
        _assistant("m3", [{"type": "text", "text": "Done."}], new=300, read=6500, ts="2026-11-12T00:00:21Z"),
        {"type": "result", "total_cost_usd": 0.5,
         "usage": {"input_tokens": 0, "cache_creation_input_tokens": 2800, "cache_read_input_tokens": 15500,
                   "output_tokens": 400, "output_tokens_details": {"thinking_tokens": 150}}},
    ]
    p = tmp_path / "stdout.jsonl"
    p.write_text("".join(json.dumps(e) + "\n" for e in ev) + "not json\n")
    return p


def test_breakdown_reconciles_exactly_with_the_api_totals(tmp_path):
    d = tk.analyze_stream(stream(tmp_path), prompt_chars=400)
    for f in ("output_tokens", "new_input_tokens", "cache_read_tokens"):
        assert d["attributed_totals"][f] == pytest.approx(d["exact_totals"][f], abs=0.5)
    c = d["categories"]
    assert c["thinking"]["output_tokens"] == pytest.approx(150)
    assert c["Read"]["calls"] == 1 and c["Bash:test"]["calls"] == 1
    assert c["Read"]["result_chars"] == 4000 and c["Bash:test"]["tool_seconds"] == pytest.approx(10)
    assert c["Bash:test"]["model_seconds"] == pytest.approx(6)  # from the Read result to the pytest call
    # 400 chars ~ 100 tokens of the first request's 5000-token context (1000 new, 4000 already cached)
    assert c["prompt"]["new_input_tokens"] == pytest.approx(20) and c["prompt"]["cache_read_tokens"] > 80
    # the Read result entered the context before request 2 and is re-read at requests 2 and 3
    assert c["Read"]["cache_read_tokens"] > 0 and c["Read"]["new_input_tokens"] > 0
    assert [r["context_tokens"] for r in d["requests"]] == [5000, 6500, 6800]


@pytest.mark.parametrize("command,expected", [
    (".venv/bin/python -m pytest -q tests/acceptance", "Bash:test"),
    ("cd /w; .venv/bin/pip install -q pyyaml", "Bash:install"),
    ("ls -la && cat a.py | head", "Bash:explore"),
    (".venv/bin/pip list", "Bash:explore"),
    (".venv/bin/python toy.py --help", "Bash:run"),
    ("python3 - <<'EOF'\ns=open('a.py').read()\nopen('a.py','w').write(s)\nEOF", "Bash:edit"),
    ("sed -i '' 's/a/b/' a.py && .venv/bin/python -m pytest -q", "Bash:edit"),
    ("git status", "Bash:git"),
    ("mkdir -p out", "Bash:other"),
])
def test_bash_categories(command, expected):
    assert tk.bash_category(command, "toy.py") == expected


def test_prices_are_recovered_from_the_cli_costs():
    a, b, c = 6e-6, 5e-7, 2.5e-5
    rows = [(n, r, o, n * a + r * b + o * c) for n, r, o in
            [(1000, 5000, 300), (20000, 100000, 7000), (500, 90000, 100), (7000, 3000, 9000)]]
    assert tk.fit_prices(rows) == pytest.approx((a, b, c), rel=1e-6)


def test_phase_of_layout(tmp_path):
    assert tk.phase_of(tmp_path / "attempt-1" / "test-phase" / "invocation.json") == ("test", 0)
    assert tk.phase_of(tmp_path / "attempt-1" / "qa-2" / "repair-3" / "invocation.json") == ("repair", 2)
    assert tk.phase_of(tmp_path / "attempt-1" / "implementation" / "invocation.json") == ("implement", 0)


def test_study_report_from_artifacts(tmp_path):
    root = tmp_path / "study"
    for arm in ("baseline", "atdd"):
        d = root / "toy" / arm / "rep-01" / "checkpoint-01" / "attempt-1" / "implementation"
        d.mkdir(parents=True)
        stream(tmp_path).replace(d / "stdout.jsonl")
        (d / "invocation.json").write_text(json.dumps({"status": "success"}))
    out = tk.write_report(root, tmp_path / "report", {"toy": "toy.py"})
    text = (out / "tokens.md").read_text()
    assert "## Arm `atdd`" in text and "Bash:test" in text and "thinking" in text
    summary = json.loads((out / "token_summary.json").read_text())
    assert "baseline|Read" in summary["by_arm_activity"]
    assert (root / "toy" / "atdd" / "rep-01" / "checkpoint-01" / "attempt-1" / "implementation"
            / "token-breakdown.json").exists()
