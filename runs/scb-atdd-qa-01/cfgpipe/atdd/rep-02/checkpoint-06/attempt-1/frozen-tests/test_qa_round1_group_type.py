"""QA round 1 (checkpoint 3): a group must not define a string-valued `type`.

Spec section 3: "A group must not define a string-valued `type` field for
itself ... Violations are schema validation failures that halt before
resolution."  An object that contains object-valued child entries (parameter
declarations or sub-groups) is a group; if it also carries a string `type`
the schema is invalid.  The program previously treated such an object as a
parameter and failed with "unresolved parameters: server" (or even succeeded
when the object also had a `default`).
"""
import pytest


def assert_schema_failure(res, path):
    assert res.returncode != 0, res.stdout
    assert res.stdout.strip() == "", f"stdout must be empty on failure: {res.stdout!r}"
    err = res.stderr
    assert path in err, err
    # The error must describe the group/type problem, not a resolution failure.
    assert "unresolved" not in err.lower(), err
    low = err.lower()
    assert "group" in low or "type" in low, err


def test_group_with_type_field_is_rejected(run):
    schema = {
        "server": {
            "type": "string",
            "host": {"type": "string", "default": "localhost"},
        }
    }
    res = run(schema)
    assert_schema_failure(res, "server")


def test_group_with_type_and_default_is_rejected_not_resolved(run):
    schema = {
        "server": {
            "type": "string",
            "default": "x",
            "host": {"type": "string", "default": "localhost"},
        }
    }
    res = run(schema)
    assert_schema_failure(res, "server")


def test_nested_group_with_type_field_reports_full_path(run):
    schema = {
        "db": {
            "connection": {
                "type": "integer",
                "port": {"type": "port", "default": "5432"},
            }
        }
    }
    res = run(schema)
    assert_schema_failure(res, "db.connection")


def test_group_with_type_and_subgroup_is_rejected(run):
    schema = {
        "app": {
            "type": "string",
            "limits": {"max": {"type": "integer", "default": "10"}},
        }
    }
    res = run(schema)
    assert_schema_failure(res, "app")
