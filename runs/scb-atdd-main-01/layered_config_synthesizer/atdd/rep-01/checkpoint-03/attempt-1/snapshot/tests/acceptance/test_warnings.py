"""warnings.txt behaviour."""

MIN_BASE = """\
experiment_name: exp
training:
  lr: 0.1
resources:
  profile: standard
"""


def assert_ok(res):
    assert res.returncode == 0, f"stderr: {res.stderr}"
    assert res.out_files() == ["final_spec.json", "warnings.txt"]


def test_no_conflicts_warnings_empty(case):
    case.set_base(MIN_BASE)
    case.set_defaults("training:\n  epochs: 2\n")
    case.set_run("training:\n  batch: 4\n")
    case.set_flags('{"extra": {"k": 1}}')
    res = case.run()
    assert_ok(res)
    assert res.warnings_text() in ("", "\n")


def test_type_conflict_string_to_object_warns(case):
    case.set_base(
        "experiment_name: exp\ntraining:\n  optim: sgd\nresources:\n  profile: p\n"
    )
    case.set_defaults("{}\n")
    case.set_run("training:\n  optim:\n    name: adam\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["training"]["optim"] == {"name": "adam"}
    text = res.warnings_text()
    assert text.endswith("\n")
    lines = res.warning_lines()
    assert len(lines) == 1, lines
    line = lines[0]
    assert line.startswith("CONFLICT /training/optim ")
    assert "base.yaml" in line and "run.yaml" in line
    # loser listed before winner
    assert line.index("base.yaml") < line.index("run.yaml")


def test_type_conflict_array_to_scalar_from_flags(case):
    case.set_base(
        "experiment_name: exp\ntraining:\n  tags: [a, b]\nresources:\n  profile: p\n"
    )
    case.set_defaults("{}\n")
    case.set_flags('{"training": {"tags": "single"}}')
    res = case.run()
    assert_ok(res)
    assert res.spec()["training"]["tags"] == "single"
    lines = res.warning_lines()
    assert len(lines) == 1, lines
    line = lines[0]
    assert line.startswith("CONFLICT /training/tags ")
    assert "base.yaml" in line and "flags.json" in line
    assert line.index("base.yaml") < line.index("flags.json")


def test_type_conflict_defaults_over_base(case):
    case.set_base(
        "experiment_name: exp\ntraining:\n  epochs: 10\nresources:\n  profile: p\n"
    )
    case.set_defaults("training:\n  epochs: \"ten\"\n")
    res = case.run()
    assert_ok(res)
    assert res.spec()["training"]["epochs"] == "ten"
    lines = res.warning_lines()
    assert len(lines) == 1, lines
    line = lines[0]
    assert line.startswith("CONFLICT /training/epochs ")
    assert "base.yaml" in line and "defaults.yaml" in line
    assert line.index("base.yaml") < line.index("defaults.yaml")


def test_multiple_type_conflicts_each_line(case):
    case.set_base(
        "experiment_name: exp\n"
        "training:\n  a: 1\n  b: [1]\n"
        "resources:\n  profile: p\n"
    )
    case.set_defaults("{}\n")
    case.set_run("training:\n  a: {x: 1}\n")
    case.set_flags('{"training": {"b": {"y": 2}}}')
    res = case.run()
    assert_ok(res)
    lines = res.warning_lines()
    assert len(lines) == 2, lines
    assert all(l.startswith("CONFLICT ") for l in lines)
    joined = "\n".join(lines)
    assert "CONFLICT /training/a " in joined
    assert "CONFLICT /training/b " in joined
    assert res.warnings_text().endswith("\n")


def test_warnings_deterministic_across_runs(case):
    case.set_base(
        "experiment_name: exp\n"
        "training:\n  a: 1\n  b: [1]\n  c: x\n"
        "resources:\n  profile: p\n"
    )
    case.set_defaults("{}\n")
    case.set_run("training:\n  a: {x: 1}\n  c: [1]\n")
    case.set_flags('{"training": {"b": {"y": 2}}}')
    first = case.run()
    assert_ok(first)
    w1 = first.warnings_text()
    s1 = first.spec_text()
    for p in case.out.iterdir():
        p.unlink()
    second = case.run()
    assert_ok(second)
    assert second.warnings_text() == w1
    assert second.spec_text() == s1
