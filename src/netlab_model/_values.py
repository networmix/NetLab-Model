"""The values that campaigns set: how an answer writes them, when two are one value, and their order."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from fractions import Fraction
from typing import cast

from ._grammar import address_order
from ._integer_text import decimal_text, model_number
from ._records import Number, RecordValue

RankValue = str | Number | bool


def exact_value(value: RecordValue | None) -> RecordValue | None:
    """A written value with its numbers exact."""
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        return {key: cast(RecordValue, exact_value(item)) for key, item in value.items()}
    if isinstance(value, Sequence):
        return tuple(cast(RecordValue, exact_value(item)) for item in value)
    return model_number(value)


def value_form(value: RecordValue | None) -> Mapping[str, RecordValue]:
    """A value as an answer writes it. The form names its type, and so do those of the items inside it."""
    if value is None:
        return {"absent": True}
    if isinstance(value, Mapping):
        return {"value": {key: value_form(item) for key, item in value.items()}}
    if isinstance(value, Sequence) and not isinstance(value, str):
        return {"value": tuple(map(value_form, value))}
    if isinstance(value, float):
        value = model_number(value)
    if isinstance(value, Fraction):
        return {"number": f"{decimal_text(value.numerator)}/{decimal_text(value.denominator)}"}
    return {"value": value}


def form_key(form: object) -> str:
    """The identity of one form, or of a map or list of them: equal for equal values, whatever holds them."""
    return json.dumps(form, sort_keys=True, default=dict)


def written_key(value: RecordValue | None) -> str:
    """The identity of a value of the model, the same as that of its form in an answer."""
    return form_key(value_form(value))


def rank_value(value: RecordValue | None) -> RankValue | None:
    """A rank compares text, numbers and flags. Anything else gives none."""
    if isinstance(value, float):
        return model_number(value)
    return value if isinstance(value, (str, int, Fraction, bool)) else None


def value_rank(value: RecordValue) -> tuple[int, object]:
    """Sort flags, numbers, text and then everything else."""
    rank = rank_value(value)
    if rank is None:
        return 3, written_key(value)
    return 0 if isinstance(rank, bool) else 2 if isinstance(rank, str) else 1, rank


def name_rank(address: str, identity: str) -> str:
    """Text that sorts by address, with numeric indices as numbers, and then by identity."""

    def index_text(kind: int, index: int | str) -> str:
        digits = str(index) if kind else decimal_text(cast(int, index))
        return f"1{digits}" if kind else f"0{len(digits):09d}{digits}"

    # No name holds control characters. An address sorts before a further step, and that before an index.
    steps = (
        "\2".join((name, *(index_text(*index) for index in indices)))
        for name, indices in address_order(address)
    )
    return "\1".join(steps) + "\0" + identity


def value_text(value: RecordValue | None) -> str:
    """A value in the text of a message."""
    if value is None:
        return "unwritten"
    if isinstance(value, Mapping):
        return "{" + ", ".join(f"{key}: {value_text(item)}" for key, item in value.items()) + "}"
    if isinstance(value, Sequence) and not isinstance(value, str):
        return "[" + ", ".join(map(value_text, value)) + "]"
    return repr(value) if isinstance(value, str) else str(value)
