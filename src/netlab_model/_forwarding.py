"""Resolve a routing domain's policy and its authored operands to model rows."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from fractions import Fraction
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, Never, TypeVar, cast

from ._columns import FlagColumn, State, ValueColumn
from ._integer_text import model_number
from ._link_directions import DirectedLink, LinkDirections
from ._records import Entry, Index, Place, RecordValue, Refused, refuse
from ._selection import select_entry

if TYPE_CHECKING:
    from ._model import Model

T = TypeVar("T")
Path = tuple[str | int, ...]
Admission = Literal["controlled", "none"]


@dataclass(frozen=True, slots=True)
class Route:
    head: int | None
    nodes: tuple[int, ...] | None
    links: tuple[int, ...] | None
    support: str | None
    weight: int


@dataclass(frozen=True, slots=True)
class Support:
    edges: tuple[DirectedLink, ...]


@dataclass(frozen=True, slots=True)
class Weight:
    entries: tuple[tuple[DirectedLink, int], ...]


@dataclass(frozen=True, slots=True)
class ControllerGroup:
    share: RecordValue
    edge: DirectedLink | None
    children: tuple[ControllerGroup, ...]


@dataclass(frozen=True, slots=True)
class ForwardingGroup:
    router: int
    groups: tuple[ControllerGroup, ...]


@dataclass(frozen=True, slots=True)
class RoutingDomain:
    """The row of a routing domain, its nodes and whether it carries transit traffic."""

    row: int
    nodes: tuple[int, ...]
    transit: bool


@dataclass(frozen=True, slots=True)
class WCMPController:
    scope: RecordValue
    igp_domain: tuple[int, ...]
    bgp_edge: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class ForwardingModel:
    """One forwarding scope with the places of its authored fields.

    `options` has the fields that the routing reads. A field that is not written has its default there, and
    is missing if the language gives it none.
    """

    domain: int | None
    mesh: str | None
    routing: str
    options: Mapping[str, RecordValue]
    admission: Admission
    count: int | None
    up_to: bool
    routes: Mapping[str, Route]
    supports: Mapping[str, Support]
    weights: Mapping[str, Weight]
    forwarding_groups: Mapping[str, ForwardingGroup]
    wcmp_controller: WCMPController | None
    places: Mapping[Path, Place]

    @property
    def headroom(self) -> int | Fraction:
        """How many times the forecast demand the paths are laid for."""
        return cast(int | Fraction, self.options.get("headroom", 1))

    def place(self, path: Path = ()) -> Place:
        """Return the place of a written field, or of the nearest part above it that is written."""
        while path not in self.places:
            path = path[:-1]
        return self.places[path]


def _positions(
    value: RecordValue | None, original: Place, entry: Entry | None, path: Path = ()
) -> Iterator[tuple[Path, Place]]:
    if entry is not None:
        place = entry.place
    else:
        keys = (*original.key_path, *(Index(p) if isinstance(p, int) else p for p in path))
        place = Place(original.source, original.line, original.column, keys)
    yield path, place
    written = None if entry is None else entry.value
    if isinstance(value, Mapping):
        for name, item in value.items():
            child = written.get(name) if isinstance(written, dict) else None
            yield from _positions(item, original, child, (*path, name))
    elif isinstance(value, tuple):
        for i, item in enumerate(value):
            child = written[i] if isinstance(written, tuple) and i < len(written) else None
            yield from _positions(item, original, child, (*path, i))


def _entry(raw: RecordValue, places: Mapping[Path, Place], path: Path = ()) -> Entry:
    if isinstance(raw, Mapping):
        return Entry({k: _entry(v, places, (*path, k)) for k, v in raw.items()}, places[path])
    if isinstance(raw, tuple):
        return Entry(tuple(_entry(v, places, (*path, i)) for i, v in enumerate(raw)), places[path])
    return Entry(cast(str | int | float | bool, raw), places[path])


_COMMON_PATHS = frozenset({"tie_break", "parallel_edges"})
_WEIGHTED = frozenset({"allocation", "edge_weights", "weights"})
# The demand a controller lays its paths for.
_PLANNED = frozenset({"traffic_matrix", "headroom"})
_FORWARDING_FIELDS = {
    "shortest_paths": _WEIGHTED | _COMMON_PATHS | {"source_allocation", "multipath"},
    "open_r": frozenset[str](),
    "bgp": frozenset({"igp", "multipath"}),
    "centralized_te": frozenset({"source_allocation"}) | _PLANNED,
    "pinned": _WEIGHTED | {"routes", "supports"},
    "wcmp_controller": frozenset({"scope", "igp_domain", "bgp_edge", "forwarding_groups"}),
}
_MESH_FIELDS = {
    "centralized_te": frozenset({"source_allocation", "prefer_headroom"}) | _PLANNED,
    "distributed_te": _COMMON_PATHS | {"max_metric", "max_stretch", "min_unreserved_bandwidth"},
}
# What an option is when the forwarding does not write it. The others have no value unless written.
_DEFAULTS: Mapping[str, str | int] = {
    "allocation": "equal",
    "tie_break": "fewer_hops",
    "multipath": True,
    "parallel_edges": True,
    "prefer_headroom": False,
    "min_unreserved_bandwidth": 0,
}


@dataclass(frozen=True, slots=True)
class DomainPolicy:
    forwarding: ForwardingModel | None
    meshes: tuple[tuple[str, Entry, ForwardingModel], ...]


class ForwardingReader:
    def __init__(self, model: Model) -> None:
        self.model = model

    def _value(self, name: str, domain: int) -> tuple[RecordValue | None, Entry | None, Place]:
        column = cast(ValueColumn, self.model.domains.column(name))
        place = int(column.place[domain])
        if column.state[domain] != State.STATED:
            return None, None, self.model.place(int(self.model.domains.column("address").place[domain]))
        stored = column.entries
        entry = None
        if stored is not None and (i := int(stored[0][domain])) >= 0:
            entry = stored[1][i]
        return column.value_at(domain), entry, self.model.place(place)

    def read(self, domain: int) -> DomainPolicy:
        value, entry, root = self._value("forwarding", domain)
        forwarding = None
        if isinstance(value, Mapping):
            forwarding = self._model(value, dict(_positions(value, root, entry)), domain)
        meshes = tuple(
            (name, selector, self._model(raw, places, domain, name))
            for name, selector, raw, places in self.meshes(domain)
        )
        return DomainPolicy(forwarding, meshes)

    def meshes(
        self, domain: int
    ) -> Iterator[tuple[str, Entry, Mapping[str, RecordValue], dict[Path, Place]]]:
        value, entry, root = self._value("meshes", domain)
        if not isinstance(value, Mapping):
            return
        for name in sorted(value):
            raw = cast(Mapping[str, RecordValue], value[name])
            authored = entry.value.get(name) if entry is not None and isinstance(entry.value, dict) else None
            if authored is not None:
                place = authored.place
            else:
                place = Place(root.source, root.line, root.column, (*root.key_path, name))
            places = dict(_positions(raw, place, authored))
            if "demands" not in raw:
                raise refuse("presence", f"Mesh {name!r} must state demands", place)
            yield name, _entry(raw["demands"], places, ("demands",)), raw, places

    def _model(
        self, raw: Mapping[str, RecordValue], places: dict[Path, Place], domain: int, mesh: str | None = None
    ) -> ForwardingModel:
        def fail(path: Path, message: str, rule: str = "shape") -> Never:
            while path not in places:
                path = path[:-1]
            raise refuse(rule, message, places[path])

        routing = raw.get("routing")
        if not isinstance(routing, str):
            fail((), "Write the routing of this forwarding or mesh", "presence")
        mesh_fields: set[str] = {"count", "demands"} if mesh is not None else set()
        allowed = (_MESH_FIELDS if mesh is not None else _FORWARDING_FIELDS).get(routing)
        if allowed is None:
            fail(("routing",), f"{routing} lays LSPs. Write it on a mesh", "unknown-key")
        if raw.get("source_allocation") == "weighted":
            fail(
                ("source_allocation",),
                "Weighted source allocation needs source weights. Write equal or optimized",
                "not-implemented",
            )
        for key in raw:
            if key not in allowed | mesh_fields | {"routing", "admission"}:
                suffix = (
                    ". Write prefer_headroom on a centralized_te mesh" if key == "prefer_headroom" else ""
                )
                fail((key,), f"{key} is not read by {routing}{suffix}", "unknown-key")

        allocation = raw.get("allocation", "equal")
        if routing == "pinned" and allocation == "optimized":
            fail(("allocation",), "Write equal or weighted allocation under pinned", "unknown-key")
        if (
            routing == "shortest_paths"
            and allocation != "optimized"
            and raw.get("source_allocation") == "optimized"
        ):
            fail(
                ("source_allocation",),
                "Optimized sources under shortest_paths require allocation: optimized",
                "rule-refused",
            )
        if "edge_weights" in raw and allocation != "weighted":
            fail(("edge_weights",), "Write allocation: weighted to read edge_weights", "unknown-key")
        if "max_metric" in raw and "max_stretch" in raw:
            fail(("max_stretch",), "Write max_metric or max_stretch, not both", "rule-refused")
        if "max_stretch" in raw and cast(int | float, raw["max_stretch"]) >= 2**63:
            fail(("max_stretch",), "Write max_stretch below 2**63", "range")

        if "headroom" in raw and raw.get("traffic_matrix") != "forecast":
            fail(
                ("headroom",),
                "Write traffic_matrix: forecast with headroom, which multiplies the forecast demand",
                "rule-refused",
            )

        nodes, links = self.model.nodes, self.model.links
        directions = LinkDirections(links, nodes)
        leaf = cast(FlagColumn, nodes.column("is_leaf")).values
        forwards = cast(FlagColumn, links.column("forwards")).values

        def node(value: RecordValue, path: Path) -> int:
            address = cast(str, value)
            try:
                rows = nodes.rows((address,))
            except Refused:
                fail(path, f"Write the address of one leaf node, got {address!r}", "name-does-not-resolve")
            if len(rows) != 1 or not leaf[rows[0]]:
                fail(path, f"Write the address of one leaf node, got {address!r}", "wrong-kind")
            return int(rows[0])

        def candidates(
            value: RecordValue, path: Path, sender: int | None = None, *, route: bool = False
        ) -> tuple[tuple[int, ...], int | None]:
            spec: Mapping[str, RecordValue] = value if isinstance(value, Mapping) else {}
            name = cast(str, spec.get("link", value))
            if "from" in spec:
                written = node(spec["from"], (*path, "from"))
                if sender is not None and written != sender:
                    fail(
                        (*path, "from"),
                        f"Write the router {nodes.addresses[sender]!r} as the sending end",
                        "not-its-end",
                    )
                sender = written
            to = node(spec["to"], (*path, "to")) if "to" in spec else None
            try:
                rows = links.rows((name,))
            except Refused:
                fail(path, f"Write an existing link address, got {name!r}", "name-does-not-resolve")
            matching = tuple(int(row) for row in rows if forwards[row])
            if not matching:
                fail(path, f"{name!r} is not a forwarding link", "wrong-kind")
            if sender is not None:
                matching = tuple(row for row in matching if sender in directions.rows(row))
                if not matching:
                    fail(
                        (*path, "from"),
                        f"{nodes.addresses[sender]!r} is not an end of {name!r}",
                        "not-its-end",
                    )
            if to is not None:
                matching = tuple(
                    row
                    for row in matching
                    if to in directions.rows(row) and (sender != to or directions.rows(row) == (to, to))
                )
                if not matching:
                    fail(
                        (*path, "to"),
                        f"{nodes.addresses[to]!r} is not the other end of {name!r}",
                        "not-its-end",
                    )
            if route and (sender is None) != (to is None):
                fail(path, "Write a link address or name both ends with {link, from, to}", "presence")
            return matching, sender

        def one(rows: tuple[int, ...], path: Path) -> int:
            if len(rows) != 1:
                found = ", ".join(links.identity(row) for row in rows)
                fail(path, f"Write {{link, from, to}} for one of {found}", "names-two")
            return rows[0]

        def wire(value: RecordValue, path: Path, sender: int | None = None) -> tuple[int, int]:
            rows, sender = candidates(value, path, sender)
            if sender is None:
                fail((*path, "from"), "Write a directed link as {link, from}", "presence")
            return one(rows, (*path, "link") if isinstance(value, Mapping) else path), sender

        def support(value: RecordValue, path: Path) -> Support:
            edges: list[DirectedLink] = []
            for i, item in enumerate(
                cast(tuple[RecordValue, ...], cast(Mapping[str, RecordValue], value).get("edges", ()))
            ):
                row, sender = wire(item, (*path, "edges", i))
                assert sender is not None
                edges.append(DirectedLink(row, sender))
            if not edges:
                fail((*path, "edges"), "Write a nonempty list of directed edges", "presence")
            return Support(tuple(edges))

        def route(value: RecordValue, path: Path) -> Route:
            spec = cast(Mapping[str, RecordValue], value)
            keys = spec.keys() & {"nodes", "links", "support"}
            if len(keys) != 1:
                fail(path, "Write exactly one of nodes, links or support")
            head = node(spec["head"], (*path, "head")) if "head" in spec else None
            ns = None
            ws = None
            if "nodes" in keys:
                ns = tuple(
                    node(item, (*path, "nodes", i))
                    for i, item in enumerate(cast(tuple[RecordValue, ...], spec["nodes"]))
                )
                if len(ns) < 2:
                    fail((*path, "nodes"), "Write at least two nodes")
                if head is not None:
                    fail(
                        (*path, "head"),
                        "A route by nodes starts at its first node. Remove head",
                        "rule-refused",
                    )
            if "links" in keys:
                hops = cast(tuple[RecordValue, ...], spec["links"])
                if not hops:
                    fail((*path, "links"), "Write at least one link")
                row_sets = tuple(
                    candidates(hop, (*path, "links", i), route=True)[0] for i, hop in enumerate(hops)
                )
                sender = head
                if len(row_sets) >= 2:
                    first, second = row_sets[:2]
                    next_ends = {end for row in second for end in directions.rows(row)}
                    possible = {
                        a if b in next_ends else b
                        for row in first
                        for a, b in (directions.rows(row),)
                        if (a in next_ends) != (b in next_ends)
                    }
                    if len(possible) == 1:
                        if head is not None:
                            fail(
                                (*path, "head"),
                                "The first two links identify the start. Remove head",
                                "rule-refused",
                            )
                        (sender,) = possible
                if sender is None:
                    fail(path, "Write head to choose where this link route starts", "presence")
                walked: list[int] = []
                for i, rows in enumerate(row_sets):
                    at = (*path, "links", i)
                    incident = tuple(row for row in rows if sender in directions.rows(row))
                    if not incident:
                        label = nodes.addresses[sender]
                        fail(
                            (*path, "head") if i == 0 and head is not None else at,
                            f"{label!r} is not an end of the next link",
                            "not-its-end",
                        )
                    wire_row = one(incident, at)
                    walked.append(wire_row)
                    a, b = directions.rows(wire_row)
                    sender = b if sender == a else a
                ws = tuple(walked)
            if "support" in keys and head is None:
                fail(path, "Write head for a route using a support", "presence")
            return Route(
                head, ns, ws, cast(str | None, spec.get("support")), cast(int, spec.get("weight", 1))
            )

        def weights(value: RecordValue, path: Path) -> Weight:
            spec = cast(Mapping[str, RecordValue], value)
            entries: list[tuple[DirectedLink, int]] = []
            for i, item in enumerate(cast(tuple[Mapping[str, RecordValue], ...], spec.get("entries", ()))):
                at = (*path, "entries", i)
                router = node(item["router"], (*at, "router"))
                row, _ = wire(item["link"], (*at, "link"), router)
                entries.append((DirectedLink(row, router), cast(int, item["value"])))
            return Weight(tuple(entries))

        def group(value: RecordValue, path: Path) -> ForwardingGroup:
            spec = cast(Mapping[str, RecordValue], value)
            router = node(spec["router"], (*path, "router"))

            def children(items: RecordValue, path: Path) -> tuple[ControllerGroup, ...]:
                result: list[ControllerGroup] = []
                for i, child in enumerate(cast(tuple[Mapping[str, RecordValue], ...], items)):
                    at = (*path, i)
                    edge = None
                    nested = ()
                    if ("link" in child) == ("children" in child):
                        fail(at, "Write exactly one of link and children")
                    if "link" in child:
                        row, _ = wire(child["link"], (*at, "link"), router)
                        edge = DirectedLink(row, router)
                    else:
                        nested = children(child["children"], (*at, "children"))
                    share = child.get("share", 1)
                    result.append(
                        ControllerGroup(
                            model_number(share) if isinstance(share, float) else share, edge, nested
                        )
                    )
                if not result:
                    fail(path, "Write a nonempty list of forwarding groups")
                return tuple(result)

            return ForwardingGroup(router, children(spec.get("groups", ()), (*path, "groups")))

        def definitions(key: str, read: Callable[[RecordValue, Path], T]) -> Mapping[str, T]:
            data = cast(Mapping[str, RecordValue], raw.get(key, {}))
            return MappingProxyType({name: read(data[name], (key, name)) for name in sorted(data)})

        routes = definitions("routes", route)
        supports = definitions("supports", support)
        weight_defs = definitions("weights", weights)
        groups = definitions("forwarding_groups", group)
        if routing == "pinned" and not routes:
            fail((), "Write at least one route under routes for pinned forwarding", "presence")
        named_supports = {route.support for route in routes.values() if route.support is not None}
        for name, item in routes.items():
            if item.support is not None and item.support not in supports:
                fail(
                    ("routes", name, "support"),
                    f"Write support {item.support!r} under supports",
                    "name-does-not-resolve",
                )
        for name in sorted(supports.keys() - named_supports):
            fail(("supports", name), f"Support {name!r} is not used by a route", "unknown-key")
        used_weights = raw.get("edge_weights")
        if isinstance(used_weights, str) and used_weights not in weight_defs:
            fail(
                ("edge_weights",), f"Write the vector {used_weights!r} under weights", "name-does-not-resolve"
            )
        for name in weight_defs:
            if name != used_weights:
                fail(("weights", name), f"Weight vector {name!r} is not used by edge_weights", "unknown-key")
        controller = None
        if routing == "wcmp_controller":

            def devices(key: str) -> tuple[int, ...]:
                if key not in raw:
                    fail((), f"wcmp_controller must state {key}", "presence")
                entry = _entry(raw[key], places, (key,))
                roster = select_entry(self.model.tables(), "nodes", entry)
                if not len(roster) or not leaf[roster].all():
                    fail((key,), f"Select a nonempty set of leaf nodes in {key}", "wrong-kind")
                return tuple(map(int, roster))

            igp, bgp = devices("igp_domain"), devices("bgp_edge")
            if not set(igp).isdisjoint(bgp):
                fail(("bgp_edge",), "Write disjoint igp_domain and bgp_edge node sets", "rule-refused")
            seen: set[int] = set()
            for name, item in groups.items():
                if item.router in seen:
                    fail(("forwarding_groups", name), "Write one forwarding group per router", "rule-refused")
                seen.add(item.router)
            controller = WCMPController(raw.get("scope", "next_hop"), igp, bgp)

        options = {
            k: model_number(v) if isinstance(v, float) else v
            for k, v in raw.items()
            if k
            not in {
                "routing",
                "admission",
                "count",
                "demands",
                "routes",
                "supports",
                "weights",
                "forwarding_groups",
                "igp_domain",
                "bgp_edge",
                "scope",
            }
        }
        # Only a support has several next hops to split over, so routes by nodes or links have no allocation.
        read = allowed if routing != "pinned" or supports else allowed - {"allocation"}
        for field, default in _DEFAULTS.items():
            if field in read:
                options.setdefault(field, default)
        if options.get("traffic_matrix") == "forecast":
            options.setdefault("headroom", 1)
        if "source_allocation" in allowed:
            options.setdefault(
                "source_allocation",
                "optimized" if routing == "centralized_te" or allocation == "optimized" else "equal",
            )
        count = raw.get("count")
        if mesh is not None and count is None:
            fail((), "Write count on the mesh", "presence")
        up_to = isinstance(count, Mapping)
        return ForwardingModel(
            domain,
            mesh,
            routing,
            MappingProxyType(options),
            cast(Admission, raw.get("admission", "controlled")),
            int(cast(int, count["up_to"] if isinstance(count, Mapping) else count))
            if count is not None
            else None,
            up_to,
            routes,
            supports,
            weight_defs,
            groups,
            controller,
            MappingProxyType(places),
        )


def check_support_weights(model: Model, forwarding: ForwardingModel, targets: frozenset[int]) -> None:
    """Refuse a support that sends to a destination over a link its router gives no weight.

    Only a written route shows its next hops before a solver runs. The solver
    checks the next hops that shortest paths choose.
    """
    name = forwarding.options.get("edge_weights")
    if forwarding.routing != "pinned" or not isinstance(name, str):
        return
    listed = dict(forwarding.weights[name].entries)
    routers = {edge.from_ for edge in listed}
    directions = LinkDirections(model.links, model.nodes)
    for route in forwarding.routes.values():
        if route.support is None or route.head is None:
            continue
        hops: dict[int, list[tuple[DirectedLink, int]]] = {}
        incoming: dict[int, list[int]] = {}
        for edge in forwarding.supports[route.support].edges:
            a, b = directions.rows(edge.link)
            end = b if edge.from_ == a else a
            hops.setdefault(edge.from_, []).append((edge, end))
            incoming.setdefault(end, []).append(edge.from_)
        reaching = set(targets)
        pending = list(targets)
        while pending:
            for router in incoming.get(pending.pop(), ()):
                if router not in reaching:
                    reaching.add(router)
                    pending.append(router)
        frontier = [route.head]
        seen = {route.head}
        for router in frontier:
            if router in targets:
                continue
            for edge, end in sorted(hops.get(router, ()), key=lambda hop: hop[0].link):
                if end not in reaching:
                    continue
                weight = listed.get(edge) if router in routers else 1
                if weight is None:
                    sender = model.nodes.addresses[router]
                    identity, link = model.links.identity(edge.link), model.links.addresses[edge.link]
                    shown = link if len(model.links.rows((link,))) == 1 else identity
                    raise refuse(
                        "rule-refused",
                        f"router {sender!r} has weights but none for its next hop {shown!r}. Write one, or 0",
                        forwarding.place(("weights", name)),
                        elements=(sender, identity),
                    )
                if weight and end not in seen:
                    seen.add(end)
                    frontier.append(end)


def capacity_forwarding(place: Place) -> ForwardingModel:
    """The unlimited controlled bound, independent of domain forwarding."""
    empty: Mapping[str, Never] = MappingProxyType({})
    return ForwardingModel(
        None,
        None,
        "centralized_te",
        MappingProxyType({"source_allocation": "optimized"}),
        "controlled",
        None,
        False,
        empty,
        empty,
        empty,
        empty,
        None,
        MappingProxyType({(): place}),
    )
