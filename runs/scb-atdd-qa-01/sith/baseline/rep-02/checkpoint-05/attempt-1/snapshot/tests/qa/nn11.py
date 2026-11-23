from typing import Optional, List
import random

def f(x: int = None):
    if x is not None:
        x

def g(x: "Optional[str]" = None):
    if x is not None:
        x

class A:
    def __init__(self, v: Optional[int] = None):
        self.v = v
        if v is not None:
            v
    def m(self):
        if self.v is not None:
            self.v

def h(lst: List[Optional[int]]):
    for e in lst:
        if e is not None:
            e

def outer():
    val = None
    if random.random():
        val = 3.0
    def inner():
        if val is not None:
            val
    return inner

y: Optional[int] = None
if y is not None:
    y
def get_d() -> dict:
    return {}
data = {"a": [1]}
p = data.get("a")
if p is not None:
    p
t = (1, None)[0]
if t is not None:
    t
if (u := random.choice([1, 2]) if random.random() else None) is not None:
    u
