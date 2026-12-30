"""Compare model facts and locate the statements that refer to model rows."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Literal, TypeAlias, cast, overload

from ._columns import ReferenceColumn, State
from ._grammar import bare_selection, full_link_reference
from ._model import Model, Stated, _source_entry  # pyright: ignore[reportPrivateUsage]
from ._name_operands import field_names, name_operands, name_targets, selection_name_operands
from ._question_reading import question_group, resolve_question, written_entry
from ._records import (
    Document,
    Entry,
    Place,
    RecordValue,
    Refusal,
    Refused,
    entry_at,
    model_value_key,
    producer_entry,
)
from ._schema import CONTAINERS, address_start, derived, field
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
    """The uses of a name in a draft, and in `unread` the parts of the draft that could not be read.

    A span is a pair of character offsets within the decoded YAML scalar or key. `certain` is false for the
    values of variables and for mixed selections.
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


ModelFacts: TypeAlias = Mapping[str, Mapping[str, Mapping[str, object]]]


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


def model_facts(model: Model) -> ModelFacts:
    """Return what `changes` compares: the effective fields of each row, by kind, address and field.

    The unit declarations stand under the kind `units` and an empty address. Locations and source order are
    absent. Two models have no changes between them exactly when their facts are equal as model values.
    """
    tables = model.tables()
    addresses = {kind: [_address(table, row) for row in range(len(table))] for kind, table in tables.items()}
    keep = {"attrs", "holder", "end_a", "end_b", "forwards", "runs_over"}
    result: dict[str, dict[str, dict[str, object]]] = {"units": {"": dict(_units(model))}}
    for kind, table in tables.items():
        rows: list[dict[str, object]] = [{} for _ in addresses[kind]]
        excluded = derived(kind) - keep
        for name in table._columns.keys() | table._effective.keys():  # pyright: ignore[reportPrivateUsage]
            if name.split(".", 1)[0] in excluded:
                continue
            effective = table.get_effective(name)
            column = table.column(name) if effective is None else effective.value
            for row in (column.state == State.STATED).nonzero()[0].tolist():
                rows[row][name] = column.value_at(row)
        for name, relation in table._relations.items():  # pyright: ignore[reportPrivateUsage]
            if name in excluded or not relation.target_kind:
                continue
            targets = addresses[relation.target_kind]
            for row in (relation.state == State.STATED).nonzero()[0].tolist():
                rows[row][name] = tuple(targets[int(target)] for target in relation.targets_at(row))
        result[kind] = dict(zip(addresses[kind], rows, strict=True))
    return result


def changes(before: Model | ModelFacts, after: Model | ModelFacts) -> tuple[Change, ...]:
    """Compare model rows by kind and address, with numeric model equality.

    Locations and source order do not participate. An address change appears as
    removal and addition. Changed references appear on the rows that use them.
    Unit declarations are compared separately. A model that takes part in several
    comparisons can be given as its `model_facts`.
    """
    result: list[Change] = []
    first = model_facts(before) if isinstance(before, Model) else before
    second = model_facts(after) if isinstance(after, Model) else after
    for kind in dict.fromkeys((*first, *second)):
        a, b = first.get(kind, {}), second.get(kind, {})
        if kind == "units":
            old, new = a.get("", {}), b.get("", {})
            if _fact_key(old) != _fact_key(new):
                result.append(Change(kind, "", "changed", None, old, new))
            continue
        result.extend(Change(kind, address, "removed") for address in sorted(a.keys() - b.keys()))
        result.extend(Change(kind, address, "added") for address in sorted(b.keys() - a.keys()))
        for address in sorted(a.keys() & b.keys()):
            old, new = a[address], b[address]
            for name in sorted(old.keys() | new.keys()):
                x, y = old.get(name), new.get(name)
                if _fact_key(x) != _fact_key(y):
                    result.append(Change(kind, address, "changed", name, x, y))
    return tuple(result)


def _fact_key(value: object) -> object:
    return model_value_key(cast(RecordValue, value))


def _holders(tables: Mapping[str, Table], table: Table, row: int) -> Iterator[tuple[str, str]]:
    if isinstance(table, LinkTable):
        member = cast(ReferenceColumn, table.column("member"))
        row = int(member.targets[row])
        table = tables[member.target_kind]
    while True:
        names = ("link_holder", "node_holder") if table.kind == "link_members" else ("holder",)
        for name in names:
            holder = table.get_column(name)
            if isinstance(holder, ReferenceColumn) and holder.state[row] == State.STATED:
                row = int(holder.targets[row])
                table = tables[holder.target_kind]
                yield ("links" if table.kind == "link_members" else table.kind, table.addresses[row])
                break
        else:
            return


def _selection_places(entry: Entry, kind: str) -> Iterator[Entry]:
    if isinstance(entry.value, tuple):
        for child in entry.value:
            yield from _selection_places(child, kind)
    elif (
        isinstance(entry.value, dict)
        and kind in entry.value
        and (bare := bare_selection(entry, (kind,))) is not None
    ):
        yield from _selection_places(bare, kind)
    else:
        yield entry


@overload
def references(subject: Model, kind: str, address: str) -> tuple[Reference, ...]: ...


@overload
def references(
    subject: Document | bytes | str, kind: str, address: str, *, name: str = "<draft>"
) -> ReferenceReport: ...


def references(
    subject: Model | Document | bytes | str, kind: str, address: str, *, name: str = "<draft>"
) -> tuple[Reference, ...] | ReferenceReport:
    """Find where a built model names a record, or where the text of a draft does."""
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
    path = site.key_path
    if path and path[0] in CONTAINERS:
        path = path[1:]
    definition = (
        "key"
        if original(site) is not None and len(path) % 2 == 0 and tuple(address.split("/")) == path[1::2]
        else "generated"
    )
    found[Reference(kind, address, "address", site, definition)] = None

    def selected(operand: Entry, parent: str) -> bool:
        try:
            return row in select_entry(tables, kind, operand, parent)
        except Refused:
            return False

    def selection_names(
        entry: Entry,
        targets: tuple[str, ...],
        owner: str,
        owner_address: str,
        name: str,
        holders: tuple[tuple[str, str], ...] = (),
        scope: object = None,
    ) -> None:
        for use in selection_name_operands(entry, targets, scope):
            if kind not in name_targets(use.position):
                continue
            parent = address_start(use.position.get("scope"), kind, holders) or ""
            if selected(use.entry, parent):
                place = use.entry.place
                found[Reference(owner, owner_address, name, place, form(place, selection=True))] = None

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
            if not field_names(owner, name):
                continue
            spec = field(owner, name)
            for index in map(int, (column.state == State.STATED).nonzero()[0]):
                site = fact_place(model, table, index, name)
                entry = written_entry(table, index, name) or original(site)
                if entry is not None and isinstance(entry.value, str) and entry.value.startswith("$"):
                    entry = None
                if entry is None:
                    entry = producer_entry(column.value_at(index), site, [])
                for use in name_operands(entry, spec):
                    destinations = name_targets(use.position)
                    if kind not in destinations and "any" not in destinations:
                        continue
                    operand = use.entry
                    certain = len(destinations) == 1
                    if use.position.get("population") == "question_group_or_health":
                        value = operand.value
                        if not isinstance(value, str):
                            continue
                        group = question_group(tables["questions"], value)
                        health = value.removeprefix("/") in tables["health"].addresses
                        matches = group == row if kind == "questions" else value.removeprefix("/") == address
                        if matches:
                            ref = Reference(
                                owner,
                                _address(table, index),
                                name,
                                operand.place,
                                form(operand.place),
                                certain=group is None or not health,
                            )
                            found[ref] = None
                        continue
                    if owner == kind == "questions" and use.position.get("con") == "Scalar":
                        if (
                            not isinstance(operand.value, str)
                            or resolve_question(target, index, operand.value) != row
                        ):
                            continue
                        place = operand.place
                        found[Reference(owner, _address(table, index), name, place, form(place))] = None
                        continue
                    parent = (
                        address_start(use.position.get("scope"), kind, _holders(tables, table, index)) or ""
                    )
                    if not selected(operand, parent):
                        continue
                    for part in _selection_places(operand, kind):
                        if part is not operand and not selected(part, parent):
                            continue
                        place = part.place
                        if kind == "links" and full_link_reference(part) and isinstance(part.value, dict):
                            place = part.value["link"].place
                        mode = (
                            "key"
                            if use.key and original(place) is not None
                            else form(place, selection=use.position.get("con") == "Sel")
                        )
                        found[
                            Reference(owner, _address(table, index), name, place, mode, certain=certain)
                        ] = None
        for name, relation in table._relations.items():  # pyright: ignore[reportPrivateUsage]
            targets = tuple(field_names(owner, name))
            if relation.target_kind != kind and not targets:
                continue
            for index, code in enumerate(map(int, relation.places)):
                if code < 0:
                    continue
                hit = relation.target_kind == kind and row in relation.targets_at(index)
                for mark in relation.pool[code]:
                    place = model.place(mark)
                    operand = original(place)
                    if operand is not None and isinstance(operand.value, tuple | dict):
                        selection_names(
                            operand,
                            targets,
                            owner,
                            _address(table, index),
                            name,
                            tuple(_holders(tables, table, index)),
                            field(owner, name).get("scope"),
                        )
                    if not hit:
                        continue
                    if operand is not None and isinstance(operand.value, tuple | dict):
                        located = False
                        parent = (
                            address_start(
                                field(owner, name).get("scope"), kind, _holders(tables, table, index)
                            )
                            or ""
                        )
                        for item in _selection_places(operand, kind):
                            if item is not operand and selected(item, parent):
                                mode = form(item.place, selection=True)
                                found[Reference(owner, _address(table, index), name, item.place, mode)] = None
                                located = True
                        if located:
                            continue
                    found[
                        Reference(owner, _address(table, index), name, place, form(place, selection=True))
                    ] = None
    for source in sources.values():
        if (
            isinstance(source.value, dict)
            and (rules := source.value.get("rules")) is not None
            and isinstance(rules.value, tuple)
        ):
            for rule in rules.value:
                selection_names(rule, ("any",), "rules", "", "match")
    return tuple(found)
