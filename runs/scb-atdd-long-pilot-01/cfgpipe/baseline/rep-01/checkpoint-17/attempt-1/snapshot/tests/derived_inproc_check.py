"""In-process check for checkpoint 14 (store connectors stubbed)."""
import json, os, sys, tempfile, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import cfgpipe

cv = threading.Condition(); primary = {}; events = []; secondary = {}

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

def pset(k, v):
    with cv:
        ver = len(events) + 1; primary[k] = (v, ver); events.append((k, v, ver)); cv.notify_all()

schema = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {
  "label": {"type": "string", "default": "${region}/${tier}/${unit}"},
  "region": {"type": "string", "primary-store": "app/region"},
  "tier": {"type": "string", "secondary-store": "tier"},
  "wait": {"type": "duration", "default": "${count}${unit}", "max": "1m"},
  "count": {"type": "string", "primary-store": "app/count"},
  "unit": {"type": "string", "default": "s"},
  "tag": {"type": "string", "default": "${unit}", "env": "TAG"},
}
fd, path = tempfile.mkstemp(suffix=".json")
with os.fdopen(fd, "w") as fh: json.dump(schema, fh)
os.environ["TAG"] = "t"
t = threading.Thread(target=cfgpipe.main, args=(["--watch", "--allow-unresolved", "--primary-store", "x",
     "--secondary-store", "x", "--secondary-store-poll-interval", "50ms", path],), daemon=True)
t.start(); time.sleep(0.5)
for kind, k, v in [("p", "app/region", "eu"), ("s", "tier", "gold"), ("p", "app/count", "30"),
                   ("p", "app/count", "90"), ("p", "app/count", "x"), ("p", "app/count", "45"),
                   ("p", "app/region", "us")]:
    if kind == "p": pset(k, v)
    else:
        with cv: secondary[k] = v
    time.sleep(0.3)
