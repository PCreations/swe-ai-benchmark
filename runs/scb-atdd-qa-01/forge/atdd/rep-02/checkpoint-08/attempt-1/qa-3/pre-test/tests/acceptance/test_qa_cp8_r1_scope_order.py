"""Checkpoint 8, QA round 1: "invalid scope precedes bad subcommand [tag-update]".

The spec says `--scope` value validation applies to *all* commands and that an
unrecognized value is a `validation_error`. The program short-circuits
`tag update` with `unknown_command` before validating `--scope`, so an invalid
scope combined with the unsupported `tag update` subcommand reports
`unknown_command` instead of `validation_error`.
"""
import pytest

from conftest import assert_error
from test_module_tag import MISSING_UUID, make_module, make_tag, make_unit, ok, run


@pytest.mark.parametrize("args", [
    ("tag", "update"),
    ("tag", "update", MISSING_UUID),
    ("tag", "update", MISSING_UUID, "--key", "k"),
])
@pytest.mark.parametrize("scope_flag", [("--scope", "galaxy"), ("--scope=galaxy",)])
def test_invalid_scope_precedes_tag_update(forge, args, scope_flag):
    body = assert_error(run(forge, *scope_flag, *args), "validation_error")
    assert body["revision"] == "1.0", body


def test_invalid_scope_precedes_tag_update_at_negotiated_revision(forge):
    r = run(forge, "tag", "update", MISSING_UUID, "--scope", "System", "--revision", "1.2")
    body = assert_error(r, "validation_error")
    assert body["revision"] == "1.2", body


def test_invalid_scope_on_tag_update_leaves_tag_untouched(forge):
    unit = make_unit(forge)
    module = make_module(forge, unit["uuid"])
    tag = make_tag(forge, module["uuid"], "env", "prod")
    assert_error(run(forge, "--scope", "galaxy", "tag", "update", tag["uuid"]),
                 "validation_error")
    assert ok(run(forge, "tag", "get", tag["uuid"])) == tag


def test_valid_scope_tag_update_still_unknown_command(forge):
    # Guard: with a recognized scope, tag update keeps its earlier behaviour.
    for scope in ("project", "system"):
        assert_error(run(forge, "--scope", scope, "tag", "update", MISSING_UUID),
                     "unknown_command")
