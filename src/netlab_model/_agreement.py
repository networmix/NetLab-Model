"""Compare repeated statements of a field after each has been resolved."""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

import numpy as np

from ._columns import Ints
from ._integer_text import number_repr
from ._records import Entry, Refusal, Refused, member_agreement_message, plain_value, refuse

T = TypeVar("T")


def agree_resolved(
    entry: Entry,
    resolve: Callable[[Entry], T],
    equal: Callable[[T, T], bool],
    field: str,
    *,
    elements: tuple[str, ...] = (),
) -> T:
    """Resolve each statement of a field on its own and return their common value, or refuse."""
    if not entry.others:
        return resolve(entry)
    values = resolve_contributions(entry, resolve)
    first, result = values[0]
    for other, value in values[1:]:
        if not equal(result, value):
            raise refuse(
                "stated-twice",
                member_agreement_message(
                    f"conflicting statements for {field}: "
                    f"{number_repr(plain_value(first))} and {number_repr(plain_value(other))}",
                    first.place,
                    other.place,
                ),
                first.place,
                other.place,
                elements=elements,
            )
    return result


def resolve_contributions(entry: Entry, resolve: Callable[[Entry], T]) -> list[tuple[Entry, T]]:
    values: list[tuple[Entry, T]] = []
    issues: list[Refusal] = []
    for statement in (entry, *entry.others):
        try:
            values.append((statement, resolve(statement)))
        except Refused as error:
            issues.extend(error.refusals)
    if issues:
        raise Refused(issues)
    return values


def equal_rows(left: Ints, right: Ints) -> bool:
    """Whether two sets of targets are equal. One list of targets can stand for all contexts."""
    if left.shape[-1] != right.shape[-1]:
        return False
    left_count, right_count = len(left) if left.ndim > 1 else 1, len(right) if right.ndim > 1 else 1
    return (left_count == right_count or min(left_count, right_count) == 1) and bool((left == right).all())


def packed_rows(rows: Ints) -> Ints:
    present = rows >= 0
    if rows.ndim == 1:
        return rows[present]
    width = int(present.sum(axis=1).max(initial=0))
    if present.all():
        return rows
    packed = np.full((len(rows), width), -1, dtype=np.int64)
    packed[present.nonzero()[0], (present.cumsum(axis=1) - 1)[present]] = rows[present]
    return packed
