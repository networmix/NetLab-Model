"""Compare model facts and locate the statements that refer to model rows."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Literal, cast, overload

from ._columns import ReferenceColumn, State
from ._grammar import bare_selection, value_position
from ._model import Model, Stated, _source_entry  # pyright: ignore[reportPrivateUsage]
from ._question_reading import question_group, written_entry
from ._records import (
    Document,
    Entry,
    Index,
    Place,
    RecordValue,
    Refusal,
    Refused,
    entry_at,
    model_value_key,
    producer_entry,
)
from ._schema import Cells, child_field, derived, expand, field, mapping
from ._selection import select_entry
from ._tables import LinkTable, Table
from ._time_facts import fact_place
from ._view_values import literal_address


@dataclass(frozen=True, slots=True)
class Reference:
    """A model row and field using the queried object, with its source place.

    A literal or key identifies an editable token. A selector identifies a
    selection expression. A generated use identifies a contributing statement.
    """

    kind: str
    address: str
    field: str
    place: Place
    form: Literal["literal", "key", "selector", "generated"]
    span: tuple[int, int] | None = None
    certain: bool = True


@dataclass(frozen=True, slots=True)
class ReferenceReport:
    """Occurrences and declarations the draft reader could not interpret.

    A span is a pair of character offsets within the decoded YAML scalar or
    key. ``certain`` is false for variable values and mixed selections.
    """

    uses: tuple[Reference, ...]
    unread: tuple[Refusal, ...]


@dataclass(frozen=True, slots=True)
class Change:
    """One addition, removal, or changed field of the effective model."""

    kind: str
    address: str
    status: Literal["added", "removed", "changed"]
    field: str | None = None
    before: object = None
    after: object = None


def _facts(tables: Mapping[str, Table], table: Table, row: int) -> dict[str, object]:
    result: dict[str, object] = {}
    keep = {"attrs", "holder", "end_a", "end_b", "forwards", "runs_over"}
    excluded = derived(table.kind) - keep
    for name in table._columns.keys() | table._effective.keys():  # pyright: ignore[reportPrivateUsage]
        if name.split(".", 1)[0] not in excluded:
            value = table.effective_at(name, row)
            if value is not None:
                result[name] = value[0]
    for name, relation in table._relations.items():  # pyright: ignore[reportPrivateUsage]
        if name not in excluded and relation.target_kind and relation.state[row] == State.STATED:
            result[name] = tuple(
                _address(tables[relation.target_kind], int(i)) for i in relation.targets_at(row)
            )
    return result


def _address(table: Table, row: int) -> str:
    if isinstance(table, LinkTable) and "ends" in table.reference(row):
        return table.identity(row)
    return table.addresses[row]


def _units(model: Model) -> dict[str, RecordValue]:
    units = model.units
    values = {
        "rate": units.rate,
        "time": units.time,
        "resolution": units.resolution,
        "precision": units.precision,
        "length": units.length,
    }
    return {name: value.value for name, value in values.items() if isinstance(value, Stated)}


def changes(before: Model, after: Model) -> tuple[Change, ...]:
    """Compare model rows by kind and address, with numeric model equality.

    Locations and source order do not participate. An address change appears as
    removal and addition. Changed references appear on the rows that use them.
    Unit declarations are compared separately.
    """
    result: list[Change] = []
    first, second = before.tables(), after.tables()
    units_before, units_after = _units(before), _units(after)
    if model_value_key(units_before) != model_value_key(units_after):
        result.append(Change("units", "", "changed", None, units_before, units_after))
    for kind, left in first.items():
        right = second[kind]
        a = {_address(left, row): row for row in range(len(left))}
        b = {_address(right, row): row for row in range(len(right))}
        result.extend(Change(kind, address, "removed") for address in sorted(a.keys() - b.keys()))
        result.extend(Change(kind, address, "added") for address in sorted(b.keys() - a.keys()))
        for address in sorted(a.keys() & b.keys()):
            old, new = _facts(first, left, a[address]), _facts(second, right, b[address])
            for name in sorted(old.keys() | new.keys()):
                x, y = old.get(name), new.get(name)
                if model_value_key(cast(RecordValue, x)) != model_value_key(cast(RecordValue, y)):
                    result.append(Change(kind, address, "changed", name, x, y))
    return tuple(result)


def _operands(entry: Entry, spec: Cells) -> Iterator[tuple[str, Entry, bool, bool]]:
    spec = value_position(spec, entry)
    constructor = spec.get("con")
    if constructor in {"Ref", "Sel"} and isinstance(target := spec.get("target"), str):
        yield target.split(".")[-1], entry, False, constructor == "Sel"
    elif constructor == "Seq" and isinstance(entry.value, tuple):
        for item in entry.value:
            yield from _operands(item, expand(mapping(spec["item"])))
    elif constructor in {"Map", "Record"} and isinstance(entry.value, dict):
        key_spec: Cells = expand(mapping(spec["key"])) if constructor == "Map" else {}
        for key, child in entry.value.items():
            if key_spec.get("con") == "Ref":
                yield str(key_spec["target"]).split(".")[-1], Entry(key, child.place), True, False
            yield from _operands(child, child_field(spec, key))


@overload
def references(subject: Model, kind: str, address: str) -> tuple[Reference, ...]: ...


@overload
def references(
    subject: Document | bytes | str, kind: str, address: str, *, name: str = "<draft>"
) -> ReferenceReport: ...


def references(
    subject: Model | Document | bytes | str, kind: str, address: str, *, name: str = "<draft>"
) -> tuple[Reference, ...] | ReferenceReport:
    """Find effective uses in a model or authored tokens in a draft document."""
    from ._draft_refs import draft_references

    if not isinstance(subject, Model):
        return draft_references(subject, kind, address, name)
    model = subject
    tables = model.tables()
    target = tables[kind]
    try:
        row = target.row(address)
    except Refused:
        declared = tuple(
            dict.fromkeys(
                ref
                for source in model._sources  # pyright: ignore[reportPrivateUsage]
                if source.data
                for ref in draft_references(_source_entry(source, []), kind, address, source.name).uses
            )
        )
        if any(ref.field == "address" for ref in declared):
            return declared
        raise
    address = target.addresses[row]
    sources: dict[str, Entry] = {}
    for source in model._sources:  # pyright: ignore[reportPrivateUsage]
        if source.data:
            sources[source.name] = _source_entry(source, [])
    found: dict[Reference, None] = {}

    def original(place: Place) -> Entry | None:
        if place.source in sources:
            try:
                return entry_at(sources[place.source], place.key_path)
            except KeyError:
                pass
        return None

    def form(place: Place, *, selection: bool = False) -> Literal["literal", "selector", "generated"]:
        operand = original(place)
        if operand is None:
            return "generated"
        if isinstance(operand.value, str):
            if operand.value.startswith("$"):
                return "generated"
            try:
                literal = literal_address(operand)
            except Refused:
                return "generated"
            if literal == address or (literal is not None and address.endswith("/" + literal)):
                return "literal"
        return "selector" if selection else "generated"

    site = fact_place(model, target, row)
    declared = original(site)
    token = site.key_path[-1] if site.key_path else None
    definition = (
        "key"
        if declared is not None and isinstance(token, str) and address.split("/")[-1] == token
        else "generated"
    )
    found[Reference(kind, address, "address", site, definition)] = None

    for owner, table in tables.items():
        for name, column in table._columns.items():  # pyright: ignore[reportPrivateUsage]
            if isinstance(column, ReferenceColumn) and column.target_kind == kind:
                for index in map(
                    int, ((column.state == State.STATED) & (column.targets == row)).nonzero()[0]
                ):
                    if (code := int(column.place[index])) >= 0:
                        place = model.place(code)
                        found[Reference(owner, _address(table, index), name, place, form(place))] = None
                continue
            spec = field(owner, name)
            gate = (owner, name) == ("maintenance", "gate") and kind in {"questions", "health"}
            if not gate and not _targets(spec, kind):
                continue
            for index in map(int, (column.state == State.STATED).nonzero()[0]):
                site = fact_place(model, table, index, name)
                entry = written_entry(table, index, name)
                if entry is None:
                    entry = producer_entry(column.value_at(index), site, [])
                if gate:
                    for i, value in enumerate(cast(tuple[str, ...], column.value_at(index))):
                        matches = (
                            question_group(target, value) == row
                            if kind == "questions"
                            else value.removeprefix("/") == address
                        )
                        if matches:
                            place = fact_place(model, table, index, name, (Index(i),))
                            found[Reference(owner, _address(table, index), name, place, form(place))] = None
                    continue
                holder = table.get_column("holder")
                parent = (
                    holder.value_at(index)
                    if isinstance(holder, ReferenceColumn) and holder.state[index] == State.STATED
                    else ""
                )
                for destination, operand, key, selection in _operands(entry, spec):
                    if destination != kind:
                        continue
                    try:
                        bare = bare_selection(operand, (kind,)) if isinstance(operand.value, dict) else None
                        rows = select_entry(tables, kind, operand, parent)
                    except Refused:
                        continue
                    if row in rows:
                        place = (bare or operand).place
                        mode = (
                            "key" if key and original(place) is not None else form(place, selection=selection)
                        )
                        found[Reference(owner, _address(table, index), name, place, mode)] = None
        for name, relation in table._relations.items():  # pyright: ignore[reportPrivateUsage]
            if relation.target_kind != kind:
                continue
            for index, code in enumerate(map(int, relation.places)):
                if code < 0 or row not in relation.targets_at(index):
                    continue
                for mark in relation.pool[code]:
                    place = model.place(mark)
                    operand = original(place)
                    if operand is not None and isinstance(operand.value, tuple):
                        for item in operand.value:
                            try:
                                literal = literal_address(item)
                            except Refused:
                                continue
                            if literal == address:
                                found[
                                    Reference(owner, _address(table, index), name, item.place, "literal")
                                ] = None
                    found[
                        Reference(owner, _address(table, index), name, place, form(place, selection=True))
                    ] = None
    return tuple(found)


def _targets(spec: Cells, kind: str, seen: frozenset[str] = frozenset()) -> bool:
    target = spec.get("target")
    if isinstance(target, str) and target.split(".")[-1] == kind:
        return True
    constructor = spec.get("con")
    if constructor == "Record":
        children = mapping(spec.get("fields", {})).values()
    elif constructor == "OneOf":
        children = (part["type"] for part in cast(list[Cells], spec["alternatives"]))
    elif constructor == "Map":
        children = (spec["key"], spec["value"])
    elif constructor == "Seq":
        children = (spec["item"],)
    else:
        return False
    for item in children:
        child = mapping(item)
        use = str(child.get("use", ""))
        if use not in seen and _targets(expand(child), kind, seen | {use} if use else seen):
            return True
    return False
