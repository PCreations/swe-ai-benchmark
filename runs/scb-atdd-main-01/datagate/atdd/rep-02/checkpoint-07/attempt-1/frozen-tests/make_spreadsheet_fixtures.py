"""Regenerate the spreadsheet fixtures in data/ (not collected by pytest).

Requires openpyxl and xlwt, which are NOT runtime dependencies; only needed to
rebuild the committed binary fixtures:

    pip install --target /some/tmp openpyxl xlwt
    PYTHONPATH=/some/tmp python make_spreadsheet_fixtures.py
"""

from pathlib import Path

import openpyxl
import xlwt

DATA = Path(__file__).resolve().parent / "data"

HEADER = ["city", "name", "age"]
ROWS = [
    ["Paris", "Alice", 30],
    ["Lyon", "Bob", 25],
    ["Nice", "Carol", 41],
]
OTHER_HEADER = ["zzz", "yyy"]
OTHER_ROWS = [["other", "sheet"]]


def xlsx(path, sheets):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for title, rows in sheets:
        ws = wb.create_sheet(title)
        for r in rows:
            ws.append(r)
    wb.save(path)


def xls(path, sheets):
    wb = xlwt.Workbook()
    for title, rows in sheets:
        ws = wb.add_sheet(title)
        for i, r in enumerate(rows):
            for j, v in enumerate(r):
                ws.write(i, j, v)
    wb.save(str(path))


def main():
    people = [("People", [HEADER] + ROWS), ("Other", [OTHER_HEADER] + OTHER_ROWS)]
    xlsx(DATA / "people.xlsx", people)
    xls(DATA / "people.xls", people)
    header_only = [("Header", [HEADER]), ("Other", [OTHER_HEADER] + OTHER_ROWS)]
    xlsx(DATA / "header_only.xlsx", header_only)
    xls(DATA / "header_only.xls", header_only)


if __name__ == "__main__":
    main()
