import openpyxl, sys
from openpyxl.comments import Comment
d=sys.argv[1]
k=openpyxl.Workbook(); m=k.active; m.title="EvalManifest"; m.append(["x","name","sheet"]); m.append(["","Budget","ignored"]); m.append(["","", "Nope"])
b=k.create_sheet("Budget"); c=k.create_sheet("Budget_Checklist"); c.append(["note","flags","id"])
b["A1"]=1; b["A1"].comment=Comment("rule:\n  kind: literal\n  points: 5","me")
b["A2"]="x"; b["A2"].comment=Comment("Author:\nrule:\n  kind: literal\n  points: 2.5","me")
b["A3"]=3; b["A3"].comment=Comment("rule:\n  kind: regex\n  points: 1","me")
b["A4"]=4; b["A4"].comment=Comment("rule: [bad","me")
b["A5"]=5; b["A5"].comment=Comment("rule:\n  kind: literal\n  points: 7","me")
for r,f in [("A1",None),("A2",""),("A3",None),("A4",None),("A5","MANUAL"),("a1",None),("A6",None)]: c.append([None,f,r])
k.save(d+"/key.xlsx")
s=openpyxl.Workbook(); x=s.active; x.title="Budget"; x["A1"]=1; x["A2"]="x"; x["A5"]=5
s.save(d+"/sub.xlsx")
s=openpyxl.Workbook(); x=s.active; x.title="Budget"; x["A1"]="1"; x["A2"]="x"; s.save(d+"/sub2.xlsx")
