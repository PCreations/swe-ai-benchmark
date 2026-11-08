import json


def test_toml_rename_keeps_position_and_comment(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules({"ren": {"type": "rename_key", "old_key": "db.hostname", "new_key": "db.host"}})
    f = write("c.toml", '[db]\nhostname = "localhost"  # main\nport = 5432\n')
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert f.read_text() == '[db]\nhost = "localhost"  # main\nport = 5432\n'


def test_yaml_comments_preserved(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules({"r": {"type": "replace_value", "key": "a.b", "value": 2}})
    f = write("c.yaml", "# header\na:\n  b: 1  # inline\n  c: x\n")
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert f.read_text() == "# header\na:\n  b: 2  # inline\n  c: x\n"


def test_ini_comments_preserved(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules({"r": {"type": "replace_value", "key": "s.k", "value": True}})
    f = write("c.ini", "; top\n[s]\n# note\nk = no\nother: 1\n")
    r = run(rules, configs)
    assert r.returncode == 0, r.stderr
    assert f.read_text() == "; top\n[s]\n# note\nk = true\nother: 1\n"


def test_broken_file_aborts_before_any_write(run, workspace):
    _, configs, write, write_rules = workspace
    rules = write_rules({"r": {"type": "replace_value", "key": "x", "value": 2}})
    good = write("a.json", '{"x": 1}')
    write("z.json", "{bad")
    r = run(rules, configs)
    assert r.returncode == 1
    assert r.stdout == ""
    assert json.loads(good.read_text()) == {"x": 1}
