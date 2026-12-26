"""HTTP cursor and page size conventions."""

import base64
import json
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, overload

from fastapi import Query

from api.core.errors import APIError

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 100
_MAX_CURSOR_LENGTH = 512
PageLimit = Annotated[
    int,
    Query(
        ge=1,
        le=MAX_PAGE_SIZE,
        description=(
            f"Maximum number of records to return (default {DEFAULT_PAGE_SIZE}, "
            f"maximum {MAX_PAGE_SIZE})."
        ),
    ),
]
PageCursor = Annotated[
    str | None,
    Query(description="Opaque continuation cursor returned as next_cursor by the previous page."),
]


def encode_cursor(*values: str) -> str:
    payload = json.dumps(values, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


@overload
def decode_cursor[T](cursor: str | None, parser: Callable[[str], T], /) -> tuple[T] | None: ...


@overload
def decode_cursor[T, U](
    cursor: str | None, first: Callable[[str], T], second: Callable[[str], U], /
) -> tuple[T, U] | None: ...


def decode_cursor(
    cursor: str | None, /, *parsers: Callable[[str], object]
) -> tuple[object, ...] | None:
    if cursor is None:
        return None
    try:
        if not cursor or len(cursor) > _MAX_CURSOR_LENGTH:
            raise ValueError
        padded = cursor + "=" * (-len(cursor) % 4)
        values = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
        if (
            not isinstance(values, list)
            or len(values) != len(parsers)
            or not all(isinstance(value, str) for value in values)
            or encode_cursor(*values) != cursor
        ):
            raise ValueError
        return tuple(parser(value) for parser, value in zip(parsers, values, strict=True))
    except (ValueError, OverflowError, RecursionError):
        raise APIError(400, "invalid_cursor", "Pagination cursor is invalid") from None


def parse_cursor_timestamp(value: str) -> datetime:
    timestamp = datetime.fromisoformat(value)
    if timestamp.utcoffset() is None:
        raise ValueError
    return timestamp


def parse_cursor_offset(value: str) -> int:
    offset = int(value)
    if offset < 0:
        raise ValueError
    return offset
