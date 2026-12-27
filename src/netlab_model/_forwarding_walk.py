"""Validate a recorded forwarding table and walk the parts that a request's pairs reach."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, Literal, cast

from ._consequences import CaseRows
from ._given_table import BoundTable, TableKey
from ._integer_text import read_fraction
from ._maintenance import ActionTargets
from ._records import Entry, Number, Place, Refusal, Refused, ordered_refusals, refuse
from ._replay import ReplayPairs

if TYPE_CHECKING:
    from ._placement import Request
    from ._question_reading import TableIngress

_Key = tuple[int, int, int]
_Admission = Literal["controlled", "none"]
_Arc = tuple[_Key | None, int, int]
_Fault = tuple[str, _Key, tuple[_Key, ...]]


@dataclass(frozen=True, slots=True)
class TableVisit:
    """One table row that a walk reaches.

    Each arc is (next visit, direction, weight). The next visit is an index into the walk, or -1 when the
    hop's link, end or node is down or drops. The direction is ``2 * i + side`` for
    ``request.network.link_rows[i]``, where side 1 sends from end b, or -1 for a ``hand_to``.
    ``context`` is the row's (domain row, destination node row).
    """

    action: Literal["next_hops", "hand_to", "drop", "receive"]
    arcs: tuple[tuple[int, int, int], ...]
    context: tuple[int, int]


@dataclass(frozen=True, slots=True)
class TableWalks:
    """One table walked in one case.

    ``walks`` follows ``request.pairs``: the visits of each pair with its ingress row first and every
    visit before the visits it sends to, or None when the case leaves the pair unsent.
    ``admission`` follows ``request.demands.rows``. ``live_directions`` are the directions that some
    walk sends traffic on.
    """

    walks: tuple[tuple[TableVisit, ...] | None, ...]
    admission: tuple[_Admission, ...]
    live_directions: tuple[int, ...]
    case: CaseRows


@dataclass(frozen=True, slots=True)
class RecordedOffers:
    """A capture's quantum and its recorded injections in units of that quantum, following ``request.pairs``.

    ``place`` locates the written quantum.
    """

    q: Fraction
    place: Place
    units: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class TableReplay:
    """The recorded table that one case replays.

    The capture's injections come from walking the table in its capture case (``capture``) or from its
    recorded offers (``offers``), never both. ``target`` walks the same table in this case.
    """

    table: BoundTable
    capture: TableWalks | None
    offers: RecordedOffers | None
    target: TableWalks


@dataclass(frozen=True, slots=True)
class ReplayAmounts:
    """Demand quantities in units of q and their capture admission modes."""

    demand: Mapping[str, tuple[int, ...]]
    admission: tuple[_Admission, ...]

    def check_quantity(self, name: str, leaf_demands: Iterable[int] | None = None) -> None:
        if name not in self.demand:
            raise ValueError(f"no quantity {name!r}")
        modes = self.admission if leaf_demands is None else (self.admission[i] for i in leaf_demands)
        if (
            name in {"admitted", "unadmitted"}
            and not (name == "unadmitted" and len(set(self.admission)) > 1)
            and "none" in modes
        ):
            raise ValueError(f"no quantity {name!r} for this replay's admission")


def _check(request: Request, issues: list[Refusal]) -> None:
    if issues:
        sources = tuple(source.name for source in request.model._sources)  # pyright: ignore[reportPrivateUsage]
        sources = tuple(dict.fromkeys((*sources, *(p.source for issue in issues for p in issue.places))))
        raise Refused(ordered_refusals(issues, sources))


def _ingresses(
    request: Request, pairs: ReplayPairs, supplied: Sequence[TableIngress], place: Place
) -> tuple[dict[int, int], list[Refusal]]:
    model = request.model
    sources = set(map(int, pairs.source))
    router_rows = model.domains.relation("routers")
    routers: defaultdict[int, list[int]] = defaultdict(list)
    for domain in range(len(model.domains)):
        for node in map(int, router_rows.targets_at(domain)):
            if node in sources:
                routers[node].append(domain)
    issues: list[Refusal] = []
    entries: defaultdict[int, list[TableIngress]] = defaultdict(list)
    for selection in supplied:
        used = sources.intersection(selection.nodes)
        if not used:
            issues.append(
                Refusal(
                    "rule-refused", "Write ingress keys that name the question's sources", (selection.place,)
                )
            )
        for node in used:
            entries[node].append(selection)
    chosen: dict[int, int] = {}
    for node in sorted(sources):
        name = model.nodes.addresses[node]
        candidates = routers[node]
        applicable = entries.get(node, ())
        stated = {entry.domain for entry in applicable}
        if len(stated) > 1:
            issues.extend(
                Refusal("stated-twice", f"Write one ingress domain for {name}", (entry.place,))
                for entry in applicable
            )
        elif applicable:
            domain = applicable[0].domain
            if domain not in candidates:
                shown = model.domains.addresses[domain]
                issues.extend(
                    Refusal(
                        "no-router",
                        f"{shown} has no router at {name}. Name an ingress domain with a router there",
                        (entry.place,),
                    )
                    for entry in applicable
                )
            else:
                chosen[node] = domain
        elif len(candidates) == 1:
            chosen[node] = candidates[0]
        elif candidates:
            shown = ", ".join(model.domains.address(candidates))
            issues.append(
                Refusal(
                    "presence",
                    f"Ingress at {name} has several domains ({shown}). "
                    f"Write domain: {{{name}: <one of them>}}",
                    (place,),
                )
            )
        else:
            issues.append(
                Refusal(
                    "no-router", f"Ingress at {name} has no router. Declare a routing domain there", (place,)
                )
            )
    # A consumer reports the producer's selections at its own `from`, where two of them read alike.
    return chosen, list(dict.fromkeys(issues))


def _children(arcs: tuple[_Arc, ...]) -> Iterator[_Key]:
    return (target for target, _, _ in arcs if target is not None)


def _finish(graph: Mapping[_Key, tuple[_Arc, ...]], root: _Key) -> tuple[list[_Key], bool]:
    seen = {root}
    active = {root}
    stack = [(root, _children(graph[root]))]
    order: list[_Key] = []
    loop = False
    while stack:
        key, children = stack[-1]
        child = next(children, None)
        if child is None:
            stack.pop()
            active.remove(key)
            order.append(key)
        elif child in active:
            loop = True
        elif child not in seen:
            seen.add(child)
            active.add(child)
            stack.append((child, _children(graph[child])))
    return order, loop


def _cycles(graph: Mapping[_Key, tuple[_Arc, ...]], order: list[_Key]) -> Iterator[tuple[_Key, ...]]:
    # A reverse walk in decreasing finish order finds each strongly connected component.
    parents: defaultdict[_Key, list[_Key]] = defaultdict(list)
    for key, arcs in graph.items():
        for target in _children(arcs):
            parents[target].append(key)
    seen: set[_Key] = set()
    for root in reversed(order):
        if root in seen:
            continue
        group = [root]
        seen.add(root)
        for key in group:
            for parent in parents[key]:
                if parent not in seen:
                    seen.add(parent)
                    group.append(parent)
        if len(group) > 1 or root in parents[root]:
            yield tuple(sorted(group))


class _Topology:
    def __init__(self, request: Request, table: BoundTable, case: CaseRows, hard: ActionTargets) -> None:
        self.keys = {(key.node, key.domain, key.destination): key for key in table.keys}
        self.model = request.model
        network = request.network
        self.right = network.b
        self.wires = {int(wire): i for i, wire in enumerate(network.link_rows)}
        self.down = set(case.links)
        self.down_edges = set(case.edges)
        self.nodes = set(case.nodes)
        self.drop = set(case.drop_links)
        self.drop_edges = set(case.drop_edges)
        self.drop_nodes = set(case.drop_nodes)
        self.hard = set(hard.links)
        self.hard_edges = set(hard.edges)
        self.hard_nodes = set(hard.nodes)
        self.local_repair = network.node_local_repair
        self.edges: dict[_Key, tuple[_Arc, ...]] = {}

    def hops(self, key: _Key, row: TableKey) -> tuple[_Arc, ...]:
        if key in self.edges:
            return self.edges[key]
        active: list[tuple[_Arc, bool, bool]] = []
        if row.hand_to is not None:
            active.append((((row.node, row.hand_to, row.destination), -1, 1), False, False))
        for wire, (node, domain), weight in zip(row.hops, row.onward, row.weights, strict=True):
            if not weight:
                continue
            edge = wire, row.node
            if wire in self.hard or edge in self.hard_edges or node in self.hard_nodes:
                continue
            index = self.wires[wire]
            direction = 2 * index + (int(self.right[index]) == row.node)
            down = wire in self.down or edge in self.down_edges or node in self.nodes
            drop = wire in self.drop or edge in self.drop_edges or node in self.drop_nodes
            active.append(
                ((None if down or drop else (node, domain, row.destination), direction, weight), down, drop)
            )
        if any(down for _, down, _ in active) and any(not down and not drop for _, down, drop in active):
            # Invisible drops stay as installed members even when visible members are repaired.
            if self.local_repair[row.node] is None:
                node = self.model.nodes.addresses[row.node]
                raise refuse(
                    "missing-fact",
                    f"Write local_repair on {node}. A live next hop remains beside a failed member",
                    self.model.place(int(cast(int, self.model.nodes.column("place").value_at(row.node)))),
                    elements=(node,),
                )
            if self.local_repair[row.node]:
                active = [(arc, down, drop) for arc, down, drop in active if not down]
        arcs = tuple(arc for arc, _, _ in active)
        self.edges[key] = arcs
        return arcs

    def walk(self, root: _Key) -> tuple[tuple[TableVisit, ...], tuple[_Fault, ...]]:
        graph: dict[_Key, tuple[_Arc, ...]] = {}
        pending = [root]
        faults: list[_Fault] = []
        while pending:
            key = pending.pop()
            if key in graph:
                continue
            row = self.keys.get(key)
            arcs: tuple[_Arc, ...] = ()
            if key[0] in self.drop_nodes or key[0] in self.hard_nodes:
                graph[key] = ()
                continue
            if row is None:
                faults.append(("missing row", key, ()))
            else:
                if row.action == "receive" and row.node != row.destination:
                    faults.append(("receive away from the target", key, ()))
                elif row.action == "next_hops" and not row.hops:
                    faults.append(("no local next hop", key, ()))
                arcs = self.hops(key, row)
            graph[key] = arcs
            pending.extend(_children(arcs))
        order, loop = _finish(graph, root)
        if loop:
            faults.extend(("loop", key, group) for group in _cycles(graph, order) for key in group)
        if faults:
            return (), tuple(faults)
        order.reverse()
        positions = {key: i for i, key in enumerate(order)}
        visits = tuple(
            TableVisit(
                "drop" if key[0] in self.drop_nodes or key[0] in self.hard_nodes else self.keys[key].action,
                tuple(
                    (positions[target] if target is not None else -1, wire, weight)
                    for target, wire, weight in graph[key]
                ),
                (key[1], key[2]),
            )
            for key in order
        )
        return visits, ()


def _closure_refusals(
    request: Request,
    table: BoundTable,
    faults: Mapping[_Fault, list[tuple[int, _Key]]],
    operand: Place,
    topology: _Topology,
) -> list[Refusal]:
    model = request.model
    issues: list[Refusal] = []

    def label(key: _Key) -> tuple[str, str, str]:
        a, d, b = key
        return model.nodes.addresses[a], model.domains.addresses[d], model.nodes.addresses[b]

    for (kind, key, cycle), pairs in faults.items():
        labelled = ", ".join(
            f"{model.demands.addresses[d]} {label(root)[0]} → {label(root)[2]}" for d, root in pairs
        )
        if kind == "missing row":
            hint = "Write a row for this key"
        elif kind == "receive away from the target":
            hint = "Write receive at the target and a forwarding action here"
        elif kind == "no local next hop":
            hint = "Write a local hop for this device"
        else:
            names = ", ".join(dict.fromkeys(label(router)[0] for router in cycle))
            hint = (
                f"Forwarding loop through {names} for {label(key)[2]}: "
                "a transient of the timeline, answered by NetLab-Sim"
            )
        row = topology.keys.get(key)
        place = operand if row is None else table.row_place(key)
        issues.append(
            Refusal(
                "closure", f"{kind.capitalize()} at {label(key)!r}, reached by {labelled}. {hint}", (place,)
            )
        )
    return issues


def check_table_exclusions(
    request: Request, table: BoundTable, supplied: Sequence[TableIngress], place: Place
) -> None:
    """Refuse a table that sends a demand over an element that the demand excludes.

    The table is read without the failures of a case.
    """
    excluded = {
        int(demand): (set(targets.nodes), set(targets.links), set(targets.edges))
        for demand, targets in zip(request.demands.rows, request.demands.exclude, strict=True)
        if targets.nodes or targets.links or targets.edges
    }
    if not excluded:
        return
    model = request.model
    pairs = request.pairs
    ingress, issues = _ingresses(request, pairs, supplied, place)
    _check(request, issues)
    rows = {(row.node, row.domain, row.destination): row for row in table.keys}
    seen: defaultdict[int, set[_Key]] = defaultdict(set)
    for demand, source, target in zip(
        map(int, pairs.demand), map(int, pairs.source), map(int, pairs.target), strict=True
    ):
        if demand not in excluded:
            continue
        nodes, links, directions = excluded[demand]
        pending = [(source, ingress[source], target)]
        visited = seen[demand]
        while pending:
            key = pending.pop()
            if key in visited:
                continue
            visited.add(key)
            row = rows.get(key)
            if row is None:
                continue
            if row.hand_to is not None:
                pending.append((row.node, row.hand_to, row.destination))
            for wire, (node, domain), weight in zip(row.hops, row.onward, row.weights, strict=True):
                if weight <= 0:
                    continue
                if node in nodes or wire in links or (wire, row.node) in directions:
                    name = model.demands.addresses[demand]
                    link = model.links.identity(wire)
                    sender = model.nodes.addresses[row.node]
                    context = model.domains.addresses[row.domain]
                    destination = model.nodes.addresses[row.destination]
                    reason = f" into excluded node {model.nodes.addresses[node]!r}" if node in nodes else ""
                    raise refuse(
                        "rule-refused",
                        f"Table {table.name!r} row ({sender}, {context}, {destination}) sends demand "
                        f"{name!r} over {link} from {sender}{reason}, against its exclude",
                        table.row_place(key),
                        elements=(table.name, name, link, sender),
                    )
                pending.append((node, domain, row.destination))


def prepare_walks(
    request: Request,
    table: BoundTable,
    supplied: Sequence[TableIngress],
    place: Place,
    operand: Place,
    case: CaseRows,
    hard: ActionTargets,
) -> TableWalks:
    pairs = request.pairs
    ingress, issues = _ingresses(request, pairs, supplied, place)
    network = _Topology(request, table, case, hard)
    cached: dict[_Key, tuple[tuple[TableVisit, ...], tuple[_Fault, ...]]] = {}
    walks: list[tuple[TableVisit, ...] | None] = []
    faults: defaultdict[_Fault, list[tuple[int, _Key]]] = defaultdict(list)
    for demand, source, target in zip(
        map(int, pairs.demand), map(int, pairs.source), map(int, pairs.target), strict=True
    ):
        if source in network.nodes or target in network.nodes or source not in ingress:
            walks.append(None)
            continue
        root = (source, ingress[source], target)
        if root not in cached:
            cached[root] = network.walk(root)
        visits, found = cached[root]
        walks.append(visits)
        for fault in found:
            faults[fault].append((demand, root))
    if faults:
        issues.extend(_closure_refusals(request, table, faults, operand, network))
    _check(request, issues)
    directions = {
        wire
        for visits, _ in cached.values()
        for visit in visits
        for target, wire, _ in visit.arcs
        if wire >= 0 and target >= 0
    }
    return TableWalks(
        tuple(walks),
        tuple(request.forwarding_models[index].admission for index in request.demands.forwarding),
        tuple(sorted(directions)),
        case,
    )


_OfferUnits = Mapping[tuple[str, int, str], int]


def verify_offers(request: Request, entry: Entry) -> tuple[Fraction, Place, _OfferUnits]:
    """Verify recorded rows and sources against the demand leaves, independent of replay.

    Return the capture quantum, its place and the units by demand address, expansion and source address.
    """
    model = request.model
    body = cast(dict[str, Entry], entry.value)
    q = body["q"]
    try:
        raw = cast(str | Number, q.value)
        quantum = read_fraction(raw)
    except (ValueError, ZeroDivisionError):
        quantum = Fraction(0)
    if quantum <= 0:
        raise refuse("range", "Write a positive capture quantum, for example 1 or '1/2'", q.place)
    units = request.network.units
    resolution = units.resolution
    if resolution != "auto" and read_fraction(resolution) != quantum:
        origin = units.inherited_quantum_description or f"units.resolution {resolution}"
        raise refuse("range", f"Capture quantum {quantum} differs from {origin}", q.place)
    keys = {
        (model.demands.addresses[int(request.demands.rows[leaf.demand])], leaf.expansion): dict.fromkeys(
            model.nodes.addresses[node] for node in leaf.source
        )
        for leaf in request.leaves
    }
    written: dict[tuple[str, int], Entry] = {}
    values: dict[tuple[str, int, str], int] = {}
    issues: list[Refusal] = []
    rows = body["rows"]
    for row in cast(tuple[Entry, ...], rows.value):
        fields = cast(dict[str, Entry], row.value)
        demand, expansion, sources = (fields[k] for k in ("demand", "expansion", "sources"))
        key = cast(str, demand.value).removeprefix("/"), cast(int, expansion.value)
        label = f"{key[0]} expansion {key[1]}"
        if (expected := keys.get(key)) is None:
            field = expansion if any(d == key[0] for d, _ in keys) else demand
            issues.append(Refusal("name-does-not-resolve", f"No placement row for {label}", (field.place,)))
            continue
        if (before := written.get(key)) is not None:
            issues.append(
                Refusal("stated-twice", f"Write offers for {label} once", (before.place, expansion.place))
            )
            continue
        written[key] = expansion
        found: dict[str, Place] = {}
        for item in cast(tuple[Entry, ...], sources.value):
            fields = cast(dict[str, Entry], item.value)
            node, amount = fields["node"], fields["units"]
            name = cast(str, node.value).removeprefix("/")
            if name not in expected:
                allowed = " or ".join(map(repr, expected))
                issues.append(
                    Refusal(
                        "name-does-not-resolve",
                        f"{name!r} is not a source of {label}. Write {allowed}",
                        (node.place,),
                    )
                )
            elif name in found:
                issues.append(
                    Refusal(
                        "stated-twice", f"Write source {name!r} once for {label}", (found[name], node.place)
                    )
                )
            else:
                found[name] = node.place
                values[(*key, name)] = cast(int, amount.value)
        for source in expected:
            if source not in found:
                issues.append(
                    Refusal(
                        "presence",
                        f"Write an offer for source {source!r} of {label}, even if zero",
                        (sources.place,),
                    )
                )
    for demand, expansion in sorted(keys.keys() - written.keys()):
        issues.append(Refusal("presence", f"Write offers for {demand} expansion {expansion}", (rows.place,)))
    _check(request, issues)
    return quantum, q.place, values


def bind_offers(request: Request, entry: Entry) -> RecordedOffers:
    """Verify recorded offers and align their units with the request's pairs."""
    quantum, place, values = verify_offers(request, entry)
    pairs = request.pairs
    demands, nodes = request.model.demands.addresses, request.model.nodes.addresses
    units = tuple(
        values[demands[int(demand)], int(expansion), nodes[int(source)]]
        for demand, expansion, source in zip(pairs.demand, pairs.expansion, pairs.source, strict=True)
    )
    return RecordedOffers(quantum, place, units)
