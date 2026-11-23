"""Error handling: structured JSON on stderr, non-zero exit, nothing on stdout."""
import pytest

from conftest import assert_error, run_raw


BAD_QUERIES = [
    "",
    "SELECT",
    "SELECT level",
    "SELECT level FROM",
    "SELECT FROM logs",
    "SELECT level FROM other",
    "SELECT level FROM Logs",
    "SELECT level FROM LOGS",
    "SELECT level, level FROM logs",
    "SELECT http.status, level, http.status FROM logs",
    "SELECT *, level FROM logs",
    "SELECT level, FROM logs",
    "SELECT level FROM logs WHERE",
    "SELECT level FROM logs WHERE level",
    'SELECT level FROM logs WHERE level =',
    'SELECT level FROM logs WHERE = "INFO"',
    'SELECT level FROM logs WHERE "INFO" = level',
    'SELECT level FROM logs WHERE level == "INFO"',
    'SELECT level FROM logs WHERE level <> "INFO"',
    "SELECT level FROM logs WHERE level = 'INFO'",
    'SELECT level FROM logs WHERE level = "INFO',
    'SELECT level FROM logs WHERE level = INFO',
    'SELECT level FROM logs WHERE level = status',
    "SELECT level FROM logs WHERE status = 1e3",
    "SELECT level FROM logs WHERE status = 01",
    "SELECT level FROM logs WHERE status = 1.",
    "SELECT level FROM logs WHERE status = .5",
    "SELECT level FROM logs WHERE status = +5",
    'SELECT level FROM logs WHERE (level = "INFO"',
    'SELECT level FROM logs WHERE level = "INFO")',
    'SELECT level FROM logs WHERE level = "INFO" AND',
    'SELECT level FROM logs WHERE OR level = "INFO"',
    'SELECT level FROM logs WHERE level = "INFO" level = "WARN"',
    'SELECT level FROM logs extra',
    'SELECT level FROM logs WHERE ()',
    'SELECT level FROM logs WHERE level = "a\\nb"',
    "SELECT 1abc FROM logs",
    "SELECT level. FROM logs",
    "SELECT .level FROM logs",
    'SELECT level FROM logs WHERE NOT level = "INFO"',
]


@pytest.mark.parametrize("query", BAD_QUERIES)
def test_invalid_query_errors(sample_file, query):
    res = run_raw(["--log-file", sample_file, "--query", query])
    assert_error(res)


def test_missing_log_file(tmp_path):
    res = run_raw(["--log-file", str(tmp_path / "nope.ndjson"), "--query", "SELECT * FROM logs"])
    assert_error(res)


def test_invalid_json_line(write_log):
    p = write_log('{"a":1}\n{not json}\n{"a":2}\n')
    res = run_raw(["--log-file", p, "--query", "SELECT a FROM logs"])
    assert_error(res)


def test_error_not_written_to_output_file(sample_file, tmp_path):
    out_path = tmp_path / "out.json"
    res = run_raw(["--log-file", sample_file, "--query", "SELECT level FROM other",
                   "--output", str(out_path)])
    assert_error(res)
    assert not out_path.exists() or out_path.read_text() == ""


def test_missing_query_argument(sample_file):
    res = run_raw(["--log-file", sample_file])
    assert res.returncode != 0
    assert res.stdout.strip() == b""


def test_missing_log_file_argument():
    res = run_raw(["--query", "SELECT * FROM logs"])
    assert res.returncode != 0
    assert res.stdout.strip() == b""
