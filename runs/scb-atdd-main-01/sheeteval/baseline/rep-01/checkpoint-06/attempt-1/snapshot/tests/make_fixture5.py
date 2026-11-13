import sys, openpyxl
from openpyxl.comments import Comment
d = sys.argv[1]
k = openpyxl.Workbook(); m = k.active; m.title = "EvalManifest"
m.append(["name", "min-score"]); m.append(["S1", None]); m.append(["S2", 5])
s = k.create_sheet("S1")
c = k.create_sheet("S1_Checklist")
c.append(["id", "flags", "check-name", "expected-outcome", "fail-message", "expected-points"])
sub = openpyxl.Workbook(); a = sub.active; a.title = "S1"
s["A1"] = 2; s["A2"] = 3; a["A1"] = 2; a["A2"] = 3
R = lambda kind, p=1, extra="": "rule:\n  kind: %s\n  points: %s%s" % (kind, p, extra)
scen = R("scenario", 2) + """
scenarios:
  small:
    input: {A1: 1, A2: 1}
    output: 2
  big:
    input: {A1: 10, A2: 5}
    output: 15
  bad:
    output: 3
  close:
    input: {A1: 1.05}
    output: 4
    tolerance: 0.1
    fail-template: "case close got $actual want $expected"
"""
rules = [
 ("B1", 5, R("literal") + "\nfail-template: 'Expected $expected, got $actual (A1=$A1, Z=$Nope!A1)'", 6, None, None, None, None, None),
 ("B2", "=A1+A2", scen, "=A1+A2", None, "sum", None, None, None),
 ("B3", "=A1*A2", R("computed"), 7, None, None, "fail", None, None),
 ("B4", 1, R("literal", 3), 1, None, None, "maybe", None, "3"),
 ("B5", 1, R("literal", 3), 1, None, None, None, None, "abc"),
 ("B6", 1, R("literal", 3), 1, None, None, None, None, "2"),
 ("B7", 1, R("literal") + "\nfail-template: x", 2, "F", "fatal", None, "Fatal $B7 msg", None),
 ("B8", 1, R("literal"), 1, "C", None, None, None, None),
 ("B9", "=A1", scen.replace("scenario", "scenario"), 1, None, None, None, None, None),
]
for coord, kv, ann, sv, fl, nm, eo, fm, ep in rules:
    s[coord] = kv; s[coord].comment = Comment(ann, "me"); c.append([coord, fl, nm, eo, fm, ep]); a[coord] = sv
s2 = k.create_sheet("S2"); c2 = k.create_sheet("S2_Checklist"); c2.append(["id"])
a2 = sub.create_sheet("S2")
s2["A1"] = 1; s2["A1"].comment = Comment(R("literal"), "me"); a2["A1"] = 1; c2.append(["A1"])
s2["A2"] = 1; s2["A2"].comment = Comment(R("literal"), "me"); a2["A2"] = 2; c2.append(["A2"])
k.save(d + "/key.xlsx"); sub.save(d + "/sub.xlsx")
