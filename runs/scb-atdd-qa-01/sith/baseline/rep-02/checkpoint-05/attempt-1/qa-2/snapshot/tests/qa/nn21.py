import re, os, shutil
from re import match
m = re.match(r"a", "a")
if m is not None:
    m
p = re.compile("a")
pm = p.match("a")
if pm is not None:
    pm
e = os.environ.get("A")
if e is not None:
    e
w = shutil.which("ls")
if w is not None:
    w
mm = match("a", "a")
if mm is not None:
    mm
d: dict[str, int] = {}
dv = d.get("a")
if dv is not None:
    dv
lst = [1, 2]
nx = next(iter(lst), None)
if nx is not None:
    nx
gg = getattr(os, "x", None)
if m is not None:
    print(m.group(0))
