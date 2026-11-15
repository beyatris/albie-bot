"""In-memory stand-in for gspread.Spreadsheet.

Implements only the three methods SheetsClient uses, interpreting the request
shapes it sends. batch_update is all-or-nothing, like the real API.
"""

import copy
import re
from typing import Any


class FakeSpreadsheet:
    def __init__(self) -> None:
        self.sheets: dict[str, dict[str, Any]] = {}  # title -> {"id": int, "grid": list[list]}
        self.calls: list[str] = []
        self.fail_next_batch_update = False

    # helpers for tests
    def add_tab(self, title: str, rows: list[list[Any]], sheet_id: int | None = None) -> None:
        sid = sheet_id if sheet_id is not None else len(self.sheets) + 100
        self.sheets[title] = {"id": sid, "grid": [list(r) for r in rows]}

    def grid(self, title: str) -> list[list[Any]]:
        return self.sheets[title]["grid"]

    # gspread.Spreadsheet API subset
    def fetch_sheet_metadata(self, params=None):
        self.calls.append("metadata")
        return {
            "sheets": [{"properties": {"title": t, "sheetId": s["id"]}} for t, s in self.sheets.items()]
        }

    def values_batch_get(self, ranges, params=None):
        self.calls.append("batch_get")
        return {"valueRanges": [{"range": r, "values": self._get(r)} for r in ranges]}

    def batch_update(self, body):
        self.calls.append("batch_update")
        if self.fail_next_batch_update:
            self.fail_next_batch_update = False
            raise RuntimeError("API error")
        staged = copy.deepcopy(self.sheets)
        for req in body["requests"]:
            (kind, args), = req.items()
            getattr(self, f"_{kind}")(staged, args)
        self.sheets = staged

    # internals
    def _get(self, rng: str) -> list[list[Any]]:
        m = re.fullmatch(r"'((?:[^']|'')+)'(?:!(.+))?", rng)
        title, part = m.group(1).replace("''", "'"), m.group(2)
        grid = self.sheets[title]["grid"]
        if part is None:
            rows = grid
        elif part == "1:1":
            rows = grid[:1]
        elif part == "A:A":
            rows = [r[:1] for r in grid]
        else:
            raise NotImplementedError(part)
        rows = [self._trim(r) for r in rows]
        while rows and not rows[-1]:
            rows.pop()
        return rows

    @staticmethod
    def _trim(row: list[Any]) -> list[Any]:
        row = list(row)
        while row and row[-1] in ("", None):
            row.pop()
        return row

    @staticmethod
    def _value(cell: dict[str, Any]) -> Any:
        if not cell:
            return ""
        (_, v), = cell["userEnteredValue"].items()
        return v

    def _by_id(self, staged, sheet_id):
        for s in staged.values():
            if s["id"] == sheet_id:
                return s
        raise KeyError(sheet_id)

    def _addSheet(self, staged, args):
        props = args["properties"]
        if props["title"] in staged:
            raise ValueError("duplicate sheet")
        staged[props["title"]] = {"id": props["sheetId"], "grid": []}

    def _updateCells(self, staged, args):
        grid = self._by_id(staged, args["start"]["sheetId"])["grid"]
        r0, c0 = args["start"]["rowIndex"], args["start"]["columnIndex"]
        for dr, row in enumerate(args["rows"]):
            while len(grid) <= r0 + dr:
                grid.append([])
            target = grid[r0 + dr]
            for dc, cell in enumerate(row["values"]):
                while len(target) <= c0 + dc:
                    target.append("")
                target[c0 + dc] = self._value(cell)

    def _appendCells(self, staged, args):
        grid = self._by_id(staged, args["sheetId"])["grid"]
        while grid and not any(c not in ("", None) for c in grid[-1]):
            grid.pop()
        for row in args["rows"]:
            grid.append([self._value(c) for c in row["values"]])
