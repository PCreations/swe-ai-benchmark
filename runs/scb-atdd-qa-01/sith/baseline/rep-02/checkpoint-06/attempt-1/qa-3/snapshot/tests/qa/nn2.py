from typing import Optional
import os

def f(x: Optional[str]):
    if x is not None:
        return x

def g(x: Optional[int] = None):
    if x is not None:
        x

class A:
    pass

def h(a: Optional[A]):
    if a is not None:
        a

v = os.environ.get("X")
if v is not None:
    v

def k(p=None):
    if p is not None:
        p
k(3)
r: Optional[A] = None
if r is not None:
    r
