import random
from typing import Optional

def maybe() -> Optional[int]:
    return None

x = maybe()
w = x if x is not None else 2
ys = [v for v in [1, None] if v is not None]
z = None
for i in range(3):
    if random.random():
        z = "s"
if z is not None:
    z

def loop(items):
    for it in items:
        if it is None:
            continue
        it

loop([1, None])

class C:
    def m(self):
        return 1

def k(c: Optional[C] = None):
    if c is not None:
        c.m()
    if c is None:
        return
    c

a = None
if random.random():
    a = C()
if a is not None:
    a.m()
b = C() if random.random() else None
if b is not None and b.m():
    b
q = [None, "a"][1]
if q is not None:
    q
r = None
try:
    r = 3
except Exception:
    pass
if r is not None:
    r
s = random.choice([1, None])
if s is not None:
    s
s
