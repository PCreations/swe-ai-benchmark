import sys, openpyxl
from openpyxl.comments import Comment
d = sys.argv[1]
k = openpyxl.Workbook(); m = k.active; m.title = "EvalManifest"
m.append(["x", "name"]); m.append([None, "S1"]); m.append([None, "S2"]); m.append([None, "S3"])
s = k.create_sheet("S1"); c = k.create_sheet("S1_Checklist")
c.append(["id", "flags"])
for coord, val, ann, flag in [("A1", 1, "rule:\n  kind: literal\n  points: 2.5", None),
                              ("A2", "x", "rule:\n  kind: literal\n  points: 1", None),
                              ("A3", 5, "rule:\n  kind: literal\n  points: 3", "MANUAL"),
                              ("A4", 5, "rule: [bad", None),
                              ("A5", 5, "rule:\n  kind: regex\n  points: 3", None),
                              ("A1", 1, None, None)]:
    s[coord] = val
    if ann: s[coord].comment = Comment(ann, "me")
    c.append([coord, flag])
k.create_sheet("S2")
s3 = k.create_sheet("S3"); c3 = k.create_sheet("S3_Checklist"); c3.append(["number"]); c3.append(["B2"])
s3["B2"] = 2; s3["B2"].comment = Comment("rule:\n  kind: literal\n  points: 0.25", "me")
k.save(d + "/key.xlsx")
sub = openpyxl.Workbook(); a = sub.active; a.title = "S1"; a["A1"] = 1; a["A2"] = "y"
b = sub.create_sheet("S3"); b["B2"] = 2
sub.save(d + "/sub.xlsx")
