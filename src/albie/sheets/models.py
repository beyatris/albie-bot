"""Row models for every tab. Field order is column order: the models ARE the schema.

Conventions:
- Quantities are in base units (g, ml, pcs). Money is PHP.
- Timestamps are written as Manila local time "YYYY-MM-DD HH:MM:SS"; dates as "YYYY-MM-DD".
- The first field of each model is its key column.
- Logged rows are append-only; corrections are reversal rows that point at the original.
"""

import re
import secrets
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, ClassVar, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field

from albie.clock import TZ, now

TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"


def _to_manila(value: datetime) -> datetime:
    return value.replace(tzinfo=TZ) if value.tzinfo is None else value.astimezone(TZ)


# Google Sheets stores dates typed by hand as serial numbers: days since 1899-12-30,
# with the time of day as the fraction. Without this, Pydantic would read 46000 as
# a Unix timestamp (a date in 1970) without complaint.
_SHEETS_EPOCH = datetime(1899, 12, 30)
_NUMBER = re.compile(r"-?\d+(\.\d+)?")


def _serial_or_value(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) or (isinstance(value, str) and _NUMBER.fullmatch(value)):
        return _SHEETS_EPOCH + timedelta(days=float(value))
    return value


def _serial_to_date(value: Any) -> Any:
    value = _serial_or_value(value)
    return value.date() if isinstance(value, datetime) else value


SheetDate = Annotated[date, BeforeValidator(_serial_to_date)]
Timestamp = Annotated[datetime, BeforeValidator(_serial_or_value), AfterValidator(_to_manila)]
Qty = Decimal
Money = Annotated[Decimal, Field(decimal_places=2)]


# Expense categories for purchases, matched by the financial-statements Sheet.
# Cost of goods: ingredients, packaging, fuel (LPG). The rest are operating expenses.
ExpenseCategory = Literal[
    "ingredients",
    "packaging",
    "fuel",
    "utilities",
    "rent",
    "labor",
    "delivery",
    "supplies",
    "equipment",
    "repairs",
    "marketing",
    "fees",
    "other",
]


def new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(4)}"


class Row(BaseModel):
    # coerce_numbers_to_str: an ID typed by hand as 1 is read as "1", not rejected.
    model_config = ConfigDict(extra="forbid", coerce_numbers_to_str=True)
    TAB: ClassVar[str]

    @classmethod
    def headers(cls) -> list[str]:
        return list(cls.model_fields)

    @classmethod
    def key_field(cls) -> str:
        return cls.headers()[0]

    def to_cells(self) -> list[Any]:
        return [to_cell(getattr(self, name)) for name in self.headers()]

    @classmethod
    def from_cells(cls, cells: list[Any]) -> "Row":
        padded = list(cells) + [""] * (len(cls.headers()) - len(cells))
        data = {name: from_cell(value) for name, value in zip(cls.headers(), padded)}
        return cls.model_validate({k: v for k, v in data.items() if v is not None})


def to_cell(value: Any) -> Any:
    """Python value -> JSON-able cell value (None, bool, number, str)."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return _to_manila(value).strftime(TIMESTAMP_FORMAT)
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def from_cell(value: Any) -> Any:
    """Cell value -> something Pydantic can validate. Blank cells become None."""
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return None
    if isinstance(value, float):
        return str(value)  # avoid binary float noise when it becomes a Decimal
    return value.strip() if isinstance(value, str) else value


# --- Reference tabs (mostly edited by hand in the Sheet) ---


class Product(Row):
    TAB = "products"
    product_id: str
    name: str
    aliases: str = ""  # comma-separated, for matching Taglish names
    default_price: Money | None = None
    active: bool = True
    # "prep" = a filling/topping used only inside other recipes, never sold.
    kind: Literal["product", "prep"] = "product"
    # Preps only: grams of finished prep one batch makes. Used to show amounts in batches.
    batch_yield: Qty | None = None


class InventoryItem(Row):
    TAB = "inventory"
    item_id: str
    name: str
    aliases: str = ""
    base_unit: Literal["g", "ml", "pcs"]
    kind: Literal["ingredient", "packaging"] = "ingredient"
    pack_size_base: Qty | None = None  # e.g. 25000 for a 25 kg sack of flour
    reorder_level: Qty | None = None
    is_key: bool = False  # included in the weekly count
    last_counted_at: Timestamp | None = None
    # Grams per millilitre, for a liquid kept in g so receipts printed in mL/L can convert.
    density_g_per_ml: Qty | None = None
    # What one pack (pack_size_base) costs in PHP; costing uses it only when there's no purchase yet.
    pack_price: Money | None = None


class RecipeLine(Row):
    TAB = "recipes"
    product_id: str
    item_id: str
    qty_base_per_unit: Qty
    note: str = ""


# --- Logged tabs (written by the bot, append-only) ---


class StockMovement(Row):
    TAB = "stock_movements"
    movement_id: str = Field(default_factory=lambda: new_id("M"))
    created_at: Timestamp = Field(default_factory=now)
    effective_date: SheetDate
    item_id: str
    qty_delta_base: Qty
    reason: Literal["purchase", "sale", "adjustment", "count_correction", "reversal", "experiment"]
    ref_type: str = ""
    ref_id: str = ""
    reverses_movement_id: str = ""
    note: str = ""
    user_id: int | None = None


class Sale(Row):
    TAB = "sales"
    sale_id: str = Field(default_factory=lambda: new_id("S"))
    created_at: Timestamp = Field(default_factory=now)
    sale_date: SheetDate
    product_id: str
    qty: Qty
    unit_price: Money
    total: Money
    source: Literal["text", "checkin", "order"]
    reverses_sale_id: str = ""
    note: str = ""
    user_id: int | None = None


class Purchase(Row):
    TAB = "purchases"
    purchase_id: str = Field(default_factory=lambda: new_id("P"))
    receipt_id: str = ""
    created_at: Timestamp = Field(default_factory=now)
    purchase_date: SheetDate
    vendor: str = ""
    item_id: str = ""  # blank = expense only, no stock movement
    raw_description: str = ""
    qty_entered: Qty | None = None
    unit_entered: str = ""
    qty_base: Qty | None = None
    unit_price: Money | None = None
    line_total: Money
    receipt_total: Money | None = None
    confidence: Literal["high", "low"] = "high"
    reverses_purchase_id: str = ""
    user_id: int | None = None
    category: ExpenseCategory | Literal[""] = ""  # blank only on rows from before categories
    # Telegram file reference for the receipt photo: "photo:<id>" or "doc:<id>". Blank = none kept.
    photo: str = ""


class Order(Row):
    TAB = "orders"
    order_id: str = Field(default_factory=lambda: new_id("O"))
    form_row: int | None = None
    received_at: Timestamp = Field(default_factory=now)
    customer_name: str
    contact: str = ""
    product_id: str
    qty: Qty
    unit_price: Money | None = None
    total: Money | None = None
    pickup_date: SheetDate
    fulfilment: Literal["pickup", "delivery"] = "pickup"
    address: str = ""
    status: Literal["new", "confirmed", "fulfilled", "cancelled"] = "new"
    payment_status: Literal["unpaid", "partial", "paid"] = "unpaid"
    amount_paid: Money = Decimal("0")
    notes: str = ""
    updated_at: Timestamp = Field(default_factory=now)


class DailyStatus(Row):
    TAB = "daily_status"
    date: SheetDate
    status: Literal["logged", "closed", "unconfirmed"]
    updated_at: Timestamp = Field(default_factory=now)
    user_id: int | None = None


class Usage(Row):
    TAB = "usage"
    ts: Timestamp = Field(default_factory=now)
    model: str
    purpose: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    latency_ms: int
    ok: bool
    cost_usd: Qty | None = None  # computed from token counts; blank on rows from before this column


class Meta(Row):
    """Small key/value store for bot state, e.g. the last processed form row."""

    TAB = "meta"
    key: str
    value: str


ALL_ROWS: list[type[Row]] = [
    Product,
    InventoryItem,
    RecipeLine,
    StockMovement,
    Sale,
    Purchase,
    Order,
    DailyStatus,
    Usage,
    Meta,
]
