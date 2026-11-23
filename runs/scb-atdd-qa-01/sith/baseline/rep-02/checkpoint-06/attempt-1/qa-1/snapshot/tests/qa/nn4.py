import typing
from typing import Union
def f(a: typing.Optional[int], b: Union[str, None], c: "int | None", e: int | None = None):
    if a is not None:
        a
    if b is not None:
        b
    if c is not None:
        c
    if e is not None:
        e

class Node:
    def __init__(self):
        self.next = None
        self.val = 1
    def go(self):
        if self.next is not None:
            self.next

def mk(flag):
    if flag:
        return Node()
    return None
o = mk(1)
while o is not None:
    o
items = [1, None]
for it in items:
    if it is not None:
        it
