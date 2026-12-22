"""Row admission for a model build and its intermediate endpoint matrices."""

import operator
from contextvars import ContextVar
from math import inf

from ._integer_text import decimal_text
from ._records import Place, Refusal, refuse

DEFAULT_MAX_ROWS = 10_000_000
# Selections on a built model have no limit.
row_limit: ContextVar[float] = ContextVar("row_limit", default=inf)


class TooLarge(Exception):
    """Stop the build past every handler that collects refusals. The build call raises it as `Refused`."""

    def __init__(self, refusals: tuple[Refusal, ...]) -> None:
        self.refusals = refusals


def checked_max_rows(value: int) -> int:
    message = "max_rows must be a whole number of 1 or more"
    if isinstance(value, bool):
        raise refuse("type", message)
    try:
        limit = operator.index(value)
    except TypeError:
        raise refuse("type", message) from None
    if limit < 1:
        raise refuse("range", message)
    return limit


def admit(rows: int, label: str, *places: Place, elements: tuple[str, ...] = (), pairs: bool = False) -> None:
    limit = row_limit.get()
    if rows > limit:
        size = decimal_text(rows)
        action = f"pair up to {size} combinations of ends" if pairs else f"build {size} rows"
        error = refuse(
            "too-large",
            f"{label} would {action} (max_rows={decimal_text(int(limit))}). "
            "Reduce the number of rows or pass a larger max_rows",
            *places,
            elements=elements,
        )
        raise TooLarge(error.refusals)
