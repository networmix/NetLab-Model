"""Name-bearing positions in the model schema and their written operands."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from typing import cast

from ._field_rules import address_position, condition_path, end_position
from ._grammar import full_link_reference, selection_members, value_position
from ._records import Entry, match_leaves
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


def _condition_values(entry: Entry) -> Iterator[Entry]:
    if isinstance(entry.value, str):
        yield entry
    elif isinstance(entry.value, tuple):
        for item in entry.value:
            yield from _condition_values(item)
    elif isinstance(entry.value, dict) and entry.value.keys() == {"not"}:
        yield from _condition_values(entry.value["not"])


def condition_name_operands(condition: Entry, kind: str) -> Iterator[NameOperand]:
    """Use the selected record's field rules to distinguish names from ordinary values."""
    for path, rule in match_leaves(condition, kind=kind):
        resolved = condition_path(kind, path)
        if resolved.position.get("distinct") and not end_position(resolved.position):
            continue
        position = address_position(resolved.position)
        if not name_targets(position):
            continue
        if resolved.relations:
            position = {**position, "scope": "root"}
        for operand in _condition_values(rule):
            yield NameOperand(position, operand, False)


def selection_name_operands(
    entry: Entry, targets: tuple[str, ...], scope: object = None
) -> Iterator[NameOperand]:
    """Names used to qualify the selection, in addition to the selected addresses."""
    if isinstance(entry.value, tuple):
        for item in entry.value:
            yield from selection_name_operands(item, targets, scope)
    elif isinstance(entry.value, dict):
        if "links" in targets and full_link_reference(entry):
            position = {"con": "Ref", "target": "nodes", "scope": scope}
            yield NameOperand(position, entry.value["from"], False)
            yield NameOperand(position, entry.value["to"], False)
            return
        members = tuple(
            (kind, item) for kind, item in selection_members(entry) if "any" in targets or kind in targets
        )
        if (match := entry.value.get("match")) is not None:
            kinds = tuple(kind for kind, _ in members) or tuple(kind for kind in targets if kind != "any")
            for kind in kinds:
                yield from condition_name_operands(match, kind)
        for kind, item in members:
            yield from selection_name_operands(item, (kind,), scope)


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
        elif position.get("singleton"):
            yield from _names(item, entry)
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
        if spec.get("con") in {"Ref", "Sel"} and not key:
            yield from selection_name_operands(item, name_targets(spec), spec.get("scope"))


def name_positions(position: Cells) -> Iterator[tuple[Cells, bool]]:
    for spec, _, key in _names(position, None):
        yield spec, key


@cache
def field_names(kind: str, name: str) -> frozenset[str]:
    """The name targets a model column can contain in any of its shapes."""
    return frozenset(
        target for position, _ in name_positions(field(kind, name)) for target in name_targets(position)
    )
