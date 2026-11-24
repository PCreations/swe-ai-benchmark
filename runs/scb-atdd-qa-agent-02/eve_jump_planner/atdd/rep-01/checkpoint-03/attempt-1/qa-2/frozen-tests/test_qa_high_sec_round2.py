"""QA round 2 feedback for high-sec destinations (checkpoint 3).

Team decision recorded by QA: when several high-sec gate routes of equal
(minimum) length exist, they are ranked by their system names sorted
alphabetically (the first name of the sorted list decides, then the next,
...), *not* by taking the alphabetically first neighbour at each hop.
"""
from collections import deque

import pytest

from test_high_sec import (JITA, check_hs_route, lines, plan,  # noqa: F401
                           sde_map)
from test_qa_high_sec_round1 import KOR_AZOR, N5Y, S_U8A4

NAGUTON_GO = ("GO: Naguton (0.3) -> Sayartchen (0.8) -> Teshi (0.9) -> "
              "Ashab (0.9) -> Amarr (1.0) -> Kor-Azor Prime (0.9)")

COVRYN_GO = (
    "GO: Covryn (0.4) -> Stacmon (0.6) -> Aidart (0.6) -> Cistuvaert (1.0) "
    "-> Alentene (0.9) -> Merolles (0.9) -> Tar (0.8) -> Pakhshi (0.8) -> "
    "Synchelle (0.9) -> Kassigainen (0.9) -> Hatakani (0.9) -> Sivala (0.6) "
    "-> Uedama (0.5) -> Juunigaishi (0.6) -> Anttiri (0.7) -> "
    "Sirppala (0.9) -> Urlen (1.0) -> Perimeter (1.0) -> Jita (0.9)")


def best_hs_path(m, a, b):
    """Independent oracle: all shortest HS gate paths a->b, pick the one
    whose alphabetically sorted list of names is smallest."""
    a, b = m.by_name[a], m.by_name[b]

    def bfs(src):
        d = {src: 0}
        q = deque([src])
        while q:
            u = q.popleft()
            for v in m.adj[u]:
                if m.is_hs(v) and v not in d:
                    d[v] = d[u] + 1
                    q.append(v)
        return d

    da, db = bfs(a), bfs(b)
    n = da[b]
    res = []

    def rec(p):
        u = p[-1]
        if u == b:
            res.append([m.name[x] for x in p])
            return
        for v in m.adj[u]:
            if (m.is_hs(v) and da.get(v) == len(p)
                    and db.get(v) == n - len(p)):
                rec(p + [v])

    rec([a])
    return min(res, key=sorted), len(res)


def final_go(out):
    gos = [l for l in out if l.startswith("GO: ")]
    assert gos, out
    return gos[-1]


def test_oracle_matches_team_decision(sde_map):
    p, n = best_hs_path(sde_map, "Naguton", "Kor-Azor Prime")
    assert n == 2
    assert p == ["Naguton", "Sayartchen", "Teshi", "Ashab", "Amarr",
                 "Kor-Azor Prime"]
    p, n = best_hs_path(sde_map, "Covryn", "Jita")
    assert n == 3
    assert p[12:17] == ["Uedama", "Juunigaishi", "Anttiri", "Sirppala",
                        "Urlen"]


def test_n5y_kor_azor_equal_gate_routes_sorted_names(sde_map):
    proc = plan(N5Y, KOR_AZOR, "--max-extra-gates", "3")
    assert proc.returncode == 0, proc.stderr
    out = lines(proc)
    legs, names = check_hs_route(sde_map, N5Y, KOR_AZOR, out)
    assert final_go(out) == NAGUTON_GO
    assert names == best_hs_path(sde_map, "Naguton", "Kor-Azor Prime")[0]


@pytest.mark.parametrize("extra", [
    ("--max-extra-gates", "20"),
    ("--cloak", "--max-extra-gates", "20"),
], ids=["extra20_plain", "extra20_cloak"])
def test_s_u8a4_jita_range5_equal_gate_routes_sorted_names(sde_map, extra):
    proc = plan(S_U8A4, JITA, "--range", "5", *extra)
    assert proc.returncode == 0, proc.stderr
    out = lines(proc)
    legs, names = check_hs_route(sde_map, S_U8A4, JITA, out, rng=5,
                                 gates=18)
    assert final_go(out) == COVRYN_GO
    assert names == best_hs_path(sde_map, "Covryn", "Jita")[0]
    assert "Haatomo" not in names
