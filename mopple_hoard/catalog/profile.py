"""Repeatable profiles over a bounded row sample and a bounded distinct probe."""

import json
import math
import re
from datetime import date, datetime, time
from decimal import Decimal

SAMPLE_LIMIT = 1000
DISTINCT_LIMIT = 25

_YEAR = r"[0-9]{4}"
_PART = r"[0-9]{1,2}"
_CLOCK = r"[0-9]{2}:[0-9]{2}"
_DATE = rf"{_YEAR}-{_PART}-{_PART}"
_FORMATS = [
    (rf"{_DATE}[ T]{_CLOCK}:[0-9]{{2}}(?:\.[0-9]{{1,6}})?(?:Z|[+-][0-9]{{2}}:?[0-9]{{2}})?", None),
    (rf"{_DATE}[ T]{_CLOCK}", None),
    (_DATE, "%Y-%m-%d"),
    (rf"{_YEAR}/{_PART}/{_PART}", "%Y/%m/%d"),
    (rf"{_PART}/{_PART}/{_YEAR}", "%d/%m/%Y"),
    (rf"{_PART}/{_PART}/{_YEAR}", "%m/%d/%Y"),
    (rf"{_PART}-{_PART}-{_YEAR}", "%d-%m-%Y"),
    (rf"{_PART}-{_PART}-{_YEAR}", "%m-%d-%Y"),
    (rf"{_PART}\.{_PART}\.{_YEAR}", "%d.%m.%Y"),
    (rf"{_PART}/{_PART}/{_PART}", "%d/%m/%y"),
    (rf"{_PART}/{_PART}/{_PART}", "%m/%d/%y"),
    (rf"{_PART}-{_PART}-{_PART}", "%d-%m-%y"),
    (rf"{_PART}-{_PART}-{_PART}", "%m-%d-%y"),
    (rf"{_PART}\.{_PART}\.{_PART}", "%d.%m.%y"),
    (rf"{_CLOCK}:[0-9]{{2}}", "%H:%M:%S"),
    (_CLOCK, "%H:%M"),
]
_COMPACT_FORMATS = [(r"[0-9]{8}", "%Y%m%d"), (r"[0-9]{6}", "%y%m%d"),
                    (r"[0-9]{6}", "%Y%m"), (r"[0-9]{4}", "%Y")]
_TEMPORAL_NAME = re.compile(
    r"(?i)(?:^|_)(?:date|datetime|time|timestamp|day|year|at|on)(?:_|$)"
)
_TEMPORAL_TYPE = re.compile(r"(?i)^(?:date|datetime|time\b|timestamp|timestamptz)")


def _formats(value: str, compact: bool) -> set[str]:
    matches = set()
    candidates = _FORMATS + _COMPACT_FORMATS if compact else _FORMATS
    for pattern, fmt in candidates:
        if not re.fullmatch(pattern, value):
            continue
        if fmt is None:
            separator = "T" if "T" in value else " "
            fmt = f"%Y-%m-%d{separator}%H:%M"
            tail = value.split(separator, 1)[1]
            if tail.count(":") >= 2:
                fmt += ":%S"
            if "." in tail:
                fmt += ".%f"
            if re.search(r"Z$|[+-]", tail):
                fmt += "%z"
        try:
            datetime.strptime(value, fmt)
        except ValueError:
            continue
        matches.add(fmt)
    return matches


def infer_date_format(values: list, name: str, declared_type: str) -> str | None:
    if not values:
        return None
    if all(isinstance(value, (date, time)) for value in values):
        types = {type(value) for value in values}
        if len(types) == 1:
            return {date: "DATE", datetime: "TIMESTAMP", time: "TIME"}.get(type(values[0]))
        return None
    compact = bool(_TEMPORAL_NAME.search(name) or _TEMPORAL_TYPE.match(declared_type))
    common = None
    if any(type(value) not in (str, int) for value in values):
        return None
    for value in dict.fromkeys(str(value) for value in values):
        matches = _formats(value, compact)
        common = matches if common is None else common & matches
        if not common:
            return None
    return next(iter(common)) if len(common) == 1 else None


def _json_value(value):
    if isinstance(value, bytes):
        return {"hex": value.hex()}
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, float):
        if not math.isfinite(value):
            return str(value)
        return int(value) if value.is_integer() else value
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, Decimal) and value.is_finite() and value == value.to_integral_value():
        return int(value)
    return str(value)


def encode_json(value) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def profile_column(values: list, name: str, declared_type: str) -> dict:
    non_null = [value for value in values if value is not None]
    distinct_count = len({encode_json(_json_value(value)) for value in non_null})
    non_null_count = len(non_null)
    return {
        "non_null_count": non_null_count,
        "distinct_count": distinct_count,
        "distinct_ratio": distinct_count / non_null_count if non_null_count else None,
        "is_unique": bool(non_null_count and distinct_count * 100 >= 95 * non_null_count),
        "date_format": infer_date_format(non_null, name, declared_type),
    }


def categorical_values(values: list) -> list | None:
    if len(values) > DISTINCT_LIMIT:
        return None
    return sorted((_json_value(value) for value in values), key=encode_json)
