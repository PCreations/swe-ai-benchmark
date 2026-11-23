class K:
    def m(self, a=None):
        if a is not None:
            a
    @staticmethod
    def s(b=None):
        if b is not None:
            b
    @classmethod
    def c(cls, d=None):
        if d is not None:
            d

def f(x=None):
    if x is not None:
        x

def main():
    f(x=5)
    K().m("s")
    k = K()
    k.m(a=2.0)
    K.s(3)
    K.c(4)

def g(*args, y=None, **kw):
    if y is not None:
        y
g(1, y="q")
lam = lambda z=None: z if z is not None else 0
