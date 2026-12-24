"""Resolve the network consequences of picks over a frozen model."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from types import MappingProxyType
from typing import cast

import numpy as np

from ._columns import (
    FlagColumn,
    Ints,
    NumericColumn,
    PhysicalEndsColumn,
    ReferenceColumn,
    Relation,
    State,
    relation,
)
from ._failures import FailureEffect
from ._grammar import address_order
from ._link_directions import DirectedFailure
from ._model import Model
from ._records import refuse
from ._requires import Requirements
from ._tables import Table

_NETWORK_KINDS = ("nodes", "links", "physical")
_MEMBER_KINDS = (*_NETWORK_KINDS, "domains")
Cause = tuple[str, str]
CauseRow = tuple[str, str, int | DirectedFailure]
Picked = tuple[FailureEffect, CauseRow]
CauseWeights = tuple[tuple[tuple[int, ...], Fraction | int], ...]
DirectedRow = tuple[int, int]
CaseTrace = tuple[int, int, tuple[Cause, ...]]
CaseTraceRows = tuple[int, int, tuple[Picked, ...]]
_Circuit = tuple[int, int, int]
_Incidence = dict[int, list[int]]


@dataclass(frozen=True, slots=True, order=True)
class CaseRows:
    nodes: tuple[int, ...] = ()
    links: tuple[int, ...] = ()
    circuits: tuple[_Circuit, ...] = ()
    edges: tuple[DirectedRow, ...] = ()
    drop_nodes: tuple[int, ...] = ()
    drop_links: tuple[int, ...] = ()
    drop_edges: tuple[DirectedRow, ...] = ()


HEALTHY = CaseRows()


@dataclass(frozen=True, slots=True)
class Cases:
    """Consequences and their causes in case order.

    An inline set's cause uses its path through the policy's modes and failures.
    Wires sharing an address are distinguished by their two ends.
    """

    nodes: Relation
    links: Relation
    drop_nodes: Relation
    drop_links: Relation
    circuits: tuple[tuple[_Circuit, ...], ...]
    causes: tuple[tuple[Cause, ...], ...]
    cause_weights: tuple[CauseWeights, ...]
    chances: tuple[Fraction, ...] | None = None
    occurrences: tuple[int, ...] | None = None
    traces: tuple[CaseTrace | None, ...] | None = None
    edges: tuple[tuple[DirectedRow, ...], ...] = ()
    drop_edges: tuple[tuple[DirectedRow, ...], ...] = ()
    cause_rows: tuple[tuple[Picked, ...], ...] = ()
    trace_rows: tuple[CaseTraceRows | None, ...] = ()


def pick_order(pick: Picked) -> tuple[object, ...]:
    """Order picks by failure address, element kind, effect (down before drop), element row and sender."""
    effect, (name, kind, target) = pick
    link = target.selected if isinstance(target, DirectedFailure) else None
    return (
        address_order(name),
        kind,
        effect,
        link.link if link is not None else target,
        link.from_ if link is not None else -1,
    )


def pack_cases(
    rows: Sequence[CaseRows],
    causes: Sequence[tuple[Cause, ...]],
    *,
    cause_weights: tuple[CauseWeights, ...],
    chances: tuple[Fraction, ...] | None = None,
    occurrences: tuple[int, ...] | None = None,
    traces: tuple[CaseTrace | None, ...] | None = None,
    cause_rows: tuple[tuple[Picked, ...], ...] = (),
    trace_rows: tuple[CaseTraceRows | None, ...] = (),
) -> Cases:
    places: list[tuple[int, ...]] = [()] * len(rows)
    return Cases(
        relation([case.nodes for case in rows], places, "nodes"),
        relation([case.links for case in rows], places, "links"),
        relation([case.drop_nodes for case in rows], places, "nodes"),
        relation([case.drop_links for case in rows], places, "links"),
        tuple(case.circuits for case in rows),
        tuple(causes),
        cause_weights,
        chances,
        occurrences,
        traces,
        tuple(case.edges for case in rows),
        tuple(case.drop_edges for case in rows),
        cause_rows,
        trace_rows,
    )


def certain_case(rows: CaseRows = HEALTHY) -> Cases:
    """The one case of a question without failures: chance one and no causes."""
    return pack_cases((rows,), ((),), chances=(Fraction(1),), cause_weights=((((), 1),),))


def _references(table: Table, name: str) -> Ints:
    return cast(ReferenceColumn, table.column(name)).targets


def _inverse(targets: Ints) -> _Incidence:
    index: _Incidence = {}
    for row in np.flatnonzero(targets >= 0):  # pyright: ignore[reportUnknownMemberType]
        index.setdefault(int(targets[row]), []).append(int(row))
    return index


def _owners(relation: Relation) -> _Incidence:
    index: _Incidence = {}
    for row in np.flatnonzero(relation.offsets[1:] > relation.offsets[:-1]):  # pyright: ignore[reportUnknownMemberType]
        for member in map(int, relation.targets_at(int(row))):
            index.setdefault(member, []).append(int(row))
    return index


def _descend(rows: set[int], children: Mapping[int, Iterable[int]]) -> None:
    pending = list(rows)
    while pending:
        for child in children.get(pending.pop(), ()):
            if child not in rows:
                rows.add(child)
                pending.append(child)


class _FailureGroups:
    """What fails with an element through domains: a failed domain takes all that it contains."""

    def __init__(self, domains: Table) -> None:
        self.contained = {kind: domains.relation(f"contains_{kind}") for kind in _MEMBER_KINDS}
        # The failure domains of each direct member. A domain that one holds is its member, like one it names.
        self.groups: dict[tuple[str, int], list[int]] = defaultdict(list)
        failing = domains.column("failure").state == State.STATED
        for kind in _MEMBER_KINDS:
            relation = domains.relation(kind)
            for group in map(int, np.flatnonzero(failing)):  # pyright: ignore[reportUnknownMemberType]
                for row in map(int, relation.targets_at(group)):
                    self.groups[kind, row].append(group)
        for row, holder in enumerate(cast(ReferenceColumn, domains.column("holder")).targets.tolist()):
            if holder >= 0 and failing[holder]:
                self.groups["domains", row].append(holder)
        self.taken: dict[int, tuple[dict[str, list[int]], set[int]]] = {}

    def expand(self, down: Mapping[str, set[int]]) -> None:
        pending = set(down["domains"])
        for kind in _MEMBER_KINDS:
            for row in down[kind]:
                pending.update(self.groups.get((kind, row), ()))
        failed: set[int] = set()
        while pending:
            domain = pending.pop()
            failed.add(domain)
            contents, groups = self.taken_with(domain)
            for kind, rows in contents.items():
                down[kind].update(rows)
            pending |= groups - failed
        down["domains"].update(failed)

    def taken_with(self, domain: int) -> tuple[Mapping[str, list[int]], set[int]]:
        """What a domain contains, and the failure domains of which it or any of that is a direct member."""
        if (known := self.taken.get(domain)) is None:
            contents = {
                kind: contained.targets_at(domain).tolist() for kind, contained in self.contained.items()
            }
            groups = set(self.groups.get(("domains", domain), ()))
            for kind, rows in contents.items():
                for row in rows:
                    groups.update(self.groups.get((kind, row), ()))
            known = self.taken[domain] = contents, groups
        return known


class _PhysicalConsequences:
    def __init__(self, model: Model) -> None:
        self.model = model
        physical = model.physical
        self.parents = _references(physical, "holder")
        self.children = _inverse(self.parents)
        self.ends = cast(PhysicalEndsColumn, physical.effective("ends").value)
        self.end_a = _inverse(self.ends.first)
        self.end_b = _inverse(self.ends.second)
        segments = physical.relation("segments")
        self.courses = _owners(segments)
        self.course_children: dict[int, int] = {}
        for row in map(int, np.flatnonzero(self.ends.state == State.STATED)):  # pyright: ignore[reportUnknownMemberType]
            parent = int(self.parents[row])
            if parent >= 0 and self.ends.state[parent] != State.ABSENT:
                self.course_children[parent] = self.course_children.get(parent, 0) + 1
        self.has_ends = self.ends.state == State.STATED
        location = cast(ReferenceColumn, model.nodes.effective("location").value).targets
        self.devices = _inverse(location)
        self.runs = model.links.relation("runs_over")
        self.wires = _owners(self.runs)
        self.requirements = Requirements(model)

    def root_key(self, row: int) -> int | tuple[int, ...]:
        """Leaves that can only fail their courses have identical consequences per course list."""
        if (
            row in self.children
            or row in self.end_a
            or row in self.end_b
            or row in self.devices
            or row in self.wires
            or row in self.requirements
            or int(self.parents[row]) in self.course_children
        ):
            return row
        return tuple(self.courses.get(row, ()))

    def physical_closure(self, down: set[int]) -> dict[int, int]:
        """Add what falls with these elements. Return how many carriers each holder of carriers lost."""
        pending = list(down)
        down_courses: dict[int, int] = {}

        def fail(row: int) -> None:
            if row not in down:
                down.add(row)
                pending.append(row)

        while pending:
            row = pending.pop()
            for index in (self.children, self.end_a, self.end_b, self.courses):
                for other in index.get(row, ()):
                    fail(other)
            parent = int(self.parents[row])
            if self.has_ends[row] and parent in self.course_children:
                count = down_courses.get(parent, 0) + 1
                down_courses[parent] = count
                if count == self.course_children[parent]:
                    fail(parent)
        return down_courses

    def held_carriers(self, holder: int) -> tuple[int, ...]:
        """The carriers in a holder that fails when all of them have failed."""
        return tuple(row for row in self.children[holder] if self.has_ends[row])

    def placed_nodes(self, physical: set[int], nodes: set[int]) -> None:
        for row in physical:
            nodes.update(self.devices.get(row, ()))

    def carrier_losses(
        self, physical: set[int], links: set[int], down: Mapping[int, dict[int, int]] | None = None
    ) -> dict[int, dict[int, int]]:
        partial: dict[int, dict[int, int]] = {}
        affected = {row for carrier in physical for row in self.wires.get(carrier, ())}
        for row in affected - links:
            circuits = self.model.links.circuit_carriers(row)
            if not circuits:
                links.add(row)
                continue
            unavailable = () if down is None else down.get(row, ())
            live = tuple(group for group in circuits if group.named not in unavailable)
            lost = {group.named: group.count for group in live if group.named in physical}
            if len(lost) == len(live):
                links.add(row)
            elif lost:
                partial[row] = lost
        return partial


@dataclass(frozen=True, slots=True)
class SharedFailure:
    """What fails together with some elements, before the nodes and links over the physical ones.

    `members` has the rows of each kind that fail through domains, the elements themselves included.
    `physical` has every physical row that then fails, with those of `members`. `partial` has the holders that
    lose only some of the carriers they hold, each with all of those carriers. Such a holder fails when the
    last of them does.
    """

    members: Mapping[str, tuple[int, ...]]
    physical: tuple[int, ...]
    partial: Mapping[int, tuple[int, ...]]


@dataclass(slots=True)
class Effect:
    physical: set[int]
    nodes: set[int]
    links: set[int]
    edges: set[DirectedRow]
    partial: dict[int, dict[int, int]]


class Consequences:
    """Indices shared by the cases of one question."""

    def __init__(self, model: Model) -> None:
        self.model = model
        self.tables = model.tables()
        links = model.links
        self.children = _inverse(_references(model.nodes, "holder"))
        self.held_links = _inverse(cast(NumericColumn, links.column("held_by")).ints)
        self.forwards = cast(FlagColumn, links.column("forwards")).values
        self.wire_members = _references(links, "member")
        sizes = np.bincount(self.wire_members, minlength=len(model.link_members))  # pyright: ignore[reportUnknownMemberType]
        self.multiple_wires = sizes > 1
        self.node_links: defaultdict[int, list[int]] = defaultdict(list)
        node_holders = _references(model.link_members, "node_holder")
        left, right = (_references(links, end) for end in ("end_a", "end_b"))
        for row, (a, b, owner) in enumerate(zip(left, right, node_holders[self.wire_members], strict=True)):
            for node in (int(a), int(b), int(owner)):
                if node >= 0:
                    self.node_links[node].append(row)
        self.physical: _PhysicalConsequences | None = None
        self.failure_groups: _FailureGroups | None = None

    def physical_index(self) -> _PhysicalConsequences:
        if self.physical is None:
            self.physical = _PhysicalConsequences(self.model)
        return self.physical

    def _add_contents(self, target: Mapping[str, set[int]]) -> None:
        """Add what the domains in `target` contain."""
        for kind in _NETWORK_KINDS if target["domains"] else ():
            contains = self.model.domains.relation(f"contains_{kind}")
            for domain in target["domains"]:
                target[kind].update(map(int, contains.targets_at(domain)))

    def _expand_groups(self, target: Mapping[str, set[int]]) -> None:
        if self.failure_groups is None:
            self.failure_groups = _FailureGroups(self.model.domains)
        self.failure_groups.expand(target)

    def shared(self, elements: Iterable[tuple[str, int]], expand_groups: bool) -> SharedFailure:
        members: dict[str, set[int]] = {kind: set() for kind in _MEMBER_KINDS}
        for kind, row in elements:
            members[kind].add(row)
        self._add_contents(members)
        if expand_groups:
            self._expand_groups(members)
        physical, partial = set(members["physical"]), dict[int, tuple[int, ...]]()
        if physical:
            index = self.physical_index()
            lost = index.physical_closure(physical)
            partial = {row: index.held_carriers(row) for row in sorted(lost) if row not in physical}
        return SharedFailure(
            MappingProxyType({kind: tuple(sorted(rows)) for kind, rows in members.items()}),
            tuple(sorted(physical)),
            MappingProxyType(partial),
        )

    def forwarding_links(self, rows: Iterable[int]) -> set[int]:
        """Expand named holding links to the wires that forward."""
        links = set(rows)
        _descend(links, self.held_links)
        return {row for row in links if self.forwards[row]}

    def cause(self, picked: CauseRow) -> Cause:
        name, kind, row = picked
        if isinstance(row, DirectedFailure):
            edge = row.selected
            wire = self.model.links.identity(edge.link)
            sender = self.model.nodes.addresses[edge.from_]
            return name, f"{wire} from {sender}"
        if kind == "links" and self.multiple_wires[self.wire_members[row]]:
            return name, self.model.links.identity(row)
        return name, self.tables[kind].addresses[row]

    def ordered_causes(self, picked: Iterable[CauseRow]) -> tuple[CauseRow, ...]:
        def key(item: CauseRow) -> tuple[object, int, int]:
            name, _, row = item
            if isinstance(row, DirectedFailure):
                return address_order(name), row.selected.link, row.selected.from_
            return address_order(name), row, -1

        return tuple(sorted(picked, key=key))

    def causes(self, picked: Iterable[CauseRow]) -> tuple[Cause, ...]:
        return tuple(map(self.cause, self.ordered_causes(picked)))

    def _expand(
        self,
        picked: Iterable[CauseRow],
        expand_groups: bool,
        *,
        down: Effect | None = None,
        group_picks: Iterable[CauseRow] = (),
    ) -> Effect:
        selected: dict[str, set[int]] = {kind: set() for kind in _MEMBER_KINDS}
        directed: set[DirectedRow] = set()

        def collect(causes: Iterable[CauseRow], target: dict[str, set[int]]) -> None:
            for _, kind, row in causes:
                if isinstance(row, DirectedFailure):
                    directed.update((edge.link, edge.from_) for edge in row.wires)
                else:
                    target[kind].add(row)
            self._add_contents(target)

        collect(picked, selected)
        if expand_groups:
            self._expand_groups(selected)
        if group_picks:
            grouped: dict[str, set[int]] = {kind: set() for kind in _MEMBER_KINDS}
            collect(group_picks, grouped)
            self._expand_groups(grouped)
            for kind, members in grouped.items():
                selected[kind].update(members)

        physical, nodes, links = (selected[kind] for kind in ("physical", "nodes", "links"))
        if physical:
            index = self.physical_index()
            index.physical_closure(physical)
            if down is not None:
                physical.difference_update(down.physical)
            index.placed_nodes(physical, nodes)
            if down is None:
                nodes.update(index.requirements.fallen(physical))
        _descend(nodes, self.children)
        if down is None:
            for row in nodes:
                links.update(self.node_links.get(row, ()))
        else:
            links.update(down.links)
        _descend(links, self.held_links)
        partial: dict[int, dict[int, int]] = {}
        if physical:
            assert self.physical is not None
            partial = self.physical.carrier_losses(physical, links, None if down is None else down.partial)
            _descend(links, self.held_links)
        return Effect(
            physical,
            nodes,
            links,
            directed,
            {row: value for row, value in partial.items() if row not in links},
        )

    def effects(
        self, picked: Iterable[Picked], expand_groups: bool = False, *, grouped: Iterable[Picked] = ()
    ) -> tuple[Effect, Effect | None]:
        """Everything the causes take down, and everything they drop, `None` when nothing is dropped."""
        chosen: dict[str, tuple[list[CauseRow], list[CauseRow]]] = {"down": ([], []), "drop": ([], [])}
        for i, picks in enumerate((picked, grouped)):
            for effect, cause in picks:
                chosen[effect][i].append(cause)
        single, group = chosen["down"]
        down = self._expand(single, expand_groups, group_picks=group)
        single, group = chosen["drop"]
        if not single and not group:
            return down, None
        return down, self._expand(single, expand_groups, down=down, group_picks=group)

    def resolve(
        self,
        picked: Iterable[Picked],
        expand_groups: bool,
        *,
        grouped: Iterable[Picked] = (),
    ) -> CaseRows:
        picked, grouped = tuple(picked), tuple(grouped)
        down, dropped = self.effects(picked, expand_groups, grouped=grouped)
        down_edges = {edge for edge in down.edges if edge[0] not in down.links}
        drop_nodes: set[int] = set()
        drop_links: set[int] = set()
        drop_edges: set[DirectedRow] = set()
        if dropped is not None:
            drop_nodes = dropped.nodes - down.nodes
            drop_links = dropped.links - down.links
            if dropped.partial:
                row = min(dropped.partial)
                wire = self.model.links.identity(row)
                link = self.model.links.addresses[row]
                carriers = tuple(self.model.physical.address(sorted(dropped.partial[row])))
                names = tuple(
                    sorted(
                        {
                            name.partition("/modes/[")[0]
                            for effect, (name, _, _) in (*picked, *grouped)
                            if effect == "drop"
                        },
                        key=address_order,
                    )
                )
                failures = self.model.failures
                places = failures.column("address").place
                raise refuse(
                    "not-implemented",
                    f"Dropping {', '.join(carriers)} would drop only some circuits of {wire}; "
                    f"this release has no partial loss. Write the circuits as member links of {link}, "
                    "or effect: down if routing sees the loss",
                    *(self.model.place(int(places[record])) for record in failures.rows(names)),
                    elements=(*names, *carriers, wire),
                )
            drop_edges = {edge for edge in dropped.edges - down_edges if edge[0] not in dropped.links}
        return CaseRows(
            tuple(sorted(down.nodes)),
            tuple(sorted(down.links)),
            tuple(
                (row, carrier, count)
                for row, carriers in sorted(down.partial.items())
                for carrier, count in sorted(carriers.items())
            ),
            tuple(sorted(down_edges)),
            tuple(sorted(drop_nodes)),
            tuple(sorted(drop_links)),
            tuple(sorted(drop_edges)),
        )
