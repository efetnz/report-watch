"""Turn report text into numbers and dates without guessing silently."""
from __future__ import annotations

import re
from datetime import date

import numpy as np
import pandas as pd

ERROR_TOKENS = {
    "#div/0!", "#n/a", "#ref!", "#value!", "#name?", "#num!", "#null!", "#error",
    "nan", "inf", "-inf", "infinity", "-infinity",
}
EMPTY_TOKENS = {"", "-", "--", "—", "null", "none"}
_CURRENCY = re.compile(r"[\s\u00a0₺$€£]|TL|TRY|USD|EUR|GBP")

DATE_FORMATS = (
    "%d.%m.%Y", "%d/%m/%Y", "%m/%d/%Y", "%Y/%m/%d", "%d-%m-%Y", "%Y%m%d",
    "%d.%m.%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S", "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y %I:%M:%S %p", "%B %d, %Y", "%d %B %Y",
)


def is_error(value) -> bool:
    if isinstance(value, float):
        return np.isinf(value)
    return isinstance(value, str) and value.strip().lower() in ERROR_TOKENS


def is_empty(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in EMPTY_TOKENS
    return bool(pd.isna(value))


def to_number(series: pd.Series, decimal: str = ".") -> pd.Series:
    """Unreadable values become NaN; the caller reports them separately."""
    if pd.api.types.is_numeric_dtype(series):
        return series.astype(float).replace([np.inf, -np.inf], np.nan)
    thousands = "," if decimal == "." else "."

    def convert(value):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value) if np.isfinite(value) else np.nan
        if not isinstance(value, str) or is_empty(value) or is_error(value):
            return np.nan
        text = _CURRENCY.sub("", value)
        percent = "%" in text
        text = text.replace("%", "").replace(thousands, "").replace(decimal, ".")
        if text.startswith("(") and text.endswith(")"):
            text = "-" + text[1:-1]
        try:
            number = float(text)
        except ValueError:
            return np.nan
        return number / 100 if percent else number

    return series.map(convert).astype(float)


def to_dates(series: pd.Series, today: date, fmt: str | None = None) -> pd.Series:
    """Parse a date column, picking the one format that fits the whole column best."""
    if pd.api.types.is_datetime64_any_dtype(series):
        out = series.dt.tz_localize(None) if series.dt.tz is not None else series
        return out.dt.normalize()
    text = series.map(lambda v: None if is_empty(v) else str(v).strip())
    if fmt:
        return pd.to_datetime(text, format=fmt, errors="coerce").dt.normalize()

    limit = pd.Timestamp(today) + pd.Timedelta(days=1)
    best, best_score = None, (-1, -1)
    for candidate in ("ISO8601", *DATE_FORMATS):
        # "20261227" is also valid ISO8601, but short numbers such as "2026" are not dates.
        parsed = pd.to_datetime(text, format=candidate, errors="coerce", utc=candidate == "ISO8601")
        if candidate == "ISO8601":
            parsed = parsed.dt.tz_localize(None)
        # Day/month order can be ambiguous, so prefer the reading without future dates.
        score = (int(parsed.notna().sum()), int((parsed <= limit).sum()))
        if score > best_score:
            best, best_score = parsed, score
    return best.dt.normalize()
