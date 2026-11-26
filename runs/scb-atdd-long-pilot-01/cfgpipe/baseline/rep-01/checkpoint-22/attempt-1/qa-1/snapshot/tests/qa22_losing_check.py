"""QA r1: secondary value that lost at seed is not current."""
import json, os, sys, tempfile, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import cfgpipe
secondary = {"mode": "fast"}; lk = threading.Lock()
def sbatch(base, keys):
    with lk: return [(k, "ok", secondary[k]) if k in secondary else (k, "missing", None) for k in keys]
def slookup(base, key, name):
    with lk: return secondary.get(key)
cfgpipe.secondary_batch_read = sbatch; cfgpipe.secondary_lookup = slookup
schema = {"mode": {"type": "string", "default": "safe", "secondary-store": "mode",
                   "priority": ["secondary-store", "default", "file", "env", "primary-store", "arg"]}}
fd, path = tempfile.mkstemp(suffix=".json")
with os.fdopen(fd, "w") as fh: json.dump(schema, fh)
t = threading.Thread(target=cfgpipe.main, args=(["--watch", "--secondary-store", "x",
     "--secondary-store-poll-interval", "50ms", path],), daemon=True)
t.start(); time.sleep(0.5)
with lk: secondary.pop("mode")
time.sleep(0.5)
sys.stdout.flush(); os._exit(0)
