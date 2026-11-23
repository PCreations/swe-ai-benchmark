class Foo:
    def bar(self):
        return 1
def f(x):
    if x is not None:
        x
    return x
f(None)
f(Foo())
def g(x=None):
    if x is not None:
        x.bar()
g()
g(Foo())
val = Foo() if input() else None
if val is not None:
    val.bar()
lst = [Foo(), None]
for item in lst:
    if item is not None:
        item.bar()
