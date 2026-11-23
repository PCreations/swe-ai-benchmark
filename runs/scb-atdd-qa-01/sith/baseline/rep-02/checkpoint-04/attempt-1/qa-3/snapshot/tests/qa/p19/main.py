from lib import find_user, typed, Repo
import lib
u = find_user(1)
if u is not None:
    u
t = typed(1)
if t is not None:
    t
r = Repo()
g = r.get("a")
if g is not None:
    g
w = r.raw(1)
if w is not None:
    w
m = lib.find_user(2)
if m is not None:
    m
