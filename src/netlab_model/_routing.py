"""Derive routing domains' devices and the domain pair of each wire."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Literal, cast

import numpy as np
from numpy.typing import NDArray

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
    references,
)
from ._forwarding import ForwardingModel, ForwardingReader, RoutingDomain
from ._integer_text import number_repr
from ._layout import EMPTY, concat
from ._records import Entry, Place, RecordValue, Refusal, Refused, plain_value, refuse
from ._selection import select_entry
from ._size import admit, row_limit
from ._tables import Table

if TYPE_CHECKING:
    from ._model import Model

_FLAGS = NDArray[np.bool_]
_REASONS: tuple[RecordValue, ...] = ("unresolved-end", "named-ends", "member-link", "several-member-links")


def _empty_relation(size: int, kind: str) -> Relation:
    return Relation(
        constant(0, size + 1, np.int64),
        EMPTY,
        constant(State.ABSENT, size, np.uint8),
        constant(-1, size, np.int32),
        (),
        kind,
    )


def _derived_relation(lengths: Ints, targets: Ints, kind: str) -> Relation:
    if not len(targets):
        return _empty_relation(len(lengths), kind)
    offsets = np.empty(len(lengths) + 1, dtype=np.int64)
    offsets[0] = 0
    lengths.cumsum(out=offsets[1:])
    return Relation(
        immutable(offsets, np.int64),
        immutable(targets, np.int64),
        immutable(lengths > 0, np.uint8),
        constant(-1, len(lengths), np.int32),
        (),
        kind,
    )


def _invert(domains: Ints, rosters: Sequence[Ints], size: int) -> Relation:
    """Index each target by the routing domains that name or own it."""
    targets = concat(rosters)
    if not len(targets):
        return _empty_relation(size, "domains")
    sources = domains.repeat([len(roster) for roster in rosters])
    lengths = np.bincount(targets, minlength=size)
    grouped = sources[targets.argsort(kind="stable")]
    return _derived_relation(lengths, grouped, "domains")


def routing_mask(domains: Table) -> _FLAGS:
    """Mark by domain row the routing domains: those that state forwarding, meshes, drain or transit."""
    present = np.zeros(len(domains), dtype=np.bool_)
    for name in ("forwarding", "meshes", "drain", "transit"):
        present |= domains.column(name).state == State.STATED
    return present


def _forwarding(table: Table) -> _FLAGS:
    return cast(FlagColumn, table.column("forwards")).values


def _members(domains: Table, name: str, routing: Ints, forwards: _FLAGS) -> list[Ints]:
    relation = domains.relation(name)
    rosters = (relation.targets_at(row) for row in routing.tolist())
    return [rows[forwards[rows]] for rows in rosters]


def _lengths(relation: Relation) -> Ints:
    return relation.offsets[1:] - relation.offsets[:-1]


def _check_inside(
    domains: Table,
    routing: Ints,
    named: list[Ints],
    owned: list[Ints],
    names: Relation,
    owners: Relation,
    places: PlaceIndex,
    refusals: list[Refusal],
) -> None:
    if len(routing) < 2:
        return
    sizes = _lengths(names), _lengths(owners)
    position = {row: index for index, row in enumerate(routing.tolist())}
    marks = domains.column("address").place
    sets: dict[int, tuple[set[int], set[int]]] = {}
    equivalent: dict[tuple[bytes, bytes], list[int]] = defaultdict(list)
    totals = [len(devices) + len(wires) for devices, wires in zip(named, owned, strict=True)]
    largest = max(totals)

    def inside(row: int, other: int) -> None:
        inside_name, outside_name = domains.address((row, other))
        refusals.append(
            Refusal(
                "routing-domain-inside",
                f"routing domain {inside_name!r} is wholly inside {outside_name!r}",
                (places.place(int(marks[row])), places.place(int(marks[other]))),
                (inside_name, outside_name),
            )
        )

    def members(index: int) -> tuple[set[int], set[int]]:
        if index not in sets:
            sets[index] = set(named[index].tolist()), set(owned[index].tolist())
        return sets[index]

    for index, row in enumerate(routing.tolist()):
        candidates, width = EMPTY, len(routing) + 1
        # Any superset must contain the least shared member of either kind.
        for roster, counts, reverse in zip((named[index], owned[index]), sizes, (names, owners), strict=True):
            if not len(roster):
                continue
            key = int(roster[counts[roster].argmin()])
            if counts[key] < width:
                width = int(counts[key])
                candidates = reverse.targets_at(key)
            if width == 1:
                break
        if width == 1 or not len(candidates):
            continue
        # Equal total sizes can only contain one another with identical rosters.
        # Group them once, even if every row shares some member.
        equivalent[named[index].tobytes(), owned[index].tobytes()].append(row)
        if totals[index] == largest:
            continue
        for other in candidates.tolist():
            outside = position[other]
            if (
                totals[outside] <= totals[index]
                or len(named[index]) > len(named[outside])
                or len(owned[index]) > len(owned[outside])
            ):
                continue
            nodes, links = members(index)
            outer_nodes, outer_links = members(outside)
            if nodes <= outer_nodes and links <= outer_links:
                inside(row, other)
    for group in equivalent.values():
        for row in group:
            for other in group:
                if row != other:
                    inside(row, other)


def _end_names(names: Relation, ends: Ints, forwards: _FLAGS, links: Table, places: PlaceIndex) -> Relation:
    if not len(names.targets):
        return _empty_relation(len(ends), "domains")
    # The index includes an empty row for an end of a non-forwarding link.
    picked = np.where(forwards, ends, len(names.state) - 1)  # pyright: ignore[reportUnknownMemberType]
    lengths = _lengths(names)[picked]
    if (total := int(lengths.sum())) > row_limit.get():
        code = int(links.column("address").place[lengths.argmax()])
        admit(total, "routing domains of link ends", places.place(code))
    return names.take(picked)


def _pairs(links: Table, domains: Table, owners: Relation, names_a: Relation, names_b: Relation) -> Table:
    forwards = _forwarding(links)
    size = len(links)
    places = constant(-1, size, np.int64)
    if not (len(owners.targets) or len(names_a.targets) or len(names_b.targets)):
        absent = constant(State.ABSENT, size, np.uint8)
        no_pair = ReferenceColumn(absent, places, places, "domains", domains.addresses)
        if not size or forwards.strides[0] == 0:
            present = bool(size and forwards[0])
            state = constant(State.STATED if present else State.ABSENT, size, np.uint8)
            reason = constant(0 if present else -1, size, np.int32)
        else:
            state = immutable(forwards, np.uint8)
            reason = immutable(np.where(forwards, 0, -1), np.int32)  # pyright: ignore[reportUnknownMemberType]
        return links._with_fields(  # pyright: ignore[reportPrivateUsage]
            columns={
                "pair_a": no_pair,
                "pair_b": no_pair,
                "pair_reason": ValueColumn(state, places, reason, _REASONS),
            },
            relations={"pair_owners": owners, "pair_names_a": names_a, "pair_names_b": names_b},
        )
    a = np.full(size, -1, dtype=np.int64)
    b = a.copy()
    reason = np.zeros(size, dtype=np.int32)
    owner_counts = _lengths(owners)
    one = owner_counts == 1
    if one.any():
        picked = owners.targets[owners.offsets[:-1][one]]
        a[one] = b[one] = picked
        reason[one] = 2
    reason[owner_counts > 1] = 3
    for endpoints, names in ((a, names_a), (b, names_b)):
        named = ~one & (_lengths(names) == 1)
        endpoints[named] = names.targets[names.offsets[:-1][named]]
    reason[~one & (a >= 0) & (b >= 0)] = 1
    reason[~forwards] = -1
    return links._with_fields(  # pyright: ignore[reportPrivateUsage]
        columns={
            "pair_a": references(immutable(a, np.int64), places, "domains", domains.addresses),
            "pair_b": references(immutable(b, np.int64), places, "domains", domains.addresses),
            "pair_reason": ValueColumn(
                immutable(forwards, np.uint8), places, immutable(reason, np.int32), _REASONS
            ),
        },
        relations={"pair_owners": owners, "pair_names_a": names_a, "pair_names_b": names_b},
    )


def publish_routing(tables: dict[str, Table], places: PlaceIndex, refusals: list[Refusal]) -> None:
    domains, nodes, links = (tables[kind] for kind in ("domains", "nodes", "links"))
    routing = routing_mask(domains).nonzero()[0]
    named = _members(domains, "contains_nodes", routing, _forwarding(nodes))
    owned = _members(domains, "contains_links", routing, _forwarding(links))
    names = _invert(routing, named, len(nodes) + 1)
    owners = _invert(routing, owned, len(links))
    _check_inside(domains, routing, named, owned, names, owners, places, refusals)
    if refusals:
        return

    a, b = (cast(ReferenceColumn, links.column(end)).targets for end in ("end_a", "end_b"))
    routers = [
        np.unique(concat((devices, a[wires], b[wires])))  # pyright: ignore[reportUnknownMemberType]
        if len(wires)
        else devices
        for devices, wires in zip(named, owned, strict=True)
    ]
    sizes = np.zeros(len(domains), dtype=np.int64)
    sizes[routing] = [len(rows) for rows in routers]
    tables["domains"] = domains._with_fields(  # pyright: ignore[reportPrivateUsage]
        relations={"routers": _derived_relation(sizes, concat(routers), "nodes")}
    )
    forwards = _forwarding(links)
    tables["links"] = _pairs(
        links,
        domains,
        owners,
        _end_names(names, a, forwards, links, places),
        _end_names(names, b, forwards, links, places),
    )


def routing_domains(model: Model) -> tuple[RoutingDomain, ...]:
    domains = model.domains
    routers = domains.relation("routers")
    transit = domains.column("transit")
    return tuple(
        RoutingDomain(
            tuple(map(int, routers.targets_at(row))),
            bool(transit.state[row] == State.STATED and transit.value_at(row) is True),
        )
        for row in map(int, routing_mask(domains).nonzero()[0])
    )


def _mesh_demands(tables: Mapping[str, Table], mesh: str, selector: Entry) -> tuple[int, ...]:
    demands = tables["demands"]
    sets = cast(FlagColumn, demands.column("is_set")).values
    holders = cast(ReferenceColumn, demands.column("holder")).targets
    children: dict[int, list[int]] = defaultdict(list)
    for row, parent in enumerate(map(int, holders)):
        if parent >= 0:
            children[parent].append(row)

    def lookup(operand: Entry) -> Ints:
        expanded = set(map(int, select_entry(tables, "demands", operand)))
        work = list(expanded)
        while work:
            for child in children.get(work.pop(), ()):
                if child not in expanded:
                    expanded.add(child)
                    work.append(child)
        return immutable([row for row in sorted(expanded) if not sets[row]], np.int64)

    try:
        selected = select_entry(tables, "demands", selector, lookup=lookup)
    except Refused as error:
        label = f"Mesh {mesh!r} demands selection {number_repr(plain_value(selector))}"
        raise Refused(
            tuple(
                replace(
                    issue,
                    message=f"{label}: {issue.message}",
                    places=(selector.place,),
                    elements=(mesh, *issue.elements),
                )
                for issue in error.refusals
            )
        ) from error
    if not len(selected):
        raise refuse(
            "selection-finds-nothing",
            f"Mesh {mesh!r} demands selection {number_repr(plain_value(selector))} finds no demands",
            selector.place,
            elements=(mesh,),
        )
    return tuple(map(int, selected))


def mesh_selection_refusals(model: Model) -> list[Refusal]:
    """Resolve selectors before a query picks which domain will carry a demand."""
    stated = model.domains.column("meshes").state == State.STATED
    if not stated.any():
        return []
    tables = model.tables()
    reader = ForwardingReader(model)
    refusals: list[Refusal] = []
    for domain in map(int, stated.nonzero()[0]):
        try:
            for name, selector, _, _ in reader.meshes(domain):
                try:
                    _mesh_demands(tables, f"{model.domains.addresses[domain]}/{name}", selector)
                except Refused as error:
                    refusals.extend(error.refusals)
        except Refused as error:
            refusals.extend(error.refusals)
    return refusals


class DemandForwardings:
    """Assign the selected traffic to scopes before splitting it into flows."""

    def __init__(self, model: Model) -> None:
        self.model = model
        self.routing = routing_mask(model.domains).nonzero()[0]
        routers = model.domains.relation("routers")
        self.by_node = _invert(
            self.routing, [routers.targets_at(int(row)) for row in self.routing], len(model.nodes)
        )
        self.reader = ForwardingReader(model)
        self.demands = model.demands
        self.sources = self.demands.relation("source")
        self.priority = self.demands.effective("priority").value
        self.places = cast(NumericColumn, self.demands.column("place"))
        self.selected_meshes: dict[int, dict[int, ForwardingModel]] = {}
        self.defaults: dict[int, ForwardingModel | None] = {}

    def _carry(self, demand: int) -> tuple[int, ...]:
        own = [self.by_node.targets_at(int(node)) for node in self.sources.targets_at(demand)]
        if not own:
            return ()
        if len(own) == 1:
            return tuple(map(int, own[0]))
        return tuple(sorted(set(map(int, own[0])).intersection(*(map(int, rows) for rows in own[1:]))))

    def _place(self, demand: int, field: str | None = None) -> Place:
        if field == "source":
            code = int(self.sources.places[demand])
            mark = self.sources.pool[code][0] if code >= 0 else -1
        elif field == "priority":
            mark = int(self.priority.place[demand])
        else:
            mark = -1
        return self.model.place(mark if mark >= 0 else int(self.places.ints[demand]))

    def _admission_source(self, model: ForwardingModel) -> tuple[str, str]:
        assert model.domain is not None
        domain = self.model.domains.addresses[model.domain]
        if model.mesh is None:
            return domain, f"default forwarding of {domain!r}"
        mesh = f"{domain}/{model.mesh}"
        return mesh, f"mesh {mesh!r}"

    def _priority(self, demand: int) -> object:
        return self.priority.value_at(demand) if self.priority.state[demand] == State.STATED else 0

    def _resolve_domain(self, domain: int) -> None:
        policy = self.reader.read(domain)
        self.defaults[domain] = policy.forwarding
        taken: dict[int, ForwardingModel] = {}
        address = self.model.domains.addresses[domain]
        for name, selector, mesh in policy.meshes:
            first = None
            for row in _mesh_demands(self.model.tables(), f"{address}/{name}", selector):
                if self._carry(row) != (domain,):
                    continue
                demand = self.demands.addresses[row]
                if (previous := taken.get(row)) is not None:
                    left, right = f"{address}/{previous.mesh}", f"{address}/{name}"
                    raise refuse(
                        "two-meshes",
                        f"Demand {demand!r} is selected by {left!r} and {right!r}. Leave it in only one mesh",
                        previous.place(("demands",)),
                        mesh.place(("demands",)),
                        elements=(demand, left, right),
                    )
                taken[row] = mesh
                if first is None:
                    first = row
                p, q = self._priority(first), self._priority(row)
                if p != q:
                    other = self.demands.addresses[first]
                    if self.priority.state[first] == self.priority.state[row] == State.STATED:
                        difference = f"priorities {p} and {q} from {other!r} and {demand!r}"
                    else:
                        left = (
                            f"priority {p}"
                            if self.priority.state[first] == State.STATED
                            else "no written priority"
                        )
                        right = (
                            f"priority {q}"
                            if self.priority.state[row] == State.STATED
                            else "no written priority"
                        )
                        difference = f"{left} from {other!r} and {right} from {demand!r}"
                    raise refuse(
                        "rule-refused",
                        f"Mesh {address}/{name} carries {difference}. Select one priority per mesh",
                        self._place(first, "priority"),
                        self._place(row, "priority"),
                        elements=(other, demand, f"{address}/{name}"),
                    )
        self.selected_meshes[domain] = taken

    def resolve(self, rows: Ints, sources: Relation) -> tuple[tuple[ForwardingModel, ...], tuple[int, ...]]:
        if len(self.routing) == 1:
            domain = int(self.routing[0])
            policy = self.reader.read(domain)
            if (
                policy.forwarding is not None
                and not policy.meshes
                and (self.by_node.state[sources.targets] == State.STATED).all()
            ):
                return (policy.forwarding,), (0,) * len(rows)
        models: list[ForwardingModel] = []
        index: dict[tuple[int, str | None], int] = {}
        indices: list[int] = []
        prior: dict[object, tuple[int, ForwardingModel]] = {}
        domains = self.model.domains
        for row in map(int, rows):
            carrying = self._carry(row)
            demand = self.demands.addresses[row]
            if len(carrying) != 1:
                names = tuple(domains.address(carrying))
                problem = (
                    f"several routing domains {names} hold all its sources"
                    if names
                    else "no routing domain holds all its sources"
                )
                raise refuse(
                    "no-forwarding",
                    f"Demand {demand!r}: {problem}. "
                    "Write one routing domain over its sources with forwarding or a mesh",
                    self._place(row, "source"),
                    elements=(demand, *names),
                )
            (domain,) = carrying
            if domain not in self.defaults:
                self._resolve_domain(domain)
            model = self.selected_meshes[domain].get(row, self.defaults[domain])
            if model is None:
                name = domains.addresses[domain]
                raise refuse(
                    "no-forwarding",
                    f"Demand {demand!r} has no forwarding in {name!r}. "
                    "Write the domain's forwarding or select the demand in a mesh",
                    self._place(row, "source"),
                    elements=(demand, name),
                )
            key = domain, model.mesh
            if key not in index:
                index[key] = len(models)
                models.append(model)
            indices.append(index[key])
            priority = self._priority(row)
            before, policy = prior.setdefault(priority, (row, model))
            if model.admission != policy.admission:
                other = self.demands.addresses[before]
                before_scope, before_source = self._admission_source(policy)
                scope, source = self._admission_source(model)
                raise refuse(
                    "rule-refused",
                    f"Priority {priority} mixes admissions: "
                    f"demand {other!r} uses {policy.admission} from {before_source}; "
                    f"demand {demand!r} uses {model.admission} from {source}",
                    policy.place(("admission",)),
                    model.place(("admission",)),
                    elements=(other, demand, before_scope, scope),
                )
        return tuple(models), tuple(indices)


def drain_domains(model: Model, node: int, link: int | None = None) -> list[int]:
    """Find the domains whose drain policies apply to a node or sending direction."""
    domains = model.domains
    members = domains.relation("routers")
    holding = [
        domain
        for domain in map(int, routing_mask(domains).nonzero()[0])
        if node in members.targets_at(domain)
    ]
    if link is not None:
        ends = tuple(
            int(cast(ReferenceColumn, model.links.column(end)).targets[link]) for end in ("end_a", "end_b")
        )
        if node not in ends:
            raise ValueError("the sending node is not an end of this link")
        if len(holding) <= 1:
            pair = cast(ReferenceColumn, model.links.column("pair_a" if node == ends[0] else "pair_b"))
            pair_domain = int(pair.targets[link])
            return [] if pair_domain < 0 else [pair_domain]
    return holding


def drain_policy(
    model: Model,
    kind: Literal["nodes", "links"],
    row: int,
    action: Literal["soft", "hard"],
    *,
    from_: int | None = None,
) -> RecordValue:
    """Resolve the policy for a node or for one direction at its sending node."""
    if kind == "links":
        if from_ is None:
            raise ValueError("a link drain policy needs its sending node")
        node = from_
    else:
        node = row
    domains = model.domains
    holding = drain_domains(model, node, row if kind == "links" else None)
    table = model.nodes if kind == "nodes" else model.links
    identity = model.nodes.addresses[row] if kind == "nodes" else model.links.identity(row)
    if kind == "links":
        identity += f" from {model.nodes.addresses[node]}"
    names = tuple(domains.address(holding))
    sites: list[Place] = []
    values: list[RecordValue] = []
    column = cast(ValueColumn, domains.column("drain"))
    for domain in holding:
        raw = column.value_at(domain) if column.state[domain] == State.STATED else None
        values_here: Mapping[str, RecordValue] = raw if isinstance(raw, Mapping) else {}
        site = int(column.place[domain])
        if site < 0:
            site = int(domains.column("address").place[domain])
        sites.append(model.place(site))
        if action in values_here:
            values.append(values_here[action])
    if action == "hard":
        for domain, site in zip(holding, sites, strict=True):
            forwarding = domains.column("forwarding")
            if forwarding.state[domain] != State.STATED:
                continue
            if cast(Mapping[str, RecordValue], forwarding.value_at(domain))["routing"] == "bgp":
                name = domains.addresses[domain]
                raise refuse(
                    "no-drain-policy",
                    f"Cannot drain {identity!r}: {name}: a hard drain is unavailable under bgp",
                    site,
                    elements=(identity, name),
                )
    if not values or len(values) != len(holding) or any(value != values[0] for value in values[1:]):
        if not sites:
            sites.append(model.place(int(table.column("address").place[row])))
        details = f"domains {names} must agree on drain.{action}" if names else "no routing domain holds it"
        raise refuse(
            "no-drain-policy",
            f"Cannot drain {identity!r}: {details}. Write the domain's drain.{action} policy",
            *sites,
            elements=(identity, *names),
        )
    return values[0]
