"""Resolve maintenance tasks, allowed sets and case actions."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from functools import cached_property
from itertools import product
from math import prod
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, NamedTuple, cast

import numpy as np

from ._columns import NumericColumn, ReferenceColumn, State, ValueColumn
from ._grammar import address_order
from ._integer_text import model_number
from ._layout import Layout, Population, RowsFill
from ._link_directions import DirectedFailure, LinkDirections, SelectedDirections, pair
from ._projections import placed_entry
from ._records import Entry, Number, Place, RecordValue, Refusal, Refused, refuse
from ._routing import drain_policy, routing_mask
from ._sections import member_selection
from ._tables import LinkTable, Table

if TYPE_CHECKING:
    from ._consequences import Consequences, Picked
    from ._model import Model

Drain = Literal["soft", "hard"]
Target = Literal["nodes", "links", "physical", "domains"]
WireIdentity = str | Mapping[str, str | tuple[str, str]]
TaskIdentity = tuple[str, Target, WireIdentity]
PhaseEffect = Literal["soft", "hard", "down"]
# A task in a static state. A plan whose phases differ also says which effect holds.
StateTask = TaskIdentity | tuple[str, Target, WireIdentity, PhaseEffect]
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
    """A plan's phases and targets. A plan without `select` has no kind and works for campaigns alone."""

    kind: Target | None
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
    `down` holds the causes of the tasks that have taken their elements down.
    """

    tasks: tuple[StateTask, ...] = ()
    exclude: ActionTargets = ActionTargets()
    metric: tuple[tuple[int, int, int], ...] = ()
    prefix_metric: tuple[tuple[int, int], ...] = ()
    last_resort: ActionTargets = ActionTargets()
    soft: ActionTargets = ActionTargets()
    as_path_prepend: tuple[tuple[int, int], ...] = ()
    link_as_path_prepend: tuple[tuple[int, int, int], ...] = ()
    down: tuple[Picked, ...] = ()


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
                written = _plan_phases(table, row, group, name)
                phases = read_phases(
                    cast(RecordValue, table.column("phases").value_at(row)), written, "Maintenance plan", name
                )
                if "select" not in group.body:
                    plans[row] = MaintenancePlan(None, phases, ())
                    continue
                kind, body = _plan_selection(group)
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


def _plan_phases(table: Table, row: int, group: Population, name: str) -> Entry:
    """The phases as the plan or a rule wrote them."""
    column = table.get_column("phases")
    written = placed_entry(column, row) if isinstance(column, ValueColumn) else None
    if written is None:
        raise refuse(
            "presence",
            f"Maintenance record {name!r} must state phases, for example [{{drain: soft}}], "
            "or [] for work that takes nothing out of service",
            group.entry.place,
            elements=(name,),
        )
    return written


def _plan_selection(group: Population) -> tuple[Target, dict[str, Entry]]:
    select = group.body["select"]
    assert isinstance(select.value, dict)
    body = select.value
    kinds = body.keys() & {"nodes", "links", "physical", "domains"}
    if len(kinds) != 1:
        raise refuse("presence", "Select one of nodes, links, physical or domains for work", select.place)
    kind = cast(Target, next(iter(kinds)))
    if "from" in body and kind != "links":
        raise refuse("wrong-kind", "Write from only with a selection of links", body["from"].place)
    return kind, body


def _ceiling(question: str, place: Place) -> Refused:
    return refuse(
        "not-implemented",
        f"Question {question!r} takes more than one million maintenance states. "
        "Write a lower max_unavailable on a domain or select each task alone with {plan: {any: 1}}",
        place,
        elements=(question,),
    )


def plan_rows(
    model: Model, value: RecordValue, place: Place, *, statement: Entry | None = None
) -> tuple[int, ...]:
    """The plans that a list or a map of their names gives, in address order."""
    names = tuple(cast(Mapping[str, object] | tuple[str, ...], value))
    return named_rows(model, model.maintenance, names, place, statement=statement)


def named_rows(
    model: Model, table: Table, names: tuple[str, ...], place: Place, *, statement: Entry | None = None
) -> tuple[int, ...]:
    """The records of a table that names give, each once and in address order. A name can take a family."""
    label = {"maintenance": "maintenance record", "campaigns": "campaign", "health": "health policy"}[
        table.kind
    ]
    operands = None if statement is None else statement.value
    rows: dict[int, Place] = {}
    for index, name in enumerate(names):
        site = place
        if isinstance(operands, tuple) and index < len(operands):
            site = operands[index].place
        elif statement is not None and isinstance(operands, dict) and name in operands:
            value = operands[name].place
            site = Place(value.source, value.line, value.column, statement.place.key_path)
        try:
            matches = table.rows((name,))
        except Refused as error:
            places: tuple[Place, ...] = (site,)
            if isinstance(operands, dict):
                # The name is a key, so a variable in its value is not at fault.
                places = model._file_places(places) or places  # pyright: ignore[reportPrivateUsage]
            raise Refused(tuple(replace(issue, places=places) for issue in error.refusals)) from error
        if not len(matches):
            raise refuse(
                "selection-finds-nothing",
                f"{name!r} finds no {label}",
                site,
                elements=(name,),
            )
        for row in map(int, matches):
            if row in rows:
                raise refuse(
                    "stated-twice",
                    f"{label.capitalize()} {table.addresses[row]!r} is named twice. Name it once",
                    *dict.fromkeys((rows[row], site)),
                )
            rows[row] = site
    return tuple(sorted(rows))


def selected_kind(model: Model, row: int, place: Place) -> Target:
    """What the plan selects. A question that names a plan by itself needs the plan to select something."""
    kind = model._maintenance_plans[row].kind  # pyright: ignore[reportPrivateUsage]
    if kind is None:
        name = model.maintenance.addresses[row]
        raise refuse(
            "presence",
            f"Maintenance plan {name!r} has no select. Write it, or name the plan in the via of a campaign",
            place,
            elements=(name,),
        )
    return kind


def _effects(plan: MaintenancePlan) -> tuple[PhaseEffect, ...]:
    """The different effects of a plan's phases, in the order they first hold."""
    return tuple(dict.fromkeys(phase.drain or "down" for phase in plan.phases))


def plan_states(
    model: Model, value: RecordValue | None, question: str, place: Place, *, statement: Entry | None = None
) -> tuple[PlanState, ...]:
    """The states a static question asks about: each task alone, or every set of tasks the limits allow.

    Each task of a state has the effect of one of its phases, and every combination of them is a state.
    """
    if value is None:
        return (BASE,)
    realize = DrainActions(model)
    tasks: list[tuple[ExpandedTask, tuple[PhaseEffect, ...]]] = []
    causes: list[Picked] = []
    for row in plan_rows(model, value, place, statement=statement):
        plan = model._maintenance_plans[row]  # pyright: ignore[reportPrivateUsage]
        name = model.maintenance.addresses[row]
        kind = selected_kind(model, row, place)
        if not (effects := _effects(plan)):
            raise refuse(
                "rule-refused",
                f"Question {question!r}: work of maintenance plan {name!r} takes nothing out of service, "
                "so no state depends on it. Leave the plan out",
                place,
                elements=(question, name),
            )
        for target in plan.targets:
            tasks.append((realize.expand(name, kind, target), effects))
            causes.append(("down", (name, kind, target)))

    # A state lists its tasks by address. Their places are the same in all states, of which there can be many.
    by_address = sorted(range(len(tasks)), key=lambda i: task_order(tasks[i][0].identity))
    place_of = {i: rank for rank, i in enumerate(by_address)}

    def states(subset: tuple[int, ...]) -> Iterator[PlanState]:
        for chosen in product(*(tasks[i][1] for i in subset)):
            state = realize.state(
                tuple(
                    (tasks[i][0], None if effect == "down" else effect)
                    for i, effect in zip(subset, chosen, strict=True)
                )
            )
            effect_of = dict(zip(subset, chosen, strict=True))
            yield replace(
                state,
                tasks=tuple(
                    (*tasks[i][0].identity, effect_of[i]) if len(tasks[i][1]) > 1 else tasks[i][0].identity
                    for i in sorted(subset, key=place_of.__getitem__)
                ),
                down=tuple(causes[i] for i, effect in zip(subset, chosen, strict=True) if effect == "down"),
            )

    if isinstance(value, Mapping):
        return tuple(state for i in range(len(tasks)) for state in states((i,)))
    from ._availability import Census, Elements, Occupancy, Taken, allowed_sets, read_limits
    from ._consequences import Consequences

    consequences = Consequences(model)
    limits = tuple(limit for limit in read_limits(Elements(consequences)) if "maintenance" in limit.counts)
    taken = Taken(consequences, causes)
    census = Census(limit.members for limit in limits)
    everything = census.out(taken.everything())
    binding = {i for i, limit in enumerate(limits) if everything[i] > limit.max_unavailable}
    if taken.free(census, binding, _LIMIT.bit_length()) == _LIMIT.bit_length():
        raise _ceiling(question, place)
    allowed: list[tuple[int, ...]] = []
    count = 0
    for subset in allowed_sets(taken, Occupancy(limits)):
        count += prod(len(tasks[i][1]) for i in subset)
        if count > _LIMIT:
            raise _ceiling(question, place)
        allowed.append(subset)
    allowed.sort(key=lambda subset: (len(subset), subset))
    return tuple(state for subset in allowed for state in states(subset))


DrainTarget = tuple[Literal["nodes", "links"], int, int]


class ExpandedTask(NamedTuple):
    """A task, or a group that automation drains, with what its drain acts on and its physical elements."""

    identity: TaskIdentity
    targets: frozenset[DrainTarget]
    carriers: frozenset[int] = frozenset()


def task_order(identity: StateTask) -> tuple[object, ...]:
    """Order maintenance tasks by plan, kind and target address, the order a plan state lists them in."""
    plan, kind, target = identity[:3]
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
        self._riders: dict[frozenset[int], frozenset[DrainTarget]] = {}

    @staticmethod
    def _leaves(rows: list[int], members: Mapping[int, list[int]]) -> Iterator[int]:
        while rows:
            row = rows.pop()
            if children := members.get(row):
                rows.extend(children)
            else:
                yield row

    def _wire_name(self, row: int, sender: int | None = None) -> WireIdentity:
        reference = self.model.links.reference(row, sender)
        return MappingProxyType(reference) if len(reference) > 1 else self.model.links.addresses[row]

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
        carriers: list[int] = []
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
            carriers = [target] if kind == "physical" else []
            if kind == "domains":
                carriers = list(map(int, table.relation("contains_physical").targets_at(target)))
            if carriers:
                expanded |= self._carried(frozenset(carriers))
        return ExpandedTask((name, kind, target_name), frozenset(expanded), frozenset(carriers))

    @cached_property
    def _consequences(self) -> Consequences:
        from ._consequences import Consequences

        return Consequences(self.model)

    def _carried(self, carriers: frozenset[int]) -> frozenset[DrainTarget]:
        """The nodes and links that are down while these physical elements are."""
        if carriers not in self._riders:
            down, _ = self._consequences.effects(("down", ("", "physical", row)) for row in carriers)
            targets = self.targets(down.nodes, down.links)
            targets.update(("links", row, sender) for row, sender in down.edges)
            self._riders[carriers] = frozenset(targets)
        return self._riders[carriers]

    def _shared(
        self, items: Iterable[tuple[ExpandedTask, Drain | None]]
    ) -> tuple[frozenset[DrainTarget], frozenset[DrainTarget]]:
        """What work on several physical elements takes together, to drain hard and to drain softly.

        A link that would fall with elements that are down or drained hard is drained hard. One that needs a
        softly drained element too is drained softly.
        """
        groups: dict[Drain | None, set[int]] = {None: set(), "hard": set(), "soft": set()}
        parts = 0
        for task, drain in items:
            groups[drain].update(task.carriers)
            parts += bool(task.carriers)
        if parts < 2 or not groups["hard"] | groups["soft"]:
            return frozenset(), frozenset()
        down = frozenset(groups[None])
        gone = down | groups["hard"]
        fallen, hard, both = map(self._carried, (down, gone, gone | groups["soft"]))
        return hard - fallen, both - hard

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
        hard, soft = map(set[DrainTarget], self._shared((*tasks, *reactions)))
        for task, drain in (*tasks, *reactions):
            if drain is not None:
                (hard if drain == "hard" else soft).update(task.targets)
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
            tasks=tuple(sorted((task.identity for task, _ in tasks), key=task_order)),
            exclude=self._targets(hard_nodes, hard_edges),
            metric=tuple(metrics),
            prefix_metric=tuple(prefixes),
            last_resort=self._targets(last_nodes, last),
            soft=self._targets(soft_nodes, soft_edges),
            as_path_prepend=tuple(prepends),
            link_as_path_prepend=tuple(sorted(link_prepends)),
        )
