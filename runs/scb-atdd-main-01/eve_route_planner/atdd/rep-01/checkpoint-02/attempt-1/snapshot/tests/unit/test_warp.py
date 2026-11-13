import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from hauling import AU_IN_M, Ship, fmt_time  # noqa: E402


def ship(**kw):
    args = dict(align=3, top_speed=250, warp_speed=5, dock_time=5, gate_time=1)
    args.update(kw)
    return Ship(**args)


def test_short_warp_2au_at_5():
    assert abs(ship().warp_time(2 * AU_IN_M) - 18.233) < 0.01


def test_long_warp_100au_at_half():
    assert abs(ship(warp_speed=0.5).warp_time(100 * AU_IN_M) - 366.06) < 0.01


def test_zero_distance_is_free():
    assert ship().warp_time(0) == 0.0


def test_align_ceiled():
    assert ship(align=2.1).align == 3.0 and ship(align=3).align == 3.0


def test_fmt_time():
    assert fmt_time(0) == "00:00"
    assert fmt_time(60) == "00:01"
    assert fmt_time(60.01) == "00:02"
    assert fmt_time(80179.06) == "22:17"
