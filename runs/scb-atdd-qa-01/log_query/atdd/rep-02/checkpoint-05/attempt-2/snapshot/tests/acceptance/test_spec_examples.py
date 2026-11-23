"""Examples taken verbatim from the specification."""
from conftest import assert_ok


def test_example1_basic_projection(query):
    data = assert_ok(query("SELECT level, message FROM logs"))
    assert data == [
        {"level": "INFO", "message": "ok"},
        {"level": "ERROR", "message": "boom"},
        {"level": "WARN", "message": None},
        {"level": "INFO", "message": None},
        {"level": "INFO", "message": None},
    ]


def test_example2_select_star_numeric_filter(query):
    data = assert_ok(query("SELECT * FROM logs WHERE http.status >= 500"))
    assert data == [
        {
            "level": "ERROR",
            "message": "boom",
            "status": "500",
            "service": "api",
            "http": {"status": 500},
        },
        {
            "level": "WARN",
            "status": 503,
            "service": "worker",
            "http": {"status": 503},
        },
    ]


def test_example3_and_binds_tighter_than_or(query):
    data = assert_ok(
        query(
            'SELECT level FROM logs WHERE level = "ERROR" OR level = "WARN" AND service = "worker"'
        )
    )
    assert data == [{"level": "ERROR"}, {"level": "WARN"}]


def test_example4_null_equality(query):
    data = assert_ok(query("SELECT service FROM logs WHERE message = null"))
    assert data == [{"service": "worker"}, {"service": "api"}, {"service": "web"}]


def test_example5_dotted_selection(query):
    data = assert_ok(
        query('SELECT http.status, meta.tags FROM logs WHERE level = "INFO"')
    )
    assert data == [
        {"http.status": 200, "meta.tags": None},
        {"http.status": "404", "meta.tags": None},
        {"http.status": None, "meta.tags": ["a", "b"]},
    ]
