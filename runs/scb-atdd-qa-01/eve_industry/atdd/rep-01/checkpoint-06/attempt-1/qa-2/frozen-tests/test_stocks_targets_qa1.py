"""QA round 1 (checkpoint 6) acceptance tests for `plan --build-all --stocks --targets`.

QA reported for scenario ion_siege_real (exact inputs not provided) a mismatch on the
`Crystallite Alloy` row and on the `Datacore - Plasma Physics` end_amount. The scenario
is reconstructed with the specification's stocks/targets files plus datacores in stock,
and checked against amounts derivable from the specification: intermediate leftovers
are produced minus consumed, and stocked datacores end at start minus what invention used.
"""
from test_plan import read_text_lines
from test_stocks_targets import STOCKS, TARGETS, MAT_HEADER, plan_with_stock

ION_SIEGE = "Ion Siege Blaster II 10 None x1"
CRYSTALLITE_CONSUMERS = {"Crystalline Carbonide Reaction Formula", "Photonic Metamaterials Reaction Formula"}


def _rows(out):
    lines = read_text_lines(out / "materials.csv")
    assert lines[0] == MAT_HEADER
    return {l.split(",")[0]: l.split(",")[1:] for l in lines[1:]}


def _jobs(out):
    return [j.split(",") for j in read_text_lines(out / "jobs.csv")[1:]]


def test_ion_siege_with_stocks_crystallite_alloy_bookkeeping(tmp_path):
    out = plan_with_stock(tmp_path, build=ION_SIEGE, stocks=STOCKS, targets=TARGETS)
    jobs = _jobs(out)
    made = sum(200 * int(r) * int(c) for n, r, _, c in jobs if n == "Crystallite Alloy Reaction Formula")
    consumed = sum(100 * int(r) * int(c) for n, r, _, c in jobs if n in CRYSTALLITE_CONSUMERS)
    assert made > 0 and 0 <= made - consumed < 200
    # QA round 2: the expected output has no Crystallite Alloy row in this scenario family,
    # even where the naive count would leave half a run (see test_stocks_targets_qa2.py).
    assert "Crystallite Alloy" not in _rows(out)


def test_ion_siege_stocked_datacores_end_amount(tmp_path):
    (tmp_path / "plain").mkdir()
    plain = plan_with_stock(tmp_path / "plain", build=ION_SIEGE, stocks=STOCKS, targets=TARGETS)
    used = int(_rows(plain)["Datacore - Plasma Physics"][0])
    assert used > 0
    (tmp_path / "stocked").mkdir()
    out = plan_with_stock(tmp_path / "stocked", build=ION_SIEGE,
                          stocks=STOCKS + ["Datacore - Plasma Physics 100"], targets=TARGETS)
    assert _rows(out)["Datacore - Plasma Physics"] == ["0", "0.0", "100", str(100 - used)]


def test_ion_siege_with_stocks_is_deterministic(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a = plan_with_stock(tmp_path / "a", build=ION_SIEGE, stocks=STOCKS, targets=TARGETS)
    b = plan_with_stock(tmp_path / "b", build=ION_SIEGE, stocks=STOCKS, targets=TARGETS)
    for name in ("materials.csv", "jobs.csv"):
        assert (a / name).read_text(encoding="utf-8") == (b / name).read_text(encoding="utf-8")
