"""QA round 2 acceptance tests for `plan --build-all` job splitting.

Job durations must be compared exactly: 100 runs of a 0.1 day reaction are
exactly 10.0 days, so with split_days 1 the spec formula gives
max_runs = 10, t = ceil(100 / 10) = 10 -> 10 jobs of 10 runs (previously
floating point noise, 10.000000000000002 days, produced an 11th job).
"""
from test_build_all import JOB_HEADER, plan_all
from test_plan import read_text_lines


# Scenario "loki_l1_1d": Carbon-86 Epoxy Resin (0.1 day/run) needs exactly 100 runs.
def test_loki_carbon86_100_runs_split_into_ten_jobs_of_ten(tmp_path):
    out = plan_all(tmp_path, "Loki 20 None Intact Hull Section x2", split_days=1, me=10, te=20)
    jobs = read_text_lines(out / "jobs.csv")
    carbon = [j for j in jobs if j.startswith("Carbon-86 Epoxy Resin Reaction Formula,")]
    assert carbon == ["Carbon-86 Epoxy Resin Reaction Formula,10,1.0,10"]
    c3 = [j for j in jobs if j.startswith("C3-FTM Acid Reaction Formula,")]
    assert c3 == ["C3-FTM Acid Reaction Formula,9,0.9,6", "C3-FTM Acid Reaction Formula,10,1.0,17"]


def test_split_1_day_100_runs_gives_ten_jobs(tmp_path):
    out = plan_all(tmp_path, "Carbon Polymers 100", split_days=1, me=10, te=20)
    assert read_text_lines(out / "jobs.csv") == [
        JOB_HEADER,
        "Carbon Polymers Reaction Formula,10,1.0,10",
        "Helium Fuel Block Blueprint,13,0.09,1",
    ]


def test_split_1_day_90_runs_gives_nine_jobs(tmp_path):
    out = plan_all(tmp_path, "Carbon Polymers 90", split_days=1, me=10, te=20)
    assert read_text_lines(out / "jobs.csv") == [
        JOB_HEADER,
        "Carbon Polymers Reaction Formula,10,1.0,9",
        "Helium Fuel Block Blueprint,12,0.08,1",
    ]


def test_split_3_days_exact_multiple_of_threshold(tmp_path):
    # 300 runs * 0.1 day = 30.0 days exactly -> t = 10 jobs of 30 runs.
    out = plan_all(tmp_path, "Carbon Polymers 300", split_days=3, me=10, te=20)
    jobs = read_text_lines(out / "jobs.csv")
    assert [j for j in jobs if j.startswith("Carbon Polymers")] == ["Carbon Polymers Reaction Formula,30,3.0,10"]


def test_split_30_single_job_of_exactly_30_days_is_split_in_two(tmp_path):
    # Like the spec's Fernite Carbide 30 runs / 3.0 days -> 15 x 2 at split_days 3.
    out = plan_all(tmp_path, "Carbon Polymers 300", split_days=30, me=10, te=20)
    jobs = read_text_lines(out / "jobs.csv")
    assert [j for j in jobs if j.startswith("Carbon Polymers")] == ["Carbon Polymers Reaction Formula,150,15.0,2"]
