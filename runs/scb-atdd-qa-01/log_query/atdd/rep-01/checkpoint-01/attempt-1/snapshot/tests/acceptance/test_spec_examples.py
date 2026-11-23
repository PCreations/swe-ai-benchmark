"""Examples taken directly from the specification."""
from conftest import SAMPLE_LINES, assert_ok


def test_example1_basic_projection(run, sample_file):
    out = assert_ok(run(sample_file, "SELECT level, message FROM logs"))
    assert out == [
        {"level": "INFO", "message": "ok"},
        {"level": "ERROR", "message": "boom"},
        {"level": "WARN", "message": None},
        {"level": "INFO", "message": None},
        {"level": "INFO", "message": None},
    ]


def test_example2_select_star_numeric_filter(run, sample_file):
    out = assert_ok(run(sample_file, "SELECT * FROM logs WHERE http.status >= 500"))
    assert out == [SAMPLE_LINES[1], SAMPLE_LINES[2]]


def test_example3_and_binds_tighter_than_or(run, sample_file):
    out = assert_ok(run(
        sample_file,
        'SELECT level FROM logs WHERE level = "ERROR" OR level = "WARN" AND service = "worker"',
    ))
    assert out == [{"level": "ERROR"}, {"level": "WARN"}]


def test_example4_null_equality(run, sample_file):
    out = assert_ok(run(sample_file, "SELECT service FROM logs WHERE message = null"))
    assert out == [{"service": "worker"}, {"service": "api"}, {"service": "web"}]


def test_example5_dotted_selection(run, sample_file):
    out = assert_ok(run(sample_file, 'SELECT http.status, meta.tags FROM logs WHERE level = "INFO"'))
    assert out == [
        {"http.status": 200, "meta.tags": None},
        {"http.status": "404", "meta.tags": None},
        {"http.status": None, "meta.tags": ["a", "b"]},
    ]
