import sys
c = len(sys.argv) > 1
a = [1] if c else None
b = {"k": 1} if c else None
t = (1, 2) if c else None
s = {1} if c else None
f = f"x{c}" if c else None
by = b"x" if c else None
lc = [i for i in range(3)] if c else None
def fn(): pass
fo = fn if c else None
la = (lambda: 1) if c else None
cl = int if c else None
fl = 1.5 if c else None
bo = True if c else None
cx = 1j if c else None
ob = object() if c else None
o2 = c or None
o3 = None or 5
for v in "a b t s f by lc fo la cl fl bo cx ob o2 o3".split():
    pass
if a is not None:
    a
if b is not None:
    b
if t is not None:
    t
if s is not None:
    s
if f is not None:
    f
if by is not None:
    by
if lc is not None:
    lc
if fo is not None:
    fo
if la is not None:
    la
if cl is not None:
    cl
if fl is not None:
    fl
if bo is not None:
    bo
if cx is not None:
    cx
if ob is not None:
    ob
if o2 is not None:
    o2
if o3 is not None:
    o3
