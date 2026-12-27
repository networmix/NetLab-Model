"""Read the rows of a results document from its written values, in one walk.

The values are the entry of a file or of a normalized object, or data for which `is_plain` holds.

The grammar's own functions judge each scalar and each free record. This module only
goes down through the records, maps and lists between them, and does not wrap a value
that is right. A refusal gets the steps to its place on the way back up.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from types import MappingProxyType
from typing import cast

from ._grammar import supplied_value
from ._integer_text import read_fraction
from ._records import (
    Entry,
    Index,
    KeyPath,
    Place,
    RecordValue,
    Refusal,
    Refused,
    owned_value,
    plain_value,
    producer_entry,
    refuse,
)
from ._schema import NESTING, Cells, child_field, expand, mapping

Reader = Callable[[object], RecordValue]
Nullable = Callable[[Place], bool]

# The cells of a position that the walk below follows. A position with any other cell goes to the grammar.
_FOLLOWED = {
    "Record": {"con", "use", "required", "fields"},
    "Map": {"con", "use", "required", "key", "value"},
    "Seq": {"con", "use", "required", "order", "item", "length"},
}


# The types by their identity, since a class can claim to equal another, or have no hash.
_TEXT = frozenset((id(str),))
_LEAVES = frozenset(map(id, (str, int, float, bool, type(None))))
_PLAIN = _LEAVES | frozenset(map(id, (dict, list, tuple)))


def is_plain(value: object, depth: int = cast(int, NESTING["limit"])) -> bool:
    """Whether a value has only the types that a JSON file gives, or tuples, down to `depth` levels.

    Any other object may give other keys or values each time, so `producer_entry` has to read it once.
    """
    kind = type(value)
    if kind is dict:
        record = cast(dict[object, object], value)
        if not _TEXT.issuperset(map(id, map(type, record))):
            return False
        inside = record.values()
    elif kind is list or kind is tuple:
        inside = cast(Sequence[object], value)
    else:
        return id(kind) in _LEAVES
    kinds = set(map(id, map(type, inside)))
    if kinds <= _LEAVES:
        return True
    return (
        depth > 0
        and kinds <= _PLAIN
        and all(id(type(item)) in _LEAVES or is_plain(item, depth - 1) for item in inside)
    )


class _Fault(Exception):
    """A refusal on its way up. `steps` leads to the refused value, its last step first.

    `exact` says that the value has the declared form, and only its exact amount is wrong.
    `above` holds the rows read before it in the outermost list.
    """

    def __init__(self, refused: Refused, *, exact: bool) -> None:
        super().__init__()
        self.refused = refused
        self.exact = exact
        self.steps: list[str | Index] = []
        self.above: list[RecordValue] = []


def exact_value(entry: Entry, spec: Cells) -> RecordValue:
    """Decode just the exact fields of a checked value, keeping their places for refusals."""
    written = entry.value
    if spec.get("type") == "time_amount":
        if not isinstance(written, (int, float, str)) or isinstance(written, bool):
            raise refuse("type", "Write an exact amount as a number or fraction text", entry.place)
        try:
            ratio = read_fraction(written)
        except (ValueError, ZeroDivisionError, OverflowError) as error:
            raise refuse("type", "Write an exact amount as a number or fraction text", entry.place) from error
        if ratio < 0 or spec.get("positive") and ratio == 0:
            limit = "positive" if spec.get("positive") else "nonnegative"
            raise refuse("range", f"Write a {limit} exact amount", entry.place)
        return ratio.numerator if ratio.denominator == 1 else ratio
    if isinstance(written, dict):
        if spec.get("con") == "Record":
            return {key: exact_value(item, child_field(spec, key)) for key, item in written.items()}
        if spec.get("con") == "Map":
            position = expand(mapping(spec["value"]))
            return {key: exact_value(item, position) for key, item in written.items()}
    if isinstance(written, tuple) and spec.get("con") == "Seq":
        position = expand(mapping(spec["item"]))
        return tuple(exact_value(item, position) for item in written)
    return plain_value(entry)


def _judged(kind: str, key: str, spec: Cells, steps: KeyPath, nullable: Nullable) -> Reader:
    """Read a value of any shape with the functions of the grammar."""
    start = Place("", key_path=steps)

    def read(written: object) -> RecordValue:
        checked = False
        try:
            if isinstance(written, Entry):
                entry = written
            else:
                issues: list[Refusal] = []
                entry = producer_entry(written, start, issues, nullable=nullable)
                if issues:
                    raise Refused(issues)
            typed = supplied_value(kind, key, entry, spec)
            checked = True
            return owned_value(exact_value(typed, spec))
        except Refused as error:
            raise _Fault(error, exact=checked) from error

    return read


def _scalar(judged: Reader) -> Reader:
    """Read a scalar. The rows repeat few names and amounts many times, so each is judged once."""
    texts: dict[str, RecordValue] = {}
    numbers: dict[int, RecordValue] = {}

    def read(written: object) -> RecordValue:
        value = written.value if type(written) is Entry else written
        if type(value) is str:
            if value not in texts:
                texts[value] = judged(written)
            return texts[value]
        if type(value) is int:
            if value not in numbers:
                numbers[value] = judged(written)
            return numbers[value]
        return judged(written)

    return read


def _reader(kind: str, key: str, spec: Cells, steps: KeyPath, nullable: Nullable) -> Reader:
    judged = _judged(kind, key, spec, steps, nullable)
    constructor = cast(str, spec["con"])
    if constructor == "Scalar":
        return _scalar(judged)
    if not spec.keys() <= _FOLLOWED.get(constructor, set()):
        return judged

    def below(position: Cells, key: str, step: str | Index) -> Reader:
        return _reader(kind, key, position, (*steps, step), nullable)

    if constructor == "Record":
        positions = {name: child_field(spec, name) for name in mapping(spec["fields"])}
        members = {name: below(position, f"{key}.{name}", name) for name, position in positions.items()}
        required = {name for name, position in positions.items() if position.get("required")}
        if any("required_without" in position for position in positions.values()):
            return judged

        def record(written: object) -> RecordValue:
            body = cast(object, written.value) if type(written) is Entry else written
            # The grammar reads a path in a key, and says what is missing or unknown.
            if not isinstance(body, dict):
                return judged(written)
            values = cast(dict[str, object], body)
            if not required <= values.keys() <= members.keys():
                return judged(written)
            result: dict[str, RecordValue] = {}
            name = ""
            try:
                for name, value in values.items():
                    result[name] = members[name](value)
            except _Fault as fault:
                fault.steps.append(name)
                raise
            return MappingProxyType(result)

        return record

    if constructor == "Map":
        if expand(mapping(spec["key"])) != {"con": "Scalar", "type": "name"}:
            return judged
        item = below(expand(mapping(spec["value"])), key, "")

        def table(written: object) -> RecordValue:
            body = cast(object, written.value) if type(written) is Entry else written
            if not isinstance(body, dict):
                return judged(written)
            values = cast(dict[object, object], body)
            if any(type(name) is not str or not name.isascii() for name in values):
                return judged(written)
            result: dict[str, RecordValue] = {}
            name = ""
            try:
                for name, value in cast(dict[str, object], values).items():
                    result[name] = item(value)
            except _Fault as fault:
                fault.steps.append(name)
                raise
            return MappingProxyType(result)

        return table

    row = below(expand(mapping(spec["item"])), key, Index(0))
    length = spec.get("length")

    def rows(written: object) -> RecordValue:
        body = cast(object, written.value) if type(written) is Entry else written
        if not isinstance(body, (list, tuple)):
            return judged(written)
        values = cast(Sequence[object], body)
        if length is not None and length != len(values):
            return judged(written)
        result: list[RecordValue] = []
        try:
            for value in values:
                result.append(row(value))
        except _Fault as fault:
            fault.steps.append(Index(len(result)))
            fault.above = result
            raise
        return tuple(result)

    return rows


def read_rows(
    kind: str, key: str, spec: Cells, written: object, source: str, nullable: Nullable
) -> Iterator[RecordValue]:
    """Give the rows under `key` of a results document, from plain data or an entry.

    A wrong form is refused before the first row. A wrong exact amount is refused after the rows
    above its own, so that the caller can check those first.
    """
    refused: Refused | None = None
    try:
        rows = cast(Sequence[RecordValue], _reader(kind, key, spec, (key,), nullable)(written))
    except _Fault as fault:
        if fault.exact:
            # A wrong form further on is told before a wrong amount.
            place = Place(source, key_path=(key,))
            entry = (
                written
                if isinstance(written, Entry)
                else producer_entry(written, place, [], nullable=nullable)
            )
            supplied_value(kind, key, entry, spec)
        steps = (key, *reversed(fault.steps))

        def placed(at: Place) -> Place:
            return at if at.source else Place(source, key_path=(*steps, *at.key_path[len(steps) :]))

        refused = Refused(
            [replace(one, places=tuple(map(placed, one.places))) for one in fault.refused.refusals]
        )
        if not fault.exact:
            raise refused from fault.refused.__cause__
        rows = fault.above
    yield from rows
    if refused is not None:
        raise refused


def written_place(written: object, place: Place, path: KeyPath) -> Place:
    """The place of a value inside a written one, or of the last value on the way that is there."""
    steps: list[str | int | float | Index] = []
    for step in path:
        value = cast(object, written.value) if isinstance(written, Entry) else written
        if isinstance(step, Index) and isinstance(value, (list, tuple)):
            written = cast(list[object], value)[step.position]
        elif isinstance(step, str) and isinstance(value, dict) and step in value:
            written = cast(dict[str, object], value)[step]
        else:
            break
        steps.append(step)
    return written.place if isinstance(written, Entry) else replace(place, key_path=(*place.key_path, *steps))
