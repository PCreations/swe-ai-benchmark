import openpyxl, sys
from openpyxl.comments import Comment
d = sys.argv[1]
k = openpyxl.Workbook(); m = k.active; m.title = "EvalManifest"; m.append(["name"]); m.append(["S1"]); m.append(["S2"])
b = k.create_sheet("S1"); c = k.create_sheet("S1_Checklist"); c.append(["id"])
def rule(cell, val, body):
    b[cell] = val; b[cell].comment = Comment(body, "me"); c.append([cell])
rule("A1", 10.0, "rule:\n  kind: literal\n  points: 2\n  tolerance: 0.5")      # sub 10.5 -> correct (boundary)
rule("A2", 10.0, "rule:\n  kind: literal\n  points: 2\n  tolerance: 0.4")      # sub 10.5 -> incorrect
rule("A3", 1, "rule:\n  kind: literal\n  points: 3\n  mode: penalty")          # sub 2 -> -3
rule("A4", 1, "rule:\n  kind: literal\n  points: -3\n  mode: penalty")         # sub 1 -> 0
rule("A5", 1, "rule:\n  kind: literal\n  points: 1.5\nalternates: [\"ZZZZ1\", D5, E5]")  # sub 7 matches E5
b["D5"] = 6; b["E5"] = 7
rule("A6", 1, "rule:\n  kind: literal\n  points: 1\n  mode: weird\n  tolerance: -1")  # sub 1 correct
b2 = k.create_sheet("S2"); c2 = k.create_sheet("S2_Checklist"); c2.append(["id"])
b2["B2"] = "x"; b2["B2"].comment = Comment("rule:\n  kind: literal\n  points: 4", "me"); c2.append(["B2"])
k.save(d + "/key2.xlsx")
s = openpyxl.Workbook(); x = s.active; x.title = "S1"
x["A1"] = 10.5; x["A2"] = 10.5; x["A3"] = 2; x["A4"] = 1; x["A5"] = 7; x["A6"] = 1
y = s.create_sheet("S2"); y["B2"] = "y"
s.save(d + "/sub2b.xlsx")
