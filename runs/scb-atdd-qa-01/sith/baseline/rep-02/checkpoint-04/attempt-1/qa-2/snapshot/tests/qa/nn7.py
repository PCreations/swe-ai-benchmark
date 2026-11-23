from typing import Optional
class Foo:
    pass
class Bar:
    y: Optional[int] = None
    def __init__(self):
        self.x: Optional[Foo] = None
        self.z = None
    def set(self):
        self.z = Foo()
    def m(self):
        if self.x is not None:
            self.x
        if self.y is not None:
            self.y
        if self.z is not None:
            self.z
b = Bar()
if b.x is not None:
    b.x
