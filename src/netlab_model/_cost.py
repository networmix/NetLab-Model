"""Equipment inventory and exact cost and power for the model's cost question."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from fractions import Fraction
from functools import cache
from math import ceil
from typing import TYPE_CHECKING, Literal, cast

import numpy as np

from ._columns import FlagColumn, Ints, NumericColumn, PlaceIndex, ReferenceColumn, State, ValueColumn
from ._end_keys import rooted_readings, written_key
from ._field_rules import equipment_fields
from ._grammar import address_order, equipment_leaves
from ._integer_text import model_number
from ._records import Entry, Place, RecordValue, Refusal, Refused, fields, refuse
from ._schema import Cells, expand, field, mapping, names
from ._selection import select_entry
from ._tables import LinkTable, Table

if TYPE_CHECKING:
    from ._model import Model

Exact = int | Fraction
_Source = Literal["hardware", "default_optic"]
_Fact = tuple[str, int, str]
_BASES = ("capex", "capex_per_length")
_POWERS = ("power", "power_max")
_FIELDS = (*_BASES, *_POWERS)


@dataclass(frozen=True, slots=True)
class Installed:
    """Components of one kind at a node, or at the end of a link there. `link` is None for a platform.

    `count` can be a share of a component. `bom_count` is the number to buy: `count` rounded up if the
    hardware is `exclusive`, and `count` itself otherwise. `by` tells whether the model writes the component
    or an optic is there by default.
    """

    node: int
    link: int | None
    component: int
    count: Exact
    bom_count: Exact
    by: _Source
    exclusive: bool = dataclass_field(repr=False, default=False)


@dataclass(frozen=True, slots=True)
class Apart:
    """Optics at the end of a link whose node has no platform. The totals leave them out."""

    link: int
    node: int
    component: int
    count: Exact
    capex: Exact
    power: Exact
    power_max: Exact
    reason: Literal["no-platform"] = "no-platform"


@dataclass(frozen=True, slots=True)
class PhysicalPrice:
    """The price of one physical element. `length` is None if the model does not give it."""

    element: int
    component: int
    length: Exact | None
    capex: Exact


@dataclass(frozen=True, slots=True)
class CostRow:
    """The cost and power of all equipment under one node path, or in the whole model for the path `''`."""

    level: int
    path: str
    platform_capex: Exact
    platform_power: Exact
    platform_power_max: Exact
    optics_capex: Exact
    optics_power: Exact
    optics_power_max: Exact


@dataclass(frozen=True, slots=True)
class CostPart:
    """One part of the totals: all platforms, the optics of one link, or one physical element."""

    kind: Literal["platforms", "optics", "physical"]
    address: str | None
    capex: Exact
    power: Exact
    power_max: Exact


@dataclass(frozen=True, slots=True)
class Cost:
    """The exact cost and power of the installed equipment, by node path and by part."""

    rows: tuple[CostRow, ...]
    installed: tuple[Installed, ...]
    apart: tuple[Apart, ...]
    physical: tuple[PhysicalPrice, ...]
    capex: Exact
    power: Exact
    power_max: Exact
    parts: tuple[CostPart, ...] = ()


@dataclass(frozen=True, slots=True)
class _Component:
    holder: int
    capex: Exact | None
    capex_per_length: Exact | None
    power: Exact | None
    power_max: Exact | None


def _holders(table: Table) -> Ints:
    return cast(ReferenceColumn, table.column("holder")).targets


def _stated(table: Table, name: str, row: int) -> Exact | None:
    col = table.get_column(name)
    if isinstance(col, NumericColumn) and col.state[row] == State.STATED:
        return model_number(col.value_at(row))
    return None


def _component_fields(table: Table) -> tuple[_Component, ...]:
    return tuple(
        _Component(int(holder), *(_stated(table, key, row) for key in _FIELDS))
        for row, holder in enumerate(_holders(table))
    )


def _totals(components: tuple[_Component, ...]) -> tuple[tuple[Exact | None, ...], ...]:
    totals = [[part.capex, part.capex_per_length, part.power, part.power_max] for part in components]
    for row in reversed(range(len(components))):
        holder = components[row].holder
        if holder >= 0:
            for i, value in enumerate(totals[row]):
                if value is not None:
                    totals[holder][i] = (totals[holder][i] or 0) + value
    return tuple(tuple(values) for values in totals)


def _positions(position: Cells) -> Iterator[Cells]:
    yield position
    if position.get("con") == "Record":
        for child in mapping(position.get("fields", {})).values():
            yield from _positions(expand(mapping(child)))
    elif position.get("con") == "Map":
        yield from _positions(expand(mapping(position["value"])))
    elif position.get("con") == "OneOf":
        for shape in cast(list[Cells], position["alternatives"]):
            yield from _positions(expand(mapping(shape["type"])))


@cache
def _price_limits(kind: str, name: str) -> tuple[tuple[str, ...], ...]:
    return tuple(
        dict.fromkeys(
            allowed
            for position in _positions(field(kind, name))
            if (allowed := names(position.get("price_bases", [])))
        )
    )


@cache
def _requirements(kind: str, name: str) -> tuple[tuple[str, str], ...]:
    return tuple(
        dict.fromkeys(
            (key, peer)
            for position in _positions(field(kind, name))
            for key, peer in cast(Mapping[str, str], position.get("requires_sibling", {})).items()
        )
    )


def _may_lack_sibling(value: RecordValue, requirements: tuple[tuple[str, str], ...]) -> bool:
    return isinstance(value, Mapping) and (
        any(key in value and peer not in value for key, peer in requirements)
        or any(_may_lack_sibling(child, requirements) for child in value.values())
    )


def _suspect_entries(column: ValueColumn, suspects: list[bool]) -> Iterator[Entry]:
    if column.entries is None or not any(suspects):
        return
    selected = np.asarray(suspects, dtype=np.bool_)
    codes, entries = column.entries
    active = (column.codes >= 0) & (codes >= 0)
    used = np.zeros(len(entries), dtype=np.bool_)
    used[codes[active][selected[column.codes[active]]]] = True
    for index in used.nonzero()[0]:
        yield entries[index]


def _sibling_refusals(spec: Cells, entry: Entry) -> Iterator[Refusal]:
    for _, record, position in equipment_leaves(spec, entry, records=True):
        requirements = cast(Mapping[str, str], position.get("requires_sibling", {}))
        if isinstance(record.value, dict):
            for key, peer in requirements.items():
                if key in record.value and peer not in record.value:
                    yield Refusal("presence", f"Write {peer} beside {key}.", (record.value[key].place,))


def _may_use(value: RecordValue, candidates: set[str]) -> bool:
    """Prefilter canonical pools before checking typed references at their source places."""
    if isinstance(value, str):
        return value in candidates
    if isinstance(value, Mapping):
        return any(_may_use(child, candidates) for child in value.values())
    return False


def equipment_refusals(tables: Mapping[str, Table], places: PlaceIndex) -> Iterator[Refusal]:
    """Read field placement and installed-price conditions from their declared positions."""
    equipment: list[tuple[Table, str, str, ValueColumn]] = []
    for kind, leaf in (("nodes", "is_leaf"), ("links", "forwards"), ("physical", "")):
        table = tables[kind]
        for name in equipment_fields(kind):
            column = table.get_column(name)
            if isinstance(column, ValueColumn) and column.pool:
                equipment.append((table, name, leaf, column))
    if not equipment:
        return
    try:
        link_hardware(tables, places.place)
    except Refused as error:
        yield from error.refusals

    components = tables["components"]
    states = [cast(NumericColumn, components.column(key)).state == State.STATED for key in _BASES]
    basis: dict[str, tuple[str, ...]] = {}
    if any(present.any() for present in states):
        holders = _holders(components)
        for row in reversed(range(len(holders))):
            holder = int(holders[row])
            if holder >= 0:
                for present in states:
                    present[holder] |= present[row]
        basis = {
            name: tuple(key for key, present in zip(_BASES, states, strict=True) if present[row])
            for row, name in enumerate(components.addresses)
        }
    for table, name, leaf, col in equipment:
        spec = field(table.kind, name)
        blocked: set[Place] = set()
        if spec.get("leaf_only"):
            leaves = cast(FlagColumn, table.column(leaf)).values
            for row in ((col.state == State.STATED) & ~leaves).nonzero()[0]:
                site = places.place(int(col.place[row]))
                if site in blocked:
                    continue
                blocked.add(site)
                label = "leaf nodes" if table.kind == "nodes" else "links that forward"
                message = f"Write {name} on {label}."
                if site.key_path[:1] == ("rules",):
                    message += (
                        " Select the leaves under it in the rule with `**` and `match: {forwards: true}`."
                    )
                yield Refusal("rule-refused", message, (site,))
        reported: set[Place] = set()
        if requirements := _requirements(table.kind, name):
            for entry in _suspect_entries(
                col, [_may_lack_sibling(value, requirements) for value in col.pool]
            ):
                if entry.place not in blocked:
                    for refusal in _sibling_refusals(spec, entry):
                        if (site := refusal.places[0]) not in reported:
                            reported.add(site)
                            yield refusal
        if not basis:
            continue
        limits = _price_limits(table.kind, name)
        possible = {
            component
            for component, bases in basis.items()
            if any(len(bases) > 1 or any(key not in allowed for key in bases) for allowed in limits)
        }
        if not possible:
            continue
        for entry in _suspect_entries(col, [_may_use(value, possible) for value in col.pool]):
            if entry.place in blocked:
                continue
            for _, statement, leaf_type in equipment_leaves(spec, entry):
                value = statement.value
                if not isinstance(value, str):
                    continue
                stated = basis[value]
                allowed = names(leaf_type.get("price_bases", []))
                if not allowed:
                    continue
                if len(stated) <= 1 and all(key in allowed for key in stated):
                    continue
                if statement.place in reported:
                    continue
                reported.add(statement.place)
                message = (
                    "Price this component and its contents on one basis."
                    if len(allowed) > 1
                    else "Install this component on a physical element "
                    f"or price it by {' or '.join(allowed)}."
                )
                yield Refusal("rule-refused", message, (statement.place,), (value,))


def _hardware(column: ValueColumn, row: int) -> Mapping[str, RecordValue]:
    if column.state[row] != State.STATED:
        return {}
    value = column.value_at(row)
    return cast(Mapping[str, RecordValue], value)


def _count(
    spec: Mapping[str, RecordValue], model: Model, col: ValueColumn, row: int, path: tuple[str, ...]
) -> Exact:
    count = model_number(cast(int | float, spec.get("count", 1)))
    if count <= 0:
        assert col.entries is not None
        codes, entries = col.entries
        entry = entries[int(codes[row])]
        place = col.leaf_place(entry, (*path, "count"))
        raise refuse("range", "Write a count above 0, or omit the hardware.", model.place(place))
    return count


def link_hardware(
    tables: Mapping[str, Table], place: Callable[[int], Place]
) -> dict[tuple[int, int], tuple[Mapping[str, RecordValue], tuple[str, ...]]]:
    """Resolve address keys against the concrete ends made by each declaration."""
    links = cast(LinkTable, tables["links"])
    members = tables["link_members"]
    col = cast(ValueColumn, links.column("hardware"))
    left, right = (cast(ReferenceColumn, links.column(f"end_{side}")).targets for side in ("a", "b"))
    member = cast(ReferenceColumn, links.column("member")).targets
    owner_node, owner_link = (
        cast(ReferenceColumn, members.column(f"{kind}_holder")).targets for kind in ("node", "link")
    )
    result: dict[tuple[int, int], tuple[Mapping[str, RecordValue], tuple[str, ...]]] = {}
    inputs: dict[tuple[int, str, str], bool] = {}
    shown: dict[tuple[int, str, str], str] = {}
    resolved: dict[tuple[str, str], frozenset[int]] = {}
    for row in map(int, (col.state == State.STATED).nonzero()[0]):
        spec = _hardware(col, row)
        ends = int(left[row]), int(right[row])
        if isinstance(spec.get("component"), str):
            for end in ends:
                result[row, end] = spec, ()
            continue
        if not spec or col.entries is None:
            continue
        codes, entries = col.entries
        entry = entries[int(codes[row])]
        writer = int(member[row])
        holder = ""
        while writer >= 0:
            if (node := int(owner_node[writer])) >= 0:
                holder = tables["nodes"].addresses[node]
                break
            writer = int(owner_link[writer])
        for key, hardware in spec.items():
            if not isinstance(hardware, Mapping):
                continue
            mark = col.leaf_place(entry, (key,))
            mark = int(col.place[row]) if mark < 0 else mark
            identity = mark, key, holder
            inputs.setdefault(identity, False)
            shown[identity] = written_key(key, fields(entry, "hardware")[key])
            resolved_key = links._bound_hardware_keys.get(row, {}).get(key, key)  # pyright: ignore[reportPrivateUsage]
            name = holder, resolved_key
            reached = resolved.get(name)
            if reached is None:
                try:
                    reached = frozenset(
                        map(int, select_entry(tables, "nodes", Entry(resolved_key, place(mark)), holder))
                    )
                except Refused as error:
                    if any(issue.rule != "name-does-not-resolve" for issue in error.refusals):
                        raise
                    reached = frozenset[int]()
                resolved[name] = reached
            for end in ends:
                if end not in reached:
                    continue
                inputs[identity] = True
                slot = row, end
                prior = result.get(slot)
                if prior is not None and prior[0] != hardware:
                    raise refuse(
                        "stated-twice",
                        f"{links.identity(row)}: two hardware values reach {tables['nodes'].addresses[end]}",
                        place(mark),
                        elements=(links.identity(row),),
                    )
                result[slot] = hardware, (key,)
    if all(inputs.values()):
        return result
    # A key that one statement gives to wires of several nodes has a spelling for each node.
    found: dict[Place, set[str]] = {}
    for (mark, key, holder), matched in inputs.items():
        if matched:
            site = place(mark)
            found.setdefault(site, set()).update((key, *_readings(key, holder, site)))
    written: dict[tuple[Place, str], bool] = {}
    for (mark, key, holder), matched in inputs.items():
        site = place(mark)
        used = matched or not found.get(site, set()).isdisjoint((key, *_readings(key, holder, site)))
        identity = site, shown[mark, key, holder]
        written[identity] = written.get(identity, False) or used
    if issues := [
        Refusal(
            "not-its-end",
            f"Hardware key {key!r} is outside both ends. Write the address of a link end",
            (site,),
            (key,),
        )
        for (site, key), matched in written.items()
        if not matched
    ]:
        raise Refused(issues)
    return result


def _readings(key: str, holder: str, site: Place) -> frozenset[str]:
    return rooted_readings(key, holder, rooted=site.key_path[:1] == ("rules",))


def installed_equipment(model: Model) -> tuple[Installed, ...]:
    """Read platforms and wire-end optics by model row without prices or power."""
    component_rows = {name: row for row, name in enumerate(model.components.addresses)}
    node_hardware = cast(ValueColumn, model.nodes.column("hardware"))
    wire_hardware = cast(ValueColumn, model.links.column("hardware"))
    optics = link_hardware(
        {kind: getattr(model, kind) for kind in ("nodes", "links", "link_members")}, model.place
    )
    installed: list[Installed] = []
    platforms: dict[int, Mapping[str, RecordValue]] = {}
    leaves = cast(FlagColumn, model.nodes.column("is_leaf")).values
    for row in map(int, leaves.nonzero()[0]):
        spec = _hardware(node_hardware, row)
        if isinstance(reference := spec.get("component"), str):
            count = _count(spec, model, node_hardware, row, ())
            platforms[row] = spec
            installed.append(Installed(row, None, component_rows[reference], count, count, "hardware"))
    links = model.links
    forwards = cast(FlagColumn, links.column("forwards")).values
    left, right = (cast(ReferenceColumn, links.column(f"end_{side}")).targets for side in ("a", "b"))
    for row in map(int, forwards.nonzero()[0]):
        for endpoint in (int(left[row]), int(right[row])):
            written, path = optics.get((row, endpoint), ({}, ()))
            by: _Source = "hardware"
            if isinstance(reference := written.get("component"), str):
                count = _count(written, model, wire_hardware, row, path)
                exclusive = written.get("exclusive") is True
            else:
                reference = platforms.get(endpoint, {}).get("default_optic")
                if not isinstance(reference, str):
                    continue
                count, exclusive, by = 1, False, "default_optic"
            component = component_rows[reference]
            installed.append(
                Installed(endpoint, row, component, count, ceil(count) if exclusive else count, by, exclusive)
            )
    return tuple(installed)


def model_cost(model: Model) -> Cost:
    """Return the exact cost and power of the model's equipment."""
    inventory = installed_equipment(model)
    platforms = {use.node for use in inventory if use.link is None}
    components = _component_fields(model.components)
    totals = _totals(components)
    component_rows = {name: row for row, name in enumerate(model.components.addresses)}
    installed: list[Installed] = []
    apart: list[Apart] = []
    physical: list[PhysicalPrice] = []
    missing: set[_Fact] = set()
    children: dict[int, list[int]] = {}
    for row, comp in enumerate(components):
        if comp.holder >= 0:
            children.setdefault(comp.holder, []).append(row)

    @cache
    def validate(root: int, basis: int) -> None:
        family = [root]
        for row in family:
            family.extend(children.get(row, ()))
            for key in (_BASES[basis], *_POWERS):
                if getattr(components[row], key) is None:
                    missing.add(("components", row, key))

    def amounts(
        component: int, count: Exact, length: Exact | None = None, *, by_length: bool = False
    ) -> tuple[Exact, Exact, Exact]:
        basis = int(by_length)
        validate(component, basis)
        capex, rate, power, maximum = totals[component]
        price = (rate or 0) * (length or 0) if by_length else capex or 0
        return price * count, (power or 0) * count, (maximum or 0) * count

    for use in inventory:
        if use.link is not None and use.node not in platforms:
            apart.append(
                Apart(use.link, use.node, use.component, use.count, *amounts(use.component, use.count))
            )
        else:
            installed.append(use)
    addresses = model.nodes.addresses
    groups: dict[str, list[Exact]] = {node: [0] * 6 for node in addresses}
    groups[""] = [0] * 6
    combined: list[Exact] = [0, 0, 0]
    parts: dict[tuple[Literal["platforms", "optics", "physical"], str | None], list[Exact]] = {}

    def add_part(
        kind: Literal["platforms", "optics", "physical"],
        address: str | None,
        values: tuple[Exact, Exact, Exact],
    ) -> None:
        part = parts.setdefault((kind, address), [0, 0, 0])
        for i, value in enumerate(values):
            part[i] += value
            combined[i] += value

    for use in installed:
        values = amounts(use.component, use.count)
        node = addresses[use.node]
        if use.link is None:
            add_part("platforms", None, values)
        else:
            add_part("optics", model.links.addresses[use.link], values)
        while True:
            for i, value in enumerate(values, 3 if use.link is not None else 0):
                groups[node][i] += value
            if not node:
                break
            node = node.rpartition("/")[0]

    elements = model.physical
    hardware = cast(ValueColumn, elements.column("hardware"))
    length = cast(NumericColumn, elements.effective("length").value)
    for row in map(int, (hardware.state == State.STATED).nonzero()[0]):
        if not isinstance(reference := _hardware(hardware, row).get("component"), str):
            continue
        component = component_rows[reference]
        measured = model_number(length.value_at(row)) if length.state[row] == State.STATED else None
        by_length = totals[component][1] is not None
        if by_length and measured is None:
            missing.add(("physical", row, "length"))
        values = amounts(component, 1, measured, by_length=by_length)
        physical.append(PhysicalPrice(row, component, measured, values[0]))
        add_part("physical", elements.addresses[row], values)
    if missing:
        issues: list[Refusal] = []
        for kind, row, fact in sorted(missing):
            table = model.components if kind == "components" else elements
            name = table.addresses[row]
            field = "capex or capex_per_length" if fact == "capex" and kind == "components" else fact
            site = model.place(int(table.column("place").value_at(row)))  # pyright: ignore[reportArgumentType]
            issues.append(
                Refusal(
                    "missing-fact",
                    f"Cost requires {field} on {name}. State the missing fact",
                    (site,),
                    (name,),
                )
            )
        raise Refused(issues)
    rows = tuple(
        CostRow(path.count("/") + 1 if path else 0, path, *values)
        for path, values in sorted(
            groups.items(), key=lambda item: (item[0].count("/") + bool(item[0]), address_order(item[0]))
        )
    )
    capex, power, power_max = combined
    return Cost(
        rows,
        tuple(installed),
        tuple(apart),
        tuple(physical),
        capex,
        power,
        power_max,
        tuple(CostPart(kind, address, *values) for (kind, address), values in parts.items()),
    )
