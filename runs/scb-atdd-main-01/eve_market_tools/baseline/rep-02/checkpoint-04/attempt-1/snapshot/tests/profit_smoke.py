import gzip, json, sys
sys.path.insert(0, ".")
from market_tools import create_app
app = create_app("sde"); c = app.test_client()
gz = lambda s: gzip.compress(s.encode())
H = "order_id,duration,is_buy_order,issued,location_id,min_volume,price,range,system_id,type_id,volume_remain,volume_total\n"
J, JS = 60003760, 30000142
# 2046 Damage Control I? find a scrap item
from market_tools import SDE
sde = app.view_functions  # noqa
rows = []
oid = [0]
def o(buy, t, loc, sysid, price, vol, issued="2025-11-05T12:00:00Z"):
    oid[0] += 1
    rows.append("%d,90,%s,%s,%d,1,%s,station,%d,%d,%d,%d" % (oid[0], "true" if buy else "false", issued, loc, price, sysid, t, vol, vol))
# Item: 2046 (Damage Control I) reprocesses to minerals
o(False, 2046, J, JS, 100, 50)
o(False, 2046, J, JS, 5000, 50)
for m in (34, 35, 36, 37, 38):
    o(True, m, J, JS, 10, 100000)
# trade item: Tritanium 34 sells
o(False, 34, J, JS, 12000, 10, "2025-11-05T11:58:00Z")
o(False, 34, J, JS, 13000, 10, "2025-11-01T11:58:00Z")
o(True, 34, J, JS, 9000, 10, "2025-11-05T11:00:00Z")
# haul: Perimeter station 60003466? use Perimeter system 30000144 player structure
o(False, 35, 1035466617946, 30000144, 50, 1000)
o(False, 35, J, JS, 100, 1000, "2025-11-05T11:56:00Z")
r = c.post("/v1/prices", data=gz(H + "\n".join(rows))); print(r.status_code, r.json)
V = "date,region_id,type_id,average,highest,lowest,count,volume\n"
V += "2025-11-01,10000002,34,10000,1,1,1,100000\n2025-11-30,10000002,34,10000,1,1,1,100000\n"
V += "2025-11-01,10000002,35,100,1,1,1,1000000000\n"
r = c.post("/v1/volumes", data=gz(V)); print(r.status_code, r.json)
r = c.post("/v1/profit/reprocess", json={"k": 3, "hub": "Jita", "sort_by": "profit", "sales_tax": 0.04, "scrap_efficiency": 0.55}); print(r.status_code, json.dumps(r.json, indent=1))
r = c.get("/v1/profit/haul?capacity=100&shipping=0"); print(r.status_code, json.dumps(r.json, indent=1))
r = c.post("/v1/profit/trade", json={"hub": "jita", "daily_traded": 0, "daily_volume": 0}); print(r.status_code, json.dumps(r.json, indent=1))
r = c.post("/v1/profit/trade", json={"hub": "nope"}); print(r.status_code, r.json)
