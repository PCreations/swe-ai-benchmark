"""Where the model spends its tokens and time: per-activity breakdown of every `claude -p` call.

Built from the persisted ``stdout.jsonl`` (stream-json) of each invocation. No model call.

What is EXACT (from the API usage of each request and the final ``result``):
  * per request: context size, cache reads, new (cache-written + uncached) input tokens;
  * per invocation: total output tokens, thinking tokens, costs.

What is ESTIMATED (stated in every output):
  * the split of output tokens between the blocks of a message (visible blocks by character share,
    thinking from the CLI's ``thinking_tokens`` estimates, both scaled to the exact totals);
  * which item of the context a request's new input tokens belong to (the previous message's
    blocks at their output size, the rest shared among the new tool results by characters);
  * cache reads, attributed to the items present in the context in proportion to their size, so an
    item that stays in context is charged at every later request ("re-read").

Activities: ``prompt`` (the harness prompt), ``system`` (Claude Code's system prompt and tool
definitions), ``thinking``, ``text`` (messages), and one per tool. Bash is split by what the
command does: ``Bash:edit`` (files changed through the shell: sed -i, heredocs, scripts that
write), ``Bash:test``, ``Bash:install``, ``Bash:explore`` (ls, cat, grep, pip list...),
``Bash:run`` (the program or Python), ``Bash:git``, ``Bash:other``.

Time: ``model_seconds`` (from the previous event to the message that performs the activity) and
``tool_seconds`` (from a tool call to its result).
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections import defaultdict
from pathlib import Path

FIELDS = ("output_tokens", "new_input_tokens", "cache_read_tokens", "calls", "result_chars", "model_seconds",
          "tool_seconds")

_SPLIT = re.compile(r"\s*(?:&&|\|\||;|\n)\s*")
_EXPLORE = re.compile(r"^(?:ls|cat|head|tail|find|grep|rg|egrep|sed\s+-n|wc|tree|file|stat|less|more|du|nl|awk|"
                      r"diff|cmp|od|xxd|which|type|pwd|echo|(?:\S*/)?pip3?\s+(?:list|show|freeze)|"
                      r"(?:\S*/)?python3?\s+(?:--version|-V)\b)")
_EDIT = re.compile(r"\bsed\s+-i|\bperl\s+-\w*i|\bcat\s*>\s*\S|\btee\s+\S|"
                   r">\s*[\w./-]+\.(?:py|txt|json|ya?ml|toml|md|cfg|ini|csv)\b|open\([^)]*['\"][wa]|"
                   r"\.write_text\(|\.write\(")


def bash_category(command: str, entry_file: str | None = None) -> str:
    """What a shell command is for. A compound command takes the first match in this order:
    edit (files changed through the shell), test, install, explore (only inspection commands),
    run (the program or Python), git, other."""
    parts = [p for p in _SPLIT.split(command or "") if p and not re.match(r"^(?:cd|export|source|set)\b", p)]
    text = " ".join(parts)
    if _EDIT.search(text):
        return "Bash:edit"
    if re.search(r"\bpytest\b|\bunittest\b|\b(?:sh|bash)\s+\S*tests?/", text):
        return "Bash:test"
    if re.search(r"\bpip3?\s+install\b|\buv\s+(?:pip|add|sync|venv)\b|-m\s+(?:venv|pip\s+install)\b|"
                 r"\bvirtualenv\b", text):
        return "Bash:install"
    if parts and all(_EXPLORE.match(p) for p in parts):
        return "Bash:explore"
    if (entry_file and entry_file in text) or re.search(r"\buv\s+run\b|\bpython3?\b|\.venv/bin/python", text):
        return "Bash:run"
    if any(re.match(r"^git\b", p) for p in parts):
        return "Bash:git"
    return "Bash:other"


def tool_category(name: str, tool_input: dict | None, entry_file: str | None = None) -> str:
    if name == "Bash":
        return bash_category(str((tool_input or {}).get("command", "")), entry_file)
    return name or "tool"


def _ts(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _chars(content) -> int:
    return len(content) if isinstance(content, str) else len(json.dumps(content, ensure_ascii=False))


def analyze_stream(stdout_jsonl: Path, *, prompt_chars: int | None = None, entry_file: str | None = None,
                   resumed: bool = False, output_override: float | None = None) -> dict:
    """``resumed``: the call continued an earlier session (protocol 0.5.0); what its first request
    re-reads is charged to ``earlier phases``. ``output_override``: this call's own output tokens when
    the CLI reported session totals."""
    events = []
    for line in stdout_jsonl.read_text(errors="replace").splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                events.append(json.loads(line))
            except ValueError:
                pass
    result = next((e for e in reversed(events) if e.get("type") == "result"), None) or {}
    usage = result.get("usage") or {}

    # -- requests (one per assistant message id), in order, with their blocks
    msgs: list[dict] = []
    by_id: dict[str, dict] = {}
    tool_cat: dict[str, str] = {}
    tool_started: dict[str, float] = {}
    pending_thinking = 0.0
    last_ts = None
    items_after: dict[int, list] = defaultdict(list)  # request index -> tool results arriving after it
    for e in events:
        t = e.get("type")
        if t == "system" and e.get("subtype") == "thinking_tokens":
            pending_thinking += float(e.get("estimated_tokens_delta") or 0)
        elif t == "assistant":
            m = e.get("message") or {}
            mid = m.get("id") or f"anon-{len(msgs)}"
            ts = _ts(e.get("timestamp"))
            if mid not in by_id:
                by_id[mid] = {"id": mid, "usage": m.get("usage") or {}, "blocks": [], "thinking_est": 0.0,
                              "start_ts": last_ts, "end_ts": ts}
                msgs.append(by_id[mid])
            msg = by_id[mid]
            if ts:
                msg["end_ts"] = ts
            msg["thinking_est"] += pending_thinking
            pending_thinking = 0.0
            for c in m.get("content") or []:
                kind = c.get("type")
                if kind == "tool_use":
                    cat = tool_category(c.get("name", ""), c.get("input"), entry_file)
                    tool_cat[c.get("id", "")] = cat
                    if ts:
                        tool_started[c.get("id", "")] = ts
                    msg["blocks"].append({"cat": cat, "chars": _chars(c.get("input") or {})})
                elif kind == "text":
                    msg["blocks"].append({"cat": "text", "chars": len(c.get("text") or "")})
                elif kind in ("thinking", "redacted_thinking"):
                    msg["blocks"].append({"cat": "thinking", "chars": 0})
            if ts:
                last_ts = ts
        elif t == "user":
            ts = _ts(e.get("timestamp"))
            content = (e.get("message") or {}).get("content")
            for c in content if isinstance(content, list) else []:
                if c.get("type") == "tool_result":
                    tid = c.get("tool_use_id", "")
                    started = tool_started.get(tid)
                    items_after[len(msgs) - 1].append({
                        "cat": tool_cat.get(tid, "tool"), "chars": _chars(c.get("content")),
                        "tool_seconds": (ts - started) if ts and started else 0.0})
            if ts:
                last_ts = ts

    cats: dict[str, dict] = defaultdict(lambda: dict.fromkeys(FIELDS, 0.0))

    # -- output tokens: exact totals, split by estimate
    total_out = float(usage.get("output_tokens") or 0)
    thinking_total = float(((usage.get("output_tokens_details") or {}).get("thinking_tokens")) or 0)
    est_thinking = sum(m["thinking_est"] for m in msgs)
    if output_override is not None and output_override != total_out:  # session totals: use this call's own
        total_out = float(output_override)
        thinking_total = 0.0
    if not thinking_total:
        thinking_total = min(est_thinking, total_out)
    visible_total = max(0.0, total_out - thinking_total)
    vis_chars = sum(b["chars"] for m in msgs for b in m["blocks"] if b["cat"] != "thinking") or 1
    for m in msgs:
        m["out"] = []
        th = thinking_total * (m["thinking_est"] / est_thinking) if est_thinking else 0.0
        if th:
            m["out"].append(("thinking", th))
        for b in m["blocks"]:
            if b["cat"] != "thinking":
                m["out"].append((b["cat"], visible_total * b["chars"] / vis_chars))
        # the message's generation time goes to what it does (its tool call, else its text/thinking)
        action = next((b["cat"] for b in m["blocks"] if b["cat"] not in ("thinking", "text")),
                      next((b["cat"] for b in m["blocks"]), "text"))
        if m["start_ts"] and m["end_ts"]:  # from the previous event to the message's last block
            cats[action]["model_seconds"] += max(0.0, m["end_ts"] - m["start_ts"])
        for cat, tok in m["out"]:
            cats[cat]["output_tokens"] += tok
        for b in m["blocks"]:
            if b["cat"] not in ("thinking", "text"):
                cats[b["cat"]]["calls"] += 1

    # -- input side: exact per request, attributed to context items
    context: list[list] = []  # [category, tokens]
    per_request = []
    for k, m in enumerate(msgs):
        u = m["usage"]
        new = float(u.get("input_tokens") or 0) + float(u.get("cache_creation_input_tokens") or 0)
        read = float(u.get("cache_read_input_tokens") or 0)
        if k == 0 and resumed:  # the conversation so far + the harness's new message
            entering = [["earlier phases", read], ["prompt", new]]
            cats["earlier phases"]["cache_read_tokens"] += read
            cats["prompt"]["new_input_tokens"] += new
            context.extend(entering)
        elif k == 0:
            base = new + read
            p_tok = min(base, (prompt_chars or 0) / 4.0)
            entering = [["prompt", p_tok], ["system", base - p_tok]]
            for cat, tok in entering:
                cats[cat]["new_input_tokens"] += tok * (new / base if base else 0)
                cats[cat]["cache_read_tokens"] += tok * (read / base if base else 0)
            context.extend(entering)
        else:
            prev_out = [[c, t] for c, t in msgs[k - 1]["out"]]
            results = items_after.get(k - 1, [])
            out_sum = sum(t for _, t in prev_out)
            if out_sum > new:  # some prior output (e.g. thinking) was not re-sent: scale it down
                prev_out = [[c, t * new / out_sum] for c, t in prev_out]
                out_sum = new
            rest = new - out_sum
            rchars = sum(r["chars"] for r in results)
            res_items = [[r["cat"], rest * r["chars"] / rchars if rchars else 0.0] for r in results]
            if not results and rest > 0:
                res_items = [["system", rest]]  # harness/CLI messages without a tool result
            for cat, tok in prev_out + res_items:
                cats[cat]["new_input_tokens"] += tok
            for r in results:
                cats[r["cat"]]["result_chars"] += r["chars"]
                cats[r["cat"]]["tool_seconds"] += max(0.0, r["tool_seconds"])
            size = sum(t for _, t in context) or 1.0
            for cat, tok in context:  # cache reads: everything already in context, by size
                cats[cat]["cache_read_tokens"] += read * tok / size
            context.extend(prev_out + res_items)
        per_request.append({"request": k + 1, "context_tokens": new + read, "new_input_tokens": new,
                            "cache_read_tokens": read})

    req_new = sum(r["new_input_tokens"] for r in per_request)
    req_read = sum(r["cache_read_tokens"] for r in per_request)
    exact = {"output_tokens": total_out, "thinking_tokens": thinking_total,
             # per-request usage is exact for THIS call, also when the result reports session totals
             "new_input_tokens": req_new if msgs else
             float(usage.get("input_tokens") or 0) + float(usage.get("cache_creation_input_tokens") or 0),
             "cache_read_tokens": req_read if msgs else float(usage.get("cache_read_input_tokens") or 0),
             "cost_usd": result.get("total_cost_usd") if output_override is None else None}
    attributed = {f: sum(c[f] for c in cats.values()) for f in ("output_tokens", "new_input_tokens", "cache_read_tokens")}
    return {"categories": {k: {f: round(v, 3) for f, v in c.items()} for k, c in sorted(cats.items())},
            "exact_totals": exact, "attributed_totals": {k: round(v, 1) for k, v in attributed.items()},
            "requests": per_request, "estimated": True}


def breakdown_for(invocation_json: Path, *, entry_file: str | None = None, force: bool = False) -> dict | None:
    """Cached per-invocation breakdown (``token-breakdown.json`` next to the invocation)."""
    out = invocation_json.parent / "token-breakdown.json"
    if out.exists() and not force:
        return json.loads(out.read_text())
    stdout = invocation_json.parent / "stdout.jsonl"
    if not stdout.exists():
        return None
    prompt = invocation_json.parent / "prompt.txt"
    inv = json.loads(invocation_json.read_text())
    resumed = bool(inv.get("resumed_session"))
    data = analyze_stream(stdout, prompt_chars=len(prompt.read_text()) if prompt.exists() else None,
                          entry_file=entry_file, resumed=resumed,
                          output_override=inv.get("output_tokens") if inv.get("usage_was_cumulative") else None)
    if inv.get("usage_was_cumulative"):
        data["exact_totals"]["cost_usd"] = inv.get("estimated_api_equivalent_usd")
    out.write_text(json.dumps(data, indent=2, sort_keys=True))
    return data


def phase_of(invocation_json: Path) -> tuple[str, int]:
    """(phase, QA round) from the artifact layout: attempt-N[/qa-R]/<phase>/invocation.json."""
    phase = invocation_json.parent.name
    qa_round = 0
    parent = invocation_json.parent.parent.name
    if re.fullmatch(r"qa-\d+", parent):
        qa_round = int(parent.split("-")[1])
    phase = {"implementation": "implement", "test-phase": "test"}.get(phase, phase)
    phase = re.sub(r"^repair-\d+$", "repair", phase)
    return phase, qa_round


def fit_prices(rows: list[tuple[float, float, float, float]]) -> tuple[float, float, float] | None:
    """Per-token prices (new input, cache read, output) that reproduce the CLI's own cost estimates,
    by least squares over invocations: cost = a*new + b*read + c*out. No price is hard-coded."""
    import itertools
    m = [[0.0] * 3 for _ in range(3)]
    v = [0.0] * 3
    n = 0
    for new, read, out, cost in rows:
        if cost is None:
            continue
        x = (new, read, out)
        for i, j in itertools.product(range(3), range(3)):
            m[i][j] += x[i] * x[j]
        for i in range(3):
            v[i] += x[i] * cost
        n += 1
    if n < 3:
        return None
    # Gaussian elimination (3x3)
    a = [row[:] + [v[i]] for i, row in enumerate(m)]
    for c in range(3):
        p = max(range(c, 3), key=lambda r: abs(a[r][c]))
        if abs(a[p][c]) < 1e-12:
            return None
        a[c], a[p] = a[p], a[c]
        for r in range(3):
            if r != c:
                f = a[r][c] / a[c][c]
                a[r] = [x - f * y for x, y in zip(a[r], a[c])]
    return tuple(a[i][3] / a[i][i] for i in range(3))


# --------------------------------------------------------------------------- study level

def collect(study_root: Path, entry_files: dict[str, str] | None = None, force: bool = False) -> list[dict]:
    """One row per (invocation, activity), every call of the study (interrupted attempts included)."""
    rows = []
    for inv_path in sorted(study_root.glob("*/*/rep-*/checkpoint-*/attempt-*/**/invocation.json")):
        rel = inv_path.relative_to(study_root).parts
        problem, arm, rep, cp_dir, attempt = rel[0], rel[1], rel[2], rel[3], rel[4]
        if ".interrupted-" in "/".join(rel):
            attempt += "+interrupted"
        data = breakdown_for(inv_path, entry_file=(entry_files or {}).get(problem), force=force)
        if data is None:
            continue
        inv = json.loads(inv_path.read_text())
        phase, qa_round = phase_of(inv_path)
        meta = {"role": "qa" if phase == "qa-agent" else "developer", "problem_id": problem, "arm": arm, "repetition_id": int(rep.split("-")[1]),
                "checkpoint_index": int(cp_dir.split("-")[1]), "attempt": attempt, "phase": phase,
                "qa_round": qa_round, "status": inv.get("status"), "invocation": "/".join(rel[:-1]),
                "invocation_cost_usd": data["exact_totals"].get("cost_usd"),
                "invocation_new_input": data["exact_totals"]["new_input_tokens"],
                "invocation_cache_read": data["exact_totals"]["cache_read_tokens"],
                "invocation_output": data["exact_totals"]["output_tokens"],
                "requests": len(data.get("requests") or [])}
        for activity, vals in data["categories"].items():
            rows.append({**meta, "activity": activity, **vals})
    return rows


def priced(rows: list[dict]) -> tuple[list[dict], tuple[float, float, float] | None]:
    """Add ``cost_usd`` per row with prices fitted to the CLI's own per-invocation costs."""
    seen, fit_rows = set(), []
    for r in rows:
        if r["invocation"] not in seen:
            seen.add(r["invocation"])
            fit_rows.append((r["invocation_new_input"], r["invocation_cache_read"], r["invocation_output"],
                             r["invocation_cost_usd"]))
    prices = fit_prices(fit_rows)
    for r in rows:
        r["cost_usd"] = (r["new_input_tokens"] * prices[0] + r["cache_read_tokens"] * prices[1]
                         + r["output_tokens"] * prices[2]) if prices else None
    # The fitted prices only weight token types; each call's split is then scaled to that call's
    # exact cost (CLI figure), so every total is exact whatever the call's mix of cache tiers.
    fitted: dict[str, float] = defaultdict(float)
    for r in rows:
        fitted[r["invocation"]] += r["cost_usd"] or 0.0
    for r in rows:
        exact, f = r.get("invocation_cost_usd"), fitted[r["invocation"]]
        if exact is not None and f > 0 and r["cost_usd"] is not None:
            r["cost_usd"] = r["cost_usd"] * float(exact) / f
    return rows, prices


def _group(rows, keys, fields=("cost_usd", "output_tokens", "new_input_tokens", "cache_read_tokens", "calls",
                                 "model_seconds", "tool_seconds")):
    out: dict[tuple, dict] = defaultdict(lambda: defaultdict(float))
    for r in rows:
        k = tuple(r[x] for x in keys)
        for f in fields:
            out[k][f] += r.get(f) or 0.0
    return out


def summary(rows: list[dict], prices) -> dict:
    """Aggregates for the report: per arm and activity, per arm/phase/activity, per checkpoint index.
    Developer calls only; the QA engineer's calls (protocol 0.7.0) are totalled apart."""
    qa_rows = [r for r in rows if r.get("role") == "qa"]
    rows = [r for r in rows if r.get("role") != "qa"]
    checkpoints = {(r["problem_id"], r["arm"], r["repetition_id"], r["checkpoint_index"]) for r in rows}
    n_cp = defaultdict(int)
    for _p, arm, _r, idx in checkpoints:
        n_cp[(arm, idx)] += 1
    by_arm = _group(rows, ("arm", "activity"))
    totals = _group(rows, ("arm",))
    by_phase = _group(rows, ("arm", "phase", "activity"))
    by_cp = _group(rows, ("arm", "checkpoint_index", "activity"))
    fmt = lambda d: {f: round(v, 4) for f, v in d.items()}  # noqa: E731
    return {
        "prices_per_token_usd": {"new_input": prices[0], "cache_read": prices[1], "output": prices[2]} if prices else None,
        "by_arm_activity": {f"{a}|{act}": {**fmt(v), "cost_share": (v["cost_usd"] / totals[(a,)]["cost_usd"]
                                                                       if totals[(a,)]["cost_usd"] else None)}
                            for (a, act), v in sorted(by_arm.items())},
        "by_arm_phase_activity": {f"{a}|{ph}|{act}": fmt(v) for (a, ph, act), v in sorted(by_phase.items())},
        "per_checkpoint_mean": {f"{a}|{i}|{act}": {f: round(x / n_cp[(a, i)], 4) for f, x in v.items()}
                                for (a, i, act), v in sorted(by_cp.items())},
        "checkpoints_per_index": {f"{a}|{i}": n for (a, i), n in sorted(n_cp.items())},
        "estimated": "per-activity splits are estimates; per-invocation totals are exact",
        "qa_agent_by_arm": {a: {f: round(v, 4) for f, v in d.items()} for (a,), d in _group(qa_rows, ("arm",)).items()},
    }


def write_report(study_root: Path, out_dir: Path, entry_files: dict[str, str] | None = None) -> Path:
    import csv
    rows, prices = priced(collect(study_root, entry_files))
    out_dir.mkdir(parents=True, exist_ok=True)
    keys = list(rows[0]) if rows else []
    with (out_dir / "token_breakdown.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)
    s = summary(rows, prices)
    (out_dir / "token_summary.json").write_text(json.dumps(s, indent=2, sort_keys=True))
    (out_dir / "tokens.md").write_text(render_markdown(s))
    return out_dir


def render_markdown(s: dict) -> str:
    lines = ["# Where the tokens go", "",
             "Per-invocation totals are exact (API usage); the split between activities is an estimate "
             "(see `scb_atdd/tokens.py`). Costs use per-token prices fitted to the CLI's own cost estimates.", ""]
    arms = sorted({k.split("|")[0] for k in s["by_arm_activity"]})
    for arm in arms:
        rows = [(k.split("|")[1], v) for k, v in s["by_arm_activity"].items() if k.startswith(arm + "|")]
        rows.sort(key=lambda kv: -(kv[1]["cost_usd"] or 0))
        lines += [f"## Arm `{arm}`", "",
                  "| activity | cost share | cost USD | output tok | new input tok | cache-read tok | calls | "
                  "model s | tool s |", "|---|---|---|---|---|---|---|---|---|"]
        for act, v in rows:
            share = f"{100 * v['cost_share']:.1f}%" if v.get("cost_share") is not None else "—"
            lines.append(f"| {act} | {share} | {v['cost_usd']:.2f} | {v['output_tokens']:,.0f} | "
                         f"{v['new_input_tokens']:,.0f} | {v['cache_read_tokens']:,.0f} | {v['calls']:,.0f} | "
                         f"{v['model_seconds']:,.0f} | {v['tool_seconds']:,.0f} |")
        lines.append("")
    lines += ["## Mean cost per checkpoint, by checkpoint index (USD)", ""]
    idx = sorted({int(k.split("|")[1]) for k in s["per_checkpoint_mean"]})
    acts = sorted({k.split("|")[2] for k in s["per_checkpoint_mean"]})
    for arm in arms:
        lines += [f"### `{arm}`", "", "| activity | " + " | ".join(f"cp{i}" for i in idx) + " |",
                  "|---|" + "---|" * len(idx)]
        for act in acts:
            vals = [s["per_checkpoint_mean"].get(f"{arm}|{i}|{act}", {}).get("cost_usd") for i in idx]
            if any(vals):
                lines.append(f"| {act} | " + " | ".join(f"{v:.3f}" if v else "—" for v in vals) + " |")
        lines.append("")
    return "\n".join(lines) + "\n"
