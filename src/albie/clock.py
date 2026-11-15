"""The business runs on Manila time. Every date and timestamp goes through here."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Manila")


def now() -> datetime:
    return datetime.now(TZ)


def today() -> date:
    return now().date()
