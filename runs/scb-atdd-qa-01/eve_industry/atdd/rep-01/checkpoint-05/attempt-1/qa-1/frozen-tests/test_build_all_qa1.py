"""QA round 1 acceptance tests for `plan --build-all` job splitting.

Reactions in the test SDE (e.g. Carbon Polymers) take 0.1 day per run with
te_bonus 20.  Per the spec, a job is split only when its real time is strictly
greater than min(30, split_days), so a job that takes exactly the threshold
(e.g. 300 runs = 30.0 days, 10 runs = 1.0 day) must NOT be split, and
max_runs = floor(split_days / days_per_run) is the largest allowed job size.
"""
from test_build_all import JOB_HEADER, MAT_HEADER, plan_all, write_config
from test_plan import SDE, read_text_lines, run

CARBON_POLYMERS_600_MATERIALS = [
    MAT_HEADER,
    "Coolant,608,456.0,0,0",
    "Enriched Uranium,270,202.5,0,0",
    "Heavy Water,11475,4590.0,0,0",
    "Helium Isotopes,30375,911.25,0,0",
    "Hydrocarbons,60000,3000.0,0,0",
    "Liquid Ozone,23625,9450.0,0,0",
    "Mechanical Parts,270,202.5,0,0",
    "Oxygen,1485,282.15,0,0",
    "Robotics,75,225.0,0,0",
    "Silicates,60000,3000.0,0,0",
    "Strontium Clathrates,1350,4050.0,0,0",
]


# Scenario "kronos_invent": jobs of exactly 30.0 days (300 reaction runs) are allowed.
def test_split_30_allows_job_of_exactly_30_days(tmp_path):
    out = plan_all(tmp_path, "Carbon Polymers 600", split_days=30, me=10, te=20)
    assert read_text_lines(out / "jobs.csv") == [
        JOB_HEADER,
        "Carbon Polymers Reaction Formula,300,30.0,2",
        "Helium Fuel Block Blueprint,75,0.5,1",
    ]
    assert read_text_lines(out / "materials.csv") == CARBON_POLYMERS_600_MATERIALS


def test_split_30_uses_max_runs_of_300(tmp_path):
    out = plan_all(tmp_path, "Carbon Polymers 1200", split_days=30, me=10, te=20)
    assert read_text_lines(out / "jobs.csv") == [
        JOB_HEADER,
        "Carbon Polymers Reaction Formula,300,30.0,4",
        "Helium Fuel Block Blueprint,150,1.0,1",
    ]


def test_split_30_single_job_of_exactly_30_days_not_split(tmp_path):
    # a single 300-run reaction (30.0 days) is not split
    out = plan_all(tmp_path, "Carbon Polymers 300", split_days=30.0, me=10, te=20)
    jobs = read_text_lines(out / "jobs.csv")
    assert "Carbon Polymers Reaction Formula,300,30.0,1" in jobs, jobs


# Scenario "loki_l1_1d": with split_days 1, 10-run reaction jobs (1.0 day) are allowed.
def test_split_1_day_allows_10_run_reaction_jobs(tmp_path):
    out = plan_all(tmp_path, "Carbon Polymers 20", split_days=1, me=10, te=20)
    assert read_text_lines(out / "jobs.csv") == [
        JOB_HEADER,
        "Carbon Polymers Reaction Formula,10,1.0,2",
        "Helium Fuel Block Blueprint,3,0.02,1",
    ]


def test_split_1_day_single_job_at_threshold_not_split(tmp_path):
    out = plan_all(tmp_path, "Carbon Polymers 10", split_days=1, me=10, te=20)
    jobs = read_text_lines(out / "jobs.csv")
    assert "Carbon Polymers Reaction Formula,10,1.0,1" in jobs, jobs
    assert not any(j.startswith("Carbon Polymers Reaction Formula,") and j != "Carbon Polymers Reaction Formula,10,1.0,1"
                   for j in jobs), jobs


# Scenario "revelation_10_3d"-style boundary: other integer thresholds behave the same way.
def test_split_2_days_allows_20_run_reaction_jobs(tmp_path):
    out = plan_all(tmp_path, "Carbon Polymers 40", split_days=2, me=10, te=20)
    assert read_text_lines(out / "jobs.csv") == [
        JOB_HEADER,
        "Carbon Polymers Reaction Formula,20,2.0,2",
        "Helium Fuel Block Blueprint,5,0.03,1",
    ]


# Scenario "split days over thirty fails".
def _plan_expect_error(tmp_path, split_days):
    config = write_config(tmp_path, split_days=split_days, me=10, te=20)
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    proc = run("plan", "Barrage L 10 None x10", "--build-all", "--config", str(config),
               "--sde", str(SDE), "--output", str(out))
    assert proc.returncode != 0, f"Expected error for split_days={split_days}\nstdout:\n{proc.stdout}"


def test_split_days_31_is_an_error(tmp_path):
    _plan_expect_error(tmp_path, 31)


def test_split_days_30_5_is_an_error(tmp_path):
    _plan_expect_error(tmp_path, 30.5)


def test_split_days_100_is_an_error(tmp_path):
    _plan_expect_error(tmp_path, 100)
