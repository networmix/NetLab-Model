"""Resolve maintenance tasks, allowed sets and case actions."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import cached_property
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, cast

import numpy as np

from ._columns import NumericColumn, ReferenceColumn, State
from ._grammar import address_order, physical_drain_refusal
from ._integer_text import model_number
from ._layout import Layout, Population, RowsFill
from ._link_directions import DirectedFailure, LinkDirections, SelectedDirections, pair
from ._records import Entry, Number, Place, RecordValue, Refusal, Refused, refuse
from ._routing import drain_policy, routing_mask
from ._sections import member_selection
from ._tables import LinkTable, Table

if TYPE_CHECKING:
    from ._availability import Leaves, Occupancy
    from ._consequences import Picked
    from ._model import Model

Drain = Literal["soft", "hard"]
Target = Literal["nodes", "links", "domains"]
WireIdentity = str | Mapping[str, str | tuple[str, str]]
TaskIdentity = tuple[str, Target, WireIdentity]
Edge = tuple[int, int]

_LIMIT = 1_000_000


@dataclass(frozen=True, slots=True)
class Phase:
    """What holds from `after`, counted from the start, until the next phase: a drain, or all down."""

    after: Number
    drain: Drain | None
    down: bool


@dataclass(frozen=True, slots=True)
class MaintenancePlan:
    kind: Target
    phases: tuple[Phase, ...]
    targets: tuple[int | DirectedFailure, ...]


def read_phases(values: RecordValue, written: Entry, label: str, name: str) -> tuple[Phase, ...]:
    """Read phases in written order. The first starts at zero, and each next one later than the last."""
    phases: list[Phase] = []
    items = cast(tuple[Entry, ...], written.value)
    for item, value in zip(items, cast(tuple[Mapping[str, RecordValue], ...], values), strict=True):
        body = cast(dict[str, Entry], item.value)
        if ("drain" in value) == ("effect" in value):
            options = "drain: soft, drain: hard or effect: down" if label == "Maintenance plan" else "drain"
            raise refuse(
                "presence",
                f"{label} {name!r}: write one of {options} in each phase",
                item.place,
                elements=(name,),
            )
        after = model_number(cast(Number, value.get("after", 0)))
        if after != 0 if not phases else after <= phases[-1].after:
            rule = (
                "The first phase starts at 0" if not phases else "Each phase starts after the one before it"
            )
            raise refuse(
                "range",
                f"{label} {name!r}: after is {after}. {rule}",
                body["after"].place if "after" in body else item.place,
                elements=(name,),
            )
        phases.append(Phase(after, cast(Drain | None, value.get("drain")), "effect" in value))
    return tuple(phases)


@dataclass(frozen=True, slots=True)
class ActionTargets:
    """The node, wire and sending-direction rows of one action."""

    nodes: tuple[int, ...] = ()
    links: tuple[int, ...] = ()
    edges: tuple[Edge, ...] = ()


@dataclass(frozen=True, slots=True)
class PlanState:
    """Selected tasks and their resolved actions in one maintenance state.

    `exclude.nodes` removes whole nodes. `last_resort.nodes` marks only the nodes' addresses;
    their outgoing directions are in `last_resort.links` and `last_resort.edges`.
    `prefix_metric` pairs a node row with the metric added to reaching its address.
    `as_path_prepend` pairs a node row with how many more times it repeats an AS number in its paths.
    `link_as_path_prepend` gives a link between two ASes, the end that repeats its number more times
    in the paths it sends over the link, and how many.
    """

    tasks: tuple[TaskIdentity, ...] = ()
    exclude: ActionTargets = ActionTargets()
    metric: tuple[tuple[int, int, int], ...] = ()
    prefix_metric: tuple[tuple[int, int], ...] = ()
    last_resort: ActionTargets = ActionTargets()
    soft: ActionTargets = ActionTargets()
    as_path_prepend: tuple[tuple[int, int], ...] = ()
    link_as_path_prepend: tuple[tuple[int, int, int], ...] = ()


BASE = PlanState()


def read_maintenance(
    tables: Mapping[str, Table],
    fills: Mapping[str, RowsFill],
    layouts: Mapping[str, Layout],
    refusals: list[Refusal],
) -> Mapping[int, MaintenancePlan]:
    table = tables["maintenance"]
    directions: SelectedDirections | None = None
    plans: dict[int, MaintenancePlan] = {}
    for group in fills["maintenance"].groups:
        if not group.size or group.incomplete:
            continue
        for local, rank in enumerate(layouts["maintenance"].rank[group.rows]):
            row = int(rank)
            try:
                name = table.addresses[row]
                kind, body, written = _plan_fields(group, name)
                phases = read_phases(
                    cast(RecordValue, table.column("phases").value_at(row)), written, "Maintenance plan", name
                )
                pool = member_selection(
                    "maintenance",
                    f"select.{kind}",
                    group,
                    body,
                    body[kind],
                    tables,
                    fills,
                    layouts,
                    local_rows=np.asarray([local], dtype=np.int64),
                ).ravel()
                selected = tuple(sorted(set(map(int, pool))))
                if kind == "domains":
                    domains = tables["domains"]
                    contains = domains.relation("contains_physical")
                    for target in selected:
                        if len(members := contains.targets_at(target)):
                            raise physical_drain_refusal(
                                body[kind].place,
                                domain=domains.addresses[target],
                                physical=tuple(tables["physical"].address(members)),
                            )
                targets: tuple[int | DirectedFailure, ...] = selected
                if (field := body.get("from")) is not None:
                    if directions is None:
                        directions = SelectedDirections(cast(LinkTable, tables["links"]), tables["nodes"])
                    value = cast(Mapping[str, RecordValue], table.column("select").value_at(row))
                    targets = tuple(directions.resolve(pool, field, value["from"]).values())
                plans[row] = MaintenancePlan(kind, phases, targets)
            except Refused as error:
                refusals.extend(error.refusals)
    return MappingProxyType(plans)


def _plan_fields(group: Population, name: str) -> tuple[Target, dict[str, Entry], Entry]:
    select, phases = (group.body.get(key) for key in ("select", "phases"))
    if select is None or phases is None or not phases.value:
        missing = "select" if select is None else "phases, for example [{drain: soft}]"
        raise refuse("presence", f"Maintenance record {name!r} must state {missing}", group.entry.place)
    assert isinstance(select.value, dict)
    body = select.value
    kinds = body.keys() & {"nodes", "links", "domains"}
    if len(kinds) != 1:
        raise refuse("presence", "Select one of nodes, links or domains for maintenance", select.place)
    kind = cast(Target, next(iter(kinds)))
    if "from" in body and kind != "links":
        raise refuse("wrong-kind", "Write from only with a selection of links", body["from"].place)
    return kind, body, phases


def _selections(tasks: Sequence[Leaves], occupancy: Occupancy) -> Iterator[tuple[int, ...]]:
    """Yield each set of tasks that keeps every limit. A set that breaks one stays broken as tasks join it."""
    yield ()
    stack: list[int] = []
    i = 0
    while i < len(tasks) or stack:
        if i == len(tasks):
            i = stack.pop()
            occupancy.remove(tasks[i])
        elif occupancy.add(tasks[i]):
            stack.append(i)
            yield tuple(stack)
        i += 1


def _ceiling(question: str, place: Place) -> Refused:
    return refuse(
        "release-1",
        f"Question {question!r} takes more than one million maintenance states. "
        "Write a lower max_unavailable on a domain or select each task alone with {plan: {any: 1}}",
        place,
        elements=(question,),
    )


def plan_rows(
    model: Model, value: RecordValue, place: Place, *, statement: Entry | None = None
) -> tuple[int, ...]:
    names = tuple(cast(Mapping[str, object] | tuple[str, ...], value))
    operands = None if statement is None else statement.value
    rows: set[int] = set()
    for index, name in enumerate(names):
        site = place
        if isinstance(operands, tuple) and index < len(operands):
            site = operands[index].place
        elif isinstance(operands, dict) and name in operands:
            site = operands[name].place
        try:
            matches = model.maintenance.rows((name,))
        except Refused as error:
            places = model._file_places((site,))  # pyright: ignore[reportPrivateUsage]
            raise Refused(tuple(replace(issue, places=places) for issue in error.refusals)) from error
        if len(matches) != 1:
            raise refuse(
                "presence",
                f"Write the address of one maintenance record, not {name!r}",
                site,
                elements=(name,),
            )
        row = int(matches[0])
        if row in rows:
            raise refuse("stated-twice", f"Maintenance record {name!r} is named twice. Name it once", site)
        rows.add(row)
    return tuple(sorted(rows))


def _static_drain(plan: MaintenancePlan, name: str, place: Place) -> Drain:
    """The one drain a static question reads, since its state names each task once."""
    states = {(phase.drain, phase.down) for phase in plan.phases}
    drain = plan.phases[0].drain
    if len(states) > 1 or drain is None:
        raise refuse(
            "release-1",
            f"Maintenance plan {name!r} has phases other than one drain, and a static question reads one "
            "state of each task. Ask it in a loss_over_time question",
            place,
            elements=(name,),
        )
    return drain


def plan_states(
    model: Model, value: RecordValue | None, question: str, place: Place, *, statement: Entry | None = None
) -> tuple[PlanState, ...]:
    """The states a static question asks about: each task alone, or every set of tasks the limits allow."""
    if value is None:
        return (BASE,)
    realize = DrainActions(model)
    tasks: list[tuple[ExpandedTask, Drain]] = []
    causes: list[Picked] = []
    for row in plan_rows(model, value, place, statement=statement):
        plan = model._maintenance_plans[row]  # pyright: ignore[reportPrivateUsage]
        name = model.maintenance.addresses[row]
        drain = _static_drain(plan, name, place)
        for target in plan.targets:
            tasks.append((realize.expand(name, plan.kind, target), drain))
            causes.append(("down", (name, plan.kind, target)))
    if isinstance(value, Mapping):
        return tuple(realize.state((task,)) for task in tasks)
    from ._availability import Census, Elements, Occupancy, out_of_service, read_limits
    from ._consequences import Consequences

    consequences = Consequences(model)
    limits = tuple(limit for limit in read_limits(Elements(consequences)) if "maintenance" in limit.counts)
    taken = [tuple(out_of_service(*consequences.effects((cause,)))) for cause in causes]
    census = Census(limit.members for limit in limits)
    everything = census.out({leaf for leaves in taken for leaf in leaves})
    binding = {i for i, limit in enumerate(limits) if everything[i] > limit.count}
    if sum(not binding & census.touched(leaves) for leaves in taken) >= _LIMIT.bit_length():
        raise _ceiling(question, place)
    allowed: list[tuple[int, ...]] = []
    for subset in _selections(taken, Occupancy(limits)):
        if len(allowed) == _LIMIT:
            raise _ceiling(question, place)
        allowed.append(subset)
    allowed.sort(key=lambda subset: (len(subset), subset))
    return tuple(realize.state(tuple(tasks[i] for i in subset)) for subset in allowed)


DrainTarget = tuple[Literal["nodes", "links"], int, int]
# A task, or a group that automation drains, and the leaves its drain acts on.
ExpandedTask = tuple[TaskIdentity, frozenset[DrainTarget]]


def task_order(identity: TaskIdentity) -> tuple[object, ...]:
    """Order maintenance tasks by plan, kind and target address, the order a plan state lists them in."""
    plan, kind, target = identity
    root = address_order(plan), kind
    if isinstance(target, str):
        return (*root, address_order(target), (), (), ())
    wire = address_order(cast(str, target["link"]))
    if "ends" in target:
        a, b = cast(tuple[str, str], target["ends"])
        return (*root, wire, address_order(a), address_order(b), ())
    sender = address_order(cast(str, target["from"]))
    if "to" not in target:
        return (*root, wire, sender, (), ())
    a, b = sorted((sender, address_order(cast(str, target["to"]))))
    return (
        *root,
        wire,
        a,
        b,
        sender,
    )


class DrainActions:
    def __init__(self, model: Model) -> None:
        self.model = model
        self.topology = LinkDirections(model.links, model.nodes)
        self.node_members: dict[int, list[int]] = defaultdict(list)
        self.link_members: dict[int, list[int]] = defaultdict(list)
        self.outgoing: dict[int, list[int]] = defaultdict(list)
        self.policies: dict[tuple[Drain, DrainTarget], RecordValue] = {}
        for child, parent in enumerate(cast(ReferenceColumn, model.nodes.column("holder")).targets):
            if parent >= 0:
                self.node_members[int(parent)].append(child)
        for child, parent in enumerate(cast(NumericColumn, model.links.column("held_by")).ints):
            if parent >= 0:
                self.link_members[int(parent)].append(child)
        for row in range(len(model.links)):
            if model.links.column("forwards").value_at(row):
                for node in self.topology.rows(row):
                    self.outgoing[node].append(row)
        self.tables = model.tables()

    @staticmethod
    def _leaves(rows: list[int], members: Mapping[int, list[int]]) -> Iterator[int]:
        while rows:
            row = rows.pop()
            if children := members.get(row):
                rows.extend(children)
            else:
                yield row

    def _wire_name(self, row: int, sender: int | None = None) -> WireIdentity:
        links, nodes = self.model.links, self.model.nodes
        name = links.addresses[row]
        expanded = len(links.rows((name,))) != 1
        if sender is None:
            return MappingProxyType({"link": name, "ends": self.topology.names(row)}) if expanded else name
        address = {"link": name, "from": nodes.addresses[sender]}
        if expanded:
            a, b = self.topology.rows(row)
            address["to"] = nodes.addresses[b if sender == a else a]
        return MappingProxyType(address)

    def targets(self, nodes: Iterable[int], links: Iterable[int]) -> set[DrainTarget]:
        """Expand node and link holders to the same leaves as a static drain."""
        expanded: set[DrainTarget] = {
            ("nodes", row, -1) for row in self._leaves(list(nodes), self.node_members)
        }
        expanded.update(
            ("links", row, end)
            for row in self._leaves(list(links), self.link_members)
            if self.model.links.column("forwards").value_at(row)
            for end in self.topology.rows(row)
        )
        return expanded

    def expand(self, name: str, kind: Target, target: int | DirectedFailure) -> ExpandedTask:
        expanded: set[DrainTarget] = set()
        if isinstance(target, DirectedFailure):
            edge = target.selected
            target_name = self._wire_name(edge.link, int(edge.from_))
            expanded.update(("links", wire.link, wire.from_) for wire in target.wires)
        else:
            table = self.tables[kind]
            target_name = self._wire_name(target) if kind == "links" else table.addresses[target]
            roots: list[int] = [target] if kind == "nodes" else []
            links = [target] if kind == "links" else []
            if kind == "domains":
                roots = list(map(int, table.relation("contains_nodes").targets_at(target)))
                links = list(map(int, table.relation("contains_links").targets_at(target)))
            expanded = self.targets(roots, links)
        return (name, kind, target_name), frozenset(expanded)

    @cached_property
    def _open_r(self) -> bool:
        # Open/R charges the destination on its last link, once. Both
        # protocol profiles require a single domain covering every router.
        domains = routing_mask(self.model.domains).nonzero()[0]
        if len(domains) != 1:
            return False
        forwarding = self.model.domains.column("forwarding")
        domain = int(domains[0])
        if forwarding.state[domain] != State.STATED:
            return False
        policy = cast(Mapping[str, RecordValue], forwarding.value_at(domain))
        return policy.get("routing") == "open_r" or policy.get("igp") == "open_r"

    def _between_ases(self, link: int) -> bool:
        from ._time_facts import required_fact

        a, b = (required_fact(self.model, self.model.nodes, row, "asn") for row in self.topology.rows(link))
        return a != b

    def _targets(self, nodes: set[int], edges: set[Edge]) -> ActionTargets:
        links = {
            row
            for row, node in edges
            if (row, next(end for end in self.topology.rows(row) if end != node)) in edges
        }
        return ActionTargets(
            tuple(sorted(nodes)),
            tuple(sorted(links)),
            tuple(sorted(edge for edge in edges if edge[0] not in links)),
        )

    def state(
        self,
        tasks: tuple[tuple[ExpandedTask, Drain | None], ...],
        *,
        reactions: tuple[tuple[ExpandedTask, Drain | None], ...] = (),
    ) -> PlanState:
        """Join the drains of tasks and of automation. A task that is down now is listed without a drain."""
        if not tasks and not reactions:
            return BASE
        hard: set[DrainTarget] = set()
        soft: set[DrainTarget] = set()
        for (_, targets), drain in (*tasks, *reactions):
            if drain is not None:
                (hard if drain == "hard" else soft).update(targets)
        soft.difference_update(hard)
        soft_nodes: set[int] = set()
        soft_edges: set[Edge] = set()
        hard_nodes: set[int] = set()
        hard_edges: set[Edge] = set()
        last: set[Edge] = set()
        last_nodes: set[int] = set()
        hike: dict[Edge, list[tuple[int, DrainTarget]]] = defaultdict(list)
        prefixes: list[tuple[int, int]] = []
        prepends: list[tuple[int, int]] = []
        link_prepends: list[tuple[int, int, int]] = []
        for action, selected in (("hard", hard), ("soft", soft)):
            drain = cast(Drain, action)
            for target in sorted(selected):
                kind, row, sender = target
                key = drain, target
                if key not in self.policies:
                    self.policies[key] = drain_policy(
                        self.model, kind, row, drain, from_=sender if kind == "links" else None
                    )
                policy = self.policies[key]
                if drain == "hard":
                    if kind == "nodes":
                        hard_nodes.add(row)
                    else:
                        hard_edges.add((row, sender))
                    continue
                if kind == "nodes":
                    soft_nodes.add(row)
                    directions = [(wire, row) for wire in self.outgoing.get(row, ())]
                else:
                    soft_edges.add((row, sender))
                    directions = [(row, sender)]
                if policy == "last_resort":
                    last.update(directions)
                    if kind == "nodes":
                        last_nodes.add(row)
                else:
                    assert isinstance(policy, Mapping)
                    if (copies := cast(int | None, policy.get("as_path_prepend"))) is not None:
                        # Only the links inside an AS have an IGP metric to raise.
                        directions = [edge for edge in directions if not self._between_ases(edge[0])]
                        if kind == "nodes":
                            prepends.append((row, copies))
                        elif not directions:
                            a, b = self.topology.rows(row)
                            link_prepends.append((row, b if sender == a else a, copies))
                        if "metric" not in policy:
                            continue
                    amount = cast(int, policy["metric"])
                    if kind == "nodes" and not self._open_r:
                        if amount >= 2**62:
                            node = self.model.nodes.addresses[row]
                            raise refuse(
                                "engine-refused",
                                f"metrics: {node} has prefix metric {amount} after drain; "
                                "write a metric below 2**62",
                                self.model.place(int(self.model.nodes.column("address").place[row])),
                                elements=(node,),
                            )
                        prefixes.append((row, amount))
                    for edge in directions:
                        hike[edge].append((amount, target))
        metrics: list[tuple[int, int, int]] = []
        column = self.model.links.effective("metric").value
        for (row, node), increments in sorted(hike.items()):
            a, b = self.topology.rows(row)
            ends = self.model.nodes.addresses[a], self.model.nodes.addresses[b]
            left, right = pair(column.value_at(row), ends)
            new = int(left if node == a else right) + sum(amount for amount, _ in increments)
            if not 1 <= new < 2**62:
                wire = self.model.links.identity(row)
                sender_name = self.model.nodes.addresses[node]
                causes = tuple(
                    self.model.nodes.addresses[target]
                    if kind == "nodes"
                    else f"{self.model.links.identity(target)} from {self.model.nodes.addresses[sender]}"
                    for _, (kind, target, sender) in increments
                )
                raise refuse(
                    "engine-refused",
                    f"metrics: {wire} from {sender_name} has metric {new} after drains "
                    f"{', '.join(causes)}; write a metric below 2**62",
                    self.model.place(int(self.model.links.column("address").place[row])),
                    elements=(wire, sender_name, *causes),
                )
            metrics.append((row, node, new))
        return PlanState(
            tasks=tuple(sorted((task for (task, _), _ in tasks), key=task_order)),
            exclude=self._targets(hard_nodes, hard_edges),
            metric=tuple(metrics),
            prefix_metric=tuple(prefixes),
            last_resort=self._targets(last_nodes, last),
            soft=self._targets(soft_nodes, soft_edges),
            as_path_prepend=tuple(prepends),
            link_as_path_prepend=tuple(sorted(link_prepends)),
        )
