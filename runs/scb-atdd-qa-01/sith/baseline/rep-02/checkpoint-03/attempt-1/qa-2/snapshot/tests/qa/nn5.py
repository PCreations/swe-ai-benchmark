import sys
x = None
if len(sys.argv) > 1:
    x = 5
if x is not None:
    print(x)
    x.bit_length()
if (y := x) is not None:
    y
def f(z=None):
    if z is not None:
        return z
    return 0
f("a")
r = f("a")
def g():
    t = None
    for i in range(3):
        t = i
    if t is not None:
        t
if x is not None and x > 2:
    x
if not x is None:
    x
if None is not x:
    x
