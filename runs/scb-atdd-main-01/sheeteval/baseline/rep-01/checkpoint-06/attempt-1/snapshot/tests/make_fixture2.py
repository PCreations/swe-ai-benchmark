import sys, openpyxl
from openpyxl.comments import Comment
d = sys.argv[1]
k = openpyxl.Workbook(); m = k.active; m.title = "EvalManifest"
m.append(["name"]); m.append(["S1"]); m.append(["Missing"])
s = k.create_sheet("S1"); c = k.create_sheet("S1_Checklist"); c.append(["id"])
rules = [
 ("A1", 10, "rule:\n  kind: literal\n  points: 2\n  tolerance: 0.5"),   # sub 10.5 -> correct (boundary)
 ("A2", 10, "rule:\n  kind: literal\n  points: 2\n  tolerance: -1"),    # sub 10.1 -> incorrect, warn
 ("A3", 1, "alternates: ['ZZZ', 'D5']\nrule:\n  kind: literal\n  points: 1.5"),  # sub 7 == D5
 ("A4", 1, "rule:\n  kind: literal\n  points: 3\n  mode: penalty"),    # sub 2 -> -3
 ("A5", 1, "rule:\n  kind: literal\n  points: -4\n  mode: penalty"),   # sub 1 -> 0
 ("A6", 1, "rule:\n  kind: literal\n  points: 1\n  mode: weird"),      # warn, award
]
for coord, val, ann in rules:
    s[coord] = val; s[coord].comment = Comment(ann, "me"); c.append([coord])
s["D5"] = 7
k.save(d + "/key.xlsx")
sub = openpyxl.Workbook(); a = sub.active; a.title = "S1"
a["A1"] = 10.5; a["A2"] = 10.1; a["A3"] = 7; a["A4"] = 2; a["A5"] = 1; a["A6"] = 1
sub.save(d + "/sub.xlsx")
