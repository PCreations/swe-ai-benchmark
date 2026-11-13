import json, sys
sys.path.insert(0, ".")
from market_tools import create_app
app = create_app("sde"); c = app.test_client()
def p(r): print(r.status_code, json.dumps(r.json))
p(c.post("/v1/reprocess", json={"items": {"Radio S": 1}, "efficiency": {"scrap": 0.5}}))
r = c.post("/v1/reprocess", json={"items": {"Light Neutron Blaster II": 10}, "drill_down": True}); p(r)
p(c.post("/v1/reprocess", json={"items": {"Veldspar": 250, "Rifter": 1, "Foo": 1, "Bar": 2}}))
p(c.post("/v1/reprocess", json={"items": {"Veldspar": 250, "Rifter": 1, "Tritanium": 5}, "market": "Jita"}))
k = c.post("/v1/config", json={"structure": {"type": "tatara", "rig": "t2", "security": "nullsec"},
    "skills": {"Reprocessing": 5, "Reprocessing Efficiency": 5, "Simple Ore Processing": 5, "Scrapmetal Processing": 5}, "implant": "RX-804"}); p(k)
p(c.post("/v1/reprocess", json={"items": {"Veldspar": 250, "Radio S": 10}}, headers={"X-API-Key": k.json["key"]}))
p(c.post("/v1/reprocess", json={"items": {"Veldspar": 250}}, headers={"X-API-Key": "nope"}))
p(c.post("/v1/config", json={"structure": {"type": "npc_station", "rig": "t1"}}))
p(c.post("/v1/config", json={"structure": {"type": "x"}}))
p(c.post("/v1/config", json={}))
p(c.post("/v1/reprocess", json={"items": {"Veldspar": 0}}))
import gzip
H = "order_id,duration,is_buy_order,issued,location_id,min_volume,price,range,system_id,type_id,volume_remain,volume_total\n"
rows = ["1,90,true,2024-01-01T00:00:00Z,60003760,1,4,station,30000142,34,100,100",
        "2,90,false,2024-01-01T00:00:00Z,60003760,1,5,station,30000142,34,1000,1000",
        "3,90,false,2024-01-01T00:00:00Z,60003760,1,20,station,30000142,1230,1000,1000"]
c.post("/v1/prices", data=gzip.compress((H+"\n".join(rows)).encode()))
p(c.post("/v1/reprocess", json={"items": {"Veldspar": 100}, "market": "Jita"}))
p(c.post("/v1/reprocess", json={"items": {"Veldspar": 100}, "market": "Amarr"}))
