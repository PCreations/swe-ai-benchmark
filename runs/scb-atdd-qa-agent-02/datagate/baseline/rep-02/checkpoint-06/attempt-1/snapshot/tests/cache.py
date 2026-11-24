import sys, os, subprocess
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import datagate as dg

calls = []
content = {"v": b"a,b\n1,x\n"}

def fake_fetch(s):
    calls.append(s)
    if content["v"] is None:
        raise dg.ApiError(404, "Source unreachable: down")
    return content["v"]

dg.fetch = fake_fetch
src = "http://h/a.csv"
P = lambda **kw: {"source": [src], **{k: v for k, v in kw.items()}}

r1 = dg.convert(P())
r2 = dg.convert(P())
assert r1 == r2 and len(calls) == 1, calls
ds = dg.dataset_id(src)

# force re-ingests and replaces
content["v"] = b"a,b\n2,y\n"
assert dg.convert(P(force=[""])) == r1 and len(calls) == 2
assert dg.get_dataset(ds)["rows"] == [[2, "y"]]
# cached afterwards
dg.convert(P()); assert len(calls) == 2

# duplicate force -> 400
try:
    dg.convert(P(force=["", "1"])); assert False
except dg.ApiError as e:
    assert e.status == 400

# valued force -> 400, nothing fetched
for v in ("true", "1", "yes", "on", "ignored"):
    n = len(calls)
    try:
        dg.convert(P(force=[v])); assert False
    except dg.ApiError as e:
        assert e.status == 400
    assert len(calls) == n

# forced failure keeps prior dataset
content["v"] = None
try:
    dg.convert(P(force=[""])); assert False
except dg.ApiError as e:
    assert e.status == 404
assert dg.get_dataset(ds)["rows"] == [[2, "y"]]
content["v"] = b"<html></html>"
try:
    dg.convert(P(force=[""])); assert False
except dg.ApiError as e:
    assert e.status == 400
assert dg.get_dataset(ds)["rows"] == [[2, "y"]]
# cache still hits after failure
n = len(calls); dg.convert(P()); assert len(calls) == n

# disabled cache: always re-fetch
dg.CACHE_ENABLED = False
content["v"] = b"a,b\n3,z\n"
n = len(calls)
dg.convert(P()); dg.convert(P())
assert len(calls) == n + 2
assert dg.get_dataset(ds)["rows"] == [[3, "z"]]

# env parsing
for v in ("1", "TRUE", "Yes", "on"):
    assert dg.parse_bool_env("X", v, None) is True
for v in ("0", "False", "NO", "Off"):
    assert dg.parse_bool_env("X", v, None) is False
for v in ("", "maybe", "2"):
    try:
        dg.parse_bool_env("X", v, None); assert False
    except ValueError:
        pass
p = subprocess.run([sys.executable, "datagate.py", "start", "--port", "0"], env={**os.environ, "CACHE_ENABLED": "bogus"},
                   capture_output=True, text=True, timeout=10,
                   cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
assert p.returncode != 0 and "CACHE_ENABLED" in p.stderr, (p.returncode, p.stderr)
print("cache tests OK")
