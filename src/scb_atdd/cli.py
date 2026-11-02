"""scb-atdd command line. P0/P1 commands: doctor, inspect. Others land in P2+."""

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
    if (args.probe or args.probe_isolation) and doctor.has_failures(checks):
        checks.append(doctor.Check(doctor.FAIL, "probe", "skipped: offline checks failed (no model call made)"))
    else:
        if args.probe:
            print("NOTE: --probe makes one short `claude -p` call (small subscription usage).", file=sys.stderr)
            checks += doctor.probe_connectivity(cfg)
        if args.probe_isolation:
            print("NOTE: --probe-isolation makes one short `claude -p` call (small subscription usage).",
                  file=sys.stderr)
            checks += doctor.probe_isolation(cfg)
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
        problems = list_problems(cfg.upstream_dir / "scb-problems")
        total = 0
        for p in problems:
            total += len(p.checkpoints)
            print(f"{p.name:<30} {len(p.checkpoints):>2} checkpoints  {p.difficulty or '-':<7} entry={p.entry_file}")
        print(f"{len(problems)} problems, {total} checkpoints")
    return 0


def cmd_not_yet(args: argparse.Namespace) -> int:
    print(f"`{args.command}` is not implemented yet (milestone P2+). No model call was made.", file=sys.stderr)
    return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="scb-atdd", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    d = sub.add_parser("doctor", help="preflight checks (no model call unless --probe*)")
    d.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    d.add_argument("--json", action="store_true")
    d.add_argument("--probe", action="store_true", help="one short claude -p call (uses subscription quota)")
    d.add_argument("--probe-isolation", action="store_true",
                   help="one short claude -p canary-read test (uses subscription quota)")
    d.set_defaults(func=cmd_doctor)

    i = sub.add_parser("inspect", help="pinned upstream SHAs and problems")
    i.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    i.add_argument("--upstream", action="store_true")
    i.add_argument("--problems", action="store_true")
    i.set_defaults(func=cmd_inspect)

    for name in ("run", "resume", "eval", "report"):
        p = sub.add_parser(name, help="not implemented yet (P2+)")
        p.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
        p.add_argument("--study-id")
        p.add_argument("--dry-run", action="store_true")
        p.set_defaults(func=cmd_not_yet)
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
