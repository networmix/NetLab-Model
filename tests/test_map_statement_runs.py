"""Map statements of one level give one table, applied to one working copy or one at a time."""

import dataclasses
from collections.abc import Iterator, Mapping, Sequence
from copy import deepcopy
from dataclasses import replace
from types import MappingProxyType
from typing import Any, cast

import numpy as np
import pytest

from netlab_model import Refused, _evaluation, _facts, build_model
from netlab_model._columns import PlaceIndex, ValueColumn
from netlab_model._facts import Assignment, assign, assign_many
from netlab_model._tables import Table

_COMPONENTS: dict[str, object] = {"O": {}, "P": {}}


def _links(count: int, **fields: object) -> dict[str, object]:
    return {f"l{i}": {"ends": ["a", "b"], "capacity": 1, **fields} for i in range(count)}


def _equipped(links: dict[str, object], *hardware: tuple[str, object]) -> dict[str, object]:
    return {
        "components": _COMPONENTS,
        "network": {"nodes": {"a": {}, "b": {}}, "links": links},
        "rules": [{"links": selection, "set": {"hardware": value}} for selection, value in hardware],
    }


_THREE_LINKS = _equipped(
    _links(3),
    ("l0", {"a": {"component": "O"}}),
    ("l1", {"b": {"component": "P", "count": 2}}),
    ("l2", {"a": {"component": "O", "count": 3}}),
)

# Each case: the document, the field, the statements `assign` takes one by one inside a level, whether
# the model builds, and the statement whose selection the comparison empties (none when negative).
_CASES: dict[str, tuple[dict[str, object], str, int, bool, int]] = {
    "separate links": (
        _equipped(_links(3), *((f"l{i}", {"a": {"component": "O", "count": i + 1}}) for i in range(3))),
        "hardware",
        0,
        True,
        -1,
    ),
    "two statements on one row": (
        _equipped(
            _links(3),
            ("l0", {"a": {"component": "O"}}),
            ("l0", {"b": {"component": "P", "count": 2}}),
            ("*", {"b": {"component": "P"}}),
            ("l1", {"a": {"component": "O", "count": 3}}),
        ),
        "hardware",
        0,
        True,
        -1,
    ),
    "links that state one end": (
        _equipped(
            _links(3, hardware={"a": {"component": "O"}}),
            *((f"l{i}", {"b": {"component": "P", "count": i + 1}}) for i in range(3)),
        ),
        "hardware",
        0,
        True,
        -1,
    ),
    "a refused pair": (
        _equipped(
            _links(2),
            ("l0", {"a": {"component": "O"}}),
            ("l1", {"a": {"component": "O"}}),
            ("l1", {"a": {"component": "P"}}),
        ),
        "hardware",
        0,
        False,
        -1,
    ),
    "a carrier name between maps of carriers": (
        {
            "physical": {"p": {}, "q": {}, "x": {"ends": ["p", "q"], "physical": {"lane": {"count": 4}}}},
            "network": {"nodes": {"a": {"location": "p"}, "b": {"location": "q"}}, "links": _links(3)},
            "rules": [
                {"links": "l0", "set": {"via": {"x/lane[1]": 1}}},
                {"links": "l1", "set": {"via": "x/lane[4]"}},
                {"links": "l2", "set": {"via": {"x/lane[2]": 1, "x/lane[3]": 1}}},
            ],
        },
        "via",
        1,
        True,
        -1,
    ),
    "an empty selection between two writes": (_THREE_LINKS, "hardware", 0, True, 1),
    "an empty selection before the writes": (_THREE_LINKS, "hardware", 0, True, 0),
}


def _plain(value: object) -> object:
    """Spell a table part with plain values, keeping array types and the order of mappings."""
    if isinstance(value, np.ndarray):
        array = cast(np.ndarray[Any, Any], value)
        return str(array.dtype), array.tolist()
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return type(value).__name__, [
            (item.name, _plain(getattr(value, item.name))) for item in dataclasses.fields(value)
        ]
    if isinstance(value, Mapping):
        return [(_plain(key), _plain(item)) for key, item in cast(Mapping[object, object], value).items()]
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return [_plain(item) for item in cast(Sequence[object], value)]
    return value


def _starts(table: Table, path: str) -> Iterator[tuple[str, Table]]:
    yield "as assembled", table
    column = table.get_column(path)
    assert isinstance(column, ValueColumn) and column.entries is not None
    bare = replace(column, entries=None, entry_places=None)
    yield "without entries", table._with_fields(columns={path: bare})  # pyright: ignore[reportPrivateUsage]
    columns = {name: item for name, item in table._columns.items() if name != path}  # pyright: ignore[reportPrivateUsage]
    effective = {name: item for name, item in table._effective.items() if name != path}  # pyright: ignore[reportPrivateUsage]
    yield (
        "without the column",
        replace(table, _columns=MappingProxyType(columns), _effective=MappingProxyType(effective)),
    )


@pytest.mark.parametrize("case", _CASES)
def test_a_level_of_map_statements_equals_its_statements_one_by_one(
    case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    document, field, singly, builds, emptied = _CASES[case]
    compared: list[str] = []
    one_by_one = 0

    def count(*positional: Any, **named: Any) -> Table:
        nonlocal one_by_one
        one_by_one += 1
        return assign(*positional, **named)

    def both(
        tables: dict[str, Table],
        kind: str,
        path: str,
        assignments: Sequence[Assignment],
        places: PlaceIndex,
        *,
        read_tables: Mapping[str, Table] | None = None,
    ) -> Table:
        if (kind, path) == ("links", field):
            # No rule of a document selects nothing and is accepted, so the empty selection is made here.
            stated = [
                (rows[:0] if position == emptied else rows, entry, axes)
                for position, (rows, entry, axes) in enumerate(assignments)
            ]
            for start, table in _starts(tables[kind], path):
                results: list[tuple[object, ...]] = []
                for together in (False, True):
                    index = deepcopy(places)
                    working = {**tables, kind: table}
                    try:
                        if together:
                            before = one_by_one
                            working[kind] = assign_many(
                                working, kind, path, stated, index, read_tables=read_tables
                            )
                            assert one_by_one - before == singly
                        else:
                            for rows, entry, axes in stated:
                                working[kind] = assign(
                                    working,
                                    kind,
                                    path,
                                    rows,
                                    entry,
                                    index,
                                    read_tables=read_tables,
                                    axes=axes,
                                )
                    except Refused as error:
                        results.append(("refused", error.refusals))
                    else:
                        result = working[kind]
                        results.append(
                            (
                                "built",
                                type(result).__name__,
                                _plain(result.get_column(path)),
                                _plain(result.get_effective(path)),
                                _plain(index.freeze()),
                            )
                        )
                assert results[0] == results[1], start
                assert results[0][0] == ("built" if builds else "refused"), start
                compared.append(start)
        return assign_many(tables, kind, path, assignments, places, read_tables=read_tables)

    monkeypatch.setattr(_facts, "assign", count)
    monkeypatch.setattr(_evaluation, "assign_many", both)
    if builds:
        build_model(document)
    else:
        with pytest.raises(Refused):
            build_model(document)
    assert compared[:3] == ["as assembled", "without entries", "without the column"]
