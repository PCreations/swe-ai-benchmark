import gzip, json, sys
sys.path.insert(0, ".")
from market_tools import create_app
app = create_app("sde"); c = app.test_client()
H = "order_id,duration,is_buy_order,issued,location_id,min_volume,price,range,system_id,type_id,volume_remain,volume_total\n"
rows = [
 "1,90,true,2024-01-01T00:00:00Z,60003760,1,10,station,30000142,34,100,100",
 "2,90,true,2024-01-01T00:00:00Z,60003760,1,9,station,30000142,34,50,50",
 "3,90,true,2024-01-01T00:00:00Z,60003760,1,8,station,30000142,34,350,350",
 "4,90,true,2024-01-01T00:00:00Z,60003760,1,0.5,station,30000142,34,350,350",
 "5,90,false,2024-01-01T00:00:00Z,60003760,1,12,station,30000142,34,1000,1000",
 "6,90,false,2024-01-01T00:00:00Z,60003760,1,200,station,30000142,34,1000,1000",
 "7,90,false,2024-01-01T00:00:00Z,1035466617946,1,13,station,30000144,34,10,10",
]
gz = lambda s: gzip.compress(s.encode())
r = c.post("/v1/prices", data=gz(H+"\n".join(rows)), content_type="application/octet-stream"); print(r.status_code, r.json)
r = c.post("/v1/prices?mode=append", data=gz(H+"1,90,true,2024-01-02T00:00:00Z,60003760,1,10,station,30000142,34,100,100"), content_type="application/octet-stream"); print(r.status_code, r.json)
print(c.post("/v1/prices", data=b"junk").json)
print(c.post("/v1/prices", data=gz("a,b\n1,2")).json)
print(c.post("/v1/stations", data=gz("location_id,type,name\n1035466617946,Structure,Perimeter - Tranquility Trading Tower")).json)
print(c.get("/v1/market/10000002?type_ids=34,35&hubs=3").json)
print(c.get("/v1/market/10000002/34").json)
print(c.get("/v1/market/10000002/999999999").status_code, c.get("/v1/market/1/34").json)
print(c.get("/v1/hub-compare/34").json)
