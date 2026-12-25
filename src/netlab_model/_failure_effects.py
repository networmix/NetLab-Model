"""Resolve individual causes against the same failure plans and network as answers."""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from functools import cached_property
from typing import cast

from ._answers import _ELEMENT, _element, _encode, _Projector  # pyright: ignore[reportPrivateUsage]
from ._answers_schema import Object
from ._columns import Ints, NumericColumn, ReferenceColumn
from ._consequences import MEMBER_KINDS, Picked, SharedFailure
from ._failures import FailureEffect
from ._grammar import address_order
from ._link_directions import DirectedFailure, LinkDirections, SelectedDirections, pair
from ._model import Model
from ._records import Entry, Number, Place, Refused
from ._result_outputs import case_index
from ._studies import StudyPlan, StudySet, _chosen, check_pools, plans  # pyright: ignore[reportPrivateUsage]

_Loss = tuple[Fraction, Fraction]
_Link = tuple[str, str, str, Fraction, Fraction]
_ONE = Fraction(1)
_FULL = (_ONE, _ONE)
_PLACE = Place("<failure cause>")


@dataclass(frozen=True, slots=True)
class FailureAction:
    """What a cause takes from the network, by the addresses of whole elements.

    Actions are equal if `effect`, `nodes` and `links` are, also between models. `node_rows` and `wire_rows`
    are rows of the model they were read from. `resolved` is false for a cause that the model refuses on its
    own.
    """

    effect: FailureEffect
    nodes: tuple[str, ...]
    links: tuple[_Link, ...]
    node_rows: tuple[int, ...] = field(compare=False)
    wire_rows: tuple[tuple[int, Fraction, Fraction], ...] = field(compare=False)
    resolved: bool = field(default=True, compare=False)


@dataclass(frozen=True, slots=True)
class FailureChoice:
    """A cause as an answer writes it, the table row of its element, and what the cause does on its own."""

    cause: Object
    section: str
    row: int
    action: FailureAction


def _whole(
    leaves: dict[int, _Loss],
    parents: Ints,
    children: Mapping[int, Sequence[int]],
    directions: LinkDirections | None = None,
) -> dict[int, _Loss]:
    """Put a holder in place of its members where all of them lose the same shares, from the leaves up."""
    pending = {parent for child in leaves if (parent := int(parents[child])) >= 0}
    while pending:
        parent = pending.pop()
        siblings = children[parent]
        if len(siblings) > len(leaves):
            continue
        common = None
        for child in siblings:
            loss = leaves.get(child)
            if loss is None:
                break
            if directions is not None and loss[0] != loss[1]:
                try:
                    if directions.align(parent, child, _PLACE):
                        loss = loss[1], loss[0]
                except Refused:
                    break
            if common is not None and common != loss:
                break
            common = loss
        else:
            assert common is not None
            for child in siblings:
                del leaves[child]
            leaves[parent] = common
            if (above := int(parents[parent])) >= 0:
                pending.add(above)
    return leaves


def _rules(plan: StudyPlan) -> Iterator[tuple[StudySet, FailureEffect]]:
    """Yield each set of the plan's modes with its effect once, though several modes can name it."""
    seen: set[tuple[str, FailureEffect]] = set()
    for mode in plan.modes:
        if mode.weight == 0:
            continue
        for item in mode.sets:
            effect = item.pick.effect or mode.effect
            if (item.name, effect) not in seen:
                seen.add((item.name, effect))
                yield item, effect


class FailureEffects:
    """What the causes of a model's studies do. Create one for a model and reuse it."""

    def __init__(self, model: Model) -> None:
        self._model = model
        self._view = _Projector(model)
        self._records = model._failure_records  # pyright: ignore[reportPrivateUsage]
        self._actions: dict[tuple[FailureEffect, tuple[int, ...]], FailureAction] = {}
        self._sets: dict[tuple[str, FailureEffect, bool], list[tuple[FailureAction, list[int]]]] = {}

    def ends(self, row: int) -> tuple[int, int]:
        """Return the node rows of a link's `end_a` and `end_b`."""
        return self._view.topology.rows(row)

    def capacities(self, row: int) -> tuple[Number, Number]:
        """Return the effective capacities of a link from `end_a` and from `end_b`."""
        value = self._model.links.effective("capacity").value.value_at(row)
        return pair(value, self._view.topology.names(row))

    def expands(self, study: str | None) -> bool:
        """Whether the policy also fails the domains that a failed element is a direct member of."""
        if study is None:
            return False
        try:
            rows = self._model.failures.rows(study)
        except Refused:
            return False
        policy = self._records.policies.get(int(rows[0])) if len(rows) == 1 else None
        return policy is not None and policy.expand_groups

    def shared(self, elements: Iterable[tuple[str, int]], *, expand_groups: bool = False) -> SharedFailure:
        """What fails when these elements, pairs of a section and a row, fail at the same time.

        Ask with all of them at once: a holder can lose its last carrier only to several failures together.
        """
        tables = self._model.tables()
        members: list[tuple[str, int]] = []
        for kind, row in elements:
            if kind not in MEMBER_KINDS:
                raise ValueError(f"No {kind} can fail, only {', '.join(MEMBER_KINDS)}")
            number = case_index(row, f"row of {kind}")
            if not 0 <= number < len(tables[kind]):
                raise ValueError(f"no row of {kind} {row!r}")
            members.append((kind, number))
        return self._view.consequences.shared(members, expand_groups)

    @cached_property
    def _directions(self) -> SelectedDirections:
        return SelectedDirections(self._model.links, self._model.nodes)

    def _target(self, raw: Mapping[str, object]) -> tuple[str, int | DirectedFailure] | None:
        for section, key in _ELEMENT.items():
            if len(raw) == 1 and key in raw and isinstance(address := raw[key], str):
                # Answer addresses are literals. Avoid building a selector index for all physical rows.
                names = self._model.tables()[section].addresses
                name = address.removeprefix("/")
                row = bisect_left(names, address_order(name), key=address_order)
                if row < len(names) and names[row] == name:
                    return section, row
                return None
        if "link" not in raw:
            return None
        element = _element(self._view, raw)
        name = element["link"]
        links = self._model.links
        if "ends" in element:
            rows = links.link_rows([(name, *element["ends"])])
        elif "to" in element:
            rows = links.link_rows([(name, element["from"], element["to"])])
        else:
            rows = links.rows(name)
        if len(rows) != 1:
            return None
        row = int(rows[0])
        if "from" in element:
            sender = element["from"]
            return "links", self._directions.resolve(rows, Entry(sender, _PLACE), sender)[row]
        return "links", row

    def resolve(self, cause: Mapping[str, object], *, expand_groups: bool = False) -> FailureChoice | None:
        """Return what a cause from an answer does on its own, or None if the model has no such element.

        A cause that the model refuses on its own has an empty action with `resolved` false.
        """
        failure, effect, raw = cause.get("failure"), cause.get("effect"), cause.get("element")
        if not isinstance(failure, str) or effect not in ("down", "drop") or not isinstance(raw, Mapping):
            return None
        try:
            target = self._target(cast(Mapping[str, object], raw))
        except ValueError:
            return None
        if target is None:
            return None
        section, selected = target
        picked: Picked = effect, (failure, section, selected)
        return self._choice(picked, self._action(picked, expand_groups))

    def _choice(self, picked: Picked, action: FailureAction) -> FailureChoice:
        _, (_, section, target) = picked
        row = target if isinstance(target, int) else target.selected.link
        cause = self._view.cause(picked)
        if "ends" in cause["element"]:
            # The ends of a link are a tuple here and a list in an answers document.
            cause = cast(Object, _encode(cause))
        return FailureChoice(cause, section, row, action)

    def choices(
        self,
        question: str,
        study: str | None,
        *,
        like: Mapping[str, object] | None = None,
        include_zero: bool = False,
    ) -> Iterator[FailureChoice]:
        """Yield each cause that a study can pick, once.

        `like` keeps the causes of the same failure rule with the same effect and an equal action.
        `include_zero` adds the elements that have no chance to be picked. Modes of zero weight stay out.
        """
        try:
            rows = self._model.questions.rows(question)
        except Refused:
            return
        if len(rows) != 1:
            return
        studies = plans(self._model.failures, self._records, "questions", int(rows[0]))
        check_pools(studies)
        plan = next((p for p in studies if p.name == study), None)
        if plan is None:
            return
        match = self.resolve(like, expand_groups=plan.expand_groups) if like is not None else None
        if like is not None and match is None:
            return
        for item, effect in _rules(plan):
            if not include_zero and item.pick.amount == 0:
                continue
            weights = None if include_zero else item.pick.weights or item.pick.chances
            if match and (match.cause["failure"] != item.name or match.action.effect != effect):
                continue
            for action, positions in self._population(item, effect, plan.expand_groups):
                if match and match.action != action:
                    continue
                eligible = positions if weights is None else (i for i in positions if weights[i] > 0)
                for picked in _chosen(item, eligible, effect):
                    choice = self._choice(picked, action)
                    if match and not action.nodes and not action.links and choice.cause != match.cause:
                        continue
                    yield choice

    def _population(
        self, item: StudySet, effect: FailureEffect, expand: bool
    ) -> list[tuple[FailureAction, list[int]]]:
        key = item.name, effect, expand
        if key not in self._sets:
            pick = item.pick
            index = (
                self._view.consequences.physical_index() if pick.kind == "physical" and not expand else None
            )
            positions: dict[int | tuple[int, ...], list[int]] = defaultdict(list)
            for i, row in enumerate(pick.pool):
                positions[index.root_key(int(row)) if index else i].append(i)
            result: list[tuple[FailureAction, list[int]]] = []
            for members in positions.values():
                representative = next(_chosen(item, (members[0],), effect))
                result.append((self._action(representative, expand), members))
            self._sets[key] = result
        return self._sets[key]

    def _action(self, picked: Picked, expand: bool) -> FailureAction:
        effect, (_, section, target) = picked
        if section == "physical" and not expand and isinstance(target, int):
            key = self._view.consequences.physical_index().root_key(target)
            if isinstance(key, tuple):
                if (effect, key) not in self._actions:
                    self._actions[effect, key] = self._resolve(picked, expand)
                return self._actions[effect, key]
        return self._resolve(picked, expand)

    @cached_property
    def _node_parents(self) -> Ints:
        return cast(ReferenceColumn, self._model.nodes.column("holder")).targets

    @cached_property
    def _wire_parents(self) -> Ints:
        return cast(NumericColumn, self._model.links.column("held_by")).ints

    @cached_property
    def _forwarding_children(self) -> dict[int, tuple[int, ...]]:
        active: dict[int, set[int]] = defaultdict(set)
        consequences = self._view.consequences
        for holder, children in consequences.held_links.items():
            for child in children:
                if consequences.forwards[child]:
                    parent = holder
                    while parent >= 0 and child not in active[parent]:
                        active[parent].add(child)
                        child, parent = parent, int(self._wire_parents[parent])
        return {holder: tuple(rows) for holder, rows in active.items()}

    def _resolve(self, picked: Picked, expand: bool) -> FailureAction:
        effect = picked[0]
        consequences = self._view.consequences
        try:
            case = consequences.resolve((picked,), expand)
        except Refused:
            # A partial drop can be valid together with a failure that takes the rest down.
            return FailureAction(effect, (), (), (), (), resolved=False)
        if effect == "down":
            nodes, full, edges = case.nodes, case.links, case.edges
        else:
            nodes, full, edges = case.drop_nodes, case.drop_links, case.drop_edges
        wires = consequences.forwarding_links(full)
        affected = {wire: _FULL for wire in wires}
        losses: dict[int, int] = defaultdict(int)
        for wire, _, count in case.circuits:
            if consequences.forwards[wire]:
                losses[wire] += count
        for wire, count in losses.items():
            share = Fraction(count, sum(group.count for group in self._model.links.circuit_carriers(wire)))
            affected[wire] = share, share
        for wire, sender in edges:
            if wire not in wires:
                left, right = affected.get(wire, (Fraction(), Fraction()))
                affected[wire] = (_ONE, right) if sender == self.ends(wire)[0] else (left, _ONE)

        devices = _whole(
            {row: _FULL for row in nodes if row not in consequences.children},
            self._node_parents,
            consequences.children,
        )
        wire_rows = tuple((row, *loss) for row, loss in sorted(affected.items()))
        topology = self._view.topology
        held = _whole(affected, self._wire_parents, self._forwarding_children, topology)
        links: list[_Link] = []
        for row, loss in held.items():
            a, b = topology.names(row)
            rates = loss if a <= b else (loss[1], loss[0])
            links.append((self._model.links.addresses[row], min(a, b), max(a, b), *rates))
        names = tuple(sorted(self._model.nodes.addresses[row] for row in devices))
        return FailureAction(effect, names, tuple(sorted(links)), nodes, wire_rows)
