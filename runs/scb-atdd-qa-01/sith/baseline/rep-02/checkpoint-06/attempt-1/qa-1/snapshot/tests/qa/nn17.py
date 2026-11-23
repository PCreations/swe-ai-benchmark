from typing import Optional

def get(flag) -> Optional[int]:
    if flag:
        return 1
    return None

x = get(True)
if x is not None:
    print(x)

def f(y: Optional[str]):
    if y is not None:
        return y
    return y

z = 1 if True else None
if z is not None:
    z
def g(a: int | None):
    if a is not None:
        a
w: Optional[int] = None
if w is not None:
    w
