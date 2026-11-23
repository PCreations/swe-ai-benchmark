import openpyxl, sys
from openpyxl.comments import Comment
d = sys.argv[1]
k = openpyxl.Workbook(); m = k.active; m.title = "EvalManifest"
m.append(["name"]); m.append(["S"])
b = k.create_sheet("S"); c = k.create_sheet("S_Checklist")
c.append(["id", "flags", "check-name", "expected-outcome", "fail-message", "expected-points"])
s = openpyxl.Workbook(); x = s.active; x.title = "S"
for w in (b, x):
    w["A1"] = 2; w["A2"] = 3
def rule(cell, keyval, subval, text, row=()):
    b[cell] = keyval; b[cell].comment = Comment(text, "me")
    c.append([cell] + list(row)); x[cell] = subval
rule("B1", "=A1*A2", "=A1*A2", """rule:
  kind: scenario
  points: 2
scenarios:
  small: {input: {A1: 1, A2: 1}, output: 1}
  big: {input: {A1: 10, A2: 10}, output: 100}
  wrong: {input: {A1: 3}, output: 10, fail-template: "case wanted $expected got $actual"}
  near: {input: {A1: 3.333}, output: 10, tolerance: 0.01}
  bad: {output: 3}
""", [None, "mult"])
rule("B2", 5, 6, """rule:
  kind: literal
  points: 3
fail-template: "Expected $expected but got $actual (A1=$A1, X=$Z99, $Other!A1)"
""")
rule("B3", 5, 6, "rule:\n  kind: literal\n  points: 3", [None, None, "fail"])
rule("B4", 5, 5, "rule:\n  kind: literal\n  points: 3", [None, None, "maybe", None, "3"])
rule("B5", 5, 5, "rule:\n  kind: literal\n  points: 3", [None, None, None, None, 2])
rule("B6", 5, 5, "rule:\n  kind: literal\n  points: 3", [None, None, None, "msg $actual", "abc"])
rule("B7", 5, "=1+0.5", "rule:\n  kind: literal\n  points: 1\nfail-template: '$actual$A1 $$A2'", ["C"])
rule("B8", 5, 4, "rule:\n  kind: scenario\n  points: 1\nscenarios:\n  a: {input: {}, output: 1}")
k.save(d + "/key6.xlsx"); s.save(d + "/sub6.xlsx")
