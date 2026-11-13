import json, sys, gzip, time
sys.path.insert(0, ".")
from market_tools import create_app
app = create_app("sde"); c = app.test_client()
def p(r): print(r.status_code, json.dumps(r.json, indent=1)[:3000])
H = "order_id,duration,is_buy_order,issued,location_id,min_volume,price,range,system_id,type_id,volume_remain,volume_total\n"
rows = []
oid = [0]
def o(buy, loc, price, tid, vol, sys_=30000142):
    oid[0] += 1
    rows.append("%d,90,%s,2024-01-01T00:00:00Z,%d,1,%s,station,%d,%d,%d,%d" % (oid[0], "true" if buy else "false", loc, price, sys_, tid, vol, vol))
o(False, 60003760, 13.0, 62516, 100_000_000)
o(False, 60003760, 13.2, 62516, 50_000_000)
o(False, 60003760, 4.0, 34, 10**9); o(True, 60003760, 3.9, 34, 10**9)
o(False, 60003760, 9.0, 35, 10**9); o(True, 60003760, 8.5, 35, 10**9)
# Compressed Scordite: Trit+Pyerite
sc = {"Compressed Scordite": None}
c.post("/v1/prices", data=gzip.compress((H+"\n".join(rows)).encode()))
req = {"materials": {"Tritanium": 500000000}, "hubs": ["Jita"], "cost_per_m3": 350.0, "collateral_tax": 0.0,
       "efficiencies": {"ore": 0.9063, "gas": 0.95, "scrap": 0.55},
       "ore_variants": {"base": True, "plus5": False, "plus10": False, "plus15": False}}
t = time.time(); p(c.post("/v1/compress", json=req)); print("t", time.time()-t)
p(c.post("/v1/compress", json=dict(req, materials={"Tritanium": 10**12})))
p(c.post("/v1/compress", json=dict(req, materials={"Pyerite": 100, "Foo": 1, "Bar": 2})))
p(c.post("/v1/compress", json=dict(req, materials={"Pyerite": 100})))
p(c.post("/v1/compress", json=dict(req, hubs=["amarr"])))
