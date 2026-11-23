from conftest import run_cli


def test_missing_required_associative():
    r = run_cli("site", "update", "mysite")
    assert r.returncode == 1
    assert r.stderr.splitlines()[0] == "Error: Parameter errors:"
    assert "missing --title parameter" in r.stderr


def test_empty_required_associative_counts_as_missing():
    r = run_cli("site", "update", "mysite", "--title=")
    assert r.returncode == 1
    assert "missing --title parameter" in r.stderr


def test_multiple_parameter_errors_collected():
    r = run_cli("site", "update", "mysite", "--zzqaaa")
    assert r.returncode == 1
    lines = r.stderr.splitlines()
    assert lines[0] == "Error: Parameter errors:"
    assert any("missing --title parameter" in l for l in lines)
    assert any("unknown --zzqaaa parameter" in l for l in lines)


def test_generic_keyed_field_accepted():
    r = run_cli("site", "update", "mysite", "--title=T", "--owner=bob")
    assert r.returncode == 0, r.stderr
    assert "owner=bob" in r.stdout


def test_optional_default_applied():
    # QA round 1: `site create` requires --type, so the optional-default check
    # uses `site list`, whose --format is optional.
    r = run_cli("site", "list")
    assert r.returncode == 0, r.stderr
    assert "format: table" in r.stdout


def test_repeating_positional_accepts_many():
    # QA round 1: site delete prompts; without --yes a blank answer cancels.
    r = run_cli("site", "delete", "a", "b", "c", "--yes")
    assert r.returncode == 0, r.stderr
    for n in ("a", "b", "c"):
        assert f"'{n}'" in r.stdout


def test_repeating_positional_still_required():
    r = run_cli("site", "delete")
    assert r.returncode == 1
    assert r.stdout.startswith("usage: appctl site delete")


def test_no_prefix_sets_flag_false():
    r = run_cli("site", "create", "mysite", "--type=single", "--no-force")
    assert r.returncode == 0, r.stderr


def test_alias_dispatches_without_synonym_suggestion():
    a = run_cli("site", "ls")
    b = run_cli("site", "list")
    assert a.returncode == 0, a.stderr
    assert a.stdout == b.stdout
    assert "Did you mean" not in a.stderr


def test_synonym_suggestion_for_registered_command():
    r = run_cli("site", "new")
    assert r.returncode == 1
    lines = r.stderr.splitlines()
    assert lines[0] == (
        "Error: 'new' is not a registered subcommand of 'site'. "
        "See 'appctl help site' for available subcommands."
    )
    assert lines[1] == "Did you mean 'create'?"


def test_synonym_not_suggested_when_target_not_registered():
    # 'rm' -> 'delete' synonym exists, but 'cli' has no 'delete' subcommand.
    r = run_cli("cli", "rm")
    assert r.returncode == 1
    assert "Did you mean 'delete'?" not in r.stderr


def test_global_flag_accepted_after_command_in_default_mode():
    r = run_cli("site", "create", "mysite", "--type=single", "--url=example.test")
    assert r.returncode == 0, r.stderr


def test_strict_mode_treats_global_after_positional_as_command_arg():
    r = run_cli("site", "create", "mysite", "--url=example.test",
                env_extra={"APPCTL_STRICT_ARGS_MODE": "1"})
    assert r.returncode == 1
    assert "unknown --url parameter" in r.stderr


def test_strict_mode_allows_global_before_first_positional():
    r = run_cli("--url=example.test", "site", "create", "mysite", "--type=single",
                env_extra={"APPCTL_STRICT_ARGS_MODE": "1"})
    assert r.returncode == 0, r.stderr


def test_subcommand_help_lists_sorted_subcommands():
    r = run_cli("help", "site")
    assert r.returncode == 0
    names = []
    for line in r.stdout.splitlines():
        parts = line.split()
        if line.startswith("  ") and parts and parts[0] in ("create", "delete", "list", "update"):
            names.append(parts[0])
    assert names == sorted(names, key=str.lower) and len(names) == 4
