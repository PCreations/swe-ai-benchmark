"""Error handling: structured JSON on stderr, non-zero exit, nothing on stdout."""
import pytest

from conftest import assert_error, run_logql


@pytest.mark.parametrize(
    "sql",
    [
        "",
        "SELECT",
        "SELECT FROM logs",
        "SELECT level FROM",
        "SELECT level",
        "SELECT level FROM other",
        "SELECT level FROM LOGS",
        "SELECT level FROM logs WHERE",
        "SELECT level, FROM logs",
        "SELECT level,, message FROM logs",
        "SELECT level, level FROM logs",
        "SELECT http.status, http.status FROM logs",
        "SELECT *, level FROM logs",
        "SELECT http..status FROM logs",
        "SELECT .status FROM logs",
        "SELECT http. FROM logs",
        "SELECT 1abc FROM logs",
        "SELECT level FROM logs WHERE level",
        "SELECT level FROM logs WHERE level =",
        'SELECT level FROM logs WHERE = "INFO"',
        'SELECT level FROM logs WHERE "INFO" = level',
        "SELECT level FROM logs WHERE level == 1",
        "SELECT level FROM logs WHERE level <> 1",
        'SELECT level FROM logs WHERE level = "unterminated',
        "SELECT level FROM logs WHERE level = 'INFO'",
        "SELECT level FROM logs WHERE level = INFO",
        "SELECT level FROM logs WHERE status = 1e3",
        "SELECT level FROM logs WHERE status = 01",
        "SELECT level FROM logs WHERE status = 1.",
        "SELECT level FROM logs WHERE status = .5",
        "SELECT level FROM logs WHERE status = +5",
        r'SELECT level FROM logs WHERE level = "bad\nescape"',
        'SELECT level FROM logs WHERE (level = "INFO"',
        'SELECT level FROM logs WHERE level = "INFO")',
        'SELECT level FROM logs WHERE level = "INFO" AND',
        'SELECT level FROM logs WHERE OR level = "INFO"',
        'SELECT level FROM logs WHERE level = "INFO" status = 1',
        'SELECT level FROM logs extra',
        'SELECT level FROM logs WHERE ()',
        'SELECT level FROM logs WHERE status = 1 AND OR status = 2',
        'SELECT level FROM logs WHERE status = 1;',
        "UPDATE logs SET level = 1",
    ],
)
def test_invalid_query_is_error(example_logs, sql):
    assert_error(run_logql("--log-file", example_logs, "--query", sql))


def test_missing_log_file_argument():
    res = run_logql("--query", "SELECT * FROM logs")
    assert res.returncode != 0
    assert res.stdout.strip() == ""


def test_missing_query_argument(example_logs):
    res = run_logql("--log-file", example_logs)
    assert res.returncode != 0
    assert res.stdout.strip() == ""


def test_nonexistent_log_file(tmp_path):
    assert_error(run_logql("--log-file", tmp_path / "nope.ndjson", "--query", "SELECT * FROM logs"))


def test_invalid_json_line(make_logs):
    p = make_logs('{"a":1}\n{not json}\n')
    assert_error(run_logql("--log-file", p, "--query", "SELECT a FROM logs"))


def test_error_not_written_to_output_file(example_logs, tmp_path):
    out = tmp_path / "out.json"
    res = run_logql(
        "--log-file", example_logs,
        "--query", "SELECT level, level FROM logs",
        "--output", out,
    )
    assert_error(res)
    if out.exists():
        assert out.read_text().strip() == ""
