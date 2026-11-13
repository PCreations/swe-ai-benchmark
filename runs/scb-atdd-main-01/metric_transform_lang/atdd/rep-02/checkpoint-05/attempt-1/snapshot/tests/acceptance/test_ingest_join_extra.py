"""Extra checkpoint 4 tests: '_' chaining and nested YAML configs with mapping."""
import pytest

from test_ingest_join import WEB_ROWS, csv_text, ok, pipe, run, setup_web_pos, write


def test_chain_with_underscore(tmp_path):
    cfg = setup_web_pos(tmp_path)
    body = """
  join W with P on (W.item == P.item & W.location == P.location) type inner
    project { W.timestamp as timestamp, W.item as item, P.quantity as q }
  join _ with P on (_.item == P.item) type inner
    project { _.timestamp as timestamp, _.q as q }
  aggregate count(*) as n, sum(q) as s
"""
    # W1(apple Paris)->P1, W3(apple Lyon)->P3; each joined again to P1 and P3 (apples)
    assert ok(run(tmp_path, pipe(body), cfg)) == {"n": 4, "s": pytest.approx(16.0)}


def test_nested_yaml_mapping(tmp_path):
    w = write(tmp_path / "data" / "web" / "w.csv", csv_text(WEB_ROWS))
    p = write(tmp_path / "data" / "pos" / "p.csv", csv_text(
        ["2025-09-14T08:10:00Z,Paris,apple,1.4,3,zzz"],
        header="timestamp,location,item,price,qty,debug_col"))
    yaml_text = f"""# ingest
sources:
  - name: web
    inputs:
      - "{w}"
    schema: BaseSale
    precedence: 10
  - name: pos
    inputs: ["{p}"]
    schema: PosSale   # trailing comment
    precedence: 20
    mapping:
      rename: {{ qty: quantity }}
      defaults:
        unit: ea
      drop: [debug_col]
"""
    body = """
  join W with P on (W.item == P.item & W.location == P.location) type inner
    project { W.timestamp as timestamp, P.unit as unit, P.quantity as q }
  group_by('unit')
  aggregate sum(q) as s
"""
    out = ok(run(tmp_path, pipe(body), yaml_text, config_name="ingest.yml"))
    assert out == [{"unit": "ea", "s": pytest.approx(3.0)}]
