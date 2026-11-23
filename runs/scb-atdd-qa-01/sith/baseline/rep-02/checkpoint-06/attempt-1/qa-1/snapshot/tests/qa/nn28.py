import typing as t
import re
from typing import Optional, Union, List
def f1(a: t.Optional[int]):
    if a is not None:
        a
def f2(a: Optional["User"]):
    if a is not None:
        a
def f3(a: Union[None, int]):
    if a is not None:
        a
def f4(a: None | int):
    if a is not None:
        a
def f5(a: "User | None"):
    if a is not None:
        a
class User:
    pass
def f6(a: Optional[List[int]]):
    if a is not None:
        a
def f7() -> "Optional[User]":
    return None
r7 = f7()
if r7 is not None:
    r7
if (m := re.match("a", "b")) is not None:
    m
def f8(a: Optional[User] = None) -> None:
    if a is not None:
        a
x: "Optional[User]"
if x is not None:
    x
