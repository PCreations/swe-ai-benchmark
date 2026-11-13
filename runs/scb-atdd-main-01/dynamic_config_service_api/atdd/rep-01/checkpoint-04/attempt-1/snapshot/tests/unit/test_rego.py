import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import rego  # noqa: E402


def run(src, input_doc, data=None):
    c = rego.compile_bundle({"m.rego": src}, data or {})
    return rego.evaluate_entrypoints(c, ["guardrails"], ["deny", "warn"], input_doc, time.monotonic() + 1)


def test_partial_sets_iteration_and_builtins():
    src = """package guardrails
import future.keywords.in
default limit := 3
deny[v] {
  some n
  m := input.items[n]
  m.size > limit
  v := {"id": sprintf("big_%v", [n]), "path": concat("/", ["", "items", n])}
}
warn contains v if {
  some x in input.tags
  startswith(x, "tmp")
  v := {"id": "tmp", "x": x}
}
"""
    out = run(src, {"items": {"a": {"size": 5}, "b": {"size": 1}}, "tags": ["tmp1", "prod"]})
    assert out["deny"] == [{"id": "big_a", "path": "/items/a"}]
    assert out["warn"] == [{"id": "tmp", "x": "tmp1"}]


def test_not_and_data_and_functions():
    src = """package guardrails
needs_tls { input.env == data.c.env }
double(x) = y { y := x * 2 }
deny[v] { needs_tls; not input.tls; v := {"id": "tls", "n": double(2)} }
warn = []
"""
    assert run(src, {"env": "prod"}, {"c": {"env": "prod"}})["deny"] == [{"id": "tls", "n": 4}]
    assert run(src, {"env": "prod", "tls": True}, {"c": {"env": "prod"}})["deny"] == []


@pytest.mark.parametrize("src", [
    "package guardrails\ndeny[v] { v := http.send({}) }\nwarn = []\n",
    "package guardrails\ndeny[v] { (( }\n",
    "nopackage",
])
def test_invalid(src):
    with pytest.raises(rego.RegoError):
        rego.compile_bundle({"m.rego": src}, {})


def test_timeout():
    src = """package guardrails
warn = []
nums := [i | some i in [1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20]]
deny[v] { some a, b, c, d, e; nums[a]; nums[b]; nums[c]; nums[d]; nums[e]; false; v := 1 }
"""
    c = rego.compile_bundle({"m.rego": src}, {})
    with pytest.raises(rego.EvalTimeout):
        rego.evaluate_entrypoints(c, ["guardrails"], ["deny", "warn"], {}, time.monotonic() + 0.1)
