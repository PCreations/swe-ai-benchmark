import random
x = None if random.random() else 1
if x is not None:
    x
    y = x

def f(a=None):
    if a is not None:
        return a

z = 1 if random.random() else None
if z is not None:
    print(z)
w = x if x is not None else 2
