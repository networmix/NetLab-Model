"""Resolve each link's stated carriers and check their physical ends."""

from collections.abc import Callable, Mapping
from dataclasses import replace
from types import MappingProxyType
from typing import cast

import numpy as np

from ._address_resolution import literal_family
from ._columns import (
    FlagColumn,
    Ints,
    NumericColumn,
    PlaceIndex,
    ReferenceColumn,
    Relation,
    State,
    ValueColumn,
    constant,
    immutable,
    relation,
)
from ._grammar import address_parts
from ._integer_text import exact_decimal_text, model_number
from ._layout import Layout, RowsFill
from ._link_directions import DirectedLink, LinkColumn, LinkDirections
from ._link_directions import pair as sending_pair
from ._order import Access
from ._physical import Exact, Pair, PhysicalDelays, exact_column, inside
from ._projections import BoundAddress
from ._records import (
    Entry,
    Place,
    RecordValue,
    Refusal,
    RefusalOwner,
    Refused,
    binding_uses,
    fields,
    has_map_restatements,
    refuse,
    resolved_map_conflict,
)
from ._resolution import address_bindings
from ._selection import select_entry
from ._tables import CircuitCarrier, LinkTable, Table


def _bound_reference(entry: Entry, value: RecordValue) -> Entry:
    """Resolve the projected operand while preserving the original field marks."""
    if isinstance(entry.value, dict) and isinstance(value, Mapping):
        return replace(
            entry, value={key: _bound_reference(child, value[key]) for key, child in entry.value.items()}
        )
    if isinstance(entry.value, tuple) and isinstance(value, tuple):
        return replace(
            entry, value=tuple(_bound_reference(e, v) for e, v in zip(entry.value, value, strict=True))
        )
    return replace(entry, value=cast(str, value), address=None) if value != entry.value else entry


def read_carriers(
    tables: Mapping[str, Table],
    pairs: list[Pair | None],
    places: PlaceIndex,
    refusals: list[Refusal],
    fill: RowsFill,
    layout: Layout,
    *,
    physical_fill: RowsFill,
    physical_layout: Layout,
    invalid: frozenset[int],
    has_end_source: Callable[[int], bool],
) -> LinkTable:
    links = cast(LinkTable, tables["links"])
    nodes, physical = tables["nodes"], tables["physical"]
    via = cast(ValueColumn, links.column("via"))
    n = len(via.state)
    if (
        n == 0
        or via.state.strides[0] == 0
        and via.state[0] == State.ABSENT
        or not (via.state == State.STATED).any()
    ):
        empty = Relation(
            constant(0, n + 1, np.int64),
            immutable([], np.int64),
            via.state,
            constant(-1, n, np.int32),
            (),
            "physical",
        )
        return cast(LinkTable, links._with_fields(relations={"runs_over": empty, "via": empty}))  # pyright: ignore[reportPrivateUsage]
    ends_a, ends_b = (cast(ReferenceColumn, links.column(key)).targets for key in ("end_a", "end_b"))
    locations = cast(ReferenceColumn, nodes.effective("location").value).targets
    parents = cast(ReferenceColumn, physical.column("holder")).targets
    forwards = cast(FlagColumn, links.column("forwards")).values
    holders = cast(NumericColumn, links.column("held_by")).ints
    members = cast(ReferenceColumn, links.column("member")).targets
    children: dict[int, list[int]] = {}
    incomplete_holders = {int(parents[row]) for row in invalid if parents[row] >= 0}
    for row, pair in enumerate(pairs):
        if row not in invalid and pair is not None and min(pair) >= 0:
            parent = int(parents[row])
            if parent >= 0:
                children.setdefault(parent, []).append(row)
    named: dict[str, int] = {}
    bound_keys: dict[int, Mapping[str, str]] = {}
    bindings: dict[tuple[int, str, Place], BoundAddress] = {}
    circuit_carriers: dict[int, tuple[CircuitCarrier, ...]] = {}
    groups: list[tuple[int, ...]] = [()] * len(links)
    single: list[tuple[int, ...]] = [()] * len(links)
    marks: list[tuple[int, ...] | None] = [None] * len(links)
    single_marks: list[tuple[int, ...] | None] = marks.copy()
    reusable: dict[int, bool] = {}
    circuits_at: dict[
        tuple[int, int, int], tuple[tuple[int, ...], tuple[int, ...], tuple[CircuitCarrier, ...]]
    ] = {}

    def carrier(operand: Entry) -> int:
        text = operand.value if isinstance(operand.value, str) else None
        if text is not None and text in named:
            return named[text]
        # A literal reads the declaration index already used for ends.
        # Only a single unambiguous member can be taken directly.
        if text is not None:
            parts = operand.address or address_parts(operand, "physical")
            found = literal_family(physical_fill.roots, None, 1, parts[1])
            if found is not None:
                group, local = found
                if local.size == 1:
                    row = int(physical_layout.rank[group.start + int(local[0, 0])])
                    named[text] = row
                    return row
        rows = select_entry(tables, "physical", operand)
        if len(rows) != 1:
            names = tuple(physical.address(rows))
            raise refuse(
                "names-two" if len(rows) else "selection-finds-nothing",
                f"via must name one carrier. Name the specific carrier ({', '.join(names)})",
                operand.place,
                elements=names,
            )
        row = int(rows[0])
        if text is not None:
            named[text] = row
        return row

    def fits(device: int, end: int) -> bool:
        return inside(parents, device, end) or inside(parents, end, device)

    entries, marks_by_row = via.entries, via.place
    for row in map(int, (via.state == State.STATED).nonzero()[0]):
        code = int(marks_by_row[row])
        site = places.place(code)
        left, right = int(locations[ends_a[row]]), int(locations[ends_b[row]])
        entry_index = -1 if entries is None else int(entries[0][row])
        via_entry = entries[1][entry_index] if entries is not None and entry_index >= 0 else None
        cached_key = None
        if forwards[row] and via_entry is not None and via_entry.alternative == "map":
            if entry_index not in reusable:
                reusable[entry_index] = next(binding_uses(via_entry), None) is None
            if reusable[entry_index]:
                cached_key = entry_index, left, right
                if route := circuits_at.get(cached_key):
                    groups[row], marks[row], circuit_carriers[row] = route
                    continue
        raw = via.value_at(row)
        scalar = isinstance(raw, str) or (
            via_entry is not None and via_entry.alternative in {"list", "map_selector"}
        )
        try:
            if scalar:
                operands = (("", 1, None),)
            else:
                assert isinstance(raw, Mapping)
                if not forwards[row]:
                    held = links.address((holders == row).nonzero()[0])
                    raise refuse(
                        "rule-refused",
                        "a holder's via names one carrier, not circuit counts. "
                        "Write circuit counts on the held links",
                        site,
                        elements=tuple(dict.fromkeys(held)),
                    )
                if not raw:
                    raise refuse("presence", "write at least one carrier count under via", site)
                written = {} if via_entry is None else fields(via_entry, "via")
                operands = tuple((key, cast(int, count), written.get(key)) for key, count in raw.items())
            reached: dict[int, tuple[int, Place]] = {}
            stated_keys = [entry for _, _, entry in operands if entry is not None]
            restated = isinstance(raw, Mapping) and has_map_restatements(stated_keys)
            resolved_keys: list[tuple[Entry, RecordValue, tuple[tuple[int, int], ...]]] = []
            spellings: dict[str, str] = {}
            for key, count, entry in operands:
                mark = site if entry is None else entry.place
                text = key
                if entry is not None and entry.key_address is not None:
                    member = int(members[row])
                    group = int(layout.addresses.codes[member])
                    identity = group, key, mark
                    bound = bindings.get(identity)
                    if bound is None:
                        operand = Entry(key, mark, entry.key_address)
                        bound = bindings[identity] = BoundAddress(
                            entry.key_address, address_bindings(fill.groups[group], operand)
                        )
                    text = bound.at(int(layout.addresses.local[member]))
                    spellings[key] = text
                operand = (
                    _bound_reference(via_entry, raw)
                    if scalar and via_entry is not None and not isinstance(raw, str)
                    else Entry(cast(str, raw) if scalar else text, mark)
                )
                provisional = False
                try:
                    target = carrier(operand)
                    usable = target not in invalid and (
                        target not in incomplete_holders or target in children
                    )
                    pair = pairs[target]
                    has_ends = pair is not None and min(pair) >= 0
                    if usable and has_ends and (held := children.get(target)):
                        choices = tuple(physical.address(held))
                        name = physical.addresses[target]
                        raise refuse(
                            "names-two",
                            f"{name} holds carriers. Name the specific carrier: {', '.join(choices)}",
                            mark,
                            elements=choices,
                        )
                    if usable and not has_ends:
                        # The address is readable before its stated or derived ends publish.
                        provisional = has_end_source(target)
                        if provisional and scalar:
                            single[row], single_marks[row] = (target,), (code,)
                        name = physical.addresses[target]
                        raise refuse(
                            "wrong-kind",
                            f"{name} has no ends. Write its ends or name an element with ends",
                            mark,
                            elements=(name,),
                        )
                except Refused as error:
                    if provisional:
                        raise
                    population = address_parts(Entry(links.addresses[row], site), "link address")[1]
                    owner = RefusalOwner("links", reference=Access("links", "via", population))
                    raise Refused(tuple(replace(issue, owner=owner) for issue in error.refusals)) from error
                if restated and entry is not None:
                    resolved_keys.append((entry, count, ((target, count),)))
                if scalar:
                    # A rule may read the named carrier before placing the link.
                    single[row], single_marks[row] = (target,), (code,)
                if not usable:
                    # Physical validation supplies the precise error on an invalid chain.
                    continue
                if left < 0 or right < 0:
                    missing = tuple(
                        nodes.address(
                            [int(node) for node in (ends_a[row], ends_b[row]) if locations[node] < 0]
                        )
                    )
                    raise refuse(
                        "end-outside-carrier",
                        f"Write location on {', '.join(missing)} to place this link over its carrier",
                        mark,
                        elements=missing,
                    )
                assert pair is not None
                a, b = pair
                if not ((fits(left, a) and fits(right, b)) or (fits(left, b) and fits(right, a))):
                    raise refuse(
                        "end-outside-carrier",
                        f"link ends stand outside carrier {physical.addresses[target]}. "
                        "Name a carrier whose ends match the two node locations",
                        mark,
                        elements=(links.identity(row),),
                    )
                if (prior := reached.get(target)) is not None and prior[0] != count:
                    raise refuse(
                        "stated-twice", f"two circuit counts for {physical.addresses[target]}", prior[1], mark
                    )
                reached[target] = count, mark
            if conflict := resolved_map_conflict(resolved_keys, "via", "the carriers this link runs over"):
                raise Refused((replace(conflict, elements=(links.addresses[row],)),))
            live = {part: item for part, item in reached.items() if item[0]}
            groups[row] = tuple(sorted(live))
            route_marks = places.ordered(places.add(mark) for _, mark in live.values())
            marks[row] = route_marks
            if scalar:
                single[row] = groups[row]
                single_marks[row] = marks[row]
            elif reached:
                circuit_carriers[row] = tuple(
                    CircuitCarrier(part, (part,), reached[part][0]) for part in groups[row]
                )
                if cached_key is not None:
                    circuits_at[cached_key] = groups[row], route_marks, circuit_carriers[row]
            if spellings:
                bound_keys[row] = MappingProxyType(spellings)
        except Refused as error:
            refusals.extend(error.refusals)
    links = replace(
        links,
        _circuit_carriers=MappingProxyType(circuit_carriers),
        _bound_carrier_keys=MappingProxyType(bound_keys),
    )
    return cast(
        LinkTable,
        links._with_fields(  # pyright: ignore[reportPrivateUsage]
            relations={
                "runs_over": relation(groups, marks, "physical"),
                "via": relation(single, single_marks, "physical"),
            }
        ),
    )


_WireDelay = tuple[Exact, Exact, int]


def link_delays(
    links: LinkTable, nodes: Table, physical: Table, rows: Ints, place: Callable[[int], Place]
) -> tuple[NumericColumn, NumericColumn, Mapping[DirectedLink, Refusal]]:
    """Read each forwarding wire's two directions without requiring that they be known."""
    directions = LinkDirections(links, nodes)
    declared = cast(LinkColumn, links.effective("delay").value)
    carriers = links.relation("runs_over")
    parents = cast(NumericColumn, links.column("held_by")).ints
    places = links.column("place").place
    physics = PhysicalDelays(physical, place) if carriers.offsets[-1] else None
    known_wires: dict[int, _WireDelay | Refusal] = {}

    def own(row: int) -> _WireDelay | Refusal | None:
        route = carriers.targets_at(row)
        stated = declared.state[row] == State.STATED
        values: dict[int, Exact] = {}
        missing: Refusal | None = None
        # A measurement can cover missing physical facts, but not known unequal circuits.
        if len(route) > 1 or len(route) and not stated:
            assert physics is not None
            for carrier in map(int, route):
                result = physics.at(carrier)
                if isinstance(result, Refusal):
                    if missing is None:
                        missing = result
                else:
                    values[carrier] = result
            if len(set(values.values())) > 1:
                details = ", ".join(
                    f"{physical.addresses[r]} ({exact_decimal_text(v)})" for r, v in values.items()
                )
                return Refusal(
                    "missing-rule",
                    f"circuits of unequal delay: {details}. Write each circuit as a held link",
                    (place(int(places[row])),),
                    tuple(physical.address(tuple(values))),
                )
        if stated:
            a, b = sending_pair(declared.value_at(row), directions.names(row))
            return model_number(a), model_number(b), int(declared.place[row])
        if missing is not None:
            return missing
        if values:
            carrier, delay = next(iter(values.items()))
            return delay, delay, int(physical.column("place").place[carrier])
        return None

    def resolved(row: int) -> _WireDelay | Refusal:
        pending: list[int] = []
        current = row
        while current not in known_wires:
            result = own(current)
            if result is not None:
                known_wires[current] = result
                break
            parent = int(parents[current])
            if parent < 0:
                known_wires[current] = Refusal(
                    "missing-fact",
                    "write its delay, or name a carrier with a delay or with length and delay_per_length",
                    (place(int(places[current])),),
                )
                break
            pending.append(current)
            current = parent
        result = known_wires[current]
        for child in reversed(pending):
            if not isinstance(result, Refusal):
                a, b, mark = result
                if a != b:
                    try:
                        if directions.align(current, child, place(mark)):
                            result = b, a, mark
                    except Refused as error:
                        (result,) = error.refusals
            known_wires[child] = result
            current = child
        return result

    left: dict[int, Exact] = {}
    right: dict[int, Exact] = {}
    marks = np.full(len(rows), -1, dtype=np.int64)
    refusals: dict[DirectedLink, Refusal] = {}
    for pos, row in enumerate(map(int, rows)):
        result = resolved(row)
        if isinstance(result, Refusal):
            identity = links.identity(row)
            for end in directions.rows(row):
                sender = nodes.addresses[end]
                refusals[DirectedLink(row, end)] = replace(
                    result,
                    message=f"{identity}, sent from {sender}: {result.message}",
                    elements=tuple(dict.fromkeys((identity, sender, *result.elements))),
                )
        else:
            left[pos], right[pos], marks[pos] = result
    codes = immutable(marks, np.int64)
    return (
        exact_column(left, codes, State.ABSENT),
        exact_column(right, codes, State.ABSENT),
        MappingProxyType(refusals),
    )
