"""Wire types and timestamp representation shared by the Collector APIs."""

import re
from datetime import datetime, timedelta, timezone
from typing import Annotated

from pydantic import AfterValidator, BeforeValidator, Field

RETENTION = timedelta(days=7)
Identifier = Annotated[str, Field(min_length=1, pattern=r"\S")]
Count = Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]


def require_timestamp(value):
    if not isinstance(value, str) or "T" not in value:
        raise ValueError("expected an ISO 8601 UTC timestamp")
    return value


def require_utc(value: datetime):
    if value.utcoffset() != timedelta(0):
        raise ValueError("timestamp must have UTC offset zero")
    return value


UtcTimestamp = Annotated[datetime, BeforeValidator(require_timestamp), AfterValidator(require_utc)]


def utc_text(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")

# A Kubernetes Time may carry nine fractional digits. datetime alone truncates the
# last three and would merge distinct measurements (including idempotency keys).
_NATIVE_UTC = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(?:Z|\+00:00)")


def native_utc(value: str) -> str:
    match = _NATIVE_UTC.fullmatch(value)
    if not match:
        raise ValueError("expected an ISO 8601 UTC timestamp with at most nine fractional digits")
    datetime.fromisoformat(match[1])  # Validate calendar date and clock components.
    fraction = (match[2] or "").ljust(9, "0")
    # Retain the existing microsecond representation when it is exact.
    return match[1] + "." + (fraction[:6] if fraction.endswith("000") else fraction) + "Z"


NativeTimestamp = Annotated[str, AfterValidator(native_utc)]
