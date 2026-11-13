import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from hauling import fmt_m3, parse_yaml, plan_trips  # noqa: E402


def test_parse_config_with_comments_and_quoted_keys():
    text = """\
ships:
  "My Ship":   # a comment
    type: Freighter
    align: 2.5 # seconds
    cargo_size: 1000
times:
  dock: 5
"""
    assert parse_yaml(text) == {
        "ships": {"My Ship": {"type": "Freighter", "align": 2.5, "cargo_size": 1000}},
        "times": {"dock": 5},
    }


def test_parse_manifest_lists():
    text = """\
start_cargo: null
waypoints:
  - name: A I - Station
    cargo: 10.5
  - name: B
    cargo: ~
"""
    assert parse_yaml(text) == {
        "start_cargo": None,
        "waypoints": [{"name": "A I - Station", "cargo": 10.5},
                      {"name": "B", "cargo": None}],
    }
    assert parse_yaml("start_cargo: 5\nwaypoints: []\n") == {"start_cargo": 5, "waypoints": []}


def test_trips_prioritise_waypoints():
    trips = plan_trips("S", "E", 12500, [("W", 2500)], 5000)
    assert trips == [[("S", 2500), ("W", 2500)], [("S", 5000)], [("S", 5000)]]


def test_no_cargo_no_trips():
    assert plan_trips("S", "E", 0, [("W", 0)], 5000) == []


def test_fmt_m3():
    assert fmt_m3(1234.5) == "1,234.50 m3"
