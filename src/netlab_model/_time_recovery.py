"""Check the evidence a time record gives for routing recovery."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from fractions import Fraction
from typing import TYPE_CHECKING, Never, cast

from ._columns import FlagColumn
from ._forwarding import ForwardingReader
from ._link_directions import LinkDirections
from ._records import Index, RecordValue

if TYPE_CHECKING:
    from ._model import Model

Row = Mapping[str, RecordValue]
Exact = int | Fraction
Field = str | Index
Bad = Callable[..., Never]

_FAULTS = {"failed", "repaired", "outage_start", "outage_end"}
_OPERATIONS = {
    "task_start",
    "task_phase",
    "task_end",
    "task_return",
    "task_interrupt",
    "health_phase",
    "health_end",
}
_CONTROLLER = {"controller", "controller_read"}
_MESSAGES = {"flooding", "bgp_update"}


def _address(value: RecordValue) -> str:
    return cast(str, value).removeprefix("/")


def _name(row: Row, field: str) -> str | None:
    return _address(row[field]) if field in row else None


def check_recovery(
    recovery: Row, covered: Exact, events: tuple[Row, ...], clock: Row | None, bad: Bad
) -> None:
    changes = {
        (event["instant"], event["position"]): event["change"] for event in events if "change" in event
    }

    def effective(event: Row) -> Row:
        return cast(Row, changes.get((event["instant"], event.get("batch", event["position"])), {}))

    # The time-row reader has already parsed event instants as exact numbers.
    network_times: set[Exact] = (
        {
            cast(Exact, event["instant"])
            for event in events
            if effective(event)
            or event["kind"] == "task_end"
            and "capacity" in cast(Row, event.get("set", {}))
        }
        if clock is not None
        else set()
    )

    def cause(row: Row, instant: Exact, path: tuple[str | Index, ...]) -> Row | None:
        event = cast(int | None, row.get("event"))
        if event is None:
            if row.get("cause") != "unknown":
                bad("Write the recovery event or mark its cause unknown", *path)
            return None
        if "cause" in row or event >= len(events) or cast(Exact, events[event]["instant"]) > instant:
            bad("The recovery event must exist and precede its effect", *path, "event")
        named = events[event]
        installed_capacity = named["kind"] == "task_end" and "capacity" in cast(Row, named.get("set", {}))
        operation = (
            named["kind"] in _OPERATIONS
            and named.get("work_effect") != "none"
            and bool(effective(named) or installed_capacity)
        )
        if named["kind"] not in _FAULTS and named["kind"] != "tunnels_installed" and not operation:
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
            weights = cast(tuple[Exact, ...], route.get("tunnel_weights", ()))
            missing = cast(Exact, route.get("no_route_weight", 0))
            if weights and (len(weights) != len(tunnels) or any(w <= 0 for w in weights)):
                bad("Each recovery tunnel has one positive weight", *at, "tunnel_weights")
            if "no_route_weight" in route and missing <= 0:
                bad("A missing route share has positive weight", *at, "no_route_weight")
            if (tunnels or missing) and (hops or key[1] is None):
                bad("A recovery route uses next hops or tunnels of its own mesh", *at)
            if "tunnel_egress" in route and (key[1] is not None or key[0] != key[2]):
                bad("Tunnel egress belongs to the router's own route", *at, "tunnel_egress")
            if "tunnel_continuations" in route:
                installed = cast(tuple[int, ...], route["tunnel_continuations"])
                if key[1] is not None or key[0] != key[2]:
                    bad(
                        "Installed tunnel continuations belong to the router's own route",
                        *at,
                        "tunnel_continuations",
                    )
                if not installed or min(installed) <= 0 or len(set(installed)) != len(installed):
                    bad(
                        "Installed tunnel continuation IDs must be positive and distinct",
                        *at,
                        "tunnel_continuations",
                    )
            if "decapsulates" in route and (
                route["decapsulates"] is not True or key[1] is None or key[0] != key[2]
            ):
                bad("Tunnel termination belongs to the local router of a mesh", *at, "decapsulates")
            if route.get("protocol") == "local":
                if key[0] != key[2] or hops or tunnels or missing:
                    bad("A local route delivers at its own node", *at, "protocol")
            elif not (hops or tunnels or missing) and "protocol" in route:
                bad("A withdrawn route has no forwarding protocol", *at, "protocol")
            directions: set[tuple[str | None, str | None]] = set()
            for j, hop in enumerate(hops):
                direction = _name(hop, "link"), _name(hop, "to")
                if (
                    ("from" in hop) != ("to" in hop)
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
                if "continuations" in tunnel:
                    earlier = 0
                    continuations = cast(tuple[Row, ...], tunnel["continuations"])
                    if not continuations:
                        bad(
                            "Write at least one tunnel continuation",
                            *at,
                            "tunnels",
                            Index(j),
                            "continuations",
                        )
                    for k, continuation in enumerate(continuations):
                        after = cast(int, continuation["after_links"])
                        if not earlier < after < len(cast(tuple[Row, ...], tunnel["links"])):
                            bad(
                                "Tunnel continuation positions must increase strictly inside the path",
                                *at,
                                "tunnels",
                                Index(j),
                                "continuations",
                                Index(k),
                                "after_links",
                            )
                        if cast(int, continuation["id"]) <= 0:
                            bad(
                                "Tunnel continuation ID must be positive",
                                *at,
                                "tunnels",
                                Index(j),
                                "continuations",
                                Index(k),
                                "id",
                            )
                        earlier = after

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
        event = cause(step, start, path)
        if kind == "detection" and event is not None and event["kind"] in _OPERATIONS:
            if (
                not str(event["kind"]).startswith("task_")
                or event.get("work_effect", "carrier") != "carrier"
                or "down" not in effective(event)
                or start != event["instant"]
            ):
                bad("Detection must name the work that changed the carrier at its start", *path, "event")
        elif kind == "detection" and event is not None:
            element = cast(Row, event["element"])
            wire = element.get("link")
            if isinstance(wire, Mapping):
                link = _name(wire, "link")
                endpoints = (_address(wire["from"]), _address(wire["to"]))
            else:
                link = _name(element, "link")
                endpoints = tuple(
                    _address(end) for end in cast(Sequence[RecordValue], element.get("ends", ()))
                )
            endpoint = _name(element, "node")
            physical = _name(element, "physical")
            starts = event["kind"] in {"failed", "outage_start"}
            returns = event["kind"] in {"repaired", "outage_end"} and (
                node == endpoint or physical is not None
            )
            if (
                not (starts or returns)
                or start != event["instant"]
                or (link is None and endpoint is None and physical is None)
            ):
                bad("Detection must name the failure or restart that started observation", *path, "event")
            if link is not None and link != _name(step, "link"):
                bad("Detection points to an event on a different link", *path, "event")
            if event["kind"] in {"outage_start", "outage_end"}:
                outage = cast(Row, event["cause"])
                if cast(Row, outage["cause"])["effect"] != "down":
                    bad("Link detection cannot be triggered by a traffic drop", *path, "event")
            if endpoints and (node not in endpoints or to is not None and to not in endpoints):
                bad("Detection is at a router outside its event's link", *path, "node")
        if after is not None and (after >= i or ends[after] != start):
            bad("A recovery step follows a recorded step ending at its start", *path, "after")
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
        cycle = cast(Row | None, change.get("controller"))
        if cycle is not None:
            at_cycle = (*path, "controller")
            if any(field in change for field in ("event", "cause", "step")):
                bad("A controller installation names its own cause", *at_cycle)
            if clock is None:
                bad("A controller installation requires a controller clock", *at_cycle)
            assert clock is not None
            period, phase, delay = (cast(Exact, clock[key]) for key in ("period", "phase", "delay"))
            read, ready = cast(Exact, cycle["read"]), cast(Exact, cycle["ready"])
            if read != phase + (cast(int, cycle["cycle"]) - 1) * period:
                bad("Controller read must be at the named cycle of the clock", *at_cycle, "read")
            if not read <= ready <= instant or ready != read + delay:
                bad("The controller answer must be ready before the router installs it", *at_cycle, "ready")
            observed = cast(Row, cycle["events"])
            if observed:
                first, last = (
                    cast(Exact | None, observed.get("first")),
                    cast(Exact | None, observed.get("last")),
                )
                if first is None or last is None or not 0 <= first <= last <= read:
                    bad(
                        "Write both controller event times in order, at or before the read",
                        *at_cycle,
                        "events",
                    )
                if first not in network_times or last not in network_times:
                    bad("A controller event time must name a network change", *at_cycle, "events")
            if any(
                "mesh" not in route or _name(route, "destination") == _name(change, "node")
                for route in cast(Sequence[Row], change["routes"])
            ):
                bad("A controller installation changes the outgoing mesh routes of its head", *at_cycle)
        event = cause(change, instant, path) if cycle is None else None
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
        if at is not None and (at >= len(steps) or ends[at] != instant):
            bad("A routing change follows a recorded step ending at its instant", *path, "step")
        before = instant


class RecoveryTopology:
    """The router and wire identities against which recovery rows are read."""

    def __init__(self, model: Model, parts: Mapping[int, int]) -> None:
        self.model = model
        nodes, links = model.nodes, model.links
        self.nodes = {nodes.addresses[row] for row in parts}
        self.elements = {
            "node": set(nodes.addresses),
            "link": set(links.addresses),
            "physical": set(model.physical.addresses),
            "domain": set(model.domains.addresses),
        }
        forwarding = ForwardingReader(model)
        self.meshes = {
            f"{name}/{mesh}"
            for row, name in enumerate(model.domains.addresses)
            for mesh, *_ in forwarding.meshes(row)
        }
        self.wires: dict[str, list[tuple[str, str]]] = defaultdict(list)
        topology = LinkDirections(links, nodes)
        for row in map(int, cast(FlagColumn, links.column("forwards")).values.nonzero()[0]):
            left, right = topology.names(row)
            if left in self.nodes and right in self.nodes:
                self.wires[links.addresses[row]].append((left, right))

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
        from ._failure_effects import FailureEffects

        effects: FailureEffects | None = None
        work: dict[str, bool] = {}
        checked_events: set[int] = set()

        def check_router(node: str, path: tuple[Field, ...]) -> None:
            if node not in self.nodes:
                bad("Recovery must name a router of this model", *path)

        def check_event(row: Row, path: tuple[Field, ...]) -> Row | None:
            if "event" not in row:
                return None
            index = cast(int, row["event"])
            event = events[index]
            if index in checked_events:
                return event
            checked_events.add(index)
            element = cast(Row, event["element"])
            if event["kind"] in _OPERATIONS and "task" in element:
                plan = _address(cast(Sequence[RecordValue], element["task"])[0])
                maintenance = self.model.maintenance
                if plan not in work:
                    work[plan] = plan in maintenance.addresses and bool(
                        maintenance.value("phases", maintenance.row(plan))
                    )
                capacity = event["kind"] == "task_end" and "capacity" in cast(Row, event.get("set", {}))
                if not (work[plan] or capacity):
                    bad("The named recovery work needs a phase or an installed capacity", *path, "event")

            if any(
                _address(value) not in self.elements[key]
                for key, value in element.items()
                if key in self.elements
            ):
                bad("Recovery cause must name an element of this model", *path, "event")
            return event

        steps = cast(Sequence[Row], recovery["steps"])
        for i, step in enumerate(steps):
            kind = step["kind"]
            node, peer = _name(step, "node"), _name(step, "to")
            path = ("recovery", "steps", Index(i))
            event = check_event(step, path)
            if node is None:
                continue
            check_router(node, (*path, "node"))
            if peer is not None:
                check_router(peer, (*path, "to"))
            if kind == "detection":
                link = _address(step["link"])
                far = self.wire(link, node, peer)
                if far is None or peer is None and len(self.wires[link]) > 1:
                    bad(
                        "Detection must name a wire at its router and the peer of an expanded link",
                        *path,
                        "link",
                    )
                if event is not None and event["kind"] in _OPERATIONS:
                    name, target_kind, target = cast(
                        tuple[str, str, RecordValue], cast(Row, event["element"])["task"]
                    )
                    subject = (
                        cast(Row, target)
                        if isinstance(target, Mapping)
                        else {target_kind.removesuffix("s"): target}
                    )
                    if effects is None:
                        effects = FailureEffects(self.model)
                    choice = effects.resolve({"effect": "down", "failure": name, "element": subject})
                    link = _address(step["link"])
                    assert far is not None
                    ends = {node, far}
                    if choice is None or not (
                        any(self.model.nodes.addresses[row] in ends for row in choice.action.node_rows)
                        or any(
                            self.model.links.addresses[row] == link
                            and {self.model.nodes.addresses[i] for i in effects.ends(row)} == ends
                            for row, left, right in choice.action.wire_rows
                            if left == right == 1
                        )
                    ):
                        bad(
                            "Detection must concern the precise wire or a router affected by the work",
                            *path,
                            "event",
                        )
                elif event is not None and "physical" not in cast(Row, event["element"]):
                    ends = self.fault_ends(event)
                    observed = node if event["kind"] in {"repaired", "outage_end"} else far
                    if not (ends == (observed,) or set(ends) == {node, far}):
                        bad("Detection must concern the precise wire or its failed peer", *path, "event")

        for table in ("initial", "changes"):
            for i, entry in enumerate(cast(Sequence[Row], recovery[table])):
                path = ("recovery", table, Index(i))
                node = _address(entry["node"])
                check_router(node, (*path, "node"))
                if table == "changes":
                    check_event(entry, path)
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
                    seen.clear()
                    for k, wire in enumerate(cast(Sequence[Row], route.get("tunnel_egress", ()))):
                        link = _address(wire["link"])
                        ends = tuple(
                            _address(name) for name in cast(Sequence[RecordValue], wire.get("ends", ()))
                        )
                        peer = next((name for name in ends if name != node), None)
                        far = self.wire(link, node, peer)
                        if far is None or (ends and set(ends) != {node, far}) or (link, far) in seen:
                            bad(
                                "Tunnel egress must name a distinct wire from the router",
                                *at,
                                "tunnel_egress",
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
