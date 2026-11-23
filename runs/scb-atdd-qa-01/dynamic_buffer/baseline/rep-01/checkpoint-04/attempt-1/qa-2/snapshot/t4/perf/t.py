import sys, time, json
sys.path.insert(0, "gp")
from m import DynamicPreprocessor as D
for cache in (None, "cpy"):
    t = time.time(); out = list(D(64, cache)("big.jsonl")); 
    print(cache, len(out), round(time.time() - t, 2), [json.loads(l) for l in open("truth.jsonl")] == out)
