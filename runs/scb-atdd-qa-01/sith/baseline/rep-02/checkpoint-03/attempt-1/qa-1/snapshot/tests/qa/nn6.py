import re
m = re.match("a", "a")
if m is not None:
    m
import os
v = os.environ.get("A")
if v is not None:
    v
p = os.getenv("A")
if p is not None:
    p
pat = re.compile("a")
mm = pat.search("a")
if mm is not None:
    mm.groups()
