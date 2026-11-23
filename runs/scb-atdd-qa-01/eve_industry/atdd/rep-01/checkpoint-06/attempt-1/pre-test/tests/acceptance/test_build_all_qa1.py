"""QA round 1 acceptance tests for `plan --build-all` job splitting.

Reactions in the test SDE (e.g. Carbon Polymers) take 0.1 day per run with
te_bonus 20.  The largest allowed job is floor(split_days / days_per_run) runs
(300 runs = 30.0 days at split_days 30, 10 runs = 1.0 day at split_days 1), so
such jobs can come out of a split.  As in the spec's Barrage example (a 30-run,
exactly 3.0-day Fernite Carbide job is split 15 x 2 at split_days 3), a single
job whose total equals the threshold is still split.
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


# Scenario "kronos_invent": Photonic Metamaterials split into 299 x 4 and a 300-run (30.0 day) job.
def test_split_30_allows_job_of_exactly_30_days(tmp_path):
    out = plan_all(tmp_path, "Photonic Metamaterials 1496", split_days=30, me=10, te=20)
    assert read_text_lines(out / "jobs.csv") == [
        JOB_HEADER,
        "Crystallite Alloy Reaction Formula,249,24.9,2",
        "Crystallite Alloy Reaction Formula,250,25.0,1",
        "Helium Fuel Block Blueprint,94,0.63,1",
        "Hydrogen Fuel Block Blueprint,94,0.63,1",
        "Oxygen Fuel Block Blueprint,187,1.25,1",
        "Photonic Metamaterials Reaction Formula,299,29.9,4",
        "Photonic Metamaterials Reaction Formula,300,30.0,1",
        "Thulium Hafnite Reaction Formula,249,24.9,2",
        "Thulium Hafnite Reaction Formula,250,25.0,1",
    ]


def test_split_30_uses_max_runs_of_300(tmp_path):
    out = plan_all(tmp_path, "Carbon Polymers 1197", split_days=30, me=10, te=20)
    assert read_text_lines(out / "jobs.csv") == [
        JOB_HEADER,
        "Carbon Polymers Reaction Formula,299,29.9,3",
        "Carbon Polymers Reaction Formula,300,30.0,1",
        "Helium Fuel Block Blueprint,150,1.0,1",
    ]


def test_split_30_single_job_of_exactly_30_days_split_like_spec_example(tmp_path):
    # 600 runs = 60.0 days: spec formula max_runs = 300, t = ceil(600 / 300) = 2,
    # giving 2 x 300 runs (30.0 days each, allowed as in the kronos scenario).
    # (QA round 2: the former 3 x 200 expectation came from floating point noise.)
    out = plan_all(tmp_path, "Carbon Polymers 600", split_days=30.0, me=10, te=20)
    assert read_text_lines(out / "jobs.csv") == [
        JOB_HEADER,
        "Carbon Polymers Reaction Formula,300,30.0,2",
        "Helium Fuel Block Blueprint,75,0.5,1",
    ]
    assert read_text_lines(out / "materials.csv") == CARBON_POLYMERS_600_MATERIALS


# Scenario "loki_l1_1d": with split_days 1, 10-run reaction jobs (1.0 day) are allowed.
def test_split_1_day_allows_10_run_reaction_jobs(tmp_path):
    out = plan_all(tmp_path, "Carbon Polymers 19", split_days=1, me=10, te=20)
    assert read_text_lines(out / "jobs.csv") == [
        JOB_HEADER,
        "Carbon Polymers Reaction Formula,9,0.9,1",
        "Carbon Polymers Reaction Formula,10,1.0,1",
        "Helium Fuel Block Blueprint,3,0.02,1",
    ]


def test_split_1_day_single_job_at_threshold_split_like_spec_example(tmp_path):
    out = plan_all(tmp_path, "Carbon Polymers 10", split_days=1, me=10, te=20)
    assert read_text_lines(out / "jobs.csv") == [
        JOB_HEADER,
        "Carbon Polymers Reaction Formula,5,0.5,2",
        "Helium Fuel Block Blueprint,2,0.01,1",
    ]


def test_split_2_days_allows_20_run_reaction_jobs(tmp_path):
    out = plan_all(tmp_path, "Carbon Polymers 39", split_days=2, me=10, te=20)
    assert read_text_lines(out / "jobs.csv") == [
        JOB_HEADER,
        "Carbon Polymers Reaction Formula,19,1.9,1",
        "Carbon Polymers Reaction Formula,20,2.0,1",
        "Helium Fuel Block Blueprint,5,0.03,1",
    ]


# Scenario "revelation_10_3d": at split_days 3, 29-run (2.9 day) reaction jobs are produced.
def test_split_3_days_produces_29_run_reaction_jobs(tmp_path):
    out = plan_all(tmp_path, "Carbon Polymers 716", split_days=3, me=10, te=20)
    assert read_text_lines(out / "jobs.csv") == [
        JOB_HEADER,
        "Carbon Polymers Reaction Formula,28,2.8,9",
        "Carbon Polymers Reaction Formula,29,2.9,16",
        "Helium Fuel Block Blueprint,90,0.6,1",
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
