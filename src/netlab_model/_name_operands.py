"""Name-bearing positions in the model schema and their written operands."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from typing import cast

from ._grammar import value_position
from ._records import Entry
from ._schema import Cells, child_field, expand, field, kind_cells, mapping


def name_targets(position: Cells) -> tuple[str, ...]:
    target = position.get("target")
    if isinstance(target, str):
        return (target.rsplit(".", 1)[-1],)
    if isinstance(target, list):
        return tuple(name.rsplit(".", 1)[-1] for name in cast(list[str], target))
    return ()


@dataclass(frozen=True, slots=True)
class NameOperand:
    position: Cells
    entry: Entry
    key: bool


def _names(
    position: Cells,
    entry: Entry | None,
    *,
    key: bool = False,
    active: frozenset[str] = frozenset(),
) -> Iterator[tuple[Cells, Entry | None, bool]]:
    position = expand(position)
    kind = position.get("con")
    if kind == "OneOf":
        if entry is not None:
            yield from _names(value_position(position, entry), entry, key=key)
        else:
            for choice in cast(list[Cells], position["alternatives"]):
                yield from _names(mapping(choice["type"]), None, key=key, active=active)
        return
    if name_targets(position):
        yield position, entry, key
        return
    use = str(position.get("use", position.get("kind", "")))
    if entry is None and use:
        if use in active:
            return
        active = active | {use}
    if kind == "Seq":
        item = mapping(position["item"])
        if entry is None:
            yield from _names(item, None, active=active)
        elif isinstance(entry.value, tuple):
            for value in entry.value:
                yield from _names(item, value)
    elif kind in {"Map", "Record"}:
        key_spec: Cells = mapping(position["key"]) if kind == "Map" else {}
        if entry is None:
            yield from _names(key_spec, None, key=True, active=active)
            if kind == "Map":
                yield from _names(mapping(position["value"]), None, active=active)
            else:
                record = kind_cells(str(position.get("kind", ""))) or position
                for field in mapping(record.get("fields", {})):
                    yield from _names(child_field(position, field), None, active=active)
        elif isinstance(entry.value, dict):
            for name, value in entry.value.items():
                yield from _names(key_spec, Entry(name, value.place), key=True)
                yield from _names(child_field(position, name), value)


def name_operands(entry: Entry, position: Cells) -> Iterator[NameOperand]:
    for spec, item, key in _names(position, entry):
        assert item is not None
        yield NameOperand(spec, item, key)


def name_positions(position: Cells) -> Iterator[tuple[Cells, bool]]:
    for spec, _, key in _names(position, None):
        yield spec, key


@cache
def field_names(kind: str, name: str) -> frozenset[str]:
    """The name targets a model column can contain in any of its shapes."""
    return frozenset(
        target for position, _ in name_positions(field(kind, name)) for target in name_targets(position)
    )
