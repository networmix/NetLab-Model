"""Read health policies, and find the broken bounds and the used places in a state of the network."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import TYPE_CHECKING, Literal, cast

from ._availability import (
    AvailabilityLimit,
    Census,
    Elements,
    Leaf,
    Leaves,
    Source,
    at_least,
    out_of_service,
    read_limits,
)
from ._columns import NumericColumn, State, ValueColumn
from ._consequences import CauseRow, Consequences, Effect, Picked
from ._grammar import KINDS
from ._integer_text import model_number
from ._maintenance import DrainActions, Phase, Target, TaskIdentity, read_phases
from ._projections import placed_entry
from ._question_reading import written_field
from ._records import Entry, Index, Number, Place, RecordValue, Refusal, Refused, refuse
from ._selection import select_entry
from ._tables import Table
from ._time_facts import element_name, fact_place
from ._traffic import group_label_reader
from ._values import RankValue, name_rank, rank_value

if TYPE_CHECKING:
    from ._model import Model

BoundName = Literal["min_up", "min_passing"]
Rank = tuple[RankValue | None, ...]

_BOUNDS: tuple[BoundName, ...] = ("min_up", "min_passing")
_GROUPS: tuple[Target, ...] = ("nodes", "links", "domains")
_COUNTED: tuple[Source, ...] = ("failures", "maintenance")


@dataclass(frozen=True, slots=True)
class HealthBound:
    """At least `limit` of the members must be up, or up and passing traffic."""

    name: BoundName
    index: int
    limit: int
    members: tuple[Leaves, ...]


@dataclass(frozen=True, slots=True)
class HealthGroup:
    """One element that a policy judges and drains. `policy` is the policy's position in the request."""

    identity: TaskIdentity
    rank: Rank
    policy: int
    model: str | None = dataclass_field(default=None, compare=False, repr=False)
    cause: CauseRow | None = dataclass_field(default=None, compare=False, repr=False)
    bounds: tuple[HealthBound, ...] = dataclass_field(default=(), compare=False, repr=False)


@dataclass(frozen=True, slots=True)
class HealthPolicy:
    """When automation drains a group. `groups` and `respect` are positions in the request's tuples."""

    name: str
    groups: tuple[int, ...]
    for_time: Number
    hold: Number
    phases: tuple[Phase, ...]
    respect: tuple[int, ...]
    counts: frozenset[Source] = dataclass_field(default=frozenset(_COUNTED), compare=False, repr=False)


@dataclass(frozen=True, slots=True)
class Breach:
    """A broken bound: its place in the written list, the members it found and the members it needs."""

    bound: BoundName
    index: int
    value: int
    limit: int


def rank_reader(
    model: Model, table: Table, row: int, kind: str
) -> tuple[Callable[[int], RecordValue | None], ...]:
    """Readers of what `order` names on elements of `kind`: a field, or `name` for the address."""
    paths = cast(tuple[str, ...], written_field(table, row, "order") or ())
    elements = model.tables()[kind]

    def reader(index: int, path: str) -> Callable[[int], RecordValue | None]:
        if path == "name":
            return lambda element: name_rank(elements.addresses[element], element_name(elements, element))
        site = fact_place(model, table, row, "order", (Index(index),))
        return group_label_reader(model.tables(), path, site, kind, option="order", allow_absent=True)

    return tuple(reader(index, path) for index, path in enumerate(paths))


class BoundReader:
    """Read the bounds that `require` of a table's records puts on the members of an element."""

    def __init__(self, elements: Elements, table: Table, label: str) -> None:
        self.model = elements.model
        self.elements = elements
        self.table = table
        self.label = label

    def bounds(
        self, row: int, name: str, kind: Target, rows: tuple[int, ...]
    ) -> dict[int, tuple[HealthBound, ...]]:
        """The bounds of each element under `require` of one record."""
        table = self.table
        found: dict[int, list[HealthBound]] = {target: [] for target in rows}
        require = written_field(table, row, "require")
        if not require:
            raise refuse(
                "presence",
                f"{self.label} {name!r} must state min_up or min_passing in require",
                fact_place(self.model, table, row, "require"),
                elements=(name,),
            )
        written = cast(dict[str, Entry], written_statement(table, row, "require").value)
        for bound in _BOUNDS:
            if bound not in written:
                continue
            value = written[bound]
            if not isinstance(value.value, tuple):
                for target in rows:
                    members = self.elements.members(kind, target)
                    found[target].append(self._bound(name, bound, 0, value, members, kind, target))
                continue
            for index, item in enumerate(value.value):
                body = cast(dict[str, Entry], item.value)
                chosen = self._chosen(name, kind, rows, body, item.place)
                for target in rows:
                    found[target].append(
                        self._bound(name, bound, index, body["limit"], chosen[target], kind, target)
                    )
        return {target: tuple(bounds) for target, bounds in found.items()}

    def _bound(
        self,
        owner: str,
        bound: BoundName,
        index: int,
        limit: Entry,
        members: tuple[Leaves, ...],
        kind: Target,
        target: int,
    ) -> HealthBound:
        need = at_least(cast(int | str, limit.value), len(members))
        if need > len(members) or not members:
            group = self.model.tables()[kind].addresses[target]
            raise refuse(
                "range" if members else "selection-finds-nothing",
                f"{self.label} {owner!r}: {bound} asks for {limit.value} members of {group!r}, "
                f"which has {len(members)}",
                limit.place,
                elements=(owner, group),
            )
        return HealthBound(bound, index, need, members)

    def _chosen(
        self, name: str, kind: Target, rows: tuple[int, ...], body: dict[str, Entry], place: Place
    ) -> dict[int, tuple[Leaves, ...]]:
        """The members a bound selects in each group.

        A selection of a node's or link's own kind starts inside it, and any other reads as elsewhere and
        keeps what the group contains.
        """
        wanted = sorted(body.keys() & set(KINDS))
        if len(wanted) != 1:
            raise refuse(
                "presence",
                f"{self.label} {name!r}: a bound's selection names one of nodes, links, physical or domains",
                place,
                elements=(name,),
            )
        (section,) = wanted
        selector = Entry({key: value for key, value in body.items() if key != "limit"}, place)
        tables = self.model.tables()
        elements = self.elements
        relative = section == kind and kind != "domains"
        everywhere = None if relative else frozenset(map(int, select_entry(tables, section, selector)))
        result: dict[int, tuple[Leaves, ...]] = {}
        for target in rows:
            selected = everywhere
            if selected is None:
                try:
                    inside = select_entry(tables, section, selector, tables[kind].addresses[target])
                except Refused as error:
                    raise Refused(
                        tuple(
                            Refusal(issue.rule, f"{self.label} {name!r}: {issue.message}", (place,), (name,))
                            for issue in error.refusals
                        )
                    ) from error
                selected = frozenset(map(int, inside))
            members = elements.lowest(section, selected & elements.inside(kind, target, section))
            result[target] = tuple(elements.leaves(section, member) for member in members)
        return result


class _PolicyReader:
    def __init__(
        self, elements: Elements, limits: tuple[AvailabilityLimit, ...], identity: str | None
    ) -> None:
        self.model = elements.model
        self.elements = elements
        self.limits = limits
        self.identity = identity
        self.bounds = BoundReader(elements, self.model.health, "Health policy")
        self.actions = DrainActions(self.model)
        self.groups: list[HealthGroup] = []

    def read(self, row: int, position: int) -> HealthPolicy:
        model, table = self.model, self.model.health
        name = table.addresses[row]
        kinds: list[Target] = [
            kind
            for kind in _GROUPS
            if (selected := table.get_relation(kind)) is not None and selected.state[row] == State.STATED
        ]
        if len(kinds) != 1:
            raise refuse(
                "presence",
                f"Health policy {name!r} must select one of nodes, links or domains",
                model.place(int(cast(NumericColumn, table.column("place")).ints[row])),
                elements=(name,),
            )
        kind: Target = kinds[0]
        rows = tuple(map(int, table.relation(kind).targets_at(row)))
        phases = self._phases(row, name)
        bounds = self.bounds.bounds(row, name, kind, rows)
        readers = rank_reader(model, table, row, kind)
        first = len(self.groups)
        for target in rows:
            self.groups.append(
                HealthGroup(
                    self.actions.expand(name, kind, target)[0],
                    tuple(rank_value(read(target)) for read in readers),
                    position,
                    self.identity,
                    (name, kind, target),
                    bounds[target],
                )
            )
        return HealthPolicy(
            name,
            tuple(range(first, len(self.groups))),
            model_number(cast(Number, written_field(table, row, "for") or 0)),
            model_number(cast(Number, written_field(table, row, "hold") or 0)),
            phases,
            self._respected(row, name),
            frozenset(cast(tuple[Source, ...], _written(table, row, "counts", _COUNTED))),
        )

    def _phases(self, row: int, name: str) -> tuple[Phase, ...]:
        table = self.model.health
        if (raw := written_field(table, row, "phases")) is None:
            return ()
        entry = written_statement(table, row, "phases")
        return read_phases(raw, entry, "Health policy", name)

    def _respected(self, row: int, name: str) -> tuple[int, ...]:
        table = self.model.health
        raw = written_field(table, row, "respect_limits")
        if raw is None or raw == ():
            return ()
        entry = written_statement(table, row, "respect_limits")
        addresses = self.model.domains.addresses
        selected = {addresses[int(domain)] for domain in select_entry(self.model.tables(), "domains", entry)}
        respected = tuple(i for i, limit in enumerate(self.limits) if limit.domain in selected)
        if not respected:
            raise refuse(
                "presence",
                f"Health policy {name!r}: respect_limits names no domain with max_unavailable",
                entry.place,
                elements=(name,),
            )
        return respected


def _written(table: Table, row: int, field: str, default: RecordValue) -> RecordValue:
    value = written_field(table, row, field)
    return default if value is None else value


def written_statement(table: Table, row: int, field: str) -> Entry:
    """The stated field of a record with the places of its parts."""
    entry = placed_entry(cast(ValueColumn, table.column(field)), row)
    assert entry is not None
    return entry


def read_policies(
    elements: Elements, limits: tuple[AvailabilityLimit, ...], identity: str | None = None
) -> tuple[tuple[HealthPolicy, ...], tuple[HealthGroup, ...]]:
    """Every policy of the model, in address order, with its groups. Every time question reads them all."""
    table = elements.model.health
    if not len(table):
        return (), ()
    reader = _PolicyReader(elements, limits, identity)
    policies: list[HealthPolicy] = []
    issues: list[Refusal] = []
    for row in range(len(table)):
        try:
            policies.append(reader.read(row, row))
        except Refused as error:
            issues.extend(error.refusals)
    if issues:
        raise Refused(issues)
    return tuple(policies), tuple(reader.groups)


def health_refusals(model: Model) -> list[Refusal]:
    limits = model.domains.get_column("max_unavailable")
    if not len(model.health) and (limits is None or not (limits.state == State.STATED).any()):
        return []
    elements = Elements(Consequences(model))
    try:
        read_policies(elements, read_limits(elements))
    except Refused as error:
        return list(error.refusals)
    return []


class StateReader:
    """Judge the groups and count the used places in a state, from its causes alone."""

    def __init__(self, consequences: Consequences, identity: str | None) -> None:
        self.consequences = consequences
        self.elements = elements = Elements(consequences)
        self.limits = read_limits(elements)
        self.policies, self.groups = read_policies(elements, self.limits, identity)
        self._bounds = [
            (group, bound) for group in range(len(self.groups)) for bound in self.groups[group].bounds
        ]
        self._members = Census(bound.members for _, bound in self._bounds)
        self._places = Census(limit.members for limit in self.limits)

    def _effects(self, picked: Iterable[Picked], grouped: Iterable[Picked]) -> tuple[Effect, Effect | None]:
        return self.consequences.effects(picked, grouped=grouped)

    def broken(
        self, faults: tuple[Picked, ...], grouped: tuple[Picked, ...], work: tuple[Picked, ...]
    ) -> tuple[tuple[Breach, ...], ...]:
        """The broken bounds of each group, given the failures and the tasks whose elements are down now."""
        found: dict[int, list[Breach]] = {}
        out: dict[frozenset[Source], tuple[Mapping[int, int], Mapping[int, int]]] = {}
        for i, (group, bound) in enumerate(self._bounds):
            counts = self.policies[self.groups[group].policy].counts
            if counts not in out:
                failed = "failures" in counts
                down, dropped = self._effects(
                    (*(faults if failed else ()), *(work if "maintenance" in counts else ())),
                    grouped if failed else (),
                )
                out[counts] = (
                    self._members.out(out_of_service(down)),
                    self._members.out(out_of_service(down, dropped)),
                )
            value = len(bound.members) - out[counts][bound.name == "min_passing"].get(i, 0)
            if value < bound.limit:
                found.setdefault(group, []).append(Breach(bound.name, bound.index, value, bound.limit))
        return tuple(tuple(found.get(group, ())) for group in range(len(self.groups)))

    def usage(
        self,
        faults: tuple[Picked, ...],
        grouped: tuple[Picked, ...],
        work: tuple[Picked, ...],
        reactions: tuple[Picked, ...],
    ) -> tuple[int, ...]:
        """The members out of service that each limit counts."""
        out: dict[frozenset[Source], Mapping[int, int]] = {}
        used: list[int] = []
        for i, limit in enumerate(self.limits):
            if limit.counts not in out:
                failed = "failures" in limit.counts
                picks = (
                    *(faults if failed else ()),
                    *(work if "maintenance" in limit.counts else ()),
                    *(reactions if "health" in limit.counts else ()),
                )
                out[limit.counts] = self._places.out(
                    out_of_service(*self._effects(picks, grouped if failed else ()))
                )
            used.append(out[limit.counts].get(i, 0))
        return tuple(used)

    def touched(
        self, faults: tuple[Picked, ...], grouped: tuple[Picked, ...], task: Picked
    ) -> tuple[int, ...]:
        """The groups with a member that the task takes down, wholly or in part, and that `faults` did not."""
        before: set[Leaf] = out_of_service(self._effects(faults, grouped)[0])
        after = out_of_service(self._effects((*faults, task), grouped)[0])
        return tuple(sorted({self._bounds[i][0] for i in self._members.touched(after - before)}))
