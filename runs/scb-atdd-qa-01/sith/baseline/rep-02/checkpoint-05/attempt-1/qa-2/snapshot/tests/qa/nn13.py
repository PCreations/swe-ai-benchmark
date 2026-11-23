def maybe(x):
    if x > 0:
        return x
    return None

v = maybe(5)
if v is not None:
    v

def get_value(flag):
    if flag:
        return 42
    return None

result = get_value(True)
if result is not None:
    result

def find(items, key):
    for i in items:
        if i == key:
            return i
    return None

found = find(["a", "b"], "a")
if found is not None:
    found
def first(xs):
    return xs[0] if xs else None
fv = first([1, 2])
if fv is not None:
    fv
