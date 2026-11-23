import openpyxl, sys
from openpyxl.comments import Comment
d = sys.argv[1]
k = openpyxl.Workbook(); m = k.active; m.title = "EvalManifest"
m.append(["name", "min-score", "threshold-message"])
m.append(["G", None, None]); m.append(["T", 5, "Too low!"]); m.append(["U", "abc", None]); m.append(["V", 1, ""])
s = openpyxl.Workbook(); s.remove(s.active)
def sheet(name):
    b = k.create_sheet(name); c = k.create_sheet(name + "_Checklist"); c.append(["id", "flags"]); x = s.create_sheet(name)
    def rule(cell, keyval, subval, pts, flags=None, extra=""):
        b[cell] = keyval; b[cell].comment = Comment("rule:\n  kind: literal\n  points: %s%s" % (pts, extra), "me")
        c.append([cell, flags]); x[cell] = subval
    return rule
r = sheet("G")
r("A1", 1, 1, 2)                                   # correct
r("A2", 1, 2, 3, None, "\n  depends: [A1]")       # incorrect
r("A3", 1, 1, 4, "c", "\n  depends: [A2]")        # prereq concealed (requires A2)
r("A4", 1, 1, 1, None, "\n  depends: [Z9]")       # prereq (no rule)
r("A5", 1, 1, 1, None, "\n  depends: ['Other!A1']")  # warn, prereq
r("A6", 1, 1, 2, None, "\n  mode: penalty")       # correct, 0
r("A7", 1, 1, 2, "X", "\n  depends: [A6, A1]")    # warn flags, correct
r("A8", 1, 9, 5, "Fc", "")                        # fatal incorrect, concealed
r("A9", 1, 1, 6, None, "\n  mode: penalty")      # skipped 0/6
r("A10", 1, 1, 6, "M")                            # manual
r("A11", 1, 1, 6, "C")                            # skipped concealed
r = sheet("T")
r("B1", 1, 1, 3); r("B2", 1, 2, 4)                # 3 < 5 -> threshold
r = sheet("U")
r("B1", 1, 1, 3)
r = sheet("V")
r("B1", 1, 2, 3, None, "\n  mode: penalty")       # -3 < 1 -> default msg
k.save(d + "/key4.xlsx"); s.save(d + "/sub4.xlsx")
