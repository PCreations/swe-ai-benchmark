import re

TOP = ["cli", "help", "site", "user"]


def _listing_lines(text, names):
    found = []
    for line in text.splitlines():
        m = re.match(r"^(\s*)(\S+)(\s{2,})(\S.*)$", line)
        if m and m.group(2) in names:
            found.append((m.group(2), len(m.group(1)) + len(m.group(2)) + len(m.group(3))))
    return found


# ---- help / no args ----

def test_no_args_lists_top_level_sorted_and_aligned(appctl):
    r = appctl()
    assert r.returncode == 0
    entries = _listing_lines(r.stdout, TOP)
    names = [n for n, _ in entries]
    assert names == sorted(TOP, key=str.lower)
    assert len({col for _, col in entries}) == 1, "descriptions must be column aligned"


def test_help_site_lists_subcommands_sorted(appctl):
    r = appctl("help", "site")
    assert r.returncode == 0
    names = [n for n, _ in _listing_lines(r.stdout, ["create", "delete"])]
    assert names == ["create", "delete"]


def test_parent_without_handler_prints_usage_with_subcommands(appctl):
    r = appctl("site")
    out = r.stdout + r.stderr
    assert "usage" in out.lower()
    assert "create" in out and "delete" in out


def test_command_help_flag_rewritten_to_help(appctl):
    a = appctl("site", "create", "--help")
    b = appctl("help", "site", "create")
    assert b.returncode == 0
    assert a.returncode == b.returncode
    assert a.stdout == b.stdout
    assert "<site-name>" in b.stdout


def test_version_flag_rewritten_to_cli_version(appctl):
    a = appctl("--version")
    b = appctl("cli", "version")
    assert b.returncode == 0
    assert b.stdout.strip() != ""
    assert a.returncode == 0
    assert a.stdout == b.stdout


# ---- unrecognized commands ----

def test_unknown_top_level_without_suggestion(appctl):
    r = appctl("zzzqqq")
    assert r.returncode == 1
    assert r.stderr.strip() == (
        "Error: 'zzzqqq' is not a registered appctl command. "
        "See 'appctl help' for available commands."
    )
    assert "Did you mean" not in r.stderr


def test_unknown_top_level_with_suggestion(appctl):
    r = appctl("sitee")
    assert r.returncode == 1
    lines = r.stderr.strip().splitlines()
    assert lines[0] == (
        "Error: 'sitee' is not a registered appctl command. "
        "See 'appctl help' for available commands."
    )
    assert lines[1] == "Did you mean 'site'?"


def test_unknown_subcommand_with_suggestion(appctl):
    r = appctl("site", "creat", "foo")
    assert r.returncode == 1
    lines = r.stderr.strip().splitlines()
    assert lines[0] == (
        "Error: 'creat' is not a registered subcommand of 'site'. "
        "See 'appctl help site' for available subcommands."
    )
    assert lines[1] == "Did you mean 'create'?"


def test_unknown_subcommand_without_suggestion(appctl):
    r = appctl("site", "xyzzyq")
    assert r.returncode == 1
    assert r.stderr.strip() == (
        "Error: 'xyzzyq' is not a registered subcommand of 'site'. "
        "See 'appctl help site' for available subcommands."
    )


def test_synonym_suggestion(appctl):
    r = appctl("site", "new", "foo")
    assert r.returncode == 1
    lines = r.stderr.strip().splitlines()
    assert lines[0].startswith("Error: 'new' is not a registered subcommand of 'site'.")
    assert lines[1] == "Did you mean 'create'?"


def test_alias_dispatches_without_synonym_suggestion(appctl):
    r = appctl("site", "add", "foo")
    assert r.returncode == 0, r.stderr
    assert "Did you mean" not in r.stderr
    assert "Success: Created site 'foo' (type: standard)." in r.stdout


def test_suggestion_is_deterministic(appctl):
    results = [appctl("sitee") for _ in range(3)]
    assert all(r.returncode == 1 for r in results)
    assert all("Did you mean 'site'?" in r.stderr for r in results)
    assert len({r.stderr for r in results}) == 1


# ---- argument handling ----

def test_default_applied_for_optional_arg(appctl):
    r = appctl("site", "create", "foo")
    assert r.returncode == 0, r.stderr
    assert "Success: Created site 'foo' (type: standard)." in r.stdout


def test_keyed_param_and_flag_accepted(appctl):
    r = appctl("site", "create", "foo", "--type=blog", "--force")
    assert r.returncode == 0, r.stderr
    assert "Success: Created site 'foo' (type: blog)." in r.stdout


def test_no_prefix_boolean_accepted(appctl):
    r = appctl("site", "create", "foo", "--no-force")
    assert r.returncode == 0, r.stderr


def test_missing_positional_prints_usage(appctl):
    r = appctl("site", "create")
    assert r.returncode == 1
    assert "usage: appctl site create <site-name>" in r.stdout


def test_too_many_positionals(appctl):
    r = appctl("site", "create", "foo", "bar")
    assert r.returncode == 1
    assert "Error: Too many positional arguments: bar" in r.stderr


def test_repeating_positional_accepts_many(appctl):
    r = appctl("site", "delete", "a", "b", "c")
    assert r.returncode == 0, r.stderr
    for n in "abc":
        assert f"Success: Deleted site '{n}'." in r.stdout


def test_missing_required_associative(appctl):
    r = appctl("user", "create", "bob")
    assert r.returncode == 1
    assert "Error: Parameter errors:" in r.stderr
    assert "missing --email parameter" in r.stderr


def test_empty_required_associative_is_missing(appctl):
    r = appctl("user", "create", "bob", "--email=")
    assert r.returncode == 1
    assert "missing --email parameter" in r.stderr


def test_required_associative_present(appctl):
    r = appctl("user", "create", "bob", "--email=b@example.com")
    assert r.returncode == 0, r.stderr
    assert "Success: Created user 'bob' (b@example.com)." in r.stdout


def test_unknown_associative_no_suggestion(appctl):
    r = appctl("site", "create", "foo", "--zzqqx=1")
    assert r.returncode == 1
    assert "Error: Parameter errors:" in r.stderr
    assert "unknown --zzqqx parameter" in r.stderr
    assert "Did you mean" not in r.stderr


def test_unknown_associative_with_suggestion(appctl):
    r = appctl("site", "create", "foo", "--tpye=blog")
    assert r.returncode == 1
    assert "unknown --tpye parameter" in r.stderr
    assert "Did you mean" in r.stderr and "type" in r.stderr.split("Did you mean", 1)[1]


def test_multiple_param_errors_on_separate_lines(appctl):
    r = appctl("user", "create", "bob", "--emial=x")
    assert r.returncode == 1
    lines = r.stderr.splitlines()
    assert lines[0].startswith("Error: Parameter errors:")
    rest = lines[1:]
    assert any("unknown --emial parameter" in l for l in rest)
    assert any("missing --email parameter" in l for l in rest)
    assert not any("unknown --emial" in l and "missing --email" in l for l in rest)


# ---- strict args mode ----

def test_global_flag_after_positional_allowed_by_default(appctl):
    r = appctl("site", "create", "foo", "--quiet")
    assert r.returncode == 0, r.stderr


def test_global_flag_before_positional_allowed_in_strict_mode(appctl):
    r = appctl("--quiet", "site", "create", "foo", env_extra={"APPCTL_STRICT_ARGS_MODE": "1"})
    assert r.returncode == 0, r.stderr


def test_global_flag_after_positional_rejected_in_strict_mode(appctl):
    r = appctl("site", "create", "foo", "--quiet", env_extra={"APPCTL_STRICT_ARGS_MODE": "1"})
    assert r.returncode == 1
    assert "unknown --quiet parameter" in r.stderr
