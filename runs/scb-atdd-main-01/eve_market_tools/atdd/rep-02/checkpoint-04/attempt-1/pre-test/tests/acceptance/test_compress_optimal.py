"""POST /v1/compress -- optimality on a two-target mix (brute-force checked)."""

import itertools
import math

import pytest

from conftest import JITA_STATION, JITA_SYSTEM, order
from test_compress import _material_prices, _start, compress

C_VELD, C_SCORD, C_COND_SCORD = 62516, 62520, 62521
# per 100-unit portion: Veldspar 400 Trit; Scordite 150 Trit + 99 Pye;
# Condensed Scordite 158 Trit + 103 Pye.  Volumes 0.001 / 0.0015 / 0.0015 m3.
YIELDS = {C_VELD: {34: 400}, C_SCORD: {34: 150, 35: 99}, C_COND_SCORD: {34: 158, 35: 103}}
BOOK = {C_VELD: [(10.0, 1500)], C_SCORD: [(20.0, 400), (24.0, 2000)],
        C_COND_SCORD: [(21.5, 800)]}
VOLUME = {C_VELD: 0.001, C_SCORD: 0.0015, C_COND_SCORD: 0.0015}


@pytest.fixture(scope="module")
def mix_server():
    J, JS = JITA_STATION, JITA_SYSTEM
    rows, oid = [], 1
    for tid, levels in BOOK.items():
        for price, vol in levels:
            rows.append(order(oid, tid, price, vol, False, J, JS))
            oid += 1
    srv = _start(rows + _material_prices(100))
    try:
        yield srv
    finally:
        srv.stop()


def _brute(targets, cost_per_m3, collateral):
    def cost(tid, n):
        units, total = n * 100, 0.0
        for price, vol in BOOK[tid]:
            take = min(units, vol)
            total += take * price * (1 + collateral) + take * VOLUME[tid] * cost_per_m3
            units -= take
        return total

    tids = list(BOOK)
    ranges = [range(sum(v for _, v in BOOK[t]) // 100 + 1) for t in tids]
    best = None
    for ns in itertools.product(*ranges):
        ok = all(
            sum(math.floor(n * YIELDS[t].get(m, 0) * 0.9063) for t, n in zip(tids, ns)) >= q
            for m, q in targets.items()
        )
        if ok:
            c = sum(cost(t, n) for t, n in zip(tids, ns))
            best = c if best is None else min(best, c)
    return best


@pytest.mark.parametrize("trit,pye", [(4000, 500), (2500, 1200), (6000, 300)])
def test_mix_is_cost_optimal(mix_server, trit, pye):
    status, body = compress(
        mix_server, {"Tritanium": trit, "Pyerite": pye}, cost_per_m3=100.0, collateral=0.01
    )
    assert status == 200, body
    assert body["yields"]["Tritanium"]["actual"] >= trit
    assert body["yields"]["Pyerite"]["actual"] >= pye
    expected = _brute({34: trit, 35: pye}, 100.0, 0.01)
    assert body["total"] == pytest.approx(expected, abs=0.02)
    assert body["total"] == pytest.approx(
        body["items"] + body["shipping"] + body["collateral_tax"], abs=0.02
    )
