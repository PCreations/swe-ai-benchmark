"""QA round 1 (checkpoint 3): empty groups and groups carrying a `type` field."""


def assert_failure(r):
    assert r.returncode != 0, r.stdout
    assert r.stdout.strip() == ""
    assert r.stderr.strip() != ""


# ---------- empty group ----------

def test_empty_group_appears_as_empty_object_in_output(run):
    # A group with no entries is still a group; the output mirrors the
    # group hierarchy, so it must appear as an empty nested object.
    schema = {
        "empty": {},
        "name": {"type": "string", "default": "x"},
    }
    r = run(schema)
    assert r.returncode == 0, r.stderr
    assert r.json() == {"empty": {}, "name": "x"}


def test_nested_empty_group_preserved(run):
    schema = {
        "outer": {
            "empty": {},
            "port": {"type": "port", "default": "80"},
        },
    }
    r = run(schema)
    assert r.returncode == 0, r.stderr
    assert r.json() == {"outer": {"empty": {}, "port": "80"}}


# ---------- group defining a string-valued `type` ----------

def test_group_with_type_field_is_schema_error(run):
    # `server` contains a child parameter declaration (so it is a group), but
    # also defines a string-valued `type` for itself: schema validation failure.
    schema = {
        "server": {
            "type": "string",
            "host": {"type": "string", "default": "localhost"},
        },
    }
    r = run(schema)
    assert_failure(r)
    err = r.stderr.lower()
    assert "server" in err
    assert "group" in err or "type" in err
    assert "unresolved" not in err


def test_nested_group_with_type_field_is_schema_error(run):
    schema = {
        "app": {
            "db": {
                "type": "integer",
                "default": "1",
                "port": {"type": "port", "default": "5432"},
            },
        },
    }
    r = run(schema)
    assert_failure(r)
    err = r.stderr.lower()
    assert "app.db" in err
    assert "group" in err or "type" in err
