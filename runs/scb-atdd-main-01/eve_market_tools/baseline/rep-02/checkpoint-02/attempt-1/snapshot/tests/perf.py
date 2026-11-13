import gzip, time, random, sys
sys.path.insert(0, ".")
from market_tools import create_app
app = create_app("sde"); c = app.test_client()
H = "order_id,duration,is_buy_order,issued,location_id,min_volume,price,range,system_id,type_id,volume_remain,volume_total\n"
lines = [H.strip()]
for i in range(400000):
    lines.append(f"{i},90,{random.choice(['True','False'])},2024-01-01T00:00:00Z,{random.choice([60003760,60003761])},1,{random.uniform(1,100):.2f},region,30000142,{random.randint(18,5000)},{random.randint(1,1000)},1000")
data = gzip.compress("\n".join(lines).encode())
t=time.time(); r=c.post("/v1/prices", data=data); print(r.json, time.time()-t)
t=time.time(); r=c.get("/v1/market/10000002?type_ids=34,35&hubs=5"); print(r.status_code, time.time()-t)
t=time.time(); r=c.get("/v1/market/10000002/34"); print(r.status_code, time.time()-t)
t=time.time(); r=c.get("/v1/hub-compare/34"); print(r.json, time.time()-t)
