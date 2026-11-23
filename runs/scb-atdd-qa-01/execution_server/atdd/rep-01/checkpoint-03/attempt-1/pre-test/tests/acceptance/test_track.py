"""Checkpoint 2: optional `track` globs return output file contents in `files`."""
import pytest

from test_execute import _assert_error, _assert_run_shape


def _ok(client, payload, timeout=30):
    status, _, body = client.execute(payload, timeout=timeout)
    assert status == 201, (status, body)
    _assert_run_shape(body)
    return body


# ---------------- presence / absence ----------------


def test_files_omitted_when_track_absent(client):
    body = _ok(client, {"command": "printf x > a.txt"})
    assert "files" not in body


def test_files_omitted_when_track_empty(client):
    body = _ok(client, {"command": "printf x > a.txt", "track": []})
    assert "files" not in body


# ---------------- spec examples ----------------


def test_example_track_simple_file(client):
    body = _ok(
        client,
        {
            "command": 'echo "Hello tracked files" > test.txt',
            "env": {},
            "files": {},
            "stdin": [],
            "timeout": 10,
            "track": ["*.txt"],
        },
    )
    assert body["stdout"] == ""
    assert body["stderr"] == ""
    assert body["exit_code"] == 0
    assert body["timed_out"] is False
    assert body["files"] == {"test.txt": "Hello tracked files\n"}


def test_example_multiple_globs_with_overlap(client):
    body = _ok(
        client,
        {
            "command": "sh -c \"mkdir -p out && printf 'a\\n' > a.txt && printf 'b\\n' > out/b.txt\"",
            "track": ["*.txt", "out/*.txt", "**/*.txt"],
        },
    )
    assert body["exit_code"] == 0
    assert body["files"] == {"a.txt": "a\n", "out/b.txt": "b\n"}


def test_example_no_matches(client):
    body = _ok(client, {"command": "true", "track": ["*.doesnotexist"]})
    assert body["exit_code"] == 0
    assert body["files"] == {}


# ---------------- glob semantics ----------------


def test_single_star_does_not_cross_directories(client):
    body = _ok(
        client,
        {
            "command": "mkdir -p sub && printf top > top.txt && printf deep > sub/deep.txt",
            "track": ["*.txt"],
        },
    )
    assert body["files"] == {"top.txt": "top"}


def test_double_star_matches_nested_files(client):
    body = _ok(
        client,
        {
            "command": "mkdir -p a/b/c && printf one > a/one.log && printf three > a/b/c/three.log "
            "&& printf no > a/b/skip.txt",
            "track": ["**/*.log"],
        },
    )
    assert body["files"] == {"a/one.log": "one", "a/b/c/three.log": "three"}


def test_exact_path_pattern(client):
    body = _ok(
        client,
        {
            "command": "mkdir -p nested && printf hi > nested/out.log && printf no > other.log",
            "track": ["nested/out.log"],
        },
    )
    assert body["files"] == {"nested/out.log": "hi"}


def test_question_mark_and_character_class(client):
    body = _ok(
        client,
        {
            "command": "printf 1 > f1.dat; printf 2 > f2.dat; printf x > fx.dat; printf 10 > f10.dat",
            "track": ["f[0-9].dat", "f?.none"],
        },
    )
    assert body["files"] == {"f1.dat": "1", "f2.dat": "2"}


def test_directories_are_not_included(client):
    body = _ok(
        client,
        {
            "command": "mkdir -p out && printf c > out/c.txt && printf r > root.txt",
            "track": ["*"],
        },
    )
    assert body["files"] == {"root.txt": "r"}


def test_input_files_are_trackable(client):
    body = _ok(
        client,
        {
            "command": "cat in.txt > out.txt && printf more >> in.txt",
            "files": {"in.txt": "data"},
            "track": ["*.txt"],
        },
    )
    assert body["files"] == {"in.txt": "datamore", "out.txt": "data"}


def test_multiline_and_utf8_contents(client):
    body = _ok(
        client,
        {
            "command": "printf 'line1\\nl\\303\\251ne2\\n' > r.md",
            "track": ["r.md"],
        },
    )
    assert body["files"] == {"r.md": "line1\nléne2\n"}


def test_empty_file_is_included(client):
    body = _ok(client, {"command": ": > empty.out", "track": ["*.out"]})
    assert body["files"] == {"empty.out": ""}


def test_tracking_does_not_leak_between_runs(client):
    _ok(client, {"command": "printf first > leak.txt", "track": ["*.txt"]})
    body = _ok(client, {"command": "true", "track": ["*.txt"]})
    assert body["files"] == {}


# ---------------- tracked after failure / timeout ----------------


def test_files_tracked_after_nonzero_exit(client):
    body = _ok(
        client,
        {"command": "printf partial > result.txt; exit 7", "track": ["result.txt"]},
    )
    assert body["exit_code"] == 7
    assert body["files"] == {"result.txt": "partial"}


def test_files_tracked_after_timeout(client):
    body = _ok(
        client,
        {
            "command": "printf before > progress.txt; sleep 30",
            "timeout": 1,
            "track": ["*.txt"],
        },
        timeout=40,
    )
    assert body["timed_out"] is True
    assert body["files"] == {"progress.txt": "before"}


# ---------------- validation ----------------


@pytest.mark.parametrize(
    "track",
    [
        "*.txt",
        {"a": "*.txt"},
        42,
        [1],
        ["*.txt", None],
        [["*.txt"]],
        ["/etc/*"],
        ["../*"],
        ["sub/../../*"],
    ],
    ids=[
        "string-not-array",
        "object",
        "number",
        "array-of-number",
        "array-with-null",
        "nested-array",
        "absolute-path",
        "parent-escape",
        "nested-parent-escape",
    ],
)
def test_invalid_track_is_client_error(client, track):
    status, hdrs, body = client.execute({"command": "true", "track": track})
    _assert_error(status, hdrs, body)
