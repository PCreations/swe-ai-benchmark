def f(x):
    if x is not None:
        return x
f(None)
f(1)

def g(flag):
    v = None
    if flag:
        v = "a"
    if v is not None:
        v
    if not v is None:
        v
    if not (v is None):
        v
    if v != None:
        v
    if None is not v:
        v
    if v is None:
        return
    else:
        v

def h(a=None, b=2):
    if a is not None:
        return a.upper()
h("s")

class C:
    def __init__(self):
        self.x = None
    def set(self):
        self.x = 5
    def get(self):
        if self.x is not None:
            return self.x

def k(flag):
    r = 1 if flag else None
    if r is None:
        r = 2
    r
    if flag and r is not None:
        r

def outer(z=None):
    if z is not None:
        def inner():
            return z
    return z
outer(3)
def p(flag):
    m = None
    if flag:
        m = 1.5
    elif flag is None:
        m = "q"
    if m is not None:
        print(m)
