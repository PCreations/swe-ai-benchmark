from conftest import generate, make_sample, run_module, write_file
from test_native_targets import BUILDERS
from test_stateful import _rows
from test_qa_cp3_round1 import _TOGGLE_SAMPLE, _toggle_ref
def test_p(tmp_path):
    si=_TOGGLE_SAMPLE
    so=[{"state":r["state"],"id":r["id"],"value":r["value"]} for r in _toggle_ref(si)]
    s=make_sample(tmp_path/"s","csv",si,_rows(so))
    print((s/"output.csv").read_text()[:60])
    g=generate("dyna",s,tmp_path/"g","python")
    print([r["state"] for r in run_module("python",g,"dyna",s/"input.csv",work=tmp_path)])
    g2=generate("dyna",s,tmp_path/"g2","cpp")
    h=BUILDERS["cpp"](g2,"dyna",tmp_path)
    print([r["state"] for r in h.run(s/"input.csv")])
