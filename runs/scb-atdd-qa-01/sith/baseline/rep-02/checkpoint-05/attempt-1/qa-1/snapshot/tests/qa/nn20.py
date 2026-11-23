def find(items, target):
    for item in items:
        if item == target:
            return item

result = find([1, 2, 3], 2)
if result is not None:
    result

def lookup(d, k):
    if k in d:
        return d[k]
    return

val = lookup({"a": 1}, "a")
if val is not None:
    val

def parse(s):
    try:
        return int(s)
    except ValueError:
        return None

n = parse("3")
if n is not None:
    n

class Box:
    def __init__(self, value=None):
        self.value = value

b = Box(10)
if b.value is not None:
    b.value

def first(xs):
    for x in xs:
        return x
    return None
fx = first(["a"])
if fx is not None:
    fx.upper()
