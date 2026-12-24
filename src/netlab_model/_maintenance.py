"""Resolve maintenance tasks, allowed sets and case actions."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from functools import cached_property
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, cast

import numpy as np

from ._columns import NumericColumn, ReferenceColumn, State
from ._grammar import address_order, physical_drain_refusal
from ._layout import Layout, Population, RowsFill
from ._link_directions import DirectedFailure, LinkDirections, SelectedDirections, pair
from ._records import Entry, Place, RecordValue, Refusal, Refused, model_value_key, refuse
from ._routing import drain_policy, routing_mask
from ._sections import member_selection
from ._tables import LinkTable, Table
from ._traffic import group_label_reader

if TYPE_CHECKING:
    from ._model import Model

Drain = Literal["soft", "hard"]
Target = Literal["nodes", "links", "domains"]
WireIdentity = str | Mapping[str, str | tuple[str, str]]
TaskIdentity = tuple[str, Target, WireIdentity]
Edge = tuple[int, int]

_LIMIT = 1_000_000


@dataclass(frozen=True, slots=True)
class MaintenancePlan:
    kind: Target
    drain: Drain
    targets: tuple[int | DirectedFailure, ...]
    limits: tuple[tuple[str, int, Place], ...]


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
                kind, body, drain = _plan_fields(group, table.addresses[row])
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
                limits: list[tuple[str, int, Place]] = []
                written = group.body.get("limits")
                if written is not None:
                    values = cast(tuple[Mapping[str, RecordValue], ...], table.column("limits").value_at(row))
                    assert isinstance(written.value, tuple)
                    for item, value in zip(written.value, values, strict=True):
                        assert isinstance(item.value, dict)
                        limits.append(
                            (
                                cast(str, value["group_by"]),
                                cast(int, value["per_group"]),
                                item.value["group_by"].place,
                            )
                        )
                plans[row] = MaintenancePlan(kind, drain, targets, tuple(limits))
            except Refused as error:
                refusals.extend(error.refusals)
    return MappingProxyType(plans)


def _plan_fields(group: Population, name: str) -> tuple[Target, dict[str, Entry], Drain]:
    select, drain = (group.body.get(key) for key in ("select", "drain"))
    if select is None or drain is None:
        missing = "select" if select is None else "drain"
        raise refuse("presence", f"Maintenance record {name!r} must state {missing}", group.entry.place)
    assert isinstance(select.value, dict)
    body = select.value
    kinds = body.keys() & {"nodes", "links", "domains"}
    if len(kinds) != 1:
        raise refuse("presence", "Select one of nodes, links or domains for maintenance", select.place)
    kind = cast(Target, next(iter(kinds)))
    if "from" in body and kind != "links":
        raise refuse("wrong-kind", "Write from only with a selection of links", body["from"].place)
    return kind, body, cast(Drain, drain.value)


def _selections(
    groups: list[tuple[tuple[int, int], ...]],
    lone: bool,
) -> Iterator[tuple[int, ...]]:
    if lone:
        yield from ((i,) for i in range(len(groups)))
        return
    yield ()
    counts: Counter[int] = Counter()
    stack: list[int] = []
    i = 0
    while i < len(groups) or stack:
        if i == len(groups):
            i = stack.pop()
            for group, _ in groups[i]:
                counts[group] -= 1
        elif all(counts[group] < cap for group, cap in groups[i]):
            stack.append(i)
            for group, _ in groups[i]:
                counts[group] += 1
            yield tuple(stack)
        i += 1


def _ceiling(question: str, place: Place) -> Refused:
    return refuse(
        "release-1",
        f"Question {question!r} takes more than one million maintenance states. "
        "Write tighter limits or select each task alone with {plan: {any: 1}}",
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


def plan_limits(model: Model, plan: MaintenancePlan) -> tuple[tuple[int, tuple[int, ...]], ...]:
    """Resolve the group labels only when the question reads the concurrency limits."""
    tables = model.tables()
    target_table = tables[plan.kind]
    groups: list[tuple[int, tuple[int, ...]]] = []
    for path, cap, place in plan.limits:
        label = group_label_reader(tables, path, place, plan.kind, allow_absent=True)
        buckets: dict[object, int] = {}
        indices: list[int] = []
        missing: list[str] = []
        for target in plan.targets:
            index = target if isinstance(target, int) else target.selected.link
            found = label(index)
            if found is None:
                missing.append(
                    target_table.identity(index)
                    if isinstance(target_table, LinkTable)
                    else target_table.addresses[index]
                )
            else:
                indices.append(buckets.setdefault(model_value_key(found), len(buckets)))
        if missing:
            raise refuse(
                "missing-fact",
                f"Write {path} on maintenance tasks {', '.join(missing)}",
                place,
                elements=tuple(missing),
            )
        groups.append((cap, tuple(indices)))
    return tuple(groups)


def plan_states(
    model: Model, value: RecordValue | None, question: str, place: Place, *, statement: Entry | None = None
) -> tuple[PlanState, ...]:
    if value is None:
        return (BASE,)
    lone = isinstance(value, Mapping)
    tasks: list[tuple[str, MaintenancePlan, int | DirectedFailure]] = []
    groups: list[tuple[tuple[int, int], ...]] = []
    offset = 0
    for row in plan_rows(model, value, place, statement=statement):
        plan = model._maintenance_plans[row]  # pyright: ignore[reportPrivateUsage]
        name = model.maintenance.addresses[row]
        block: list[list[tuple[int, int]]] = [[] for _ in plan.targets]
        for cap, buckets in () if lone else plan_limits(model, plan):
            sizes = Counter(buckets)
            for i, bucket in enumerate(buckets):
                if sizes[bucket] > cap:
                    block[i].append((offset + bucket, cap))
            offset += max(buckets) + 1
        groups.extend(tuple(item) for item in block)
        tasks.extend((name, plan, target) for target in plan.targets)
    if not lone and sum(not group for group in groups) >= _LIMIT.bit_length():
        raise _ceiling(question, place)
    allowed: list[tuple[int, ...]] = []
    for subset in _selections(groups, lone):
        if len(allowed) == _LIMIT:
            raise _ceiling(question, place)
        allowed.append(subset)
    allowed.sort(key=lambda subset: (len(subset), subset))
    realize = DrainActions(model)
    expanded = tuple(realize.task(name, plan, target) for name, plan, target in tasks)
    return tuple(realize.state(tuple(expanded[i] for i in subset)) for subset in allowed)


DrainTarget = tuple[Literal["nodes", "links"], int, int]
ExpandedTask = tuple[TaskIdentity, Drain, frozenset[DrainTarget]]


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

    def task(self, name: str, plan: MaintenancePlan, target: int | DirectedFailure) -> ExpandedTask:
        kind = plan.kind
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
        return (name, kind, target_name), plan.drain, frozenset(expanded)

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
        tasks: tuple[ExpandedTask, ...],
        *,
        mitigation: Iterable[DrainTarget] = (),
    ) -> PlanState:
        hard = set(mitigation)
        if not tasks and not hard:
            return BASE
        soft: set[DrainTarget] = set()
        for _, drain, targets in tasks:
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
            tasks=tuple(sorted((task for task, _, _ in tasks), key=task_order)),
            exclude=self._targets(hard_nodes, hard_edges),
            metric=tuple(metrics),
            prefix_metric=tuple(prefixes),
            last_resort=self._targets(last_nodes, last),
            soft=self._targets(soft_nodes, soft_edges),
            as_path_prepend=tuple(prepends),
            link_as_path_prepend=tuple(sorted(link_prepends)),
        )
