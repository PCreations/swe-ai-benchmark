"""Additional acceptance tests: strict args mode, aliases, synonyms, defaults."""

SUB_ERR = ("Error: '{0}' is not a registered subcommand of '{1}'. "
           "See 'appctl help {1}' for available subcommands.")


def test_global_flag_after_command_accepted_by_default(run):
    r = run("site", "create", "mysite", "--type=blog", "--no-color")
    assert r.returncode == 0, r.stderr


def test_strict_mode_treats_global_after_positional_as_command_arg(run):
    r = run("site", "create", "mysite", "--type=blog", "--no-color",
            env_extra={"APPCTL_STRICT_ARGS_MODE": "1"})
    assert r.returncode == 1
    assert "Error: Parameter errors:" in r.stderr
    assert "unknown --no-color parameter" in r.stderr


def test_strict_mode_allows_global_before_first_positional(run):
    r = run("--no-color", "site", "create", "mysite", "--type=blog",
            env_extra={"APPCTL_STRICT_ARGS_MODE": "1"})
    assert r.returncode == 0, r.stderr


def test_alias_dispatches_without_synonym_suggestion(run):
    alias = run("site", "new", "mysite", "--type=blog")
    canon = run("site", "create", "mysite", "--type=blog")
    assert alias.returncode == 0
    assert alias.stdout == canon.stdout
    assert "Did you mean" not in alias.stderr


def test_synonym_suggestion_for_registered_command(run):
    r = run("site", "remove", "x")
    assert r.returncode == 1
    lines = r.stderr.strip().splitlines()
    idx = lines.index(SUB_ERR.format("remove", "site"))
    assert lines[idx + 1] == "Did you mean 'delete'?"


def test_defaults_applied_and_negated_flag(run):
    # `--type` is a required keyed parameter of `site create` (see
    # test_required_associative.py); defaults are checked on optional ones.
    a = run("site", "create", "mysite", "--type=blog")
    b = run("site", "create", "mysite", "--type=blog", "--no-public")
    c = run("site", "create", "mysite", "--type=shop")
    assert a.returncode == b.returncode == c.returncode == 0
    assert "blog" in a.stdout and "public" in a.stdout
    assert "private" in b.stdout
    assert "shop" in c.stdout


def test_unknown_parameter_did_you_mean(run):
    r = run("site", "create", "mysite", "--tpye=x")
    assert r.returncode == 1
    assert "Error: Parameter errors:" in r.stderr
    assert "unknown --tpye parameter" in r.stderr
    assert "Did you mean '--type'?" in r.stderr


def test_generic_field_accepts_any_key(run):
    r = run("site", "list", "--owner=bob")
    assert r.returncode == 0, r.stderr
    assert "owner=bob" in r.stdout


def test_repeating_positional_accepts_many(run):
    # --yes: a cancelled confirmation exits 1 (QA round 1), which is not
    # what this test is about.
    r = run("site", "delete", "a", "b", "c", "--yes")
    assert r.returncode == 0, r.stderr
    assert "Too many" not in r.stderr
