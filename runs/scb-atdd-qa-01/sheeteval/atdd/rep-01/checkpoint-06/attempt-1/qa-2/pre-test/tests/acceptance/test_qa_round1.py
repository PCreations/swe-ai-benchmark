"""QA round 1: report omits manual/skipped rules; unparseable YAML annotation is warned as YAML."""
from conftest import lit
from test_scoring_report import basic_key, nonblank, score_line, sub


BAD_YAML = "rule: [kind: literal\n  points: : 3\n"


def _run(runner, tmp_path):
    out = tmp_path / "report.txt"
    key = basic_key(
        runner,
        {"B2": 10, "B3": 1, "B4": 2, "B5": 7},
        {"B2": lit(4), "B3": lit(2, kind="mystery"), "B4": BAD_YAML, "B5": lit(6)},
        ["B2", "B3", "B4", "B5"],
        flags=[None, None, None, "manual"],
        sheet="ReportSkip",
    )
    s = sub(runner, {"B2": 10, "B3": 1, "B4": 2, "B5": 7}, sheet="ReportSkip")
    res = runner.run(key, s, "--report-file", out, "--detailed")
    assert res.returncode == 0, res.stderr
    return res, out


def test_report_omits_manual_and_skipped_rules(runner, tmp_path):
    res, out = _run(runner, tmp_path)
    expected = [
        "Sheet 'ReportSkip':",
        "  [CORRECT] B2 B2: 4 / 4",
        "Sheet 'ReportSkip': 4 / 4",
        "Total: 4 / 4",
    ]
    assert nonblank(out.read_text(encoding="utf-8")) == expected
    lines = nonblank(res.stdout)
    assert lines[:-1] == expected
    assert lines[-1] == "Assignment Score: 4 / 4"


def test_unparseable_yaml_annotation_warning_mentions_yaml(runner, tmp_path):
    res, _ = _run(runner, tmp_path)
    warn_lines = [l for l in res.stderr.splitlines() if "B4" in l]
    assert warn_lines, res.stderr
    assert any("yaml" in l.lower() for l in warn_lines), res.stderr
    # unknown kind is still warned about
    assert "mystery" in res.stderr
