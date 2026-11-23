import pytest
from conftest import run, run_all, generate, write_jsonl, write_csv, write_json

def v_every4(n):
    return [{"data": f"X{i+1}", "id": i+1, "segment": i//4+1} for i in range(n)]
def v_marker_prefix(n):
    out=[];seg=1
    for i in range(n):
        d = f"R{i+1}" if i%5==4 else f"X{i+1}"
        if d.startswith("R"): seg+=1
        out.append({"data": d, "id": i+1, "segment": seg})
    return out
def v_toggle_on_gap(n):
    out=[];seg=1;ids=[];x=0
    for i in range(n):
        x += 10 if i%4==3 else 1
        if i and x-ids[-1]>5: seg+=1
        ids.append(x); out.append({"data": f"X{i+1}", "id": x, "segment": seg})
    return out
def v_id_threshold(n):
    out=[];seg=1
    for i in range(n):
        idv = (i*7)%13
        if i and (idv>=10) : seg+=1
        out.append({"data": f"X{i+1}", "id": idv, "segment": seg})
    return out
V={"every4":v_every4,"prefix":v_marker_prefix,"gap":v_toggle_on_gap,"thr":v_id_threshold}

@pytest.mark.parametrize("lang", ["python", "cpp"])
@pytest.mark.parametrize("fmt", ["jsonl", "json"])
@pytest.mark.parametrize("v", list(V))
@pytest.mark.parametrize("reuse", [False, True])
def test_probe(tmp_path, lang, fmt, v, reuse):
    if lang=="python" and reuse: pytest.skip()
    rows_out = V[v](24); rows=[{k:r[k] for k in ("data","id")} for r in rows_out]
    s = tmp_path/"s"; s.mkdir()
    w = write_jsonl if fmt=="jsonl" else write_json
    w(s/f"input.{fmt}", rows[:12]); w(s/f"output.{fmt}", rows_out[:12])
    data = tmp_path/f"d.{fmt}"; w(data, rows)
    o = tmp_path/"g"; o.mkdir(); generate("dyna", s, o, lang)
    full = run_all(lang, o, "dyna", str(data), buffer=4)
    assert [r["segment"] for r in full] == [r["segment"] for r in rows_out]
    cache = tmp_path/"c"
    parts = run(lang, o, "dyna", [(str(data), k) for k in (3,4,1,6)]+[(str(data), -1)], buffer=2, cache_dir=cache, reuse=reuse)
    got=[r for p in parts for r in p]
    assert got == full
