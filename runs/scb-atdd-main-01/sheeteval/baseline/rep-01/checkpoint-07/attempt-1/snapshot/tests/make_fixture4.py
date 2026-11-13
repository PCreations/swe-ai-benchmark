import sys, openpyxl
from openpyxl.comments import Comment
d = sys.argv[1]
k = openpyxl.Workbook(); m = k.active; m.title = "EvalManifest"
m.append(["name"]); m.append(["S1"])
s = k.create_sheet("S1"); c = k.create_sheet("S1_Checklist"); c.append(["id", "flags"])
sub = openpyxl.Workbook(); a = sub.active; a.title = "S1"
s["A1"] = 1; s["A2"] = 2; s["A3"] = 3
a["A1"] = 10; a["A2"] = 20; a["A3"] = 30
R = lambda kind, p=1, extra="": "rule:\n  kind: %s\n  points: %s%s" % (kind, p, extra)
rules = [  # coord, key value, annotation, sub value, flags, expected
 ("B1", "=SUM(A1:A3)", R("reference"), 60, None, "+1"),
 ("B2", "=SUM(A1:A3)", R("reference"), "=A1+A2+A3", None, "+1"),
 ("B3", "=SUM(A1:A3)", R("reference"), 6, None, "0"),
 ("B4", 6, R("reference"), 6, None, "0 warn"),
 ("B5", "=SUM(A1:A3)", R("reference_expr"), 60, None, "0"),
 ("B6", "=SUM(A1:A3)", R("reference_expr", 2, "\n  mode: penalty"), 60, None, "-2"),
 ("B7", "=SUM(A1:A3)", R("reference_expr"), "=A3*2", None, "+1"),
 ("B8", "=A1*2", "alternates: ['D1']\n" + R("reference"), 30, None, "+1 via alt"),
 ("B9", "=FOO(A1)", R("reference"), 1, None, "0 warn"),
 ("B10", None, R("boolean"), "Yes", None, "+1"),
 ("B11", None, R("boolean"), "no", None, "0"),
 ("B12", None, R("boolean"), "=A1>5", None, "+1"),
 ("B13", None, R("boolean", 1, "\n  mode: penalty"), 0, None, "-1"),
 ("B14", None, R("result", 1, "\n  target: D10\n  tolerance: 0.1"), 41.95, None, "+1"),
 ("B15", None, R("result", 1, "\n  target: d10"), 99, None, "0"),
 ("B16", None, "alternates: [D11]\n" + R("result", 1, "\n  target: D10"), "abc", None, "+1"),
 ("B17", None, R("result"), 1, None, "skipped, not in max"),
 ("B18", None, R("result", 1, "\n  target: Z99"), 1, "C", "0 warn [concealed]"),
 ("B19", "=A1", R("reference", 1), 5, "F", "0 fatal"),
 ("B20", None, R("boolean"), True, None, "SKIPPED"),
]
for coord, kv, ann, sv, fl, _ in rules:
    s[coord] = kv; s[coord].comment = Comment(ann, "me"); c.append([coord, fl]); a[coord] = sv
s["D1"] = "=A1+A2"; s["D10"] = 42; s["D11"] = "abc"
k.save(d + "/key.xlsx"); sub.save(d + "/sub.xlsx")
