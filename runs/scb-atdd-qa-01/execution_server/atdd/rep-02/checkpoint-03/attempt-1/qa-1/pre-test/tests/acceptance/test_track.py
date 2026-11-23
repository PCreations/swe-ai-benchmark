"""Checkpoint 2: optional `track` globs returning output file contents."""
import re
import uuid

import pytest

CODE_RE = re.compile(r"^[A-Z][A-Z0-9]*(_[A-Z0-9]+)*$")


def _assert_ok(status, hdrs, body):
    assert status == 201, (status, body)
    assert "application/json" in (hdrs.get("Content-Type") or "")
    assert isinstance(body, dict)
    for key in ("id", "stdout", "stderr", "exit_code", "duration", "timed_out"):
        assert key in body, key
    assert uuid.UUID(body["id"]).version == 4


def _assert_client_error(status, hdrs, body):
    assert 400 <= status < 500, (status, body)
    assert "application/json" in (hdrs.get("Content-Type") or "")
    assert isinstance(body, dict)
    assert isinstance(body.get("error"), str) and body["error"]
    assert isinstance(body.get("code"), str) and CODE_RE.match(body["code"]), body.get("code")


def test_track_simple_file(server):
    status, hdrs, body = server.execute(
        {
            "command": 'echo "Hello tracked files" > test.txt',
            "env": {},
            "files": {},
            "stdin": [],
            "timeout": 10,
            "track": ["*.txt"],
        }
    )
    _assert_ok(status, hdrs, body)
    assert body["exit_code"] == 0
    assert body["timed_out"] is False
    assert body["stdout"] == ""
    assert body["files"] == {"test.txt": "Hello tracked files\n"}


def test_track_multiple_globs_with_overlap(server):
    status, hdrs, body = server.execute(
        {
            "command": "sh -c \"mkdir -p out && printf 'a\\n' > a.txt && printf 'b\\n' > out/b.txt\"",
            "track": ["*.txt", "out/*.txt", "**/*.txt"],
        }
    )
    _assert_ok(status, hdrs, body)
    assert body["exit_code"] == 0
    assert body["files"] == {"a.txt": "a\n", "out/b.txt": "b\n"}


def test_track_no_matches_gives_empty_object(server):
    status, hdrs, body = server.execute({"command": "true", "track": ["*.doesnotexist"]})
    _assert_ok(status, hdrs, body)
    assert body["files"] == {}


def test_files_omitted_when_track_absent(server):
    status, hdrs, body = server.execute({"command": "echo x > out.txt"})
    _assert_ok(status, hdrs, body)
    assert "files" not in body


def test_files_omitted_when_track_empty(server):
    status, hdrs, body = server.execute({"command": "echo x > out.txt", "track": []})
    _assert_ok(status, hdrs, body)
    assert "files" not in body


def test_track_only_matching_files_returned(server):
    status, hdrs, body = server.execute(
        {
            "command": "printf one > keep.log; printf two > skip.txt",
            "track": ["*.log"],
        }
    )
    _assert_ok(status, hdrs, body)
    assert body["files"] == {"keep.log": "one"}


def test_track_nested_path_with_explicit_dir(server):
    status, hdrs, body = server.execute(
        {
            "command": "mkdir -p a/b && printf deep > a/b/c.out && printf top > top.out",
            "track": ["a/b/*.out"],
        }
    )
    _assert_ok(status, hdrs, body)
    assert body["files"] == {"a/b/c.out": "deep"}


def test_track_recursive_glob_finds_nested(server):
    status, hdrs, body = server.execute(
        {
            "command": "mkdir -p x/y/z && printf n1 > x/one.dat && printf n2 > x/y/z/two.dat",
            "track": ["**/*.dat"],
        }
    )
    _assert_ok(status, hdrs, body)
    assert body["files"].get("x/one.dat") == "n1"
    assert body["files"].get("x/y/z/two.dat") == "n2"
    assert set(body["files"]) <= {"x/one.dat", "x/y/z/two.dat"}


def test_track_exact_filename(server):
    status, hdrs, body = server.execute(
        {"command": "printf 'result=42\\n' > result.txt; printf other > other.txt",
         "track": ["result.txt"]}
    )
    _assert_ok(status, hdrs, body)
    assert body["files"] == {"result.txt": "result=42\n"}


def test_track_reads_contents_after_command(server):
    status, hdrs, body = server.execute(
        {
            "command": "printf ' modified' >> input.txt",
            "files": {"input.txt": "original"},
            "track": ["input.txt"],
        }
    )
    _assert_ok(status, hdrs, body)
    assert body["files"] == {"input.txt": "original modified"}


def test_track_includes_seeded_input_files(server):
    status, hdrs, body = server.execute(
        {
            "command": "true",
            "files": {"data/seed.cfg": "k=v\n"},
            "track": ["data/*.cfg"],
        }
    )
    _assert_ok(status, hdrs, body)
    assert body["files"] == {"data/seed.cfg": "k=v\n"}


def test_track_on_failing_command(server):
    status, hdrs, body = server.execute(
        {"command": "printf partial > err.log; exit 3", "track": ["*.log"]}
    )
    _assert_ok(status, hdrs, body)
    assert body["exit_code"] == 3
    assert body["files"] == {"err.log": "partial"}


def test_track_on_timed_out_command(server):
    status, hdrs, body = server.execute(
        {"command": "printf before > progress.txt; sleep 30", "timeout": 1, "track": ["*.txt"]},
        timeout=45,
    )
    _assert_ok(status, hdrs, body)
    assert body["timed_out"] is True
    assert body["files"] == {"progress.txt": "before"}


def test_track_multiline_and_unicode_content(server):
    status, hdrs, body = server.execute(
        {
            "command": "printf 'l1\\nl2\\n' > m.txt",
            "files": {"u.txt": "héllo ✓"},
            "track": ["*.txt"],
        }
    )
    _assert_ok(status, hdrs, body)
    assert body["files"] == {"m.txt": "l1\nl2\n", "u.txt": "héllo ✓"}


def test_track_empty_file(server):
    status, hdrs, body = server.execute({"command": ": > empty.txt", "track": ["*.txt"]})
    _assert_ok(status, hdrs, body)
    assert body["files"] == {"empty.txt": ""}


def test_track_question_mark_and_class_globs(server):
    status, hdrs, body = server.execute(
        {
            "command": "printf 1 > f1.txt; printf 2 > f2.txt; printf 3 > f3.txt; printf x > f10.txt",
            "track": ["f[12].txt", "f?.nomatch"],
        }
    )
    _assert_ok(status, hdrs, body)
    assert body["files"] == {"f1.txt": "1", "f2.txt": "2"}


@pytest.mark.parametrize(
    "track",
    [
        "*.txt",
        {"a": "*.txt"},
        42,
        [1],
        ["*.txt", None],
        [["*.txt"]],
    ],
    ids=["string", "object", "number", "int_item", "null_item", "nested_list"],
)
def test_invalid_track_type_rejected(server, track):
    status, hdrs, body = server.execute({"command": "true", "track": track})
    _assert_client_error(status, hdrs, body)


@pytest.mark.parametrize(
    "pattern",
    ["/etc/*", "../*", "a/../../*"],
    ids=["absolute", "parent", "escaping"],
)
def test_track_pattern_escaping_workdir_rejected(server, pattern):
    status, hdrs, body = server.execute({"command": "true", "track": [pattern]})
    _assert_client_error(status, hdrs, body)


def test_invalid_track_does_not_break_server(server):
    status, hdrs, body = server.execute({"command": "true", "track": "nope"})
    _assert_client_error(status, hdrs, body)
    status, hdrs, body = server.execute({"command": "printf ok > r.txt", "track": ["r.txt"]})
    _assert_ok(status, hdrs, body)
    assert body["files"] == {"r.txt": "ok"}
