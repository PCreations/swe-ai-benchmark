"""QA round 1: ship materials bought in a plan must use packaged ship volume
(sde/ship_volumes.yaml, keyed by group name), like the recipe command does.

Bane (Lancer Dreadnought) consumes one Revelation (group Dreadnought ->
packaged volume 1,300,000 m3) per run.
"""
from test_plan import assert_jobs, assert_materials, mat_map, materials, plan

DREAD_PACKAGED = 1300000.0


def test_bane_ship_input_uses_packaged_volume(tmp_path):
    # 1 run x 10 jobs, ME/TE 0
    out = plan(tmp_path, "Bane 1 x10")
    assert_materials(out, {
        "Capital Antimatter Reactor Unit": (17000, 170000.0),
        "Capital Fusion Thruster": (9000, 90000.0),
        "Capital Linear Shield Emitter": (4000, 40000.0),
        "Capital Nanoelectrical Microprocessor": (15000, 150000.0),
        "Capital Radar Sensor Cluster": (9000, 90000.0),
        "Capital Tesseract Capacitor Unit": (15000, 150000.0),
        "Capital Tungsten Carbide Armor Plate": (4000, 40000.0),
        "Construction Blocks": (20000, 15000.0),
        "Morphite": (40000, 400.0),
        "R.A.M.- Starship Tech": (1000, 40.0),
        "Revelation": (10, 10 * DREAD_PACKAGED),
    })
    assert_jobs(out, [("Bane Blueprint", 1, 44.44, 10)])


def test_bane_single_run_revelation_volume(tmp_path):
    out = plan(tmp_path, "Bane 10")
    got = mat_map(materials(out))
    assert got["Revelation"][0] == 10
    assert got["Revelation"][1] == 10 * DREAD_PACKAGED, got["Revelation"]


def test_bane_invention_ship_input_uses_packaged_volume(tmp_path):
    out = plan(tmp_path, "Bane 1 None x10")
    assert_materials(out, {
        "Capital Antimatter Reactor Unit": (16660, 166600.0),
        "Capital Fusion Thruster": (8820, 88200.0),
        "Capital Linear Shield Emitter": (3920, 39200.0),
        "Capital Nanoelectrical Microprocessor": (14700, 147000.0),
        "Capital Radar Sensor Cluster": (8820, 88200.0),
        "Capital Tesseract Capacitor Unit": (14700, 147000.0),
        "Capital Tungsten Carbide Armor Plate": (3920, 39200.0),
        "Construction Blocks": (19600, 14700.0),
        "Datacore - Amarrian Starship Engineering": (3740, 374.0),
        "Datacore - High Energy Physics": (3740, 374.0),
        "Morphite": (39200, 392.0),
        "R.A.M.- Starship Tech": (980, 39.2),
        "Revelation": (10, 10 * DREAD_PACKAGED),
    })
    assert_jobs(out, [("Bane Blueprint", 1, 42.67, 10)])
