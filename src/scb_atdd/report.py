"""`scb-atdd report`: recompute everything from frozen artifacts. Never calls a model.

Outputs in ``runs/<study>/report/``: ``results.jsonl`` / ``results.csv``
(checkpoint rows with production-only quality metrics), ``trajectories.csv``,
``stats.json``, ``report.md``, ``strict_by_checkpoint.svg``.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from scb_atdd import longhorizon as L
from scb_atdd import statistics as S
from scb_atdd.config import StudyConfig
from scb_atdd.metrics import QUALITY_FIELDS, compute_quality
from scb_atdd.telemetry import atomic_write_text
from scb_atdd.trajectory import study_dir


def _record_paths(cfg: StudyConfig):
    for rec in sorted(study_dir(cfg).glob("*/*/rep-*/checkpoint-*/checkpoint-record.json")):
        traj = rec.parent.parent
        state = json.loads((traj / "state.json").read_text())
        cp = json.loads(rec.read_text())
        if cp.get("final_artifacts_dir"):  # protocol 0.4.0: the delivery QA saw last
            yield rec, rec.parent / cp["final_artifacts_dir"]
            continue
        attempt = state["checkpoints"][cp["checkpoint_name"]]["submitted_attempt"]
        yield rec, rec.parent / f"attempt-{attempt}"


def quality_pass(cfg: StudyConfig, *, force: bool = False, **kw) -> int:
    """Production-only scb-check metrics for every submitted snapshot lacking them."""
    done = 0
    for _rec, adir in _record_paths(cfg):
        if force or not (adir / "quality.json").exists():
            if compute_quality(adir / "snapshot", adir / "quality.json", force=force, **kw)["status"] == "ok":
                done += 1
    return done


def _add_reference_comparison(cfg: StudyConfig, row: dict, adir: Path) -> None:
    """strict_vs_reference: the agent fails no hidden test that the reference solution passes."""
    cal = study_dir(cfg) / "calibration" / row["problem_id"] / f"{row['checkpoint_name']}.json"
    ev = adir / "official-eval" / "evaluation.json"
    row["reference_passes_all"] = row["strict_vs_reference"] = None
    if not cal.exists() or not ev.exists():
        return
    c = json.loads(cal.read_text())
    if "reference_failing" not in c:
        return
    data = json.loads(ev.read_text())
    agent_failing = {f"{g}:{t}" for g, v in (data.get("tests") or {}).items() for t in v.get("failed", [])}
    row["reference_passes_all"] = c["reference_passes_all"]
    row["strict_vs_reference"] = agent_failing <= set(c["reference_failing"])


def hidden_test_status(evaluation_json: Path) -> dict[tuple[str, str], bool]:
    """(checkpoint the test comes from, test name) -> passed. Groups are named
    ``<checkpoint>-<Group>``, e.g. ``checkpoint_1-Core`` or, later, ``checkpoint_1-Regression``."""
    data = json.loads(evaluation_json.read_text())
    status: dict[tuple[str, str], bool] = {}
    for group, outcomes in (data.get("tests") or {}).items():
        origin = group.split("-", 1)[0]
        for outcome, names in outcomes.items():
            for name in names:
                ok = outcome == "passed"
                status[(origin, name)] = status.get((origin, name), True) and ok
    return status


def _add_breakages(rows_with_dirs: list[tuple[dict, Path]]) -> None:
    """regression_breakages: hidden tests from EARLIER checkpoints that passed at checkpoint k-1 and
    fail at k (something that worked was broken). Upstream's ``regression_failures`` instead counts
    every failing earlier test, so a miss is counted again at every later checkpoint."""
    by_traj: dict[tuple, dict[int, tuple[dict, Path]]] = {}
    for row, adir in rows_with_dirs:
        key = (row["problem_id"], row["arm"], row["repetition_id"])
        by_traj.setdefault(key, {})[row["checkpoint_index"]] = (row, adir)
    for cps in by_traj.values():
        for idx, (row, adir) in cps.items():
            row["regression_breakages"] = None
            current = adir / "official-eval" / "evaluation.json"
            if idx == 1:
                row["regression_breakages"] = 0 if current.exists() else None
                continue
            if idx - 1 not in cps:
                continue
            previous = cps[idx - 1][1] / "official-eval" / "evaluation.json"
            if not current.exists() or not previous.exists():
                continue
            before, now = hidden_test_status(previous), hidden_test_status(current)
            name = row["checkpoint_name"]
            row["regression_breakages"] = sum(1 for k, ok in now.items()
                                              if k[0] != name and not ok and before.get(k) is True)


def collect(cfg: StudyConfig) -> tuple[list[dict], dict, dict]:
    rows, with_dirs = [], []
    for rec, adir in _record_paths(cfg):
        row = json.loads(rec.read_text())
        q = adir / "quality.json"
        if q.exists():
            qd = json.loads(q.read_text())
            row.update({k: qd["metrics"].get(k) for k in QUALITY_FIELDS})
            row["quality_removed_test_files"] = len(qd["removed_test_files"])
        _add_reference_comparison(cfg, row, adir)
        rows.append(row)
        with_dirs.append((row, adir))
    _add_breakages(with_dirs)
    rows.sort(key=lambda r: (r["problem_id"], r["arm"], r["repetition_id"], r["checkpoint_index"]))
    planned, status = {}, {}
    for manifest in study_dir(cfg).glob("*/*/rep-*/manifest.json"):
        m = json.loads(manifest.read_text())
        key = (m["problem"], m["arm"], m["repetition"])
        planned[key] = len(m["checkpoints"])
        st = manifest.parent / "state.json"
        status[key] = json.loads(st.read_text()).get("status", "pending") if st.exists() else "pending"
    return rows, planned, status


def _csv(rows: list[dict]) -> str:
    if not rows:
        return ""
    keys = sorted({k for r in rows for k in r})
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=keys)
    w.writeheader()
    for r in rows:
        w.writerow({k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in r.items()})
    return buf.getvalue()


def _fmt(v, pct=False, digits=3) -> str:
    if v is None:
        return "—"
    if isinstance(v, bool):
        return "yes" if v else "no"
    if pct:
        return f"{100 * v:.1f}%"
    return f"{v:.{digits}f}" if isinstance(v, float) else str(v)


def strict_by_checkpoint_svg(rows: list[dict]) -> str:
    """Mean strict pass per checkpoint index, one line per arm (dependency-free SVG)."""
    series: dict[str, dict[int, list[float]]] = {}
    for r in rows:
        series.setdefault(r["arm"], {}).setdefault(r["checkpoint_index"], []).append(
            1.0 if r.get("official_strict_pass") else 0.0)
    max_cp = max((r["checkpoint_index"] for r in rows), default=1)
    w, h, pad = 560, 300, 50
    x = lambda i: pad + (w - 2 * pad) * ((i - 1) / max(1, max_cp - 1))  # noqa: E731
    y = lambda v: h - pad - (h - 2 * pad) * v  # noqa: E731
    colors = {"baseline": "#4269d0", "atdd": "#ef8a0c"}
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" font-family="sans-serif" font-size="12">',
             f'<rect width="{w}" height="{h}" fill="#ffffff"/>',
             f'<text x="{pad}" y="24" font-size="14">Strict pass rate by checkpoint (mean over trajectories)</text>']
    for v in (0, 0.5, 1):
        parts.append(f'<line x1="{pad}" x2="{w - pad}" y1="{y(v)}" y2="{y(v)}" stroke="#ddd"/>'
                     f'<text x="{pad - 8}" y="{y(v) + 4}" text-anchor="end">{int(v * 100)}%</text>')
    for i in range(1, max_cp + 1):
        parts.append(f'<text x="{x(i)}" y="{h - pad + 18}" text-anchor="middle">CP{i}</text>')
    for k, (arm, pts) in enumerate(sorted(series.items())):
        coords = [(x(i), y(sum(v) / len(v))) for i, v in sorted(pts.items())]
        color = colors.get(arm, "#666")
        parts.append(f'<polyline fill="none" stroke="{color}" stroke-width="2.5" points="'
                     + " ".join(f"{a:.1f},{b:.1f}" for a, b in coords) + '"/>')
        parts += [f'<circle cx="{a:.1f}" cy="{b:.1f}" r="4" fill="{color}"/>' for a, b in coords]
        parts.append(f'<text x="{w - pad + 6}" y="{coords[-1][1] + 4 + 14 * k}" fill="{color}">{arm}</text>')
    return "\n".join(parts + ["</svg>"]) + "\n"


def _account_lines(cfg: StudyConfig) -> list[str]:
    """Recorded account changes (``scb-atdd repin``): every call keeps the fingerprint it ran with."""
    pin = study_dir(cfg) / "account.json"
    changes = json.loads(pin.read_text()).get("changes", []) if pin.exists() else []
    if not changes:
        return [""]
    out = ["", "### Account changes (recorded)"]
    out += [f"- {c['at'][:16]}: `{c['from']}` → `{c['to']}` after {c['calls_before_change']} calls "
            f"({c.get('subscription_type') or 'plan unknown'}); reason: {c['reason']}" for c in changes]
    return out + ["- Same model and CLI before and after; each checkpoint lists the fingerprints of its calls "
                  "(`account_fingerprints`).", ""]


def render_markdown(cfg: StudyConfig, rows, trajs, stats, manifest: dict) -> str:
    p = stats["primary"]
    rate = p["metric"].endswith("_itt") or p["metric"].endswith("_rate")
    lines = [f"# scb-atdd report — `{cfg.study_id}`", ""]
    waivers = manifest.get("waivers") or {}
    if waivers.get("allow_nested_claude_session") or waivers.get("tolerated_parent_env_vars"):
        lines += [f"> ⚠️ **Diagnostic run with protocol waivers** ({waivers.get('reason')}). "
                  "These numbers are NOT study data.", ""]
    lines += [
        "## Method",
        f"- Protocol {manifest.get('protocol_version')}, model `{manifest.get('model')}`, "
        f"CLI {manifest.get('claude_cli_version')}, effort {manifest.get('effort')}, subscription-only `claude -p`.",
        f"- Runner `{manifest.get('runner_git_sha', '')[:12]}`, problems `{manifest.get('problems_git_sha', '')[:12]}`, "
        f"prompt set `{manifest.get('prompt_set_sha256', '')[:12]}`, config `{manifest.get('config_sha256', '')[:12]}`.",
        f"- Unit = trajectory (problem, arm, repetition). Primary outcome (preregistered): `{p['metric']}`. "
        "Rates are over **planned** checkpoints (censored/unreached = not passed).", "",
        *_account_lines(cfg),
        "## Flow",
        f"- Trajectories: {len(trajs)}; evaluated checkpoints: {len(rows)}; censored or unreached checkpoints: "
        f"{stats['censored_or_unreached_checkpoints']}.",
        f"- Trajectory status: " + ", ".join(f"{t['problem_id']}/{t['arm']}/rep-{t['repetition_id']:02d}={t['status']}"
                                             for t in trajs), "",
        f"## Primary result (B − A, `{p['metric']}`)",
        f"- Δ_global = **{_fmt(p['delta_global'], pct=rate)}** over {p['problems_with_both_arms']} problem(s) "
        f"with both arms; 95% problem-bootstrap CI: "
        + (f"[{_fmt(p['ci95_problem_bootstrap'][0], pct=rate)}, {_fmt(p['ci95_problem_bootstrap'][1], pct=rate)}]"
           if p["ci95_problem_bootstrap"] else "not estimable (fewer than 2 problems)") + ".",
        "- No statistical significance claim is made; a non-significant difference does not show equivalence.", "",
        f"| problem | Δ `{p['metric']}` |", "|---|---|",
    ]
    lines += [f"| {k} | {_fmt(v, pct=rate)} |" for k, v in p["per_problem_delta"].items()]
    if stats.get("long_horizon"):
        lines += ["", *_long_horizon_lines(stats["long_horizon"])]
    lines += ["", "## Trajectories", "",
              "| problem | arm | rep | strict ITT | all strict | earlier-test failures | breakages | "
              "est. API-equiv. USD | turns | mean erosion | mean verbosity | RED valid | GREEN | violations | weakened |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for t in trajs:
        lines.append(" | ".join([
            f"| {t['problem_id']}", t["arm"], str(t["repetition_id"]), _fmt(t["strict_rate_itt"], pct=True),
            _fmt(t["all_strict"]), _fmt(t["regression_failures"], digits=0),
            _fmt(t.get("regression_breakages"), digits=0), _fmt(t["estimated_api_equivalent_usd"]),
            _fmt(t["total_turns"], digits=0), _fmt(t["mean_erosion"]), _fmt(t["mean_verbosity"]),
            _fmt(t["red_valid_fraction"], pct=True), _fmt(t["green_fraction"], pct=True),
            _fmt(t["protocol_violations"]), _fmt(t["weakened_checkpoints"])]) + " |")
    lines += ["", "## Checkpoints", "",
              "| problem | arm | rep | cp | strict | isolated | core | earlier-test failures | breakages | agent status | "
              "RED | GREEN | tokens out | est. USD | erosion | verbosity |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(" | ".join([
            f"| {r['problem_id']}", r["arm"], str(r["repetition_id"]), str(r["checkpoint_index"]),
            _fmt(r.get("official_strict_pass")), _fmt(r.get("official_isolated_pass")),
            _fmt(r.get("official_core_pass")), _fmt(r.get("regression_failures")),
            _fmt(r.get("regression_breakages")), str(r.get("agent_status")),
            str(r.get("red_status") or "—"), str(r.get("green_status") or "—"), _fmt(r.get("output_tokens")),
            _fmt(r.get("estimated_api_equivalent_usd")), _fmt(r.get("erosion")), _fmt(r.get("verbosity"))]) + " |")
    lines += ["", "## Secondary comparisons (B − A, per-problem means)", "", "| metric | Δ_global | 95% CI |",
              "|---|---|---|"]
    for m, c in stats["secondary"].items():
        ci = c["ci95_problem_bootstrap"]
        lines.append(f"| {m} | {_fmt(c['delta_global'])} | "
                     f"{'[' + _fmt(ci[0]) + ', ' + _fmt(ci[1]) + ']' if ci else '—'} |")
    lines += ["", "## Notes",
              "- `est. API-equiv. USD` is the CLI's client-side estimate at API list prices — **not** the subscription "
              "bill; incremental subscription cost is not observable.",
              "- Erosion/verbosity: `scb-check` 0.1.3 on production code only (test files removed by the same rule "
              "for both arms).",
              "- RED/GREEN measure workflow adherence on the agent's own tests, not correctness.",
              "- `earlier-test failures` (upstream `regression_failures`): failing hidden tests from earlier "
              "checkpoints, so one miss is counted again at every later checkpoint. `breakages`: earlier hidden "
              "tests that passed at the previous checkpoint and fail now (something that worked was broken).",
              "- Threats to validity and limits: see docs/protocol.md and docs/security.md.", ""]
    return "\n".join(lines)


def long_horizon_tickets(cfg: StudyConfig, rows: list[dict], planned: dict) -> list[dict]:
    """Matched tickets with their reference size; empty for a study on the upstream problems."""
    if not any(r.get("ticket_type") for r in rows):
        return []
    from scb_atdd.study import load_problems
    problems = load_problems(cfg)
    sizes = {(name, i): n for name, pb in problems.items()
             for i, n in L.reference_churn(pb.path, pb.checkpoints).items()}
    n_planned: dict[str, int] = {}
    for (problem, _arm, _rep), n in planned.items():
        n_planned[problem] = max(n_planned.get(problem, 0), n)
    return L.matched_tickets(rows, n_planned, sizes)


def _long_horizon_lines(lh: dict) -> list[str]:
    def est(e: dict, pct: bool) -> str:
        if e["estimate"] is None:
            return "— | — | —"
        show = (lambda v: f"{v:+.1%}") if pct else (lambda v: f"{v:.2f}")
        ci = lambda c: f"[{show(c[0])}, {show(c[1])}]" if c else "—"  # noqa: E731
        return f"{show(e['estimate'])} | {ci(e['ci95_problem_bootstrap'])} | {ci(e['ci95_ticket_bootstrap'])}"

    lines = ["## Long-horizon outcomes (matched tickets, developer cost, QA engineer excluded)", "",
             f"- Tickets with a cost in both arms: {lh['tickets_matched']} of {lh['tickets_seen']} "
             f"({lh['tickets_without_cost_in_an_arm']} left out: cost unknown in an arm).",
             f"- **Decision rule: {lh['decision']}.**",
             "- The problem-bootstrap interval is the preregistered one (needs at least two problems). The "
             "ticket-bootstrap interval treats the tickets of a problem as independent: descriptive only.",
             "- Crossover (ticket where the fitted B/A line reaches 1, extrapolated): "
             + (f"{lh['crossover_ticket_extrapolated']:.0f}" if lh["crossover_ticket_extrapolated"] is not None
                else "none (the ratio does not fall)") + ".", "",
             "| outcome | tickets | estimate | 95 % CI (problems) | 95 % CI (tickets, descriptive) |",
             "|---|---|---|---|---|"]
    rows = [("H1 (primary): change of the B/A cost ratio per ticket", lh["h1_ratio_change_per_ticket"], True),
            ("H2: B/A cost ratio over the last third of the tickets", lh["h2_late_ratio"], False),
            ("H3: change per ticket of (B outside its TEST phase) / A", lh["h3_outside_test_ratio_change_per_ticket"],
             True),
            ("H3 on change requests only", lh["h3_change_requests_only"], True),
            ("B/A cost ratio, all tickets", lh["overall_ratio"], False),
            *[(f"B/A cost ratio, tickets of type {ty}", e, False) for ty, e in lh["ratio_by_ticket_type"].items()],
            *[(f"change per ticket of cost per changed reference line, arm {arm}", e, True)
              for arm, e in lh["normalized_cost_change_per_ticket"].items()]]
    lines += [f"| {name} | {e['tickets']} | {est(e, pct)} |" for name, e, pct in rows]
    return [*lines, ""]


def write_report(cfg: StudyConfig, *, with_quality: bool = True, n_boot: int = 10000) -> Path:
    if with_quality:
        quality_pass(cfg)
    rows, planned, status = collect(cfg)
    trajs = S.trajectory_outcomes(rows, planned, status)
    stats = S.analyze(trajs, primary=cfg.design.primary_outcome, n_boot=n_boot, seed=cfg.design.run_order_seed)
    out = study_dir(cfg) / "report"
    out.mkdir(parents=True, exist_ok=True)
    tickets = long_horizon_tickets(cfg, rows, planned)
    if tickets:  # extended problems only: the long-horizon outcomes of docs/long-horizon-design.md
        stats["long_horizon"] = L.analyze(tickets, n_boot=n_boot, seed=cfg.design.run_order_seed)
        atomic_write_text(out / "tickets.csv", _csv(tickets))
    manifest_path = study_dir(cfg) / "study-manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    atomic_write_text(out / "results.jsonl", "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
    atomic_write_text(out / "results.csv", _csv(rows))
    atomic_write_text(out / "trajectories.csv", _csv(trajs))
    atomic_write_text(out / "stats.json", json.dumps({"stats": stats, "trajectories": trajs}, indent=2, sort_keys=True,
                                                     default=list))
    atomic_write_text(out / "strict_by_checkpoint.svg", strict_by_checkpoint_svg(rows))
    atomic_write_text(out / "report.md", render_markdown(cfg, rows, trajs, stats, manifest))
    token_report(cfg, out)
    return out


def token_report(cfg: StudyConfig, out: Path | None = None) -> Path:
    """Per-activity token, cost and time breakdown (token_breakdown.csv, token_summary.json, tokens.md)."""
    from scb_atdd import tokens
    entry = {}
    try:
        from scb_atdd.upstream import list_problems
        entry = {p.name: p.entry_file for p in list_problems(cfg.problems_dir)}
    except (OSError, KeyError, ValueError):
        pass
    return tokens.write_report(study_dir(cfg), out or study_dir(cfg) / "report", entry)
