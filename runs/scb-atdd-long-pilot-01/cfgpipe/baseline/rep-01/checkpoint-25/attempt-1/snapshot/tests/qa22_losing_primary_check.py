"""Losing secondary at seed (primary wins): primary updates still write events."""
import json, os, sys, tempfile, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import cfgpipe
cv = threading.Condition(); primary = {"k": ("p1", 5)}; events = []; secondary = {"m": "s1"}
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
schema = {"m": {"type": "string", "primary-store": "k", "secondary-store": "m",
   "priority": ["default", "file", "env", "secondary-store", "primary-store", "arg"]}}
fd, path = tempfile.mkstemp(suffix=".json")
with os.fdopen(fd, "w") as fh: json.dump(schema, fh)
with cv: secondary.pop("m")   # gone before first poll; seed lookup already done below
threading.Thread(target=cfgpipe.main, args=(["--watch", "--primary-store", "x", "--secondary-store", "x",
     "--secondary-store-poll-interval", "50ms", path],), daemon=True).start()
time.sleep(0.5)
print("## p2 v6"); sys.stdout.flush()
with cv: primary["k"] = ("p2", 6); events.append(("k", "p2", 6)); cv.notify_all()
time.sleep(0.5); sys.stdout.flush(); os._exit(0)
