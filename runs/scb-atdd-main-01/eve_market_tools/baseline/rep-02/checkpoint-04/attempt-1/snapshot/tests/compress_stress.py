import json, sys, gzip, time, random
sys.path.insert(0, ".")
from market_tools import create_app
app = create_app("sde"); c = app.test_client()
sde = None
import market_tools as mt
s = mt.SDE("sde"); s.load_reprocessing()
random.seed(1)
H = "order_id,duration,is_buy_order,issued,location_id,min_volume,price,range,system_id,type_id,volume_remain,volume_total\n"
rows=[]; oid=0
ores=[t for t,cat in s.type_category.items() if (cat==25 or s.type_group.get(t) in (4168,)) and t in s.materials and "Compressed" in s.type_names[t]]
print(len(ores))
for t in ores:
    val = sum(q for _,q in s.materials[t]) / s.type_portion[t]
    for loc in (60003760, 60008494):
        for k in range(20):
            oid+=1
            rows.append("%d,90,false,2024-01-01T00:00:00Z,%d,1,%.2f,station,30000142,%d,%d,%d"%(oid,loc,val*random.uniform(3,8),t,random.randint(1000,2000000),3000000))
for m in (34,35,36,37,38,39,40,11399):
    oid+=1; rows.append("%d,90,false,2024-01-01T00:00:00Z,60003760,1,%.2f,station,30000142,%d,%d,%d"%(oid,random.uniform(4,500),m,10**8,10**8))
    oid+=1; rows.append("%d,90,true,2024-01-01T00:00:00Z,60003760,1,%.2f,station,30000142,%d,%d,%d"%(oid,random.uniform(3,4),m,10**8,10**8))
c.post("/v1/prices", data=gzip.compress((H+"\n".join(rows)).encode()))
req={"materials":{"Tritanium":200000000,"Pyerite":50000000,"Mexallon":10000000,"Isogen":3000000,"Nocxium":500000,"Zydrine":100000,"Megacyte":50000},
     "hubs":["jita","AMARR"],"cost_per_m3":350.0,"collateral_tax":0.01,"efficiencies":{"ore":0.9063,"gas":0.95}}
for v in [None, {"base":True,"plus5":False,"plus10":False,"plus15":False}]:
    r=dict(req); 
    if v: r["ore_variants"]=v
    t=time.time(); res=c.post("/v1/compress",json=r); print(res.status_code, time.time()-t)
    j=res.json
    print({k:j[k] for k in ("total","items","shipping","collateral_tax","raw_ship","material_value","excess_value")})
    print({k:(x["target"],x["actual"]) for k,x in j["yields"].items()})
    print({k:(x["quantity"],len(x["purchases"])) for k,x in j["buy_list"].items()})
