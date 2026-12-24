"""Read campaigns: the values they set, the elements they set them on, their stages and their plans."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from fractions import Fraction
from functools import cached_property
from itertools import product
from math import ceil, inf, log
from random import Random
from typing import TYPE_CHECKING, Any, cast

from ._columns import FlagColumn, State
from ._grammar import share
from ._health import StateReader, written_statement
from ._integer_text import exact_number, model_number
from ._maintenance import DrainActions, Target, WireIdentity, named_rows, plan_rows
from ._question_reading import written_entry, written_field
from ._random import log_weight, seeded_stream
from ._reachable import CampaignOnElement, Values, reachable_values
from ._records import Entry, Number, Place, RecordValue, Refusal, Refused, refuse, value_key
from ._selection import leaf_rows, select_typed
from ._tables import Table
from ._time_facts import element_name, fact_place, link_capacity, required_fact
from ._time_results import CampaignWork, Exact, campaign_course, campaign_totals, campaign_work, field_values
from ._traffic import group_label_reader
from ._values import (
    exact_value,
    form_key,
    name_rank,
    rank_value,
    value_form,
    value_rank,
    value_text,
    written_key,
)

if TYPE_CHECKING:
    from ._model import Model
    from ._time import TimeRequest

_PICKS = ("select", "first", "any")
_SECTIONS = ("nodes", "links", "physical", "domains")


@dataclass(frozen=True, slots=True)
class TimedTarget:
    """An element that campaigns change, named as in the identity of a task."""

    kind: Target
    name: WireIdentity
    row: int = dataclass_field(compare=False, repr=False)


@dataclass(frozen=True, slots=True)
class TimedField:
    """A field that campaigns set, and every value it takes in the question.

    A value of `None` is a field that is not written. `initial` gives the position in `values` of what each
    target of the request has at zero. `forms` gives each value as the events of an answer write it.
    """

    name: str
    values: tuple[RecordValue | None, ...]
    initial: tuple[int, ...]
    forms: tuple[Mapping[str, RecordValue], ...]


@dataclass(frozen=True, slots=True)
class Rollback:
    """How a campaign that stays sick for `after` gives way. `plans` has one plan for each of its targets."""

    after: Number
    plans: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class CampaignStage:
    """One stage. `plans` has the plan that sets the values on each target of the campaign.

    `ordered` says that the stage names its targets in the order that work takes them.
    """

    done: Fraction
    hold: Number
    plans: tuple[int, ...]
    rollback: Rollback | None
    ordered: bool


@dataclass(frozen=True, slots=True)
class StagePick:
    """How a stage picks its targets, as positions among the targets of the campaign.

    `order` has the candidates in the order they are taken, or `None` when they are picked at random. Then
    `weights` has the logarithm of each target's weight, `None` where the weight is zero. `groups` gives each
    target's group and `sizes` how many of each group the stage holds, or `None` when it takes them all.
    """

    order: tuple[int, ...] | None
    weights: tuple[float | None, ...] = ()
    groups: tuple[int, ...] = ()
    sizes: tuple[int, ...] | None = None

    @property
    def candidates(self) -> tuple[int, ...]:
        """The targets that the stage can take, in its order if it has one."""
        if self.order is not None:
            return self.order
        return tuple(target for target, weight in enumerate(self.weights) if weight is not None)

    def take(self, held: dict[int, None], order: Iterable[int]) -> None:
        """Add targets in this order until the stage has its size. What earlier stages took counts too."""
        if self.sizes is None:
            held.update(dict.fromkeys(order))
            return
        room = list(self.sizes)
        for target in held:
            room[self.groups[target]] -= 1
        for target in order:
            group = self.groups[target]
            if target not in held and room[group] > 0:
                held[target] = None
                room[group] -= 1

    @property
    def drawn(self) -> bool:
        if self.order is not None or self.sizes is None:
            return False
        able = Counter(
            group for group, weight in zip(self.groups, self.weights, strict=True) if weight is not None
        )
        return any(size and able[group] > 1 for group, size in enumerate(self.sizes))


@dataclass(frozen=True, slots=True)
class TimedCampaign:
    """A campaign. `targets` and `set` name positions in the request's `targets`, `fields` and their values.

    `judges` has, for each target, the health groups that decide whether it is sick.
    """

    name: str
    start: Number
    targets: tuple[int, ...]
    set: tuple[tuple[int, int], ...]
    judges: tuple[tuple[int, ...], ...]
    stages: tuple[CampaignStage, ...]
    picks: tuple[StagePick, ...] = dataclass_field(compare=False, repr=False)

    @property
    def plans(self) -> tuple[int, ...]:
        """Every plan that can do work for the campaign, as positions in the request's `maintenance`."""
        return tuple(
            sorted(
                {
                    plan
                    for stage in self.stages
                    for plan in (*stage.plans, *(() if stage.rollback is None else stage.rollback.plans))
                }
            )
        )

    @property
    def drawn(self) -> bool:
        """Whether runs can differ in what the stages take or in its order."""
        return any(pick.drawn for pick in self.picks)

    def compose(self, stream: Callable[[int], Random]) -> tuple[tuple[int, ...], ...]:
        """The targets of each stage with those of the stages before it, in the order they were taken."""
        held: dict[int, None] = {}
        stages: list[tuple[int, ...]] = []
        for i, pick in enumerate(self.picks):
            pick.take(held, _race(pick.weights, stream(i)) if pick.drawn else pick.candidates)
            stages.append(tuple(self.targets[target] for target in held))
        return tuple(stages)


def _race(weights: Sequence[float | None], stream: Random) -> list[int]:
    """Order targets as draws without replacement do, each in proportion to its weight among those left."""
    scores: dict[int, float] = {}
    for target, weight in enumerate(weights):
        uniform = stream.random()
        if weight is not None:
            scores[target] = log(-log(uniform)) - weight if uniform else inf
    return sorted(scores, key=scores.__getitem__)


def run_stages(
    campaigns: Iterable[TimedCampaign], seed: int | None, occurrence: int
) -> tuple[tuple[tuple[int, ...], ...], ...]:
    """The targets of each stage of each campaign in one run."""

    def streams(name: str) -> Callable[[int], Random]:
        def stream(stage: int) -> Random:
            assert seed is not None
            return seeded_stream((seed, occurrence, ("campaign", name, "stage", str(stage))))

        return stream

    return tuple(campaign.compose(streams(campaign.name)) for campaign in campaigns)


def attribute(attrs: RecordValue | None, path: Sequence[str]) -> RecordValue | None:
    """The attribute under a path without its `attrs`, or `None` where nothing is written."""
    for key in path:
        if not isinstance(attrs, Mapping) or key not in attrs:
            return None
        attrs = attrs[key]
    return exact_value(attrs)


@dataclass(frozen=True, slots=True)
class _Way:
    """The plan that does the work on each target of a campaign, as a row of the maintenance table."""

    plans: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Taken:
    """Which targets a stage itself takes in some draw, and which it holds in every one."""

    enters: frozenset[int]
    held: frozenset[int]


@dataclass(frozen=True, slots=True)
class _WrittenStage:
    done: Fraction
    hold: Number
    via: _Way
    rollback: tuple[Number, _Way] | None
    ordered: bool
    pick: StagePick
    taken: Taken


@dataclass(frozen=True, slots=True)
class WrittenCampaign:
    """A campaign as the model writes it, on rows of the model's tables."""

    row: int
    name: str
    kind: Target
    rows: tuple[int, ...]
    start: Number
    values: Mapping[str, RecordValue]
    judges: tuple[tuple[int, ...], ...]
    stages: tuple[_WrittenStage, ...]


class _Held:
    """What every draw of the stages so far holds at least, and what some draw can hold."""

    def __init__(self, count: int) -> None:
        self.always: set[int] = set()
        self.ever: set[int] = set()
        # Separate sets of targets that cover all of them, each with the most that one draw holds of it.
        self._most: list[tuple[set[int], int]] = [(set(range(count)), 0)]
        # The groups of each stage with a size, and what some draw could hold after that stage.
        self._sized: list[tuple[list[tuple[set[int], int]], frozenset[int]]] = []

    def add(self, pick: StagePick) -> Taken:
        before = frozenset(self.always)
        enters = self._add(pick)
        return Taken(frozenset(enters - before), frozenset(self.always))

    def _add(self, pick: StagePick) -> set[int]:
        """Count a stage in and return what it can take itself."""
        candidates = pick.candidates
        if pick.sizes is None:
            chosen = set(candidates)
            self.always |= chosen
            self.ever |= chosen
            self._most = [(chosen, len(chosen)), *((part - chosen, most) for part, most in self._most)]
            return chosen
        groups = _groups(pick)
        part_of = {target: i for i, (part, _) in enumerate(self._most) for target in part}
        always, ever, caps = set(self.always), set(self.ever), list[tuple[set[int], int]]()
        taken: set[int] = set()
        for number, (members, size) in enumerate(groups):
            parts = Counter(part_of[target] for target in members)
            most = sum(min(count, self._most[part][1]) for part, count in parts.items())
            able = [target for target in candidates if pick.groups[target] == number]
            if pick.order is None:
                if size > len(members & self.always):
                    taken.update(able)
                    ever.update(able)
                if len(members & ever) <= size:
                    always.update(ever.intersection(able))
            else:
                # A target is taken unless the ones before it and the held ones after it fill the size.
                sure = len(members & self.always)
                after = Counter(part_of[target] for target in members & self.ever)
                later = sum(min(count, self._most[part][1]) for part, count in after.items())
                for before, target in enumerate(able):
                    sure -= target in self.always
                    if target in self.ever:
                        after[part_of[target]] -= 1
                        later -= after[part_of[target]] < self._most[part_of[target]][1]
                    if before + sure < size:
                        taken.add(target)
                        ever.add(target)
                    if before + later < size:
                        always.add(target)
            if size == len(members):
                always |= members
                ever |= members
                taken |= members
            caps.append((members, max(size, most)))
        self.always, self.ever, self._most = always, ever, caps
        self._sized.append((groups, frozenset(ever)))
        return taken

    def supply(self, pick: StagePick) -> Iterator[tuple[int, int]]:
        """For each group of a random stage, its size and how many the worst draw before leaves it."""
        able = {*pick.candidates, *self.always}
        for members, size in _groups(pick):
            sure = members & able
            least = len(sure)
            for groups, ever in self._sized:
                total = 0
                for theirs, held in groups:
                    # In the worst draw the earlier stage held targets of others and ones that count anyway.
                    common = theirs & sure
                    spared = len((theirs - members) & ever) + len(common & ever)
                    total += len(common) + max(0, held - spared)
                least = max(least, total)
            yield size, least


def _groups(pick: StagePick) -> list[tuple[set[int], int]]:
    groups: list[tuple[set[int], int]] = [(set(), size) for size in pick.sizes or ()]
    for target, group in enumerate(pick.groups):
        groups[group][0].add(target)
    return groups


class CampaignReader:
    """Read the campaigns of a model against its health groups."""

    def __init__(self, model: Model, state: StateReader) -> None:
        self.model = model
        self.state = state
        self.table = model.campaigns
        self.tables = model.tables()

    def read(self, row: int) -> WrittenCampaign:
        table, name = self.table, self.table.addresses[row]
        select = self._required(row, "select")
        kind, rows = self._selected(select, name)
        if not rows:
            raise refuse(
                "selection-finds-nothing",
                f"Campaign {name!r} selects no elements",
                self._place(row, "select"),
                elements=(name,),
            )
        values = self._values(row, name)
        if "capacity" in values:
            self._check_capacity(row, name, kind, rows, select, values["capacity"])
        stages = self._required(row, "stages")
        healthy = written_field(table, row, "healthy")
        judges = self._judges(row, name, kind, rows) if healthy else ((),) * len(rows)
        body = {
            key: written_statement(table, row, key)
            for key in ("via", "rollback")
            if written_field(table, row, key) is not None
        }
        usual = {key: written_field(table, row, key) for key in ("done", "hold")}
        if not stages.value:
            raise refuse(
                "presence",
                f"Campaign {name!r} must state at least one stage, for example "
                "[{first: 100%, order: [name]}]",
                stages.place,
                elements=(name,),
            )
        ways: dict[tuple[str, ...], _Way] = {}
        read: list[_WrittenStage] = []
        held = _Held(len(rows))
        for item in cast(tuple[Entry, ...], stages.value):
            stage = cast(dict[str, Entry], item.value)
            settings = {**body, **{key: stage[key] for key in ("via", "rollback") if key in stage}}
            done, hold = (stage[key].value if key in stage else usual[key] for key in ("done", "hold"))
            if "via" not in settings:
                raise refuse(
                    "presence",
                    f"Campaign {name!r} must name in via the maintenance plans that set its values",
                    item.place,
                    elements=(name,),
                )
            via = self._way(name, kind, rows, settings["via"], ways)
            rollback = None
            if (written := settings.get("rollback")) is not None:
                if not healthy:
                    raise refuse(
                        "presence",
                        f"Campaign {name!r}: rollback needs healthy, the policies that tell when it is sick",
                        written.place,
                        elements=(name,),
                    )
                back = cast(dict[str, Entry], written.value)
                rollback = (
                    model_number(cast(Number, back["after"].value)),
                    self._way(name, kind, rows, back["via"], ways) if "via" in back else via,
                )
            pick = self._pick(name, kind, rows, stage, item.place)
            if pick.order is None:
                for wanted, sure in held.supply(pick):
                    if wanted > sure:
                        raise refuse(
                            "rule-refused",
                            f"Campaign {name!r}: any asks for {wanted} elements, but only {sure} are sure to "
                            "have a weight above zero or to be in the stage before",
                            stage["any"].place,
                            elements=(name,),
                        )
            taken = held.add(pick)
            read.append(
                _WrittenStage(
                    Fraction(1) if done is None else share(cast(str, done)),
                    0 if hold is None else model_number(cast(Number, hold)),
                    via,
                    rollback,
                    "select" not in stage,
                    pick,
                    taken,
                )
            )
        return WrittenCampaign(
            row,
            name,
            kind,
            rows,
            model_number(cast(Number, required_fact(self.model, table, row, "start"))),
            values,
            judges,
            tuple(read),
        )

    def _place(self, row: int, field: str) -> Place:
        return fact_place(self.model, self.table, row, field)

    def _required(self, row: int, field: str) -> Entry:
        if written_field(self.table, row, field) is None:
            name = self.table.addresses[row]
            raise refuse(
                "presence",
                f"Campaign {name!r} must state {field}",
                self._place(row, field),
                elements=(name,),
            )
        return written_statement(self.table, row, field)

    def _selected(self, entry: Entry, name: str) -> tuple[Target, tuple[int, ...]]:
        """The leaf nodes, forwarding links, physical elements or domains of a selection."""
        selected = select_typed(self.tables, entry)
        kind = cast(Target, selected.kind)
        rows = tuple(map(int, selected.rows))
        if kind == "nodes":
            rows = leaf_rows(self.model.nodes, rows)
        elif kind == "links":
            forwards = self.state.consequences.forwarding_links(rows)
            rows = tuple(sorted(forwards))
        elif kind not in ("physical", "domains"):
            raise refuse(
                "wrong-kind",
                f"Campaign {name!r}: select one of nodes, links, physical or domains",
                entry.place,
                elements=(name,),
            )
        return kind, rows

    def _values(self, row: int, name: str) -> Mapping[str, RecordValue]:
        written = cast(dict[str, Entry], self._required(row, "set").value)
        if not written:
            raise refuse(
                "presence",
                f"Campaign {name!r} must set a value, for example {{attrs.version: 42}}",
                self._place(row, "set"),
                elements=(name,),
            )
        values = cast(Mapping[str, RecordValue], self.table.column("set").value_at(row))
        for path, entry in written.items():
            steps = path.split(".")
            if path != "capacity" and (steps[0] != "attrs" or not all(steps[1:]) or len(steps) < 2):
                raise refuse(
                    "not-implemented",
                    f"Campaign {name!r} sets {path!r}. Only attributes, such as attrs.version, and the "
                    "capacity of links can be set",
                    entry.place,
                    elements=(name,),
                )
            if any(other.startswith(path + ".") for other in written):
                raise refuse(
                    "stated-twice",
                    f"Campaign {name!r} sets both {path!r} and a part of it. Write one of them",
                    entry.place,
                    elements=(name,),
                )
        return {path: cast(RecordValue, exact_value(value)) for path, value in values.items()}

    def _check_capacity(
        self,
        row: int,
        name: str,
        kind: Target,
        rows: tuple[int, ...],
        select: Entry,
        amount: RecordValue,
    ) -> None:
        """Refuse a capacity that is not one positive number for each wire, before the work and after it."""
        written = cast(dict[str, Entry], self._required(row, "set").value)["capacity"]
        if kind != "links":
            raise refuse(
                "wrong-kind",
                f"Campaign {name!r} sets capacity, which only links have. Select links",
                written.place,
                select.place,
                elements=(name,),
            )
        if isinstance(amount, bool) or not isinstance(amount, (int, Fraction)) or amount <= 0:
            raise refuse(
                "range",
                f"Campaign {name!r} must set capacity to one number above zero, the same in both directions",
                written.place,
                elements=(name,),
            )
        links = self.model.links
        consequences = self.state.consequences
        named = set(map(int, select_typed(self.tables, select).rows))
        for holder in sorted(named):
            if not consequences.forwards[holder] and not consequences.forwarding_links((holder,)) <= named:
                bundle = links.identity(holder)
                raise refuse(
                    "rule-refused",
                    f"Campaign {name!r} sets capacity on {bundle!r}, whose capacity is the sum of the links "
                    f"it holds. Select those links, for example {links.addresses[holder] + '/**'!r}",
                    select.place,
                    written.place,
                    elements=(name, bundle),
                )
        for link in rows:
            now = link_capacity(links, link)
            if isinstance(now, Mapping) or not now:
                wire = links.identity(link)
                raise refuse(
                    "rule-refused",
                    f"Campaign {name!r} sets capacity on {wire!r}, which has "
                    + ("other capacities by direction" if now else "no capacity")
                    + ". It must have one above zero, the same in both directions",
                    written.place,
                    *self._capacity_places(link),
                    elements=(name, wire),
                )

    def _capacity_places(self, link: int) -> tuple[Place, ...]:
        mark = int(self.model.links.column("capacity").place[link])
        return (self.model.place(mark),) if mark >= 0 else ()

    def _judges(
        self, row: int, name: str, kind: Target, rows: tuple[int, ...]
    ) -> tuple[tuple[int, ...], ...]:
        """The groups of the named policies that each element belongs to."""
        entry = written_statement(self.table, row, "healthy")
        names = cast(tuple[str, ...], written_field(self.table, row, "healthy"))
        chosen = set(named_rows(self.model, self.model.health, names, entry.place, statement=entry))
        elements = self.state.elements
        members: dict[tuple[str, int], list[int]] = {}
        for i, group in enumerate(self.state.groups):
            if group.policy not in chosen:
                continue
            assert group.cause is not None
            _, group_kind, target = group.cause
            leaves = set(elements.leaves(group_kind, cast(int, target)))
            for bound in group.bounds:
                leaves.update(leaf for member in bound.members for leaf in member)
            for leaf in leaves:
                members.setdefault(leaf, []).append(i)
        judges: list[tuple[int, ...]] = []
        for target in rows:
            found = {i for leaf in elements.leaves(kind, target) for i in members.get(leaf, ())}
            if not found:
                element = element_name(self.tables[kind], target)
                raise refuse(
                    "rule-refused",
                    f"Campaign {name!r}: no group of the policies in healthy holds {element!r}, "
                    "so nothing tells whether it is sick",
                    entry.place,
                    elements=(name, element),
                )
            judges.append(tuple(sorted(found)))
        return tuple(judges)

    def _way(
        self,
        name: str,
        kind: Target,
        rows: tuple[int, ...],
        entry: Entry,
        ways: dict[tuple[str, ...], _Way],
    ) -> _Way:
        """The one named plan that covers each element."""
        names = tuple(cast(str, item.value) for item in cast(tuple[Entry, ...], entry.value))
        if names in ways:
            return ways[names]
        model = self.model
        covered: dict[int, int] = {}
        plans = plan_rows(model, names, entry.place, statement=entry)
        for plan_row in plans:
            plan = model._maintenance_plans[plan_row]  # pyright: ignore[reportPrivateUsage]
            plan_name = model.maintenance.addresses[plan_row]
            if plan.kind is None:
                targets: Iterable[object] = rows
            elif plan.kind == kind:
                targets = plan.targets
            else:
                targets = ()
            for target in targets:
                if not isinstance(target, int):
                    raise refuse(
                        "rule-refused",
                        f"Campaign {name!r}: plan {plan_name!r} works on one direction of a link. "
                        "Name a plan that works on whole links",
                        entry.place,
                        elements=(name, plan_name),
                    )
                if (other := covered.setdefault(target, plan_row)) != plan_row and target in rows:
                    element = element_name(self.tables[kind], target)
                    first = model.maintenance.addresses[other]
                    raise refuse(
                        "stated-twice",
                        f"Campaign {name!r}: both {first!r} and {plan_name!r} cover {element!r}. "
                        "Each element needs exactly one plan of via",
                        entry.place,
                        elements=(name, element),
                    )
        for target in rows:
            if target not in covered:
                element = element_name(self.tables[kind], target)
                raise refuse(
                    "rule-refused",
                    f"Campaign {name!r}: no plan of via selects {element!r} on its own",
                    entry.place,
                    elements=(name, element),
                )
        ways[names] = way = _Way(tuple(covered[target] for target in rows))
        return way

    def _pick(
        self, name: str, kind: Target, rows: tuple[int, ...], stage: dict[str, Entry], place: Place
    ) -> StagePick:
        picks = [key for key in _PICKS if key in stage]
        if len(picks) != 1:
            raise refuse(
                "presence",
                f"Campaign {name!r}: write one of select, first or any in each stage",
                place,
                elements=(name,),
            )
        (pick,) = picks
        for field, owners in (("order", ("first",)), ("weight_by", ("any",)), ("per", ("first", "any"))):
            if field in stage and pick not in owners:
                raise refuse(
                    "rule-refused",
                    f"Campaign {name!r}: {field} goes with {' or '.join(owners)}, not with {pick}",
                    stage[field].place,
                    elements=(name,),
                )
        if pick == "select":
            return self._chosen(name, kind, rows, stage["select"])
        labels = self._labels(name, kind, rows, stage.get("per"))
        keys = list(map(written_key, labels))
        different = sorted(dict(zip(keys, labels, strict=True)).values(), key=value_rank)
        numbers = {written_key(label): i for i, label in enumerate(different)}
        groups = tuple(numbers[key] for key in keys)
        amount = cast(int | str, stage[pick].value)
        sizes: list[int] = []
        for i, label in enumerate(different):
            size = groups.count(i)
            wanted = ceil(share(amount) * size) if isinstance(amount, str) else amount
            if wanted > size:
                where = "" if "per" not in stage else f" where {stage['per'].value} is {value_text(label)}"
                raise refuse(
                    "range",
                    f"Campaign {name!r}: {pick} asks for {amount} elements, but there are only {size}{where}",
                    stage[pick].place,
                    elements=(name,),
                )
            sizes.append(wanted)
        if pick == "first":
            order = self._ordered(name, kind, rows, groups, stage)
            return StagePick(order, groups=groups, sizes=tuple(sizes))
        weights = self._weights(name, kind, rows, stage.get("weight_by"))
        return StagePick(None, weights, groups, tuple(sizes))

    def _chosen(self, name: str, kind: Target, rows: tuple[int, ...], entry: Entry) -> StagePick:
        other, selected = self._selected(entry, name)
        inside = set(selected) if other == kind else set[int]()
        order = tuple(i for i, row in enumerate(rows) if row in inside)
        if not order:
            raise refuse(
                "selection-finds-nothing",
                f"Campaign {name!r}: a stage selects none of the campaign's elements",
                entry.place,
                elements=(name,),
            )
        return StagePick(order)

    def _read(
        self, name: str, kind: Target, rows: tuple[int, ...], entry: Entry, field: str
    ) -> list[RecordValue]:
        """The value under a path on each element. Every element needs one."""
        path = cast(str, entry.value)
        read = group_label_reader(self.tables, path, entry.place, kind, option=field, allow_absent=True)
        values = [read(row) for row in rows]
        missing = [element_name(self.tables[kind], row) for row, value in zip(rows, values) if value is None]
        if missing:
            raise refuse(
                "missing-fact",
                f"Campaign {name!r}: {field} reads {path!r}, which {', '.join(missing)} do not state",
                entry.place,
                elements=(name, *missing),
            )
        return cast(list[RecordValue], values)

    def _labels(
        self, name: str, kind: Target, rows: tuple[int, ...], entry: Entry | None
    ) -> list[RecordValue]:
        return [""] * len(rows) if entry is None else self._read(name, kind, rows, entry, "per")

    def _ordered(
        self,
        name: str,
        kind: Target,
        rows: tuple[int, ...],
        groups: tuple[int, ...],
        stage: dict[str, Entry],
    ) -> tuple[int, ...]:
        """The targets in the written order, which must tell every two of them apart."""
        entry = stage.get("order")
        if entry is None or not entry.value:
            raise refuse(
                "presence",
                f"Campaign {name!r}: first needs order, the fields that say which elements come first, "
                "for example [name]",
                stage["first"].place,
                elements=(name,),
            )
        table = self.tables[kind]
        ranks: list[list[tuple[object, ...]]] = [[] for _ in rows]
        for item in cast(tuple[Entry, ...], entry.value):
            if item.value == "name":
                for rank, row in zip(ranks, rows, strict=True):
                    rank.append(value_rank(name_rank(table.addresses[row], element_name(table, row))))
                continue
            for rank, value in zip(ranks, self._read(name, kind, rows, item, "order"), strict=True):
                if rank_value(value) is None:
                    raise refuse(
                        "type",
                        f"Campaign {name!r}: {item.value!r} in order must be text, a number or a flag",
                        item.place,
                        elements=(name,),
                    )
                rank.append(value_rank(value))
        keys = [(*rank, groups[i]) for i, rank in enumerate(ranks)]
        order = sorted(range(len(rows)), key=keys.__getitem__)
        for a, b in zip(order, order[1:]):
            if keys[a] == keys[b]:
                pair = element_name(table, rows[a]), element_name(table, rows[b])
                raise refuse(
                    "rule-refused",
                    f"Campaign {name!r}: order does not say whether {pair[0]!r} or {pair[1]!r} is first. "
                    "Add a field that tells them apart, such as name",
                    entry.place,
                    elements=(name, *pair),
                )
        return tuple(order)

    def _weights(
        self, name: str, kind: Target, rows: tuple[int, ...], entry: Entry | None
    ) -> tuple[float | None, ...]:
        if entry is None:
            return (0.0,) * len(rows)
        weights: list[float | None] = []
        for row, value in zip(rows, self._read(name, kind, rows, entry, "weight_by"), strict=True):
            if isinstance(value, bool) or not isinstance(value, (int, float, Fraction)) or value < 0:
                element = element_name(self.tables[kind], row)
                raise refuse(
                    "type",
                    f"Campaign {name!r}: weight_by needs a number of zero or more in {entry.value!r} "
                    f"on {element!r}",
                    entry.place,
                    elements=(name, element),
                )
            weights.append(log_weight(value) if value else None)
        return tuple(weights)


def campaign_rows(model: Model, question: int) -> tuple[int, ...]:
    """The campaigns that a question names, in address order."""
    table = model.questions
    names = cast("tuple[str, ...] | None", written_field(table, question, "campaigns"))
    if not names:
        return ()
    place = fact_place(model, table, question, "campaigns")
    entry = written_entry(table, question, "campaigns")
    return named_rows(model, model.campaigns, names, place, statement=entry)


@dataclass(frozen=True)
class BoundCampaigns:
    """The campaigns of a question on numbered targets, fields and values.

    `rows` numbers the targets by kind and row. `work` gives, for each plan of the campaigns, the targets
    that need a task of it, and `taken` what each stage of a campaign can take.
    """

    campaigns: tuple[TimedCampaign, ...] = ()
    targets: tuple[TimedTarget, ...] = ()
    fields: tuple[TimedField, ...] = ()
    rows: Mapping[tuple[str, int], int] = dataclass_field(default_factory=dict[tuple[str, int], int])
    work: Mapping[int, tuple[int, ...]] = dataclass_field(default_factory=dict[int, tuple[int, ...]])
    taken: tuple[tuple[Taken, ...], ...] = ()
    horizon: Number = 0

    @cached_property
    def _views(self) -> tuple[tuple[tuple[CampaignOnElement, ...], Values], ...]:
        """What the campaigns do with each target, and its values at the start."""
        views: list[list[CampaignOnElement]] = [[] for _ in self.targets]
        for campaign, taken in zip(self.campaigns, self.taken, strict=True):
            if campaign.start >= self.horizon:
                continue
            for i, target in enumerate(campaign.targets):
                plans = [
                    stage.plans[i]
                    for stage, own in zip(campaign.stages, taken, strict=True)
                    if i in own.enters
                ]
                if plans:
                    rollbacks = {
                        stage.rollback.plans[i] for stage in campaign.stages if stage.rollback is not None
                    }
                    views[target].append(
                        CampaignOnElement(
                            campaign.start,
                            campaign.set,
                            tuple(dict.fromkeys(plans)),
                            i in taken[0].held,
                            tuple(sorted(rollbacks)),
                            any(campaign.judges),
                        )
                    )
        return tuple(
            (tuple(view), tuple(field.initial[target] for field in self.fields))
            for target, view in enumerate(views)
        )

    @cached_property
    def _known(self) -> dict[Values, tuple[frozenset[Values], ...]]:
        return {}

    def states(self, fields: Sequence[int]) -> tuple[frozenset[Values], ...]:
        """The values of some fields that each target can have together in a run, as positions in theirs.

        Every field has its own history, so what happens to the others does not matter to these.
        """
        asked = tuple(fields)
        if asked not in self._known:
            places = {field: i for i, field in enumerate(asked)}
            found: dict[tuple[tuple[CampaignOnElement, ...], Values], frozenset[Values]] = {}
            states: list[frozenset[Values]] = []
            for campaigns, initial in self._views:
                view: list[CampaignOnElement] = []
                for campaign in campaigns:
                    own = tuple((places[field], value) for field, value in campaign.set if field in places)
                    if own:
                        view.append(replace(campaign, set=own))
                key = tuple(view), tuple(initial[field] for field in asked)
                if key not in found:
                    found[key] = reachable_values(*key)
                states.append(found[key])
            self._known[asked] = tuple(states)
        return self._known[asked]

    def changes(self, target: int, field: int) -> bool:
        """Whether a target can have different values of a field in a run."""
        return len(self.states((field,))[target]) > 1


def bind_campaigns(
    model: Model,
    question: int,
    state: StateReader,
    own: Iterable[int],
    horizon: Number,
    extra: Iterable[tuple[str, int]] = (),
) -> BoundCampaigns:
    """Number what the campaigns of a question change. `own` has the plans it names in `maintenance`.

    `extra` adds elements that no campaign changes and that failures by value can still take.
    """
    own = set(own)
    rows = campaign_rows(model, question)
    if not rows:
        return BoundCampaigns()
    reader = CampaignReader(model, state)
    place = fact_place(model, model.questions, question, "campaigns")
    written = [reader.read(row) for row in rows]
    written.sort(key=lambda campaign: (campaign.start, campaign.row))
    _check_conflicts(model, written, place)
    work: dict[int, dict[tuple[str, int], None]] = {}
    for campaign in written:
        for stage in campaign.stages:
            for way in (stage.via, *(() if stage.rollback is None else (stage.rollback[1],))):
                for row, plan in zip(campaign.rows, way.plans, strict=True):
                    work.setdefault(plan, {})[campaign.kind, row] = None
    if shared := sorted(work.keys() & own):
        name = model.maintenance.addresses[shared[0]]
        raise refuse(
            "rule-refused",
            f"Plan {name!r} is in the question's maintenance and in the via of its campaigns, and the same "
            "work cannot be both always due and due on demand. Leave it out of maintenance",
            fact_place(model, model.questions, question, "maintenance"),
            elements=(name,),
        )
    elements: set[tuple[str, int]] = {(campaign.kind, row) for campaign in written for row in campaign.rows}
    elements.update(extra)
    ordered = sorted(elements)
    numbers = {element: i for i, element in enumerate(ordered)}
    numbered = {plan: position for position, plan in enumerate(sorted((*work, *own)))}
    values: dict[str, list[RecordValue]] = {}
    for campaign in written:
        for path, value in campaign.values.items():
            values.setdefault(path, []).append(value)
    fields = _numbered_fields(model, ordered, values)
    positions = {field.name: i for i, field in enumerate(fields)}
    campaigns: list[TimedCampaign] = []
    for campaign in written:
        stages = tuple(
            CampaignStage(
                stage.done,
                stage.hold,
                tuple(numbered[plan] for plan in stage.via.plans),
                None
                if stage.rollback is None
                else Rollback(stage.rollback[0], tuple(numbered[plan] for plan in stage.rollback[1].plans)),
                stage.ordered,
            )
            for stage in campaign.stages
        )
        campaigns.append(
            TimedCampaign(
                campaign.name,
                campaign.start,
                tuple(numbers[campaign.kind, row] for row in campaign.rows),
                tuple(
                    (positions[path], _position(fields[positions[path]], value))
                    for path, value in sorted(campaign.values.items())
                ),
                campaign.judges,
                stages,
                tuple(stage.pick for stage in campaign.stages),
            )
        )
    return BoundCampaigns(
        tuple(campaigns),
        _numbered_targets(model, ordered),
        fields,
        numbers,
        {plan: tuple(sorted(numbers[element] for element in needed)) for plan, needed in work.items()},
        tuple(tuple(stage.taken for stage in campaign.stages) for campaign in written),
        horizon,
    )


def _numbered_targets(model: Model, elements: Iterable[tuple[str, int]]) -> tuple[TimedTarget, ...]:
    actions = DrainActions(model)
    return tuple(
        TimedTarget(cast(Target, kind), actions.expand("", cast(Target, kind), row).identity[2], row)
        for kind, row in elements
    )


def _numbered_fields(
    model: Model, elements: Iterable[tuple[str, int]], values: Mapping[str, Iterable[RecordValue]]
) -> tuple[TimedField, ...]:
    """Number the values of each field: those that the elements have at zero, then the given ones."""
    ordered = tuple(elements)
    fields: list[TimedField] = []
    for path, given in sorted(values.items()):
        pool: list[RecordValue | None] = []
        known: dict[object, int] = {}

        def number(
            value: RecordValue | None, pool: list[RecordValue | None] = pool, known: dict[object, int] = known
        ) -> int:
            key = written_key(value)
            if key not in known:
                known[key] = len(pool)
                pool.append(value)
            return known[key]

        initial = tuple(number(_written_value(model, kind, row, path)) for kind, row in ordered)
        for value in given:
            number(value)
        fields.append(TimedField(path, tuple(pool), initial, tuple(map(value_form, pool))))
    return tuple(fields)


@dataclass(frozen=True)
class GivenValues(BoundCampaigns):
    """Elements that can have some values at any time, without campaigns that say how.

    `given` has the positions of those values by target and field. The value of the start is always possible.
    """

    given: Mapping[tuple[int, int], frozenset[int]] = dataclass_field(
        default_factory=dict[tuple[int, int], frozenset[int]]
    )

    def states(self, fields: Sequence[int]) -> tuple[frozenset[Values], ...]:
        return tuple(
            frozenset(
                product(
                    *(
                        {self.fields[field].initial[target], *self.given.get((target, field), ())}
                        for field in fields
                    )
                )
            )
            for target in range(len(self.targets))
        )


def bind_values(
    model: Model,
    reach: Mapping[tuple[str, str], tuple[Iterable[str], Iterable[RecordValue]]],
    extra: Iterable[tuple[str, int]] = (),
) -> GivenValues:
    """Number elements and values by section and field, each element with every value given for the field."""
    chosen: dict[tuple[str, str], tuple[tuple[int, ...], tuple[RecordValue, ...]]] = {}
    for (kind, path), (addresses, values) in reach.items():
        if kind not in _SECTIONS or not (path.startswith("attrs.") or (kind, path) == ("links", "capacity")):
            raise ValueError(f"No campaign sets {path!r} of {kind}")
        rows = tuple(sorted({int(row) for row in model.tables()[kind].rows(addresses)}))
        given = tuple(cast(RecordValue, exact_value(value)) for value in values)
        if path == "capacity":
            _check_wires(model, rows)
            for amount in given:
                if isinstance(amount, bool) or not isinstance(amount, (int, Fraction)) or amount <= 0:
                    raise ValueError(f"A capacity must be a number above zero, not {amount!r}")
        chosen[kind, path] = rows, given
    elements = {(kind, row) for (kind, _), (rows, _) in chosen.items() for row in rows}
    ordered = sorted(elements.union(extra))
    numbers = {element: i for i, element in enumerate(ordered)}
    written: dict[str, list[RecordValue]] = {}
    for (_, path), (_, values) in chosen.items():
        written.setdefault(path, []).extend(values)
    fields = _numbered_fields(model, ordered, written)
    positions = {field.name: i for i, field in enumerate(fields)}
    given = {
        (numbers[kind, row], positions[path]): frozenset(
            _position(fields[positions[path]], value) for value in values
        )
        for (kind, path), (rows, values) in chosen.items()
        for row in rows
    }
    return GivenValues((), _numbered_targets(model, ordered), fields, numbers, given=given)


def _check_wires(model: Model, rows: Iterable[int]) -> None:
    """Refuse links whose capacity is not one number that a campaign could change."""
    links = model.links
    forwards = cast(FlagColumn, links.column("forwards")).values
    for row in rows:
        now = link_capacity(links, row)
        if not forwards[row] or not now or isinstance(now, Mapping):
            wire = links.identity(row)
            raise refuse(
                "rule-refused",
                f"No campaign can set the capacity of {wire!r}, which is not one number above zero",
                fact_place(model, links, row, "capacity"),
                elements=(wire,),
            )


def _position(field: TimedField, value: RecordValue) -> int:
    return list(map(form_key, field.forms)).index(written_key(value))


def _written_value(model: Model, kind: str, row: int, path: str) -> RecordValue | None:
    """What an element has at zero in a field that campaigns set."""
    if path == "capacity":
        return link_capacity(model.links, row) if kind == "links" else None
    return attribute(_attrs(model.tables()[kind], row), path.split(".")[1:])


def _attrs(table: Table, row: int) -> RecordValue | None:
    column = table.get_column("attrs")
    if column is None or column.state[row] != State.STATED:
        return None
    return cast(RecordValue, column.value_at(row))


def _check_conflicts(model: Model, campaigns: Sequence[WrittenCampaign], place: Place) -> None:
    """Refuse campaigns between which the start does not decide, and fields that hold each other."""
    seen: dict[tuple[Number, str, str, int], tuple[WrittenCampaign, object]] = {}
    paths: dict[str, WrittenCampaign] = {}
    for campaign in campaigns:
        for path in campaign.values:
            paths.setdefault(path, campaign)
        for path, value in campaign.values.items():
            key = written_key(value)
            for row in campaign.rows:
                other, wanted = seen.setdefault((campaign.start, path, campaign.kind, row), (campaign, key))
                if wanted != key:
                    element = element_name(model.tables()[campaign.kind], row)
                    raise refuse(
                        "invalid-question",
                        f"Campaigns {other.name!r} and {campaign.name!r} both start at {campaign.start} and "
                        f"set different {path!r} on {element!r}. Write different start times",
                        place,
                        fact_place(model, model.campaigns, other.row, "start"),
                        fact_place(model, model.campaigns, campaign.row, "start"),
                        elements=(other.name, campaign.name, element),
                    )
    for path, campaign in paths.items():
        parts = path.split(".")
        for size in range(2, len(parts)):
            if (outer := paths.get(".".join(parts[:size]))) is not None:
                raise refuse(
                    "invalid-question",
                    f"Campaign {outer.name!r} sets {'.'.join(parts[:size])!r} and {campaign.name!r} sets "
                    f"{path!r}, a part of it. Set the same fields in both",
                    place,
                    elements=(outer.name, campaign.name),
                )


def campaign_refusals(model: Model) -> list[Refusal]:
    """What is wrong in the campaigns of a model, asked or not."""
    if not len(model.campaigns):
        return []
    from ._consequences import Consequences

    issues: list[Refusal] = []
    try:
        reader = CampaignReader(model, StateReader(Consequences(model), None))
    except Refused as error:
        return list(error.refusals)
    for row in range(len(model.campaigns)):
        try:
            reader.read(row)
        except Refused as error:
            issues.extend(error.refusals)
    return list(dict.fromkeys(issues))


def stated_fields(time: TimeRequest) -> dict[str, list[tuple[Mapping[str, RecordValue], list[TimedTarget]]]]:
    """The targets that campaigns can give each field, by the value they have at zero."""
    result: dict[str, list[tuple[Mapping[str, RecordValue], list[TimedTarget]]]] = {}
    for i, field in enumerate(time.fields):
        covered = {
            target
            for campaign in time.campaigns
            if any(position == i for position, _ in campaign.set)
            for target in campaign.targets
        }
        groups: dict[int, list[TimedTarget]] = {}
        for target in sorted(covered):
            groups.setdefault(field.initial[target], []).append(time.targets[target])
        result[field.name] = [(field.forms[value], targets) for value, targets in groups.items()]
    return result


def campaign_outcomes(
    time: TimeRequest, events: Iterable[Mapping[str, Any]], end: Exact
) -> tuple[tuple[dict[str, Any], ...], tuple[dict[str, Any], ...], dict[str, dict[str, Any]]]:
    """The rows of campaigns and of fields that a run's events give, and the totals of their plans."""
    if not time.campaigns:
        return (), (), {}
    courses: dict[str, list[Mapping[str, Any]]] = {campaign.name: [] for campaign in time.campaigns}
    work: dict[object, list[Mapping[str, Any]]] = {}
    for event in events:
        element = event.get("element", {})
        if (name := element.get("campaign")) is not None:
            if name not in courses:
                raise ValueError(f"the question has no campaign {name!r}")
            courses[name].append(event)
        elif (task := element.get("task")) is not None:
            work.setdefault(value_key(task), []).append(event)
    campaigns: list[dict[str, Any]] = []
    numbers = {value_key((target.kind, target.name)): i for i, target in enumerate(time.targets)}
    for campaign in time.campaigns:
        try:
            for event in courses[campaign.name]:
                named = [numbers.get(value_key(target), -1) for target in event.get("targets", ())]
                if not set(named) <= set(campaign.targets) or named != sorted(named):
                    raise ValueError(
                        f"{event['kind']} at {event['instant']} must name targets of the campaign in the "
                        "order of the request"
                    )
            campaigns.append(
                campaign_course(
                    campaign.name,
                    exact_number(Fraction(campaign.start)),
                    len(campaign.stages),
                    len(campaign.targets),
                    courses[campaign.name],
                    end,
                )
            )
        except ValueError as error:
            raise ValueError(f"campaign {campaign.name!r}: {error}") from error
    works: list[tuple[object, CampaignWork]] = []
    totals: dict[str, dict[str, Any]] = {}
    for plan in time.maintenance:
        if not plan.campaign:
            continue
        found: list[CampaignWork] = []
        for task in plan.tasks:
            assert task.target is not None
            try:
                done = campaign_work(work.get(value_key(task.identity), ()), end)
                _check_lengths(done, Fraction(task.duration), end)
            except ValueError as error:
                raise ValueError(f"task {task.identity!r}: {error}") from error
            found.append(done)
            works.append((task.target, done))
        totals[plan.name] = {"plan": plan.name, **campaign_totals(found, end)}
    initial = {
        name: [
            (form, [numbers[value_key((target.kind, target.name))] for target in targets])
            for form, targets in groups
        ]
        for name, groups in stated_fields(time).items()
    }
    # A target gets what a campaign gives it, or goes back to what it had at the start.
    keys = {field.name: tuple(map(form_key, field.forms)) for field in time.fields}
    given = {
        (target, field.name): {keys[field.name][value]}
        for field in time.fields
        for target, value in enumerate(field.initial)
    }
    for campaign in time.campaigns:
        for position, value in campaign.set:
            name = time.fields[position].name
            for target in campaign.targets:
                given[target, name].add(keys[name][value])
    for target, done in works:
        for _, _, values in (*done.jobs, *done.interrupted):
            for name, form in values.items():
                if form_key(form) not in given.get((cast(int, target), name), ()):
                    raise ValueError(
                        f"work on {time.targets[cast(int, target)].name!r} sets {name!r} to a value that no "
                        "campaign gives it and that it did not have at the start"
                    )
    return tuple(campaigns), tuple(field_values(initial, works, end)), totals


def _check_lengths(work: CampaignWork, duration: Fraction, end: Exact) -> None:
    """Every job ends a duration after its start, unless it is interrupted before."""
    for i, (start, ended, _) in enumerate(work.jobs):
        due = start + duration
        if ended != (due if due < end else None):
            raise ValueError(
                f"the work started at {start} needs its task_end at {due}"
                if due < end
                else f"the work started at {start} has a task_end at {ended}, but its end is not before {end}"
            )
        if i == len(work.jobs) - 1 and work.running != (due > end):
            raise ValueError(
                f"the work is done at {end}, but a report there says it is not"
                if work.running
                else f"the work needs the report task_still_running at {end}"
            )
    for start, stopped, _ in work.interrupted:
        if stopped > start + duration:
            raise ValueError(f"the work started at {start} is interrupted at {stopped}, after its end")
