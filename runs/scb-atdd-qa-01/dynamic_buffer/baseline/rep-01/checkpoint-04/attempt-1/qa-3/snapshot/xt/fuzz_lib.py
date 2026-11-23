import os, sys, random, shutil, subprocess, json, importlib
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
W = os.path.join(ROOT, "xt", "fz")


def fam(name, a, b):
    def f(vals):
        out = []; s = "low"
        for v in vals:
            if name == "plain2":
                s = "high" if v >= a else "low"
            elif name == "hyst2":
                if s == "low" and v >= a: s = "high"
                elif s == "high" and v <= b: s = "low"
            elif name == "hyst2s":
                if s == "low" and v > a: s = "high"
                elif s == "high" and v < b: s = "low"
            elif name == "plain3":
                s = "high" if v >= a else ("mid" if v >= b else "low")
            out.append(s)
        return out
    return f

def write(p, ids, vals, bands=None):
    with open(p, "w") as f:
        f.write("id,value" + (",band" if bands else "") + "\n")
        for k, (i, v) in enumerate(zip(ids, vals)):
            f.write("%d,%d%s\n" % (i, v, ("," + bands[k]) if bands else ""))
