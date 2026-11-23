"""QA round 1: required associative (keyed) arguments of `site create`.

`site create` declares `--type=<type>` as a required keyed parameter. Per the
spec, all required associative arguments must be present with non-empty
values; otherwise the command must not run and the tool prints
`Error: Parameter errors:` followed by `missing --<key> parameter` on STDERR,
exiting with code 1.
"""


def _assert_missing_type(r):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "Success" not in r.stdout
    lines = [l.strip() for l in r.stderr.splitlines()]
    hdr = next(i for i, l in enumerate(lines) if l == "Error: Parameter errors:")
    assert "missing --type parameter" in lines[hdr + 1:]


def test_required_associative_missing_error(run):
    _assert_missing_type(run("site", "create", "example.test"))


def test_required_associative_empty_value_is_rejected(run):
    _assert_missing_type(run("site", "create", "example.test", "--type="))


def test_required_associative_missing_with_other_options(run):
    _assert_missing_type(
        run("site", "create", "example.test", "--title=Hello", "--no-public"))


def test_required_associative_present_succeeds(run):
    r = run("site", "create", "example.test", "--type=shop")
    assert r.returncode == 0, r.stderr
    assert "shop" in r.stdout
