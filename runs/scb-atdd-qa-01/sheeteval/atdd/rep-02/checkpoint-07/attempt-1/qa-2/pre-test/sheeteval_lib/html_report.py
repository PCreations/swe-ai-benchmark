"""Standalone HTML report rendering."""
from __future__ import annotations

from html import escape as _escape


def escape(text) -> str:
    return _escape(text, quote=False)

NORMAL_HEADERS = ("Rule ID", "Cell", "Outcome", "Earned", "Possible")
CHECK_HEADERS = ("Rule ID", "Cell", "Check Name", "Result", "Fail Message")

STYLE = (
    "body{font-family:sans-serif;margin:2em;}"
    "table{border-collapse:collapse;margin-bottom:0.5em;}"
    "th,td{border:1px solid #999;padding:0.25em 0.6em;text-align:left;}"
    "tr.feedback td{font-style:italic;color:#555;}"
    ".threshold{color:#a00;font-weight:bold;}"
    ".subtotal{font-weight:bold;}"
    ".total{font-weight:bold;font-size:1.2em;}"
)


def _cell_td(row: dict) -> str:
    if row["concealed"]:
        return ('<td>[concealed]<span class="hint" style="display:none">'
                f'{escape(row["cell"])}</span></td>')
    return f"<td>{escape(row['cell'])}</td>"


def _td(text) -> str:
    return f"<td>{escape(str(text))}</td>"


def render_html(sheets: list[dict], total: str, check_mode: bool) -> str:
    out = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        "<title>sheeteval report</title>",
        f"<style>{STYLE}</style>",
        "</head>",
        "<body>",
        "<h1>sheeteval report</h1>",
    ]
    headers = CHECK_HEADERS if check_mode else NORMAL_HEADERS
    for sheet in sheets:
        out.append('<section class="sheet">')
        out.append(f"<h2>{escape(sheet['name'])}</h2>")
        if sheet["threshold"] is not None:
            out.append(f'<p class="threshold">{escape(sheet["threshold"])}</p>')
        else:
            out.append("<table>")
            out.append("<tr>" + "".join(f"<th>{h}</th>" for h in headers) + "</tr>")
            for row in sheet["rows"]:
                if check_mode:
                    out.append("<tr>" + _td(row["rule_id"]) + _cell_td(row) + _td(row["name"])
                               + _td("PASS" if row["passed"] else "FAIL") + _td(row["message"])
                               + "</tr>")
                else:
                    out.append("<tr>" + _td(row["rule_id"]) + _cell_td(row) + _td(row["outcome"])
                               + _td(row["earned"]) + _td(row["possible"]) + "</tr>")
                    for fb in row["feedback"]:
                        out.append(f'<tr class="feedback"><td colspan="{len(headers)}">'
                                   f"{escape(fb)}</td></tr>")
            out.append("</table>")
        out.append(f'<p class="subtotal">{escape(sheet["subtotal"])}</p>')
        out.append("</section>")
    out.append(f'<p class="total">{escape(total)}</p>')
    out.append("</body>")
    out.append("</html>")
    return "\n".join(out) + "\n"
