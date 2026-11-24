"""Wire types and timestamp representation shared by the Collector APIs."""

from datetime import datetime, timedelta, timezone
from typing import Annotated

from pydantic import AfterValidator, BeforeValidator, Field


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
