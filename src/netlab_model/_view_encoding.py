"""The canonical JSON encoding shared by resolved views and forwarding data."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from json.encoder import encode_basestring_ascii
from typing import TypeAlias, cast

from ._columns import Ints
from ._integer_text import decimal_text, exact_decimal_text, model_number


@dataclass(frozen=True, slots=True)
class IndexedPairs:
    """An array of address pairs, with an optional third value on each pair."""

    addresses: Sequence[str]
    left: Ints
    right: Ints
    tails: tuple[Ints, Sequence[Mapping[str, JsonValue]]] | None = None


JsonValue: TypeAlias = (
    str
    | int
    | float
    | Fraction
    | bool
    | Mapping[str, "JsonValue"]
    | Sequence["JsonValue"]
    | Iterator["JsonValue"]
    | IndexedPairs
)


def text_token(value: str) -> str:
    return encode_basestring_ascii(value)


def _indexed_pairs(value: IndexedPairs) -> Iterator[str]:
    addresses = value.addresses
    codes, endings = None, ()
    if value.tails is not None:
        codes, entries = value.tails
        endings = tuple("," + "".join(iter_json(entry)) + "]" if entry else "]" for entry in entries)
    yield "["
    for start in range(0, len(value.left), 8192):
        if start:
            yield ","
        stop = start + 8192
        left = cast(list[int], value.left[start:stop].tolist())
        right = cast(list[int], value.right[start:stop].tolist())
        if codes is None:
            yield ",".join(
                "[" + addresses[a] + "," + addresses[b] + "]" for a, b in zip(left, right, strict=True)
            )
        else:
            selected = cast(list[int], codes[start:stop].tolist())
            yield ",".join(
                "[" + addresses[a] + "," + addresses[b] + endings[tail]
                for a, b, tail in zip(left, right, selected, strict=True)
            )
    yield "]"


def iter_json(value: JsonValue) -> Iterator[str]:
    """Encode JSON in key order, consuming arrays supplied as iterators in order."""
    if isinstance(value, str):
        yield text_token(value)
    elif isinstance(value, bool):
        yield "true" if value else "false"
    elif isinstance(value, int):
        yield decimal_text(value)
    elif isinstance(value, (float, Fraction)):
        number = model_number(value)
        if isinstance(number, int):
            yield decimal_text(number)
        elif isinstance(value, float):
            yield repr(value)
        else:
            decimal = exact_decimal_text(number)
            yield repr(float(number)) if "/" in decimal else decimal
    elif isinstance(value, Mapping):
        yield "{"
        for index, key in enumerate(sorted(value)):
            if index:
                yield ","
            yield text_token(key) + ":"
            yield from iter_json(value[key])
        yield "}"
    elif isinstance(value, IndexedPairs):
        yield from _indexed_pairs(value)
    else:
        yield "["
        for index, item in enumerate(cast(Sequence[JsonValue] | Iterator[JsonValue], value)):
            if index:
                yield ","
            yield from iter_json(item)
        yield "]"
