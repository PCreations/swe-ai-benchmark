import openpyxl, sys
from openpyxl.comments import Comment
d = sys.argv[1]
k = openpyxl.Workbook(); m = k.active; m.title = "EvalManifest"; m.append(["name"]); m.append(["F"])
b = k.create_sheet("F"); c = k.create_sheet("F_Checklist"); c.append(["id"])
s = openpyxl.Workbook(); x = s.active; x.title = "F"
for i, v in enumerate([1, 2, 3, 4, 5], start=1):
    b["A%d" % i] = v; x["A%d" % i] = v
def rule(cell, keyval, subval, body):
    b[cell] = keyval; b[cell].comment = Comment(body, "me"); c.append([cell])
    if subval is not None: x[cell] = subval
E = "rule:\n  kind: expression\n  points: 2"
C = "rule:\n  kind: computed\n  points: 3"
rule("C1", "=SUM(A1:A5)", "= sum( a1 : a5 )", E)                     # correct
rule("C2", "=A1+B1", "=B1+A1", E)                                    # incorrect
rule("C3", 5, "=A1+B1", E)                                           # key no formula -> warn 0
rule("C4", "=A1", 1, E)                                              # sub plain -> incorrect
rule("C5", "=A1*2", "=A1+A1", E + "\nalternates: [H5]"); b["H5"] = "=a1 + A1"  # alt correct
rule("D1", 15, "=SUM(A1:A5)", C)                                     # correct
rule("D2", 3, "=AVERAGE(A1:A5)", C)                                  # correct
rule("D3", 7, "=2+A5", C)                                            # correct
rule("D4", 1, "=VLookup(A1,A1:A5,1)", C)                             # unsupported -> 0
rule("D5", 1, "=D5+1", C)                                            # circular -> 0
rule("D6", 1, "=SUM(A1", C)                                          # malformed -> 0
rule("D7", -4, "=-2^2", C)                                           # -4
rule("D8", 2, "=COUNTIF(A1:A5,\">3\")", C)                           # 2
rule("D9", 3.14, "=ROUND(3.14159,2)", C)                             # correct
rule("D10", 1, "=IF(A1>0,MOD(7,3),0)", C)                            # 1
rule("D11", 10, "=A1*10.04", "rule:\n  kind: computed\n  points: 3\n  tolerance: 0.05")  # correct
rule("D12", 5, 5, C)                                                 # no formula -> incorrect
rule("D13", 5, "=1+1", "rule:\n  kind: computed\n  points: 3\n  mode: penalty")  # -3
rule("D14", 5, "=FOO(1)", "rule:\n  kind: computed\n  points: 3\n  mode: penalty")  # 0
rule("D15", 9, "=E1+E2", C); x["E1"] = "=E2*2"; x["E2"] = 3          # 9 via nested
rule("D16", 99, "=E3", C); x["E3"] = "=E4"; x["E4"] = "=E3"          # circular nested
rule("D17", 2, "=INT(2.7)+ABS(-0)+MIN(5,A2)-MAX(0)+COUNT(A1:A5)-5", C)  # 2
k.save(d + "/key3.xlsx"); s.save(d + "/sub3.xlsx")
