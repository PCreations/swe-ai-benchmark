"""Acceptance tests for checkpoint 2: tracking output files via `track` globs."""

import pytest

from test_execute import assert_error, assert_run_shape


def _ok(r):
    assert r.status == 201, (r.status, r.payload)
    assert "application/json" in r.content_type
    b = r.json()
    assert_run_shape(b)
    return b


# ---------- success paths ----------


def test_track_simple_file(client):
    b = _ok(
        client.execute(
            {
                "command": 'echo "Hello tracked files" > test.txt',
                "env": {},
                "files": {},
                "stdin": [],
                "timeout": 10,
                "track": ["*.txt"],
            }
        )
    )
    assert b["exit_code"] == 0
    assert b["timed_out"] is False
    assert b["files"] == {"test.txt": "Hello tracked files\n"}


def test_track_multiple_globs_with_overlap_deduplicated(client):
    b = _ok(
        client.execute(
            {
                "command": "sh -c \"mkdir -p out && printf 'a\\n' > a.txt && printf 'b\\n' > out/b.txt\"",
                "track": ["*.txt", "out/*.txt", "**/*.txt"],
            }
        )
    )
    assert b["exit_code"] == 0
    assert b["files"] == {"a.txt": "a\n", "out/b.txt": "b\n"}


def test_track_no_matches_gives_empty_object(client):
    b = _ok(client.execute({"command": "true", "track": ["*.doesnotexist"]}))
    assert b["files"] == {}


def test_files_omitted_when_track_absent(client):
    b = _ok(client.execute({"command": "echo hi > out.txt"}))
    assert "files" not in b


def test_files_omitted_when_track_empty(client):
    b = _ok(client.execute({"command": "echo hi > out.txt", "track": []}))
    assert "files" not in b


def test_track_only_matching_files(client):
    b = _ok(
        client.execute(
            {
                "command": "printf one > one.txt; printf two > two.log; printf three > three.md",
                "track": ["*.txt", "*.md"],
            }
        )
    )
    assert b["files"] == {"one.txt": "one", "three.md": "three"}


def test_track_nested_path_relative_keys(client):
    b = _ok(
        client.execute(
            {
                "command": "mkdir -p nested/deep && printf 'log\\n' > nested/deep/out.log",
                "track": ["nested/deep/*.log"],
            }
        )
    )
    assert b["files"] == {"nested/deep/out.log": "log\n"}


def test_track_recursive_double_star(client):
    b = _ok(
        client.execute(
            {
                "command": "mkdir -p x/y/z && printf 1 > x/a.log && printf 2 > x/y/z/b.log && printf 3 > x/c.txt",
                "track": ["x/**/*.log"],
            }
        )
    )
    files = b["files"]
    assert files.get("x/y/z/b.log") == "2"
    assert "x/c.txt" not in files
    assert set(files) <= {"x/a.log", "x/y/z/b.log"}


def test_track_content_preserved_exactly(client):
    content = "line1\nline2\n  spaced\ttab\n\nend"
    b = _ok(
        client.execute(
            {
                "command": "cat > result.txt",
                "stdin": content,
                "track": ["result.txt"],
            }
        )
    )
    assert b["files"] == {"result.txt": content}


def test_track_literal_filename(client):
    b = _ok(client.execute({"command": "printf data > report.csv", "track": ["report.csv"]}))
    assert b["files"] == {"report.csv": "data"}


def test_track_question_mark_and_class_globs(client):
    b = _ok(
        client.execute(
            {
                "command": "printf 1 > f1.txt; printf 2 > f2.txt; printf 3 > f10.txt; printf a > ga.dat; printf b > gb.dat",
                "track": ["f?.txt", "g[a].dat"],
            }
        )
    )
    assert b["files"] == {"f1.txt": "1", "f2.txt": "2", "ga.dat": "a"}


def test_track_directories_are_not_reported_as_files(client):
    b = _ok(
        client.execute(
            {
                "command": "mkdir -p somedir && printf x > plain",
                "track": ["*"],
            }
        )
    )
    assert "somedir" not in b["files"]
    assert b["files"].get("plain") == "x"


def test_track_after_nonzero_exit(client):
    b = _ok(
        client.execute(
            {
                "command": "printf partial > out.txt; exit 4",
                "track": ["*.txt"],
            }
        )
    )
    assert b["exit_code"] == 4
    assert b["files"] == {"out.txt": "partial"}


def test_track_after_timeout(client):
    b = _ok(
        client.execute(
            {
                "command": "printf early > early.txt; sleep 5",
                "timeout": 1,
                "track": ["*.txt"],
            },
            timeout=30,
        )
    )
    assert b["timed_out"] is True
    assert b["exit_code"] == -1
    assert b["files"] == {"early.txt": "early"}


def test_track_sees_modified_input_file(client):
    b = _ok(
        client.execute(
            {
                "command": "printf ' world' >> greeting.txt",
                "files": {"greeting.txt": "hello"},
                "track": ["greeting.txt"],
            }
        )
    )
    assert b["files"] == {"greeting.txt": "hello world"}


def test_track_does_not_leak_between_runs(client):
    b1 = _ok(client.execute({"command": "printf x > leak_marker.txt", "track": ["*.txt"]}))
    assert b1["files"] == {"leak_marker.txt": "x"}
    b2 = _ok(client.execute({"command": "true", "track": ["*.txt"]}))
    assert b2["files"] == {}


def test_track_with_null_is_treated_as_absent_or_rejected(client):
    r = client.execute({"command": "echo hi", "track": None})
    if r.status == 201:
        assert "files" not in r.json()
    else:
        assert_error(r)


# ---------- errors ----------


@pytest.mark.parametrize(
    "track",
    [
        "*.txt",
        {"a": "*.txt"},
        5,
        [1, 2],
        ["*.txt", None],
        ["/etc/*"],
        ["../*"],
        ["sub/../../*"],
    ],
    ids=[
        "string-not-array",
        "object-not-array",
        "int-not-array",
        "array-of-ints",
        "array-with-null",
        "absolute-pattern",
        "parent-escape",
        "nested-parent-escape",
    ],
)
def test_invalid_track(client, track):
    assert_error(client.execute({"command": "true", "track": track}))


def test_invalid_track_does_not_count_as_run(fresh_client):
    assert_error(fresh_client.execute({"command": "true", "track": 5}))
    assert fresh_client.stats().json()["ran"] == 0
