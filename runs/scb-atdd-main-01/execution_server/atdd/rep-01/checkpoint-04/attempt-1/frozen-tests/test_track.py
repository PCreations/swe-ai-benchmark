"""Acceptance tests for checkpoint 2: tracking output files via `track` globs."""
import uuid

import pytest

from test_execute import RESULT_KEYS, assert_error, is_json


def ok(server, body):
    status, headers, resp = server.execute(body)
    assert status == 201, (status, resp)
    assert is_json(headers)
    assert RESULT_KEYS <= set(resp)
    return resp


# ---------------------------------------------------------------- success


def test_track_simple_file(server):
    resp = ok(server, {
        "command": "echo \"Hello tracked files\" > test.txt",
        "env": {},
        "files": {},
        "stdin": [],
        "timeout": 10,
        "track": ["*.txt"],
    })
    assert resp["stdout"] == ""
    assert resp["stderr"] == ""
    assert resp["exit_code"] == 0
    assert resp["timed_out"] is False
    assert uuid.UUID(resp["id"]).version == 4
    assert resp["files"] == {"test.txt": "Hello tracked files\n"}


def test_multiple_globs_with_overlap_deduplicated(server):
    resp = ok(server, {
        "command": "sh -c \"mkdir -p out && printf 'a\\n' > a.txt && printf 'b\\n' > out/b.txt\"",
        "track": ["*.txt", "out/*.txt", "**/*.txt"],
    })
    assert resp["exit_code"] == 0
    assert resp["files"] == {"a.txt": "a\n", "out/b.txt": "b\n"}


def test_no_matches_gives_empty_files_object(server):
    resp = ok(server, {"command": "true", "track": ["*.doesnotexist"]})
    assert resp["exit_code"] == 0
    assert "files" in resp
    assert resp["files"] == {}


def test_files_omitted_when_track_absent(server):
    resp = ok(server, {"command": "echo hi > test.txt"})
    assert "files" not in resp


def test_files_omitted_when_track_empty(server):
    resp = ok(server, {"command": "echo hi > test.txt", "track": []})
    assert "files" not in resp


def test_single_star_does_not_cross_directories(server):
    resp = ok(server, {
        "command": "mkdir -p out && printf 'a' > a.txt && printf 'b' > out/b.txt",
        "track": ["*.txt"],
    })
    assert resp["files"] == {"a.txt": "a"}


def test_nested_path_keys_use_forward_slash(server):
    resp = ok(server, {
        "command": "mkdir -p out/deep && printf 'x' > out/deep/x.log && printf 'y' > out/y.log",
        "track": ["out/deep/*.log", "out/*.log"],
    })
    assert resp["files"] == {"out/deep/x.log": "x", "out/y.log": "y"}


def test_only_matching_extension_tracked(server):
    resp = ok(server, {
        "command": "printf 'keep' > keep.txt && printf 'skip' > skip.log",
        "track": ["*.txt"],
    })
    assert resp["files"] == {"keep.txt": "keep"}


def test_directories_matched_by_glob_are_not_included(server):
    resp = ok(server, {
        "command": "mkdir -p outdir && printf 'f' > file.txt",
        "track": ["*"],
    })
    assert resp["files"] == {"file.txt": "f"}


def test_tracks_input_files_from_request(server):
    resp = ok(server, {
        "command": "true",
        "files": {"input.txt": "provided\n"},
        "track": ["*.txt"],
    })
    assert resp["files"] == {"input.txt": "provided\n"}


def test_tracks_modified_input_file_contents_after_run(server):
    resp = ok(server, {
        "command": "printf 'changed' > data.txt",
        "files": {"data.txt": "original"},
        "track": ["data.txt"],
    })
    assert resp["files"] == {"data.txt": "changed"}


def test_literal_filename_pattern(server):
    resp = ok(server, {
        "command": "printf 'one' > one.txt && printf 'two' > two.txt",
        "track": ["two.txt"],
    })
    assert resp["files"] == {"two.txt": "two"}


def test_question_mark_and_bracket_globs(server):
    resp = ok(server, {
        "command": "printf 1 > f1.out && printf 2 > f2.out && printf 3 > f3.out && printf 10 > f10.out",
        "track": ["f[12].out", "f?0.out"],
    })
    assert resp["files"] == {"f1.out": "1", "f2.out": "2", "f10.out": "10"}


def test_multiline_content_preserved_exactly(server):
    resp = ok(server, {
        "command": "printf 'line1\\nline2\\n\\nline4' > multi.txt",
        "track": ["multi.txt"],
    })
    assert resp["files"] == {"multi.txt": "line1\nline2\n\nline4"}


def test_empty_file_tracked(server):
    resp = ok(server, {"command": ": > empty.txt", "track": ["*.txt"]})
    assert resp["files"] == {"empty.txt": ""}


def test_tracked_after_command_failure(server):
    resp = ok(server, {
        "command": "printf 'partial' > result.txt; exit 3",
        "track": ["*.txt"],
    })
    assert resp["exit_code"] == 3
    assert resp["timed_out"] is False
    assert resp["files"] == {"result.txt": "partial"}


def test_tracked_after_timeout(server):
    resp = ok(server, {
        "command": "printf 'before' > early.txt; sleep 10",
        "timeout": 1,
        "track": ["*.txt"],
    })
    assert resp["timed_out"] is True
    assert resp["files"] == {"early.txt": "before"}


def test_track_with_stdout_and_stdin(server):
    resp = ok(server, {
        "command": "cat > copy.txt && echo done",
        "stdin": ["hello", "world"],
        "track": ["copy.txt"],
    })
    assert resp["stdout"] == "done\n"
    assert resp["files"] == {"copy.txt": "hello\nworld\n"}


def test_working_directories_are_isolated_between_runs(server):
    ok(server, {"command": "printf 'first' > leftover.txt", "track": ["*.txt"]})
    resp = ok(server, {"command": "true", "track": ["*.txt"]})
    assert resp["files"] == {}


def test_track_run_counts_in_stats(server):
    ok(server, {"command": "printf x > x.txt", "track": ["*.txt"]})
    status, _, stats = server.stats()
    assert status == 200
    assert stats["ran"] == 1


# ---------------------------------------------------------------- errors


@pytest.mark.parametrize("track", ["*.txt", 5, {"a": "b"}, True])
def test_track_must_be_array(server, track):
    status, headers, body = server.execute({"command": "true", "track": track})
    assert_error(status, headers, body)


@pytest.mark.parametrize("track", [[1], [None], ["*.txt", 2], [["*.txt"]], [{"p": "*"}]])
def test_track_entries_must_be_strings(server, track):
    status, headers, body = server.execute({"command": "true", "track": track})
    assert_error(status, headers, body)


@pytest.mark.parametrize("pattern", ["/etc/*", "/tmp/*.txt"])
def test_absolute_track_pattern_rejected(server, pattern):
    status, headers, body = server.execute({"command": "true", "track": [pattern]})
    assert_error(status, headers, body)


@pytest.mark.parametrize("pattern", ["../*", "../../*.txt", "out/../../*"])
def test_track_pattern_escaping_workdir_rejected(server, pattern):
    status, headers, body = server.execute({"command": "true", "track": [pattern]})
    assert_error(status, headers, body)


def test_invalid_track_does_not_run_command_or_count(server):
    status, headers, body = server.execute({"command": "true", "track": "nope"})
    assert_error(status, headers, body)
    status, _, stats = server.stats()
    assert status == 200
    assert stats["ran"] == 0


def test_missing_command_with_track_still_rejected(server):
    status, headers, body = server.execute({"track": ["*.txt"]})
    assert_error(status, headers, body)
