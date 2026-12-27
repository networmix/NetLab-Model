"""Check the evidence a time record gives for routing recovery."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from fractions import Fraction
from typing import TYPE_CHECKING, Never, cast

from ._columns import FlagColumn, State
from ._forwarding import ForwardingReader
from ._integer_text import model_number
from ._link_directions import LinkDirections
from ._records import Index, Number, RecordValue

if TYPE_CHECKING:
    from ._model import Model

Row = Mapping[str, RecordValue]
Exact = int | Fraction
Field = str | Index
Bad = Callable[..., Never]

_FAULTS = {"failed", "repaired", "outage_start", "outage_end"}
_CONTROLLER = {"controller", "controller_read"}
_MESSAGES = {"flooding", "bgp_update"}


def _address(value: RecordValue) -> str:
    return cast(str, value).removeprefix("/")


def _name(row: Row, field: str) -> str | None:
    return _address(row[field]) if field in row else None


def _receiver(step: Row) -> str | None:
    if step["kind"] in {*_MESSAGES, "hello"}:
        return _name(step, "to") or _name(step, "node")
    return _name(step, "node")


def check_recovery(recovery: Row, covered: Exact, events: tuple[Row, ...], bad: Bad) -> None:
    def cause(row: Row, instant: Exact, path: tuple[str | Index, ...]) -> Row | None:
        event = cast(int | None, row.get("event"))
        if event is None:
            if row.get("cause") != "unknown":
                bad("Write the recovery event or mark its cause unknown", *path)
            return None
        if "cause" in row or event >= len(events) or cast(Exact, events[event]["instant"]) > instant:
            bad("The recovery event must exist and precede its effect", *path, "event")
        named = events[event]
        if named["kind"] not in _FAULTS and named["kind"] != "tunnels_installed":
            bad("The named recovery event must change the network or install tunnels", *path, "event")
        return named

    def routes(row: Row, seen: set[tuple[str, str | None, str]], path: tuple[str | Index, ...]) -> None:
        for i, route in enumerate(cast(tuple[Row, ...], row["routes"])):
            at = (*path, "routes", Index(i))
            key = _address(row["node"]), _name(route, "mesh"), _address(route["destination"])
            if key in seen:
                bad("Duplicate recovery route for this node, mesh and destination", *at)
            seen.add(key)
            hops = cast(tuple[Row, ...], route["next_hops"])
            tunnels = cast(tuple[Row, ...], route.get("tunnels", ()))
            if hops and tunnels or tunnels and "mesh" not in route:
                bad("A recovery route uses next hops or tunnels of its own mesh", *at)
            if _name(row, "node") == _name(route, "destination"):
                bad("A router does not install a recovery route to itself", *at, "destination")
            if not (hops or tunnels) and "protocol" in route:
                bad("A withdrawn route has no forwarding protocol", *at, "protocol")
            directions: set[tuple[str | None, str | None]] = set()
            for j, hop in enumerate(hops):
                direction = _name(hop, "link"), _name(hop, "to")
                if (
                    cast(Exact, hop.get("weight", 0)) <= 0
                    or ("from" in hop) != ("to" in hop)
                    or "from" in hop
                    and (_name(hop, "from") != key[0] or _name(hop, "to") == key[0])
                    or direction in directions
                ):
                    bad("Invalid recovery next hop from this node", *at, "next_hops", Index(j))
                directions.add(direction)
            lsps: set[tuple[str, int]] = set()
            for j, tunnel in enumerate(tunnels):
                numbers = cast(tuple[int, ...], tunnel["lsps"])
                keyed = {(_address(tunnel["tail"]), number) for number in numbers}
                if (
                    _name(tunnel, "head") != key[0]
                    or _name(tunnel, "mesh") != key[1]
                    or _name(tunnel, "tail") == key[0]
                    or not tunnel["links"]
                    or not numbers
                    or tuple(sorted(set(numbers))) != numbers
                    or not lsps.isdisjoint(keyed)
                ):
                    bad("Invalid recovery tunnel or repeated LSP", *at, "tunnels", Index(j))
                lsps.update(keyed)

    initial: set[tuple[str, str | None, str]] = set()
    for i, row in enumerate(cast(tuple[Row, ...], recovery["initial"])):
        routes(row, initial, ("recovery", "initial", Index(i)))

    steps = cast(tuple[Row, ...], recovery["steps"])
    ends = tuple(cast(Exact, step["end"]) for step in steps)
    for i, step in enumerate(steps):
        path = ("recovery", "steps", Index(i))
        start = cast(Exact, step["start"])
        after, joined = cast(int | None, step.get("after")), cast(tuple[int, ...], step.get("joined", ()))
        if not 0 <= start <= ends[i] < covered:
            bad("A recovery step must lie within coverage", *path)
        kind = step["kind"]
        node, to = _name(step, "node"), _name(step, "to")
        if kind in _CONTROLLER:
            if node is not None:
                bad("A controller step has no router", *path, "node")
        elif node is None:
            bad("The recovery step must name its router", *path, "node")
        if to is None and kind in _MESSAGES:
            bad("A recovery message must name its receiver", *path, "to")
        if to is not None and (to == node or kind not in {*_MESSAGES, "hello", "detection"}):
            bad("Only a message or detection on a link member has a distinct second router", *path, "to")
        if ("link" in step) != (kind == "detection"):
            bad("Only detection names the link it observes", *path, "link")
        if kind in {"detection", "spf", "flooding"} and start == ends[i]:
            bad("The recorded step must take positive time", *path, "end")
        event = cause(step, start, path)
        if kind == "detection" and joined:
            bad("Link detection does not collect other routing work", *path, "joined")
        if kind == "detection" and event is not None:
            element = cast(Row, event["element"])
            link = _name(element, "link")
            endpoint = _name(element, "node")
            if (
                event["kind"] not in {"failed", "outage_start"}
                or start != event["instant"]
                or after is not None
                or (link is None and endpoint is None)
                or (link is not None and link != _name(step, "link"))
            ):
                bad("Detection must name the link or node failure it starts with", *path, "event")
            if event["kind"] == "outage_start":
                outage = cast(Row, event["cause"])
                if cast(Row, outage["cause"])["effect"] != "down":
                    bad("Link detection cannot be triggered by a traffic drop", *path, "event")
            endpoints = tuple(_address(end) for end in cast(Sequence[RecordValue], element.get("ends", ())))
            if endpoints and (node not in endpoints or to is not None and to not in endpoints):
                bad("Detection is at a router outside its event's link", *path, "node")
        if after is not None and (
            after >= i or ends[after] != start or steps[after].get("event") != step.get("event")
        ):
            bad("A recovery step follows a step of the same cause that ends at its start", *path, "after")
        if after is not None:
            predecessor = steps[after]
            if (
                kind in _MESSAGES
                or predecessor["kind"] in _MESSAGES
                or kind == "fib_update"
                and predecessor["kind"] in {"spf", "route_delete", "bgp_decision"}
            ) and _receiver(predecessor) != node:
                bad("The recovery chain continues at the router that received its cause", *path, "after")
        if (
            len(set(joined)) != len(joined)
            or after in joined
            or any(j >= i or not start <= ends[j] <= ends[i] for j in joined)
        ):
            bad("A step that joins a recovery step ends while it lasts", *path, "joined")

    before: Exact = 0
    changed: set[tuple[str, str | None, str]] = set()
    for i, change in enumerate(cast(tuple[Row, ...], recovery["changes"])):
        path = ("recovery", "changes", Index(i))
        instant, at = cast(Exact, change["instant"]), cast(int | None, change.get("step"))
        if not before <= instant < covered:
            bad("Routing changes are in order of time within coverage", *path)
        if instant != before:
            changed.clear()
        routes(change, changed, path)
        event = cause(change, instant, path)
        if event is not None and event["kind"] == "tunnels_installed":
            installed_meshes = {
                (_name(tunnel, "head"), _name(tunnel, "mesh"))
                for field in ("added", "removed")
                for tunnel in cast(Sequence[Row], event[field])
            }
            if instant != event["instant"] or any(
                (_name(change, "node"), _name(route, "mesh")) not in installed_meshes
                for route in cast(Sequence[Row], change["routes"])
            ):
                bad("The tunnel installation must change these mesh routes at this instant", *path, "event")
        if at is not None:
            if at >= len(steps) or ends[at] != instant or steps[at].get("event") != change.get("event"):
                bad("A routing change follows a step of the same cause ending at its instant", *path, "step")
            install = steps[at]
            if _receiver(install) != _name(change, "node"):
                bad("A routing change cannot follow a step at another router", *path, "step")
        before = instant


class RecoveryTopology:
    """The router and wire identities against which recovery rows are read."""

    def __init__(self, model: Model, parts: Mapping[int, int]) -> None:
        self.model = model
        nodes, links = model.nodes, model.links
        self.nodes = {nodes.addresses[row]: row for row in parts}
        self.parts = {nodes.addresses[row]: part for row, part in parts.items()}
        forwarding = ForwardingReader(model)
        self.meshes = {
            f"{name}/{mesh}"
            for row, name in enumerate(model.domains.addresses)
            for mesh, *_ in forwarding.meshes(row)
        }
        self.wires: dict[str, list[tuple[str, str]]] = defaultdict(list)
        topology = LinkDirections(links, nodes)
        self.adjacent: dict[str, set[str]] = defaultdict(set)
        for row in map(int, cast(FlagColumn, links.column("forwards")).values.nonzero()[0]):
            left, right = topology.names(row)
            if left in self.nodes and right in self.nodes:
                self.wires[links.addresses[row]].append((left, right))
                self.adjacent[left].add(right)
                self.adjacent[right].add(left)

    def wire(self, link: str, node: str, peer: str | None) -> str | None:
        """Return the opposite end of the uniquely identified wire from this router."""
        peers = [
            right if left == node else left
            for left, right in self.wires.get(link, ())
            if node in (left, right) and (peer is None or {left, right} == {node, peer})
        ]
        return peers[0] if len(peers) == 1 else None

    def fault_ends(self, event: Row) -> tuple[str, ...]:
        """Resolve the physical element of an event that says it started router work."""
        element = cast(Row, event["element"])
        if (node := _name(element, "node")) is not None:
            return (node,) if node in self.nodes else ()
        link = _name(element, "link")
        if link is None:
            return ()
        if (sender := _name(element, "from")) is not None:
            peer = self.wire(link, sender, _name(element, "to"))
            return () if peer is None else (sender, peer)
        pairs = self.wires.get(link, ())
        if "ends" in element:
            ends = {_address(name) for name in cast(Sequence[RecordValue], element["ends"])}
            pairs = [pair for pair in pairs if set(pair) == ends]
        return pairs[0] if len(pairs) == 1 else ()

    def check(self, recovery: Row, events: Sequence[Row], bad: Bad) -> None:
        def check_router(node: str, path: tuple[Field, ...]) -> None:
            if node not in self.nodes:
                bad("Recovery must name a router of this model", *path)

        def check_cause(row: Row, node: str, path: tuple[Field, ...]) -> tuple[str, ...]:
            if "event" not in row:
                return ()
            event = events[cast(int, row["event"])]
            if event["kind"] not in _FAULTS:
                return ()
            ends = self.fault_ends(event)
            if not ends or self.parts[node] != self.parts[ends[0]]:
                bad(
                    "The recovery event must affect a physical element in this router's network",
                    *path,
                    "event",
                )
            return ends

        steps = cast(Sequence[Row], recovery["steps"])
        for i, step in enumerate(steps):
            kind = step["kind"]
            node, peer = _name(step, "node"), _name(step, "to")
            path = ("recovery", "steps", Index(i))
            if node is None:
                continue
            check_router(node, (*path, "node"))
            if peer is not None:
                check_router(peer, (*path, "to"))
                if (
                    self.parts[node] != self.parts[peer]
                    or kind == "flooding"
                    and peer not in self.adjacent[node]
                ):
                    bad("The recovery message must reach a router on its network", *path, "to")
            ends = check_cause(step, node, path)
            if kind == "detection":
                link = _address(step["link"])
                far = self.wire(link, node, peer)
                if far is None or peer is None and len(self.wires[link]) > 1:
                    bad(
                        "Detection must name a wire at its router and the peer of an expanded link",
                        *path,
                        "link",
                    )
                if ends and (
                    len(ends) == 2 and set(ends) != {node, far} or len(ends) == 1 and ends[0] != far
                ):
                    bad("Detection must concern the precise wire or its failed peer", *path, "event")
            if kind in {"detection", "fib_update"}:
                field = "detection_time" if kind == "detection" else "fib_update_time"
                column = self.model.nodes.get_column(field)
                row = self.nodes[node]
                if column is not None and column.state[row] == State.STATED:
                    delay = model_number(cast(Number, column.value_at(row)))
                    duration = Fraction(cast(str | Exact, step["end"])) - Fraction(
                        cast(str | Exact, step["start"])
                    )
                    if duration != delay:
                        bad(f"Recovery step duration must agree with {field} at {node}", *path, "end")
            predecessors = (
                *((cast(int, step["after"]),) if "after" in step else ()),
                *cast(Sequence[int], step.get("joined", ())),
            )
            for predecessor in predecessors:
                endpoint = _receiver(steps[predecessor])
                if endpoint is not None and self.parts[endpoint] != self.parts[node]:
                    bad(
                        "Recovery steps can only pass work inside their network",
                        *path,
                        "after" if predecessor == step.get("after") else "joined",
                    )

        for table in ("initial", "changes"):
            for i, entry in enumerate(cast(Sequence[Row], recovery[table])):
                path = ("recovery", table, Index(i))
                node = _address(entry["node"])
                check_router(node, (*path, "node"))
                if table == "changes":
                    check_cause(entry, node, path)
                for j, route in enumerate(cast(Sequence[Row], entry["routes"])):
                    at = (*path, "routes", Index(j))
                    check_router(_address(route["destination"]), (*at, "destination"))
                    mesh = _name(route, "mesh")
                    if mesh is not None and mesh not in self.meshes:
                        bad("Recovery route must name a mesh of this model", *at, "mesh")
                    seen: set[tuple[str, str]] = set()
                    for k, hop in enumerate(cast(Sequence[Row], route["next_hops"])):
                        link = _address(hop["link"])
                        far = self.wire(link, node, _name(hop, "to"))
                        if far is None or (link, far) in seen:
                            bad(
                                "Recovery next hop must use a distinct wire from this router",
                                *at,
                                "next_hops",
                                Index(k),
                            )
                        seen.add((link, far))
                    for k, tunnel in enumerate(cast(Sequence[Row], route.get("tunnels", ()))):
                        end = node
                        for wire in cast(Sequence[Row], tunnel["links"]):
                            link = _address(wire["link"])
                            ends = tuple(
                                _address(name) for name in cast(Sequence[RecordValue], wire.get("ends", ()))
                            )
                            peer = next((name for name in ends if name != end), None)
                            far = self.wire(link, end, peer)
                            if far is None or (ends and set(ends) != {end, far}):
                                bad(
                                    "Recovery tunnel must follow connected wires from its head",
                                    *at,
                                    "tunnels",
                                    Index(k),
                                    "links",
                                )
                            end = far
                        if end != _name(tunnel, "tail"):
                            bad(
                                "Recovery tunnel must end at its named tail", *at, "tunnels", Index(k), "tail"
                            )
