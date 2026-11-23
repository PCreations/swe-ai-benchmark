"""QA round 1: job splitting must follow the spec formula literally.

    max_runs = floor(split_days / days_per_run)

A job lasting exactly `split_days` days does NOT breach the threshold (only
"> min(30, split_days)" does), so e.g. reactions at 0.1 day/run (10800 s with
te_bonus 20) may run 10 runs with split_days 1, 30 runs with split_days 3 and
300 runs with split_days 30.  The delivered code capped these at 9 / 29 / 299.

Also: split_days must be <= 30; a larger value is a config error.

Scenarios avoid totals that are exact multiples of max_runs (where the spec's
Barrage example is ambiguous) so the expectations follow unambiguously from the
spec formula.
"""
import csv

from helpers import run_cli


def _config(split_days):
    return (
        f"split_days: {split_days}\n"
        "component_bpo_defaults:\n  me: 10\n  te: 20\n"
        "te_bonus: 20\ninvention_skill: 3\n"
    )


def _jobs(tmp_path, build, split_days):
    cfg = tmp_path / "build.yaml"
    cfg.write_text(_config(split_days), encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    proc = run_cli("plan", build, "--build-all", "--config", str(cfg),
                   "--output", str(out))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    with open(out / "jobs.csv", newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == ["name", "runs", "days", "count"]
    by_name = {}
    for name, runs, days, count in rows[1:]:
        by_name.setdefault(name, {})[int(runs)] = (days, int(count))
    return by_name


def test_split_30_days_allows_job_of_exactly_30_days(tmp_path):
    # Crystallite Alloy total = 3594 runs, max_runs = 300 -> t = 12,
    # B = 299, x = 6 -> 6 x 300 runs (30.0 d) and 6 x 299 runs (29.9 d).
    jobs = _jobs(tmp_path, "Kronos 1 None x32", 30)
    assert jobs["Crystallite Alloy Reaction Formula"] == {
        300: ("30.0", 6),
        299: ("29.9", 6),
    }


def test_split_30_days_kronos_sylramic(tmp_path):
    # Sylramic Fibers total = 2693 runs -> t = 9, B = 299, x = 2.
    jobs = _jobs(tmp_path, "Kronos 1 None x41", 30)
    assert jobs["Sylramic Fibers Reaction Formula"] == {
        300: ("30.0", 2),
        299: ("29.9", 7),
    }


def test_split_1_day_allows_10_run_reactions(tmp_path):
    # max_runs = floor(1 / 0.1) = 10.
    jobs = _jobs(tmp_path, "Loki 1 None x10", 1)
    # C3-FTM Acid: 56 runs -> t = 6, B = 9, x = 2.
    assert jobs["C3-FTM Acid Reaction Formula"] == {
        10: ("1.0", 2),
        9: ("0.9", 4),
    }
    # Scandium Metallofullerene: 26 runs -> t = 3, B = 8, x = 2.
    assert jobs["Scandium Metallofullerene Reaction Formula"] == {
        9: ("0.9", 2),
        8: ("0.8", 1),
    }


def test_split_3_days_revelation_uses_rebalance_rule(tmp_path):
    # 716 runs, max_runs = 30: t = 24, B = 29, x = 20; B + 1 == max_runs,
    # x > t/2 and 716 // 25 + 1 = 29 < 30 -> t = 25, B = 28, x = 16.
    jobs = _jobs(tmp_path, "Revelation 10 0 0 x1", 3)
    for name in ("Carbon Polymers Reaction Formula",
                 "Pressurized Oxidizers Reaction Formula",
                 "Sulfuric Acid Reaction Formula"):
        assert jobs[name] == {29: ("2.9", 16), 28: ("2.8", 9)}, name
    # Fullerene Intercalated Graphite: 59 runs -> t = 2 -> 30 + 29.
    assert jobs["Fullerene Intercalated Graphite Reaction Formula"] == {
        30: ("3.0", 1),
        29: ("2.9", 1),
    }


def test_split_3_days_kronos_photonic(tmp_path):
    # 1482 runs, max_runs = 30: t = 50, B = 29, x = 32; 1482 // 51 + 1 = 30
    # is not < 30, so no rebalancing.
    jobs = _jobs(tmp_path, "Kronos 1 None x28", 3)
    assert jobs["Photonic Metamaterials Reaction Formula"] == {
        30: ("3.0", 32),
        29: ("2.9", 18),
    }


def _run_with_split(tmp_path, value):
    cfg = tmp_path / "build.yaml"
    cfg.write_text(_config(value), encoding="utf-8")
    out = tmp_path / "out"
    return run_cli("plan", "Barrage L 10 None x10", "--build-all",
                   "--config", str(cfg), "--output", str(out))


def test_split_days_31_is_rejected(tmp_path):
    proc = _run_with_split(tmp_path, 31)
    assert proc.returncode != 0, (proc.stdout, proc.stderr)


def test_split_days_30_5_is_rejected(tmp_path):
    proc = _run_with_split(tmp_path, 30.5)
    assert proc.returncode != 0, (proc.stdout, proc.stderr)


def test_split_days_30_is_accepted(tmp_path):
    proc = _run_with_split(tmp_path, 30)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
