import openpyxl, sys
from openpyxl.comments import Comment
d = sys.argv[1]
k = openpyxl.Workbook(); m = k.active; m.title = "EvalManifest"
m.append(["name"]); m.append(["S"])
b = k.create_sheet("S"); c = k.create_sheet("S_Checklist"); c.append(["id", "flags"])
s = openpyxl.Workbook(); x = s.active; x.title = "S"
for w in (b, x):
    w["A1"] = 2; w["A2"] = 3
x["A1"] = 5  # submission uses different inputs
def rule(cell, keyval, subval, kind, pts=1, flags=None, extra=""):
    b[cell] = keyval; b[cell].comment = Comment("rule:\n  kind: %s\n  points: %s%s" % (kind, pts, extra), "me")
    c.append([cell, flags]); x[cell] = subval
rule("B1", "=A1*A2", 15, "reference")                      # correct (5*3)
rule("B2", "=A1*A2", "=A1*A2", "reference")                # correct
rule("B3", "=A1*A2", 6, "reference")                       # incorrect
rule("B4", "=A1+A2", 15, "reference", extra="\n  alternates: [D1]")  # correct via alt
b["D1"] = "=A1*A2"
rule("B5", 6, 15, "reference")                             # warn, 0
rule("B6", "=A1*A2", 15, "reference_expr")                 # incorrect, no warn
rule("B7", "=A1*A2", "=A2*A1", "reference_expr")           # correct
rule("B8", "=FOO(A1)", 1, "reference")                     # warn unsupported
rule("C1", None, "Yes", "boolean")                         # correct
rule("C2", None, 0, "boolean")                             # incorrect
rule("C3", None, "nope", "boolean", 2, None, "\n  mode: penalty")  # -2
rule("C4", 42, 10.05, "result", extra="\n  target: d10\n  tolerance: 0.1")  # correct
b["D10"] = 10
rule("C5", 42, 7, "result", extra="\n  target: D10\n  alternates: [D11]")  # correct via alt
b["D11"] = 7
rule("C6", 42, 7, "result")                                # warn, skipped
rule("C7", 42, 7, "result", extra="\n  target: Z99")       # warn, 0
rule("C8", 42, 1, "boolean", 3, "Fc")                      # correct concealed
rule("C9", "=A1", 4, "reference", 1, "F")                  # incorrect fatal
rule("C10", 1, 1, "boolean")                               # skipped
k.save(d + "/key5.xlsx"); s.save(d + "/sub5.xlsx")
