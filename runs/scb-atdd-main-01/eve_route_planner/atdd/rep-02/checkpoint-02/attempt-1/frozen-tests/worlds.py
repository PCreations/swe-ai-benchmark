"""Synthetic universes used by the manifest-mode acceptance tests."""
from conftest import build_sde, link


def chain_world(path):
    """Linear high-sec chain Origa - Pell - Quen - Rist, one station each."""
    systems = [
        (30000101, "Origa", 0.9),
        (30000102, "Pell", 0.8),
        (30000103, "Quen", 0.7),
        (30000104, "Rist", 0.6),
    ]
    gates = {}
    link(gates, "Origa", "Pell", (20, 0, 0), (0, 0, 0))
    link(gates, "Pell", "Quen", (0, 15, 0), (0, 0, 0))
    link(gates, "Quen", "Rist", (10, 10, 0), (0, 0, 0))
    stations = [
        (60000101, "Origa", "Origa I - Home Station", (0, 0, 0)),
        (60000102, "Pell", "Pell II - Trade Post", (5, 0, 0)),
        (60000103, "Quen", "Quen III - Storage", (0, 5, 0)),
        (60000104, "Rist", "Rist IV - Depot", (0, 0, 5)),
    ]
    return build_sde(path, systems, gates, stations)


def lowsec_shortcut_world(path, with_highsec_detour=True):
    """Amber -> Lowe (0.3) -> Dusk is short; Amber -> Cedar -> Cove -> Dusk is
    a longer all high-sec detour (optional)."""
    systems = [
        (30000201, "Amber", 0.9),
        (30000202, "Lowe", 0.3),
        (30000205, "Dusk", 0.8),
    ]
    if with_highsec_detour:
        systems += [(30000203, "Cedar", 0.7), (30000204, "Cove", 0.6)]
    gates = {}
    link(gates, "Amber", "Lowe", (1, 0, 0), (0, 0, 0))
    link(gates, "Lowe", "Dusk", (2, 0, 0), (0, 0, 0))
    if with_highsec_detour:
        link(gates, "Amber", "Cedar", (0, 60, 0), (0, 0, 0))
        link(gates, "Cedar", "Cove", (60, 0, 0), (0, 0, 0))
        link(gates, "Cove", "Dusk", (60, 0, 0), (1, 1, 0))
    stations = [
        (60000201, "Amber", "Amber I - Port", (0, 0, 0)),
        (60000205, "Dusk", "Dusk I - Port", (0, 0, 1)),
    ]
    return build_sde(path, systems, gates, stations)
