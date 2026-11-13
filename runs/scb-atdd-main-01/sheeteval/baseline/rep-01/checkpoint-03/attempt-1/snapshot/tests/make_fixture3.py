import sys, openpyxl
from openpyxl.comments import Comment
d = sys.argv[1]
k = openpyxl.Workbook(); m = k.active; m.title = "EvalManifest"
m.append(["name"]); m.append(["S1"])
s = k.create_sheet("S1"); c = k.create_sheet("S1_Checklist"); c.append(["id"])
sub = openpyxl.Workbook(); a = sub.active; a.title = "S1"
for ws in (s, a):
    ws["A1"] = 1; ws["A2"] = 2; ws["A3"] = 3; ws["A4"] = "x"
E = lambda p, extra="": "rule:\n  kind: expression\n  points: %s%s" % (p, extra)
C = lambda p, extra="": "rule:\n  kind: computed\n  points: %s%s" % (p, extra)
rules = [  # coord, key value, annotation, sub value, expected outcome
 ("B1", "=SUM(A1:A3)", E(1), "= sum( a1 : a3 )", "+1"),
 ("B2", "=A1+A2", E(1), "=A2+A1", "0"),
 ("B3", "=A1+A2", E(1, "\n  mode: penalty"), 3, "-1"),
 ("B4", 5, E(1), "=A1", "0 warn"),
 ("B5", 6, C(2), "=SUM(A1:A3)", "+2"),
 ("B6", 6, C(2), 6, "0"),
 ("B7", 4, C(2, "\n  tolerance: 0.5"), "=AVERAGE(A1:A3)*2-ROUND(0.5,0)+0.4", "+2"),  # 4-1+0.4 = 3.4 -> incorrect
 ("B8", 1, C(1, "\n  mode: penalty"), "=fooBar(A1)", "0 warn"),
 ("B9", 1, C(1), "=B9+1", "0 warn circ"),
 ("B10", 1, C(1), "=A1+*", "0 warn malformed"),
 ("B11", 2, C(1), "=COUNTIF(A1:A4,\">1\")", "+1"),
 ("B12", -8, C(1), "=-2^3", "+1"),
 ("B13", 7, C(1), "=IF(A1>0,MOD(-3,10),0)", "+1"),
 ("B14", 3, C(1), "=MAX(A1:A4)*INT(1.9)+ABS(-0)", "+1"),
 ("B15", 9, "alternates: ['D1']\nrule:\n  kind: computed\n  points: 1", "=A3^2", "+1"),
 ("B16", "=A1*2", "alternates: ['D2']\nrule:\n  kind: expression\n  points: 1", "=2*a1", "+1"),
 ("B17", 1, C(1), "=C1", "0 warn circ"),
 ("B18", 3, C(1), "=COUNT(A1:A4)", "+1"),
 ("B19", 1, C(1), "=(1<2)+(\"a\"&\"b\"=\"AB\")-1", "+1"),
]
for coord, kv, ann, sv, _ in rules:
    s[coord] = kv; s[coord].comment = Comment(ann, "me"); c.append([coord]); a[coord] = sv
s["D1"] = 9; s["D2"] = "=2*A1"
a["C1"] = "=C2"; a["C2"] = "=Lower(C1)"
a["C2"] = "=C1"
k.save(d + "/key.xlsx"); sub.save(d + "/sub.xlsx")
