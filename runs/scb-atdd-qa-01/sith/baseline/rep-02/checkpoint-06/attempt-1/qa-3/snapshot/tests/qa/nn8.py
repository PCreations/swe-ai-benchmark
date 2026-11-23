from typing import Optional, Union
import typing as t
def a() -> Optional[int]:
    pass
def b() -> "Optional[str]":
    ...
def c() -> t.Optional[float]:
    ...
def d() -> Union[int, None]:
    ...
def e() -> int | None:
    ...
x1 = a()
if x1 is not None:
    x1
x2 = b()
if x2 is not None:
    x2
x3 = c()
if x3 is not None:
    x3
x4 = d()
if x4 is not None:
    x4
x5 = e()
if x5 is not None:
    x5
