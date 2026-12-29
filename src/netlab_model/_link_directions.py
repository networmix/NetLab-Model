"""Resolve a wire's sending ends and their alignment through link holding."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from operator import index
from types import MappingProxyType
from typing import cast

import numpy as np

from ._columns import Ints, NumericColumn, ReferenceColumn, State, ValueColumn, value_column
from ._end_keys import rooted_readings
from ._grammar import address_parts, address_text
from ._integer_text import model_number
from ._records import (
    Entry,
    Number,
    Place,
    RecordValue,
    Refusal,
    Refused,
    binding_uses,
    refuse,
    require_binding_role,
)
from ._tables import LinkTable, Table, WireBindings

Amount = int | Fraction
LinkColumn = NumericColumn | ValueColumn


@dataclass(frozen=True, slots=True, order=True)
class DirectedLink:
    link: int
    from_: int

    def __post_init__(self) -> None:
        check_sender(self.from_)


def check_sender(sender: int) -> None:
    try:
        index(sender)
    except TypeError as error:
        raise ValueError("Write from_ as the sending node row") from error
    if isinstance(sender, bool):
        raise ValueError("Write from_ as the sending node row")


@dataclass(frozen=True, slots=True)
class DirectedFailure:
    selected: DirectedLink
    wires: tuple[DirectedLink, ...]


def pair(value: object, ends: tuple[str, str]) -> tuple[Number, Number]:
    if isinstance(value, Mapping):
        amounts = cast(Mapping[str, Number], value)
        return amounts[ends[0]], amounts[ends[1]]
    amount = cast(Number, value)
    return amount, amount


def by_sender(ends: tuple[str, str], values: tuple[Number, Number]) -> RecordValue:
    return cast(RecordValue, dict(zip(ends, values, strict=True)))


class LinkDirections:
    def __init__(self, links: LinkTable, nodes: Table) -> None:
        self.links = links
        self.nodes = nodes
        self.a, self.b = (cast(ReferenceColumn, links.column(field)).targets for field in ("end_a", "end_b"))
        self.subtree = cast(NumericColumn, nodes.column("subtree_end")).ints

    def rows(self, wire: int) -> tuple[int, int]:
        return int(self.a[wire]), int(self.b[wire])

    def names(self, wire: int) -> tuple[str, str]:
        a, b = self.rows(wire)
        return self.nodes.addresses[a], self.nodes.addresses[b]

    def align(self, holder: int, child: int, place: Place) -> bool:
        """Return whether the child and its holder have opposite column order."""
        a, b = self.rows(holder)
        u, v = self.rows(child)
        straight = a <= u < self.subtree[a] and b <= v < self.subtree[b]
        crossed = a <= v < self.subtree[a] and b <= u < self.subtree[b]
        if straight == crossed:
            parent, wire = self.links.identity(holder), self.links.identity(child)
            raise refuse(
                "ambiguous-ends",
                f"Cannot align the sending ends of {wire} with {parent}. Write distinct holder sides "
                "or name the sending end of the wire itself where a failure is selected",
                place,
                elements=(parent, wire),
            )
        return bool(crossed)


class SelectedDirections:
    """Resolve sending ends on selected wires, following the alignment of held links."""

    def __init__(self, links: LinkTable, nodes: Table) -> None:
        self.links, self.nodes = links, nodes
        self.topology = LinkDirections(links, nodes)
        self.held_wires: dict[int, list[int]] = {}
        parents = cast(NumericColumn, links.column("held_by")).ints
        for row in map(int, np.flatnonzero(parents >= 0)):  # pyright: ignore[reportUnknownMemberType]
            self.held_wires.setdefault(int(parents[row]), []).append(row)

    def resolve(self, pool: Ints, field: Entry, value: object) -> Mapping[int, DirectedFailure]:
        links, nodes, topology = self.links, self.nodes, self.topology
        if not isinstance(value, str):
            raise refuse("type", "Write from as the address of one sending node", field.place)
        address = value
        try:
            rows = nodes.rows((address,))
        except Refused:
            rows = ()
        sender = int(rows[0]) if len(rows) == 1 else -1
        wrong = tuple(links.identity(row) for row in map(int, pool) if sender not in topology.rows(row))
        if wrong:
            raise refuse(
                "not-its-end",
                f"{address!r} is not a sending end of {', '.join(wrong)}. Write an end of each selected link",
                field.place,
                elements=(*wrong, address),
            )
        directed: dict[int, DirectedFailure] = {}
        for row in map(int, pool):
            selected = DirectedLink(row, sender)
            pending = [(row, topology.rows(row).index(sender))]
            wires: list[DirectedLink] = []
            while pending:
                wire, side = pending.pop()
                if children := self.held_wires.get(wire):
                    pending.extend(
                        (child, side ^ topology.align(wire, child, field.place)) for child in children
                    )
                elif links.column("forwards").value_at(wire):
                    wires.append(DirectedLink(wire, topology.rows(wire)[side]))
            directed[row] = DirectedFailure(selected, tuple(sorted(wires)))
        return MappingProxyType(directed)


def as_values(column: LinkColumn) -> ValueColumn:
    if isinstance(column, ValueColumn):
        return column
    return value_column(
        (
            cast(RecordValue, column.value_at(row)) if state == State.STATED else None
            for row, state in enumerate(column.state)
        ),
        column.place,
    )


def resolved_maps(
    column: ValueColumn,
    name: str,
    directions: LinkDirections,
    members: Table,
    place: Callable[[int], Place],
    refusals: list[Refusal],
    *,
    on_direction: Callable[[int, int, Place], None] | None = None,
) -> dict[int, RecordValue]:
    """Resolve each authored map against the concrete ends it supplies."""
    used = {code for code, value in enumerate(column.pool) if isinstance(value, Mapping)}
    if not used:
        return {}
    rows = np.flatnonzero(np.isin(column.codes, list(used)))  # pyright: ignore[reportUnknownMemberType]
    member = cast(ReferenceColumn, directions.links.column("member")).targets
    node_owner = cast(ReferenceColumn, members.column("node_holder")).targets
    link_owner = cast(ReferenceColumn, members.column("link_holder")).targets
    groups: defaultdict[tuple[int, int, int], list[int]] = defaultdict(list)
    scopes: dict[int, int] = {}
    for row in map(int, rows):
        mark = int(column.place[row])
        owner = int(member[row])
        while link_owner[owner] >= 0:
            owner = int(link_owner[owner])
        scope = int(node_owner[owner])
        scopes[row] = scope
        # A rule has one map across its whole selection, even across node holders.
        grouped_scope = -1 if place(mark).key_path[:1] == ("rules",) else scope
        groups[mark, int(column.codes[row]), grouped_scope].append(row)

    node_matches: dict[str, set[int]] = {}

    def matching(address: str) -> set[int]:
        if address not in node_matches:
            try:
                node_matches[address] = set(map(int, directions.nodes.rows((address,))))
            except Refused as error:
                if any(issue.rule != "name-does-not-resolve" for issue in error.refusals):
                    raise
                node_matches[address] = set()
        return node_matches[address]

    resolved: dict[int, RecordValue] = {}
    nodes = directions.nodes.addresses
    duplicates: set[tuple[Place, str, int]] = set()
    for (mark, code, _), wires in groups.items():
        raw = cast(Mapping[str, RecordValue], column.pool[code])
        source = place(mark)
        rooted = source.key_path[:1] == ("rules",)
        uses: defaultdict[int, defaultdict[int, list[int]]] = defaultdict(lambda: defaultdict(list))
        roster: set[str] = set()
        for wire in wires:
            for end in directions.rows(wire):
                uses[scopes[wire]][end].append(wire)
                roster.add(directions.nodes.addresses[end])
        keys: dict[int, dict[int, RecordValue]] = {wire: {} for wire in wires}
        written: dict[tuple[int, int], str] = {}
        failed = False
        for address, amount in raw.items():
            hits: defaultdict[int, set[int]] = defaultdict(set)
            if "$" not in address:
                for wire_scope, selected in uses.items():
                    for local in _scoped_addresses(address, wire_scope, directions.nodes, rooted):
                        for end in matching(local).intersection(selected):
                            for wire in selected[end]:
                                hits[wire].add(end)
            else:
                site = _key_place(column, wires[0], address, source)
                operand = Entry(address, site, address_parts(Entry(address, site), "sending end"))
                role_uses = tuple(binding_uses(operand))
                required = {variable for variable, _, _ in role_uses}
                bound_any = False
                errors: dict[Refusal, None] = {}
                for wire in wires:
                    variants = directions.links._direction_bindings.get(wire, ())  # pyright: ignore[reportPrivateUsage]
                    try:
                        spellings = _render_key(operand, role_uses, required, variants)
                    except Refused as error:
                        errors.update(dict.fromkeys(error.refusals))
                        continue
                    if not spellings:
                        continue
                    bound_any = True
                    if len(spellings) > 1:
                        identity = directions.links.identity(wire)
                        refusals.append(
                            Refusal(
                                "names-two",
                                f"Sending-end key {address!r} has several readings on {identity}: "
                                f"{', '.join(sorted(spellings))}",
                                (site,),
                                (identity, *sorted(spellings)),
                            )
                        )
                        failed = True
                        continue
                    (rendered,) = spellings
                    for local in _scoped_addresses(rendered, scopes[wire], directions.nodes, rooted):
                        reached = matching(local)
                        for matched in directions.rows(wire):
                            if matched in reached:
                                hits[wire].add(matched)
                if errors:
                    refusals.extend(errors)
                    failed = True
                    continue
                if not bound_any:
                    variables = ", ".join(f"${variable}" for variable in sorted(required))
                    refusals.append(
                        Refusal(
                            "unbound-variable",
                            f"Unbound variable in sending end {address!r}: {variables}",
                            (site,),
                        )
                    )
                    failed = True
                    continue
            if not hits:
                identity = directions.links.identity(wires[0])
                refusals.append(
                    Refusal(
                        "not-its-end",
                        f"{address!r} is not a sending end for {name} on {identity}. "
                        f"Write an end: {', '.join(sorted(roster))}",
                        (_key_place(column, wires[0], address, source),),
                        (identity, address),
                    )
                )
                failed = True
            for wire, ends in sorted(hits.items()):
                if len(ends) > 1:
                    identity = directions.links.identity(wire)
                    names = directions.nodes.address(sorted(ends))
                    refusals.append(
                        Refusal(
                            "names-two",
                            f"{address!r} names both sending ends of {identity}. Write the concrete ends",
                            (_key_place(column, wire, address, source),),
                            (identity, *names),
                        )
                    )
                    failed = True
                    continue
                (end,) = ends
                if end in keys[wire]:
                    prior, holder = written[wire, end], scopes[wire]
                    first, second = (
                        rooted_readings(key, nodes[holder] if holder >= 0 else "", rooted=rooted)
                        for key in (prior, address)
                    )
                    one_address = not first.isdisjoint(second)
                    if one_address and keys[wire][end] == amount:
                        continue
                    site = _key_place(column, wire, address, source)
                    if (site, address, end) not in duplicates:
                        duplicates.add((site, address, end))
                        label = directions.nodes.addresses[end]
                        refusals.append(
                            Refusal(
                                "stated-twice",
                                f"Write just one {name} for sending end {label!r}",
                                (_key_place(column, wire, prior, source), site) if one_address else (site,),
                                (label,),
                            )
                        )
                    failed = True
                keys[wire][end] = amount
                written[wire, end] = address
                if on_direction is not None:
                    on_direction(wire, end, _key_place(column, wire, address, source))
        if failed:
            continue
        for wire, supplied in keys.items():
            ends = directions.rows(wire)
            if missing := tuple(directions.nodes.addresses[end] for end in ends if end not in supplied):
                identity = directions.links.identity(wire)
                refusals.append(
                    Refusal(
                        "presence",
                        f"{name} on {identity} must state both sending ends. Write {', '.join(missing)}",
                        (source,),
                        (identity, *missing),
                    )
                )
            else:
                resolved[wire] = {directions.nodes.addresses[end]: supplied[end] for end in ends}

    return resolved


def _scoped_addresses(address: str, scope: int, nodes: Table, rooted: bool) -> tuple[str, ...]:
    if scope < 0 or address.startswith("/"):
        return (address.removeprefix("/"),)
    local = f"{nodes.addresses[scope]}/{address}"
    # A rule can spell an end from the root, or as the selected record spells it.
    return (address, local) if rooted else (local,)


def _render_key(
    operand: Entry, uses: tuple[tuple[str, str, Place], ...], required: set[str], variants: WireBindings
) -> set[str]:
    assert operand.address is not None
    names: set[str] = set()
    for bindings in variants:
        if required <= bindings.keys():
            for variable, role, place in uses:
                require_binding_role(bindings[variable][1], role, place, variable)
            names.add(
                address_text(operand.address, {variable: bindings[variable][0] for variable in required})
            )
    return names


def _key_place(column: ValueColumn, row: int, name: str, source: Place) -> Place:
    if column.entries is not None and (code := int(column.entries[0][row])) >= 0:
        body = column.entries[1][code].value
        if isinstance(body, dict) and isinstance(item := body.get(name), Entry):
            return item.place
    return Place(source.source, source.line, source.column, (*source.key_path, name))


def capacity_pair(value: object, ends: tuple[str, str]) -> tuple[Amount, Amount]:
    a, b = pair(value, ends)
    return model_number(a), model_number(b)
