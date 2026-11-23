"""QA round 1: `site create` requires --type=<type>."""
from conftest import run_cli


def test_required_associative_missing_error():
    r = run_cli("site", "create", "example.test")
    assert r.returncode == 1, r.stdout
    lines = r.stderr.splitlines()
    assert lines[0] == "Error: Parameter errors:"
    assert "missing --type parameter" in r.stderr
    assert "Success" not in r.stdout


def test_required_associative_empty_value_is_rejected():
    r = run_cli("site", "create", "example.test", "--type=")
    assert r.returncode == 1, r.stdout
    assert r.stderr.splitlines()[0] == "Error: Parameter errors:"
    assert "missing --type parameter" in r.stderr


def test_required_associative_supplied_succeeds():
    r = run_cli("site", "create", "example.test", "--type=multi")
    assert r.returncode == 0, r.stderr
    assert "type: multi" in r.stdout
