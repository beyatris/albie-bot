"""Async access to the Google Sheet.

- Every gspread call runs in a worker thread (asyncio.to_thread).
- Reads of several tabs are one API call (values.batchGet).
- Every write goes through `commit`, which holds a single asyncio lock and sends
  ONE spreadsheets.batchUpdate. That request is atomic: either all rows land or none do.
- Appends use typed cell values (stringValue, numberValue, ...), so text such as
  "=IMPORTXML(...)" from a form or chat is stored literally, never run as a formula.
"""

import asyncio
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Annotated, Any, TypeVar

import gspread
from gspread.http_client import BackOffHTTPClient
from pydantic import TypeAdapter, ValidationError

from albie.sheets.models import ALL_ROWS, Meta, Row, from_cell, to_cell

log = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
R = TypeVar("R", bound=Row)


class SchemaMismatch(Exception):
    """A tab's header row doesn't match the code. The bot never rewrites existing headers."""


@dataclass(frozen=True)
class RowUpdate:
    """Change some cells of the row whose key column equals `key`.

    With upsert=True a missing row is appended instead, built from key + fields.
    """

    model: type[Row]
    key: str
    fields: dict[str, Any] = field(default_factory=dict)
    upsert: bool = False


def _validate_field(model: type[Row], name: str, value: Any) -> Any:
    """Validate one value against the model's type for that column (same rules as appends)."""
    info = model.model_fields[name]
    annotation = Annotated[info.annotation, *info.metadata] if info.metadata else info.annotation
    return TypeAdapter(annotation).validate_python(value)


def _normalise_key(model: type[Row], raw: Any) -> str:
    """Key as the bot writes it, so a hand-typed date serial matches "2026-11-15"."""
    return str(to_cell(_validate_field(model, model.key_field(), from_cell(raw))))


def _quote(tab: str) -> str:
    return "'" + tab.replace("'", "''") + "'"


def _cell_data(value: Any) -> dict[str, Any]:
    value = to_cell(value)
    if value is None or value == "":
        return {}
    if isinstance(value, bool):
        return {"userEnteredValue": {"boolValue": value}}
    if isinstance(value, (int, float)):
        return {"userEnteredValue": {"numberValue": value}}
    return {"userEnteredValue": {"stringValue": str(value)}}


def _row_data(cells: Sequence[Any]) -> dict[str, Any]:
    return {"values": [_cell_data(v) for v in cells]}


class SheetsClient:
    def __init__(self, spreadsheet: Any, models: Sequence[type[Row]] = ALL_ROWS) -> None:
        self._ss = spreadsheet
        self._models = list(models)
        self._sheet_ids: dict[str, int] = {}
        self._lock = asyncio.Lock()

    @classmethod
    def connect(cls, service_account_file: str, sheet_id: str) -> "SheetsClient":
        """Synchronous; call once at startup via asyncio.to_thread."""
        gc = gspread.service_account(
            filename=service_account_file, scopes=SCOPES, http_client=BackOffHTTPClient
        )
        return cls(gc.open_by_key(sheet_id))

    async def _call(self, fn: Callable[..., Any], *args: Any) -> Any:
        return await asyncio.to_thread(fn, *args)

    # ---------- bootstrap ----------

    async def bootstrap(self) -> None:
        """Create missing tabs and headers. Safe to run on every start.

        Existing tabs: an empty header row is filled in; new trailing columns are
        added; the user's own columns to the right of the bot's are left alone;
        any other difference raises SchemaMismatch and nothing is changed.
        """
        meta = await self._call(self._ss.fetch_sheet_metadata)
        self._sheet_ids = {
            s["properties"]["title"]: s["properties"]["sheetId"] for s in meta.get("sheets", [])
        }
        existing = [m for m in self._models if m.TAB in self._sheet_ids]
        current = await self._read_header_rows([m.TAB for m in existing])

        requests: list[dict[str, Any]] = []
        problems: list[str] = []
        next_id = max(self._sheet_ids.values(), default=0) + 1
        for model in self._models:
            expected = model.headers()
            if model.TAB not in self._sheet_ids:
                self._sheet_ids[model.TAB] = next_id
                requests.append(self._add_sheet_request(model.TAB, next_id, len(expected)))
                requests.append(self._header_request(model.TAB, 0, expected))
                log.info("creating tab", extra={"tab": model.TAB})
                next_id += 1
                continue
            have = current.get(model.TAB, [])
            if have[: len(expected)] == expected:
                continue  # extra columns on the right are the user's own; leave them alone
            if have == expected[: len(have)]:
                requests.append(self._header_request(model.TAB, len(have), expected[len(have) :]))
                log.info("adding columns", extra={"tab": model.TAB, "columns": expected[len(have) :]})
            else:
                problems.append(f"{model.TAB}: expected {expected}, found {have}")

        if problems:
            raise SchemaMismatch(
                "Header rows don't match the code:\n"
                + "\n".join(problems)
                + "\nThe bot's columns must come first, in this order. Your own columns can go"
                " to the right of them. If this version added a column, move your columns"
                " one place to the right to make room."
            )
        if requests:
            await self._call(self._ss.batch_update, {"requests": requests})
        log.info("sheet schema ok", extra={"created_or_changed": len(requests)})

    def _add_sheet_request(self, tab: str, sheet_id: int, columns: int) -> dict[str, Any]:
        return {
            "addSheet": {
                "properties": {
                    "sheetId": sheet_id,
                    "title": tab,
                    "gridProperties": {"frozenRowCount": 1, "columnCount": max(columns, 26)},
                }
            }
        }

    def _header_request(self, tab: str, start_col: int, headers: list[str]) -> dict[str, Any]:
        return {
            "updateCells": {
                "start": {"sheetId": self._sheet_ids[tab], "rowIndex": 0, "columnIndex": start_col},
                "rows": [_row_data(headers)],
                "fields": "userEnteredValue",
            }
        }

    async def _read_header_rows(self, tabs: list[str]) -> dict[str, list[str]]:
        if not tabs:
            return {}
        ranges = [f"{_quote(t)}!1:1" for t in tabs]
        result = await self._call(self._ss.values_batch_get, ranges)
        rows = [vr.get("values", [[]]) for vr in result.get("valueRanges", [])]
        return {t: [str(c).strip() for c in (r[0] if r else [])] for t, r in zip(tabs, rows)}

    # ---------- reads ----------

    async def read(self, model: type[R]) -> list[R]:
        return (await self.read_many([model]))[model]  # type: ignore[return-value]

    async def read_many(self, models: Sequence[type[Row]]) -> dict[type[Row], list[Row]]:
        """Read whole tabs in one API call. Invalid rows are logged and skipped."""
        ranges = [_quote(m.TAB) for m in models]
        result = await self._call(
            self._ss.values_batch_get, ranges, {"valueRenderOption": "UNFORMATTED_VALUE"}
        )
        out: dict[type[Row], list[Row]] = {}
        for model, vr in zip(models, result.get("valueRanges", [])):
            out[model] = self._parse(model, vr.get("values", []))
        return out

    async def read_raw(self, model: type[Row]) -> list[tuple[int, list[Any]]]:
        """Non-blank rows as (sheet row number, cells), without validating them. For rows people
        type by hand that the bot has to look at before they are valid (e.g. a blank order_id)."""
        ranges = [_quote(model.TAB)]
        result = await self._call(
            self._ss.values_batch_get, ranges, {"valueRenderOption": "UNFORMATTED_VALUE"}
        )
        values = result["valueRanges"][0].get("values", [])
        headers = [str(c).strip() for c in values[0]] if values else []
        expected = model.headers()
        if headers[: len(expected)] != expected:
            raise SchemaMismatch(f"{model.TAB}: header row changed; expected {expected}, found {headers}")
        return [
            (i, list(cells[: len(expected)]))
            for i, cells in enumerate(values[1:], start=2)
            if any(str(c).strip() for c in cells)
        ]

    def _parse(self, model: type[R], values: list[list[Any]]) -> list[R]:
        headers = [str(c).strip() for c in values[0]] if values else []
        expected = model.headers()
        if headers[: len(expected)] != expected:
            raise SchemaMismatch(f"{model.TAB}: header row changed; expected {expected}, found {headers}")
        rows: list[R] = []
        for i, cells in enumerate(values[1:], start=2):
            if not any(str(c).strip() for c in cells):
                continue
            try:
                rows.append(model.from_cells(cells[: len(expected)]))  # type: ignore[arg-type]
            except ValidationError as exc:
                # Field names only: cell values may contain customer details.
                bad = sorted({str(e["loc"][0]) for e in exc.errors() if e["loc"]})
                log.warning("skipping invalid row", extra={"tab": model.TAB, "row": i, "fields": bad})
        return rows

    async def get_meta(self, key: str) -> str | None:
        for row in await self.read(Meta):
            if row.key == key:
                return row.value
        return None

    async def set_meta(self, key: str, value: str) -> None:
        await self.commit(updates=[RowUpdate(Meta, key, {"value": value}, upsert=True)])

    # ---------- writes ----------

    async def commit(
        self, appends: Sequence[Row] = (), updates: Sequence[RowUpdate] = ()
    ) -> None:
        """Write appends and in-place updates across any tabs, atomically, in one request."""
        if not appends and not updates:
            return
        async with self._lock:
            requests: list[dict[str, Any]] = []
            updated = 0
            to_append: dict[type[Row], list[Row]] = {}
            for row in appends:
                to_append.setdefault(type(row), []).append(row)

            if updates:
                keys = await self._read_key_columns({u.model for u in updates})
                for u in updates:
                    idx = keys[u.model].get(_normalise_key(u.model, u.key))
                    if idx is None:
                        if not u.upsert:
                            raise KeyError(f"{u.model.TAB}: no row with key {u.key!r}")
                        new_row = u.model.model_validate({u.model.key_field(): u.key, **u.fields})
                        to_append.setdefault(u.model, []).append(new_row)
                        continue
                    requests.extend(self._update_requests(u, idx))
                    updated += 1

            for model, rows in to_append.items():
                requests.append(
                    {
                        "appendCells": {
                            "sheetId": self._sheet_id(model.TAB),
                            "rows": [_row_data(r.to_cells()) for r in rows],
                            "fields": "userEnteredValue",
                        }
                    }
                )
            await self._call(self._ss.batch_update, {"requests": requests})
            log.info(
                "sheet write",
                extra={"appended": {m.TAB: len(r) for m, r in to_append.items()}, "updated": updated},
            )

    async def fill_blank_key_rows(self, model: type[Row], fills: dict[int, dict[str, Any]]) -> list[int]:
        """Write cells into rows (by sheet row number) whose key cell is still blank, under the lock.
        A row someone filled in or moved since it was read is skipped. Returns the rows written."""
        if not fills:
            return []
        async with self._lock:
            result = await self._call(
                self._ss.values_batch_get, [f"{_quote(model.TAB)}!A:A"], {"valueRenderOption": "UNFORMATTED_VALUE"}
            )
            column = result["valueRanges"][0].get("values", [])
            headers = model.headers()
            requests: list[dict[str, Any]] = []
            written: list[int] = []
            for row, fields in sorted(fills.items()):
                key_cell = column[row - 1][0] if row - 1 < len(column) and column[row - 1] else ""
                if str(key_cell).strip():
                    continue
                for name, value in fields.items():
                    if name not in headers:
                        raise ValueError(f"{model.TAB} has no column {name!r}")
                    requests.append({
                        "updateCells": {
                            "start": {
                                "sheetId": self._sheet_id(model.TAB),
                                "rowIndex": row - 1,
                                "columnIndex": headers.index(name),
                            },
                            "rows": [_row_data([_validate_field(model, name, value)])],
                            "fields": "userEnteredValue",
                        }
                    })
                written.append(row)
            if requests:
                await self._call(self._ss.batch_update, {"requests": requests})
                log.info("sheet write", extra={"filled": {model.TAB: len(written)}})
            return written

    async def _read_key_columns(self, models: set[type[Row]]) -> dict[type[Row], dict[str, int]]:
        ordered = list(models)
        ranges = [f"{_quote(m.TAB)}!A:A" for m in ordered]
        result = await self._call(
            self._ss.values_batch_get, ranges, {"valueRenderOption": "UNFORMATTED_VALUE"}
        )
        out: dict[type[Row], dict[str, int]] = {}
        for model, vr in zip(ordered, result.get("valueRanges", [])):
            column = vr.get("values", [])
            index: dict[str, int] = {}
            for i, cells in enumerate(column[1:], start=1):  # 0-based row index, skip header
                if cells and str(cells[0]).strip():
                    key = _normalise_key(model, cells[0])
                    if key in index:
                        raise SchemaMismatch(f"{model.TAB}: duplicate key {key!r}; fix it in the Sheet")
                    index[key] = i
            out[model] = index
        return out

    def _update_requests(self, u: RowUpdate, row_index: int) -> list[dict[str, Any]]:
        headers = u.model.headers()
        requests = []
        for name, value in u.fields.items():
            if name not in headers:
                raise ValueError(f"{u.model.TAB} has no column {name!r}")
            if name == u.model.key_field():
                raise ValueError("key columns are never updated")
            value = _validate_field(u.model, name, value)
            requests.append(
                {
                    "updateCells": {
                        "start": {
                            "sheetId": self._sheet_id(u.model.TAB),
                            "rowIndex": row_index,
                            "columnIndex": headers.index(name),
                        },
                        "rows": [_row_data([value])],
                        "fields": "userEnteredValue",
                    }
                }
            )
        return requests

    def _sheet_id(self, tab: str) -> int:
        if tab not in self._sheet_ids:
            raise RuntimeError("bootstrap() must run before writing")
        return self._sheet_ids[tab]
