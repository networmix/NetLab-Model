"""Resolve domain membership through selections and holding."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import cast

import numpy as np

from ._columns import Ints, NumericColumn, PlaceIndex, ReferenceColumn, Relation, State, constant, relation
from ._layout import EMPTY
from ._order import strong_components
from ._records import Place, Refusal
from ._schema import COMPUTATIONS, mapping, relation_fields
from ._schema import field as field_spec
from ._size import admit
from ._tables import Table

_READS = cast(list[Mapping[str, object]], mapping(COMPUTATIONS["containment"])["reads"])
_SELECTIONS = frozenset(
    name
    for name in relation_fields("domains")
    if field_spec("domains", name).get("effect") == "with_contents"
    and any(read["over"] == "itself" and read["field"] == name for read in _READS)
)
_KINDS = ("nodes", "links", "physical", "domains")


@dataclass(frozen=True, slots=True)
class DomainSelection:
    kind: str
    sources: Ints
    targets: Ints
    place: Place
    rule: Place | None = None

    def rows(self) -> Iterator[tuple[int, Ints]]:
        if self.targets.ndim == 1 or len(self.targets) == 1:
            rows = self.targets.ravel()
            yield from ((int(source), rows) for source in self.sources)
        else:
            for source, rows in zip(self.sources, self.targets, strict=True):
                yield int(source), rows[rows >= 0]


@dataclass(slots=True)
class DomainMembership:
    selections: list[DomainSelection] = field(default_factory=list[DomainSelection])
    unavailable_rosters: dict[str, set[int]] = field(default_factory=dict[str, set[int]])

    def unavailable(self, kind: str, rows: Iterable[int]) -> None:
        self.unavailable_rosters.setdefault(kind, set()).update(rows)

    def record(
        self, field: str, sources: Ints, targets: Ints, place: Place, rule: Place | None = None
    ) -> None:
        if field in _SELECTIONS and targets.size:
            self.selections.append(DomainSelection(field, sources, targets, place, rule))


def _children(holders: Ints) -> dict[int, list[int]]:
    result: dict[int, list[int]] = defaultdict(list)
    for row in (holders >= 0).nonzero()[0].tolist():
        result[int(holders[row])].append(row)
    return result


def _include(rows: set[int], targets: Iterable[int], children: Mapping[int, Iterable[int]]) -> None:
    if not children:
        rows.update(targets)
        return
    pending = list(targets)
    while pending:
        row = pending.pop()
        if row not in rows:
            rows.add(row)
            pending.extend(children.get(row, ()))


def containment(
    tables: Mapping[str, Table],
    membership: DomainMembership,
    places: PlaceIndex,
    refusals: list[Refusal],
    *,
    partial: bool = False,
) -> Table:
    domains = tables["domains"]
    size = len(domains)
    holders = cast(ReferenceColumn, domains.column("holder")).targets
    held = (holders >= 0).nonzero()[0]
    if not membership.selections and not len(held):
        offsets = constant(0, size + 1, np.int64)
        absent = constant(State.ABSENT, size, np.uint8)
        unwritten = constant(-1, size, np.int32)
        return domains._with_fields(  # pyright: ignore[reportPrivateUsage]
            relations={
                f"contains_{kind}": Relation(offsets, EMPTY, absent, unwritten, (), kind) for kind in _KINDS
            }
        )
    selected: list[list[tuple[str, Iterable[int], int, Place]]] = [[] for _ in range(size)]
    edges: list[set[int]] = [set() for _ in range(size)]
    reverse: list[set[int]] = [set() for _ in range(size)]

    def edges_from(source: int, targets: Iterable[int]) -> None:
        for target in targets:
            edges[source].add(target)
            reverse[target].add(source)

    for selection in membership.selections:
        mark = places.add(selection.place)
        for source, selected_rows in selection.rows():
            targets = selected_rows.tolist()
            if targets:
                selected[source].append((selection.kind, targets, mark, selection.rule or selection.place))
                if selection.kind == domains.kind:
                    edges_from(source, targets)
    records = domains.column("address").place
    for child in held.tolist():
        parent, mark = int(holders[child]), int(records[child])
        edges_from(parent, (child,))
        selected[parent].append((domains.kind, (child,), mark, places.place(mark)))

    blocked: set[int] = set()
    if not partial:
        for unavailable_rows in membership.unavailable_rosters.values():
            blocked.update(unavailable_rows)

    order: list[int] = []
    for component in strong_components(edges, reverse):
        row = next(iter(component))
        if len(component) == 1 and row not in edges[row]:
            order.append(row)
            continue
        # A cyclic set of resolved edges is a fault in its own right.
        elements = tuple(domains.address(sorted(component)))
        sources = {
            places.add(origin)
            for parent in component
            for kind, targets, _, origin in selected[parent]
            if kind == domains.kind and any(target in component for target in targets)
        }
        refusals.append(
            Refusal(
                "cycle",
                f"domain cycle involving {', '.join(elements)}",
                tuple(places.place(mark) for mark in places.ordered(sources)),
                elements,
            )
        )

    # The read cannot publish a partial model. Inspect the complete graph for
    # diagnostics before allocating any of its closure.
    if refusals:
        return domains
    pending = list(blocked)
    while pending:
        for parent in reverse[pending.pop()] - blocked:
            blocked.add(parent)
            pending.append(parent)

    shared = {row for row, parents in enumerate(reverse) if len(parents) > 1}
    edges.clear()
    reverse.clear()
    rows: dict[str, list[Sequence[int]]] = {kind: [()] * size for kind in _KINDS}
    marks: dict[str, list[tuple[int, ...] | None]] = {kind: [None] * size for kind in _KINDS}
    if size:
        _close(
            tables,
            selected,
            (row for row in reversed(order) if row not in blocked),
            shared,
            places,
            rows,
            marks,
        )
    return domains._with_fields(  # pyright: ignore[reportPrivateUsage]
        relations={f"contains_{kind}": relation(rows[kind], marks[kind], kind) for kind in _KINDS}
    )


def _close(
    tables: Mapping[str, Table],
    selected: list[list[tuple[str, Iterable[int], int, Place]]],
    order: Iterable[int],
    shared: set[int],
    places: PlaceIndex,
    rows: dict[str, list[Sequence[int]]],
    marks: dict[str, list[tuple[int, ...] | None]],
) -> None:
    physical = _children(cast(ReferenceColumn, tables["physical"].column("holder")).targets)
    kinds = tuple(rows)
    node_end: list[int] = []
    links_before: list[int] = []
    direct: dict[int, list[range]] = defaultdict(list)
    wire_children: dict[int, list[int]] = {}
    if "nodes" in rows:
        node_end = cast(NumericColumn, tables["nodes"].column("subtree_end")).ints.tolist()
        wires = tables["links"]
        wire_children = _children(cast(NumericColumn, wires.column("held_by")).ints)
        members = tables["link_members"]
        member_nodes = cast(ReferenceColumn, members.column("node_holder")).targets
        wire_members = cast(ReferenceColumn, wires.column("member")).targets
        local_members = (member_nodes >= 0).nonzero()[0]
        if len(local_members):
            ends = np.bincount(wire_members, minlength=len(members)).cumsum()  # pyright: ignore[reportUnknownMemberType]
            for member in local_members.tolist():
                start, end = (int(ends[member - 1]) if member else 0), int(ends[member])
                if start < end:
                    direct[int(member_nodes[member])].append(range(start, end))
        node_links = np.zeros(len(node_end) + 1, dtype=np.int64)
        if direct:
            node_links[np.fromiter(direct, dtype=np.int64) + 1] = 1
            node_links.cumsum(out=node_links)
        links_before = node_links.tolist()
    pools: dict[str, dict[tuple[int, ...], tuple[int, tuple[int, ...]]]] = {kind: {} for kind in kinds}
    codes: dict[str, dict[int, int]] = {kind: {} for kind in kinds}

    totals = dict.fromkeys(kinds, 0)
    for domain in order:
        contained: dict[str, set[int]] = {kind: set() for kind in kinds}
        sources: dict[str, list[int]] = {kind: [] for kind in kinds}
        incorporated: dict[str, set[int]] = {kind: set() for kind in kinds} if shared else {}
        for kind, targets, mark, _ in selected[domain]:
            sources[kind].append(mark)
            if kind == "nodes":
                nodes = contained[kind]
                linked = False
                for node in targets:
                    end = node_end[node]
                    linked |= links_before[node] != links_before[end]
                    if node not in nodes:
                        for member in range(node, end):
                            for block in direct.get(member, ()):
                                _include(contained["links"], block, wire_children)
                        nodes.update(range(node, end))
                if linked:
                    sources["links"].append(mark)
            elif kind == "links":
                _include(contained[kind], targets, wire_children)
            elif kind == "physical":
                _include(contained[kind], targets, physical)
            else:
                for child in targets:
                    contained[kind].add(child)
                    reuse = child in shared
                    for other in kinds:
                        added = rows[other][child]
                        if added:
                            if reuse:
                                code = codes[other][child]
                                if code not in incorporated[other]:
                                    contained[other].update(added)
                                    incorporated[other].add(code)
                            else:
                                contained[other].update(added)
                            if other != kind:
                                sources[other].append(mark)
        for kind in kinds:
            if targets_in_kind := contained[kind]:
                totals[kind] += len(targets_in_kind)
                admit(totals[kind], f"domains contains_{kind}", places.place(sources[kind][0]))
                ordered: Sequence[int] = sorted(targets_in_kind)
                if domain in shared:
                    roster = tuple(ordered)
                    code, ordered = pools[kind].setdefault(roster, (len(pools[kind]), roster))
                    codes[kind][domain] = code
                rows[kind][domain] = ordered
                sites = sources[kind]
                marks[kind][domain] = (sites[0],) if len(sites) == 1 else places.ordered(sites, by_path=True)
