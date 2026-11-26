"""In-process check for checkpoint 16 (deleted secondary keys). Arg 'req' makes region required."""
import json, os, sys, tempfile, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import cfgpipe

cv = threading.Condition(); primary = {"app/host": ("db1", 10)}; events = []
secondary = {"region": "eu", "dsn": "pg://pinned", "pool": "5"}

def plookup(base, key, name):
    with cv: return primary.get(key)
def pwatch(base, cursor, keys):
    with cv:
        cv.wait_for(lambda: len(events) > cursor, timeout=0.5)
        return len(events), [e for e in events[cursor:] if e[0] in keys]
def sbatch(base, keys):
    with cv: return [(k, "ok", secondary[k]) if k in secondary else (k, "missing", None) for k in keys]
def slookup(base, key, name):
    with cv: return secondary.get(key)
cfgpipe.primary_lookup_full = plookup; cfgpipe.primary_watch = pwatch
cfgpipe.secondary_batch_read = sbatch; cfgpipe.secondary_lookup = slookup

def pver(k, v, ver):
    with cv: primary[k] = (v, ver); events.append((k, v, ver)); cv.notify_all()
def s(k, v=None):
    with cv:
        if v is None: secondary.pop(k, None)
        else: secondary[k] = v

schema = {
  "host": {"type": "string", "default": "localhost", "primary-store": "app/host", "secondary-store": "host"},
  "dsn": {"type": "string", "default": "pg://${host}", "secondary-store": "dsn"},
  "region": {"type": "string", "secondary-store": "region", "required": sys.argv[1:] == ["req"]},
  "zone": {"type": "string", "default": "${region}-a", "required": False},
  "pool": {"type": "integer", "secondary-store": "pool"},
}
fd, path = tempfile.mkstemp(suffix=".json")
with os.fdopen(fd, "w") as fh: json.dump(schema, fh)
t = threading.Thread(target=cfgpipe.main, args=(["--watch", "--primary-store", "x",
     "--secondary-store", "x", "--secondary-store-poll-interval", "50ms", path],), daemon=True)
t.start(); time.sleep(0.5)
steps = [("host=cache", lambda: s("host", "cache")), ("app/host=old v9", lambda: pver("app/host", "old", 9)),
         ("app/host=db2 v11", lambda: pver("app/host", "db2", 11)), ("del host", lambda: s("host")),
         ("host=db2", lambda: s("host", "db2")), ("del host", lambda: s("host")), ("del dsn", lambda: s("dsn")),
         ("app/host=db3 v12", lambda: pver("app/host", "db3", 12)), ("del region", lambda: s("region")),
         ("region=us", lambda: s("region", "us")), ("del pool", lambda: s("pool")),
         ("pool=7", lambda: s("pool", "7"))]
for label, f in steps:
    print("##", label); sys.stdout.flush(); sys.stderr.flush()
    f(); time.sleep(0.3)
