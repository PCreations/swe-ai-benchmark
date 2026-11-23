import sys
c = len(sys.argv) > 1
a = [1] if c else None
if a is not None:
    a
