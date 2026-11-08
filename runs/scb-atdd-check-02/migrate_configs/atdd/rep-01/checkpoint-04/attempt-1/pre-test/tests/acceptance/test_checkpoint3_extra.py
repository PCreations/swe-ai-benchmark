import json

from test_checkpoint3 import dump, run_inh, ws  # noqa: F401


def test_filter_value_containing_dot(ws):
    rules = ws.rules({"r": {"type": "pattern_replace", "key_pattern": "hosts[?name=a.example.com].port", "value": 1}})
    f = ws.write("c.json", dump({"hosts": [{"name": "a.example.com", "port": 0}, {"name": "b", "port": 0}]}))
    r = run_inh(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {"hosts": [{"name": "a.example.com", "port": 1}, {"name": "b", "port": 0}]}


def test_negative_index(ws):
    rules = ws.rules({"r": {"type": "replace_value", "key": "xs[-1]", "value": 9}})
    f = ws.write("c.json", dump({"xs": [1, 2, 3]}))
    r = run_inh(rules, ws.dir)
    assert r.returncode == 0, r.stderr
    assert json.loads(f.read_text()) == {"xs": [1, 2, 9]}


def test_three_file_cycle(ws):
    inh = ws.inheritance({"json": {"pattern": "extends"}})
    rules = ws.rules({})
    ws.write("a.json", dump({"extends": "b.json"}))
    ws.write("b.json", dump({"extends": "c.json"}))
    ws.write("c.json", dump({"extends": "a.json"}))
    r = run_inh(rules, ws.dir, inh)
    assert r.returncode == 1
    assert "Error: circular dependency detected: a.json -> b.json -> c.json -> a.json" in r.stderr
    assert r.stdout == ""
