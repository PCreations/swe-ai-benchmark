"""In-process check for checkpoint 15 (shared store keys; connectors stubbed)."""
import json, os, sys, tempfile, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import cfgpipe

cv = threading.Condition(); primary = {}; events = []; lookups = []; wkeys = []; secondary = {}; skeys = []
def plookup(base, key, name):
    lookups.append(("p", key))
    with cv: return primary.get(key)
def pwatch(base, cursor, keys):
    wkeys.append(list(keys))
    with cv:
        cv.wait_for(lambda: len(events) > cursor, timeout=0.5)
        return len(events), [e for e in events[cursor:] if e[0] in keys]
def sbatch(base, keys):
    skeys.append(list(keys))
    with cv: return [(k, "ok", secondary[k]) if k in secondary else (k, "missing", None) for k in keys]
def slookup(base, key, name):
    lookups.append(("s", key))
    with cv: return secondary.get(key)
cfgpipe.primary_lookup_full = plookup; cfgpipe.primary_watch = pwatch
cfgpipe.secondary_batch_read = sbatch; cfgpipe.secondary_lookup = slookup

schema = {
  "api": {"max": {"type": "integer", "default": "1", "primary-store": "limits/max", "max": "50"}},
  "worker": {"max": {"type": "string", "default": "none", "primary-store": "limits/max"}},
  "summary": {"type": "string", "default": "${api.max}/${worker.max}"},
  "a": {"type": "string", "default": "x", "primary-store": "limits/name"},
  "b": {"type": "string", "default": "y", "primary-store": "limits/name"},
  "s1": {"type": "integer", "default": "0", "secondary-store": "k", "max": "10"},
  "s2": {"type": "string", "secondary-store": "k"},
}
fd, path = tempfile.mkstemp(suffix=".json")
with os.fdopen(fd, "w") as fh: json.dump(schema, fh)
primary["limits/max"] = ("08", 4); secondary["k"] = "5"
mode = sys.argv[1] if len(sys.argv) > 1 else "seed"
args = ["--primary-store", "x", "--secondary-store", "x", path]
if mode == "seed":
    rc = cfgpipe.main(args); print("rc", rc, "lookups", sorted(lookups))
elif mode == "bad":
    primary["limits/max"] = ("abc", 4)
    print("rc", cfgpipe.main(["--format", "json"] + args))
else:
    t = threading.Thread(target=cfgpipe.main, args=(["--watch", "--secondary-store-poll-interval", "50ms"] + args,), daemon=True)
    t.start(); time.sleep(0.5)
    for v, ver in (("20", 5), ("many", 6), ("60", 7)):
        with cv: primary["limits/max"] = (v, ver); events.append(("limits/max", v, ver)); cv.notify_all()
        time.sleep(0.3)
    with cv: secondary["k"] = "77"
    time.sleep(0.3)
    print("watch keys", wkeys[0], "poll keys", skeys[0])
