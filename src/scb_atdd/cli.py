"""scb-atdd command line: doctor, inspect, run, resume, eval, report."""

from __future__ import annotations

import argparse
import json
import signal
import sys
from dataclasses import asdict
from pathlib import Path

from scb_atdd.config import ConfigError, StudyConfig, load_config, validate
from scb_atdd import doctor
from scb_atdd.upstream import list_problems, load_lock, verify_pins

DEFAULT_CONFIG = Path("configs/pilot.yaml")


def _sigterm_to_exit(signum, frame):  # noqa: ARG001
    # Raised inside the wrapper's wait; it kills the claude process group,
    # persists partial artifacts, then re-raises.
    raise SystemExit(128 + signum)


def _load(path: Path) -> StudyConfig:
    if not path.exists():
        raise ConfigError(f"config not found: {path}")
    return load_config(path)


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = _load(args.config)
    checks = doctor.run_offline_checks(cfg)
    if (args.probe or args.probe_isolation or args.probe_resume) and doctor.has_failures(checks):
        checks.append(doctor.Check(doctor.FAIL, "probe", "skipped: offline checks failed (no model call made)"))
    else:
        if args.probe:
            print("NOTE: --probe makes one short `claude -p` call (small subscription usage).", file=sys.stderr)
            checks += doctor.probe_connectivity(cfg)
        if args.probe_isolation:
            print("NOTE: --probe-isolation makes one short `claude -p` call (small subscription usage).",
                  file=sys.stderr)
            checks += doctor.probe_isolation(cfg)
        if args.probe_resume:
            print("NOTE: --probe-resume makes two short `claude -p` calls (small subscription usage).",
                  file=sys.stderr)
            checks += doctor.probe_resume(cfg)
    if args.json:
        print(json.dumps([asdict(c) for c in checks], indent=2))
    else:
        print(doctor.format_checks(checks))
        print("\nRESULT:", "FAIL — do not run the benchmark" if doctor.has_failures(checks) else "OK")
    return 1 if doctor.has_failures(checks) else 0


def cmd_inspect(args: argparse.Namespace) -> int:
    cfg = _load(args.config)
    if args.upstream or not args.problems:
        for repo in load_lock(cfg.upstream_lock).values():
            print(f"{repo.name}: {repo.commit} ({repo.url})")
        issues = verify_pins(cfg.upstream_dir, cfg.upstream_lock)
        print("pins:", "; ".join(issues) if issues else "OK")
        if issues:
            return 1
    if args.problems:
        problems = list_problems(cfg.problems_dir)
        total = 0
        for p in problems:
            total += len(p.checkpoints)
            print(f"{p.name:<30} {len(p.checkpoints):>2} checkpoints  {p.difficulty or '-':<7} entry={p.entry_file}")
        print(f"{len(problems)} problems, {total} checkpoints")
    return 0


def cmd_lock_problems(args: argparse.Namespace) -> int:
    """Pin an in-repository problem root (paths.problems_dir) by content. No model call."""
    import yaml
    from scb_atdd.upstream import problems_lock_data
    cfg = _load(args.config)
    if not cfg.problems_lock:
        print("paths.problems_dir / paths.problems_lock are not set in this config", file=sys.stderr)
        return 2
    data = problems_lock_data(cfg.problems_dir)
    cfg.problems_lock.write_text("# Content pin of the long-horizon problem root. Written by `scb-atdd lock-problems`.\n"
                                 "# Do NOT change the problems after the first call of a study: new study id instead.\n"
                                 + yaml.safe_dump(data, sort_keys=True))
    print(f"{cfg.problems_lock}: {data['problem_count']} problem(s), {data['checkpoint_count']} checkpoints, "
          f"tree {data['tree_sha256'][:12]}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    from scb_atdd import study
    from scb_atdd.trajectory import IsolationBreach, ManifestMismatch, StopRun, study_dir
    cfg = _load(args.config)
    if args.command == "resume" and not (study_dir(cfg) / "study-manifest.json").exists():
        print(f"nothing to resume: study {cfg.study_id} has not started", file=sys.stderr)
        return 2
    p = study.plan(cfg)
    print(study.format_plan(p))
    issues = study.preflight(cfg)
    if issues:
        print("\nPREFLIGHT FAILED (no model call made):\n  - " + "\n  - ".join(issues))
        return 1
    if args.dry_run:
        print("\n--dry-run: no model call made.")
        return 0
    remaining = p.get("max_calls_with_repairs", p["planned_calls"])
    cap = cfg.safeguards.max_total_calls
    if cap < p["calls_already_used"] + 1:
        print(f"\nREFUSED: safeguards.max_total_calls={cap} allows no further call. "
              "Raise it in the config only after explicit approval.")
        return 1
    if cap < remaining:
        print(f"\nNOTE: max_total_calls={cap} is below the {remaining} calls possible with ATDD repairs; "
              "the run will stop cleanly if it reaches the cap.")
    if not args.yes:
        print("\nREFUSED: launching model calls requires --yes (explicit authorization).")
        return 1
    from scb_atdd import trajectory as traj_mod
    traj_mod.PROGRESS = lambda line: print(line, flush=True)
    workers = f" --workers {args.workers}" if args.workers > 1 else ""
    print(f"\nRunning with {args.workers} worker(s). Progress lines appear below; `scb-atdd status` works from "
          "another terminal.\n", flush=True)
    resume = f"`scb-atdd resume --config {args.config}{workers} --yes`"
    try:
        outcomes = study.run_study(cfg, workers=args.workers)
    except StopRun as exc:
        print(f"\nSTOPPED cleanly: {exc}\nResume later with {resume}.")
        return 3
    except KeyboardInterrupt:
        print(f"\nINTERRUPTED: running calls were stopped and recorded as interrupted.\nResume later with {resume}.")
        return 130
    except (IsolationBreach, ManifestMismatch, study.StudyError) as exc:
        print(f"\nBLOCKED: {exc}")
        return 1
    print("\n" + json.dumps(outcomes, indent=2))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    from scb_atdd import study
    cfg = _load(args.config)
    p = study.plan(cfg)
    rows = p["trajectories"]
    done = sum(r["status"] in ("complete", "censored") for r in rows)
    print(f"study {cfg.study_id}: {done}/{len(rows)} trajectories finished; "
          f"claude -p calls used {p['calls_already_used']}/{cfg.safeguards.max_total_calls}")
    for r in rows:
        if r["status"] != "pending":
            print(f"  {r['order']:>3}  {r['problem']}/{r['arm']}/rep-{r['repetition']:02d}: {r['status']}")
    return 0


def cmd_calibrate(args: argparse.Namespace) -> int:
    from scb_atdd import study
    cfg = _load(args.config)
    print("Calibrating (no model call). Already-calibrated checkpoints are skipped; Ctrl-C is safe.", flush=True)
    out = study.calibrate(cfg, progress=lambda line: print(line, flush=True), workers=args.workers)
    summary = json.loads((out / "summary.json").read_text())
    nondet = sorted({k.split("/")[0] for k, v in summary.items() if v.get("deterministic") is False})
    bad = {k: v for k, v in summary.items() if v["status"] != "evaluated" or v["reference_failing"]}
    print(f"{len(summary)} checkpoints calibrated; non-deterministic problems: {nondet or 'none'}")
    print(f"{len(bad)} checkpoint(s) where the REFERENCE solution does not pass every test:")
    for k, v in sorted(bad.items()):
        print(f"  {k}: {v}")
    print("(no model call made)")
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from scb_atdd import study
    from scb_atdd.trajectory import StopRun
    cfg = _load(args.config)
    try:
        n = study.evaluate_pending(cfg)
    except StopRun as exc:
        print(f"evaluation stopped: {exc}")
        return 3
    print(f"evaluated {n} checkpoint(s); no model call made.")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    from scb_atdd.report import write_report
    cfg = _load(args.config)
    out = write_report(cfg, with_quality=not args.no_quality)
    print(f"report written to {out} (no model call made)")
    return 0


def _workers(value: str) -> int:
    n = int(value)
    if not 1 <= n <= 8:
        raise argparse.ArgumentTypeError("--workers must be between 1 and 8")
    return n


def cmd_tokens(args: argparse.Namespace) -> int:
    from scb_atdd.report import token_report
    cfg = _load(args.config)
    out = token_report(cfg)
    print((out / "tokens.md").read_text())
    print(f"token breakdown written to {out} (token_breakdown.csv, token_summary.json, tokens.md; no model call made)")
    return 0


def cmd_repin(args: argparse.Namespace) -> int:
    from scb_atdd import study
    cfg = _load(args.config)
    try:
        plan = study.repin_account(cfg, args.reason or "", apply=args.yes)
    except study.RepinError as exc:
        print(f"REFUSED: {exc}")
        return 1
    print(f"study {plan['study_id']}: account {plan['from']} -> {plan['to']} ({plan['account_label']})\n"
          f"calls already made with the previous account: {plan['calls_before_change']}\n"
          f"reason: {plan['reason']}")
    if not args.yes:
        print("\nNothing changed. Add --yes to record this change; the study then continues with this account.")
        return 1
    print("\nRecorded in account.json; resume the study now. No model call made.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="scb-atdd", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    d = sub.add_parser("doctor", help="preflight checks (no model call unless --probe*)")
    d.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    d.add_argument("--json", action="store_true")
    d.add_argument("--probe", action="store_true", help="one short claude -p call (uses subscription quota)")
    d.add_argument("--probe-isolation", action="store_true",
                   help="one short claude -p canary-read test (uses subscription quota)")
    d.add_argument("--probe-resume", action="store_true",
                   help="two short claude -p calls: how the CLI continues a session (uses subscription quota)")
    d.set_defaults(func=cmd_doctor)

    i = sub.add_parser("inspect", help="pinned upstream SHAs and problems")
    i.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    i.add_argument("--upstream", action="store_true")
    i.add_argument("--problems", action="store_true")
    i.set_defaults(func=cmd_inspect)

    for name, helptext in (("run", "show the plan (--dry-run) or launch it (--yes)"),
                           ("resume", "continue a started study without re-running completed checkpoints")):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
        p.add_argument("--dry-run", action="store_true", help="print the plan; never calls a model")
        p.add_argument("--yes", action="store_true", help="explicitly authorize model calls")
        p.add_argument("--workers", type=_workers, default=1,
                       help="trajectories run at once (default 1). N workers use the subscription about N "
                            "times faster; agent-test runs and evaluations then share the machine")
        p.set_defaults(func=cmd_run)
    lp = sub.add_parser("lock-problems", help="pin the in-repository problem root by content (no model call)")
    lp.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    lp.set_defaults(func=cmd_lock_problems)
    stt = sub.add_parser("status", help="progress of a running or stopped study (no model call)")
    stt.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    stt.set_defaults(func=cmd_status)
    cal = sub.add_parser("calibrate", help="evaluate the official reference solutions (no model call)")
    cal.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    cal.add_argument("--workers", type=_workers, default=1,
                     help="checkpoints evaluated at once (default 1). A fast first pass: under load, timing-"
                          "sensitive problems can look non-deterministic; recheck those with --workers 1")
    cal.set_defaults(func=cmd_calibrate)
    e = sub.add_parser("eval", help="official evaluation of submitted snapshots (no model call)")
    e.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    e.set_defaults(func=cmd_eval)
    r = sub.add_parser("report", help="metrics, statistics and report from frozen artifacts (no model call)")
    r.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    r.add_argument("--no-quality", action="store_true", help="skip the production-only scb-check pass")
    r.set_defaults(func=cmd_report)
    rp = sub.add_parser("repin", help="move a started study to the account now logged in, on the record (no model call)")
    rp.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    rp.add_argument("--reason", required=True, help="why the account changes (stored with the study)")
    rp.add_argument("--yes", action="store_true", help="record the change (without it: show what would change)")
    rp.set_defaults(func=cmd_repin)
    tk = sub.add_parser("tokens", help="where tokens, cost and time go, per activity (no model call)")
    tk.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    tk.set_defaults(func=cmd_tokens)
    return parser


def main(argv: list[str] | None = None) -> int:
    signal.signal(signal.SIGTERM, _sigterm_to_exit)
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
