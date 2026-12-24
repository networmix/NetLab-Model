"""Draw renewal faults and resolve the cases a simulator observes."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from fractions import Fraction
from heapq import merge
from math import inf, isfinite
from random import Random
from typing import cast

from ._availability import Leaf, out_of_service
from ._consequences import (
    CaseRows,
    Cases,
    CaseTrace,
    CaseTraceRows,
    Cause,
    CauseRow,
    CauseWeights,
    Consequences,
    Picked,
    pack_cases,
    pick_order,
)
from ._grammar import address_order
from ._health import Breach, HealthGroup, StateReader
from ._integer_text import exact_number, model_number
from ._link_directions import DirectedFailure, LinkDirections
from ._maintenance import DrainActions, ExpandedTask, Phase, PlanState, Target
from ._model import Model
from ._random import Seed, draw_value, seeded_stream
from ._records import Number, refuse
from ._sections import changing_fields
from ._studies import StudyPlan, draw_picks, exact_picks
from ._time import (
    FailureProcess,
    TimedTask,
    TimeRequest,
    check_drop_target,
    check_producer,
    model_identity,
)
from ._time_facts import Duration, fact_place, link_capacity, required_fact
from ._value_faults import TimedFault


@dataclass(frozen=True, slots=True)
class SourceCase:
    """A run's published case: the distinct causes active at zero in pick order, and what they take together.

    The causes are the run's picks and those of the fixed outages active at zero, so the case is the static
    case of the same causes.
    """

    causes: tuple[Picked, ...]
    rows: CaseRows


@dataclass(frozen=True, slots=True)
class TimedRun:
    """One exact history, sampled occurrence or undrawn control.

    `model` identifies the model that produced it.
    """

    case: int
    initial: TimedFault
    chance: Fraction | None = None
    count: int | None = None
    occurrence: int | None = None
    control: bool = False
    source: SourceCase = dataclass_field(kw_only=True)
    seed: int | None = dataclass_field(default=None, kw_only=True)
    model: str | None = dataclass_field(default=None, kw_only=True, compare=False, repr=False)

    def process_faults(self, model: Model, time: TimeRequest) -> Iterator[TimedFault]:
        """Draw this occurrence's faults from its study's seed in start order, apart from fixed outages.

        The run and the time request must come from `model` or a model equal to it.
        """
        check_producer(self.model, model, "process_faults: the run")
        check_producer(time.model, model, "process_faults: the time request")
        if self.occurrence is None:
            return iter(())
        if self.seed is None:
            raise ValueError("A process occurrence requires its study seed")
        streams = (
            _process_faults(model, process, time.horizon, self.seed, self.occurrence, self.model)
            for process in time.processes
        )
        return merge(*streams, key=lambda fault: fault.start)


def _identity(model: Model, process: FailureProcess) -> tuple[str, str] | tuple[str, str, str, str]:
    table = model.tables()[process.kind]
    name = table.addresses[process.row]
    if process.kind == "links" and len(table.rows((name,))) > 1:
        ends = LinkDirections(model.links, model.nodes).rows(process.row)
        a, b = sorted(model.nodes.address(ends), key=address_order)
        return process.kind, name, a, b
    return process.kind, name


def _process_faults(
    model: Model,
    process: FailureProcess,
    horizon: Number,
    seed: int,
    occurrence: int,
    producer: str | None,
) -> Iterator[TimedFault]:
    identity = _identity(model, process)
    # Each law draws from its own stream, so that changing one leaves the other's durations as they were.
    uptimes = seeded_stream((seed, occurrence, (*identity, "time_to_failure")))
    repairs = seeded_stream((seed, occurrence, (*identity, "time_to_repair")))
    target = process.row
    name = model.links.identity(target) if process.kind == "links" and len(identity) > 2 else identity[1]
    picked: Picked = ("down", (identity[1], process.kind, target))
    table = model.tables()[process.kind]
    exact_clock = process.uptime.distribution == "constant" or (
        process.repair.distribution == "constant" and process.repair.mean > 0
    )

    def advance(offset: Number, duration: Duration, field: str, stream: Random) -> Number:
        binary_offset = float(offset)
        try:
            step = draw_value(duration, stream)
            end = binary_offset + step
            # The binary64 clock must advance even when the published time is exact.
            if isfinite(end) and (end > binary_offset or duration.mean == 0):
                if not exact_clock:
                    return end
                exact_step = duration.mean if duration.distribution == "constant" else step
                exact_end = exact_number(offset) + exact_number(exact_step)
                if isfinite(exact_end):
                    return exact_end
        except (OverflowError, ValueError, ZeroDivisionError):
            pass
        raise refuse(
            "range",
            f"Process on {name!r}: {field} cannot advance binary64 time at {binary_offset}",
            model.place(int(table.column(field).place[target])),
            elements=(name,),
        )

    end: Number = 0
    while end < horizon:
        start = advance(end, process.uptime, "time_to_failure", uptimes)
        if start >= horizon:
            return
        end = advance(start, process.repair, "time_to_repair", repairs)
        yield TimedFault(start, end, (picked,), model=producer)


@dataclass(frozen=True, slots=True)
class EffectiveTimeCase:
    """Snapshot consequences and drain actions of all causes active together.

    Two cases with the same failures, drains and capacities are the same state: equality leaves out `causes`,
    the active faults, and the `tasks` and `reactions`, each with the position of its phase. The faults and
    the tasks that are down now give `failures`. The other tasks and the reactions, groups that automation
    drains, give `drains`. `capacities` has the row and the capacity of each link that work gave another one
    than the model writes, whole, without what its lost circuits take.
    """

    failures: CaseRows
    drains: PlanState
    causes: tuple[TimedFault, ...] = dataclass_field(default=(), compare=False)
    tasks: tuple[tuple[TimedTask, int], ...] = dataclass_field(default=(), compare=False)
    reactions: tuple[tuple[HealthGroup, int], ...] = dataclass_field(default=(), compare=False)
    # Which model's rows these are, as model equality compares models: what is written, so every table
    # the rows number. An equal model, such as the same file read again, reads them alike.
    # Only the empty state, which fits any model, needs none.
    model: str | None = dataclass_field(default=None, compare=False)
    capacities: tuple[tuple[int, int | Fraction], ...] = ()


class TimeCaseResolver:
    """Resolve active causes after each change. Retain one resolver to reuse the network indices."""

    def __init__(self, model: Model) -> None:
        self.model = model
        self._consequences = Consequences(model)
        self._topology = LinkDirections(model.links, model.nodes)
        self._drains: DrainActions | None = None
        self._expanded: dict[CauseRow, ExpandedTask] = {}
        self._state: StateReader | None = None

    @property
    def _reader(self) -> StateReader:
        if self._state is None:
            self._state = StateReader(self._consequences, model_identity(self.model))
        return self._state

    def broken(
        self, active: Iterable[TimedFault], tasks: Iterable[tuple[TimedTask, int]] = ()
    ) -> tuple[tuple[Breach, ...], ...]:
        """The broken bounds of each group of `TimeRequest.groups`. A group without any is healthy.

        `tasks` pairs each task under way with the position of its phase. A drain breaks no bound.
        """
        active, tasks = tuple(active), tuple(tasks)
        self._check_events(active, tasks)
        return self._reader.broken(*_causes(active), _down(tasks))

    def usage(
        self,
        active: Iterable[TimedFault],
        tasks: Iterable[tuple[TimedTask, int]] = (),
        drains: Iterable[tuple[HealthGroup, int]] = (),
    ) -> tuple[int, ...]:
        """The places used in each of `TimeRequest.limits`.

        A task and a drained group use all that would be down if their own element were, whatever the phase.
        """
        active, tasks, drains = tuple(active), tuple(tasks), tuple(drains)
        self._check_events(active, tasks, drains)
        return self._reader.usage(
            *_causes(active), _targets(task for task, _ in tasks), _targets(group for group, _ in drains)
        )

    def touched(
        self,
        task: TimedTask,
        active: Iterable[TimedFault] = (),
        tasks: Iterable[tuple[TimedTask, int]] = (),
    ) -> tuple[int, ...]:
        """The groups with a member that the task takes and nothing else has taken.

        The active failures take members, and so do the `tasks` under way, whatever their phase.
        """
        active, tasks = tuple(active), tuple(tasks)
        self._check_events(active, (*tasks, (task, 0)))
        if not task.phases:
            return ()
        (target,) = _targets((task,))
        faults, grouped = _causes(active)
        return self._reader.touched((*faults, *_targets(other for other, _ in tasks)), grouped, target)

    def failed(self, task: TimedTask, active: Iterable[TimedFault]) -> bool:
        """Whether the failures alone take down or drop everything that the task works on."""
        active = tuple(active)
        self._check_events(active, ((task, 0),))
        assert task.cause is not None
        _, kind, target = task.cause
        ordinary, grouped = _causes(active)
        effects = [
            effect for effect in self._consequences.effects(ordinary, grouped=grouped) if effect is not None
        ]
        if isinstance(target, DirectedFailure):
            wires = target.wires
            return bool(wires) and all(
                any(
                    wire.link in effect.links or (wire.link, wire.from_) in effect.edges for effect in effects
                )
                for wire in wires
            )
        leaves = self._reader.elements.leaves(kind, target)
        return bool(leaves) and out_of_service(*effects).issuperset(leaves)

    def unmet(
        self,
        task: TimedTask,
        active: Iterable[TimedFault],
        tasks: Iterable[tuple[TimedTask, int]] = (),
        *,
        replacing: Iterable[TimedFault] = (),
    ) -> tuple[Breach, ...]:
        """The bounds of the plan's `require` that do not hold on the task's element before it starts.

        Failures and the `tasks` under way that are down now count. A drain breaks no bound. `min_up` leaves
        out the failures in `replacing`, those of a value that waiting work replaces.
        """
        active, tasks, replacing = tuple(active), tuple(tasks), tuple(replacing)
        self._check_events(active, (*tasks, (task, 0)), added=replacing)
        if not task.bounds:
            return ()
        work = _down(tasks)
        kept = active if not replacing else tuple(fault for fault in active if fault not in replacing)

        def out(faults: tuple[TimedFault, ...], dropped: bool) -> set[Leaf]:
            ordinary, grouped = _causes(faults)
            down, drop = self._consequences.effects((*ordinary, *work), grouped=grouped)
            return out_of_service(down, drop if dropped else None)

        lost = {"min_up": out(kept, False), "min_passing": out(active, True)}
        found: list[Breach] = []
        for bound in task.bounds:
            value = sum(not lost[bound.name].issuperset(leaves) for leaves in bound.members)
            if value < bound.limit:
                found.append(Breach(bound.name, bound.index, value, bound.limit))
        return tuple(found)

    def _effect(
        self,
        faults: Iterable[TimedFault],
        extra: tuple[Picked, ...] = (),
        *,
        grouped: bool = False,
        tasks: Iterable[tuple[TimedTask, int]] = (),
    ) -> CaseRows:
        ordinary, expanded = _causes(faults)
        ordinary = (*ordinary, *_down(tasks))
        if grouped:
            expanded = (*expanded, *extra)
        else:
            ordinary = (*ordinary, *extra)
        return self._consequences.resolve(ordinary, False, grouped=expanded)

    def on_base(self, base: EffectiveTimeCase, faults: Iterable[TimedFault]) -> CaseRows:
        """Resolve added faults together with all that is down in the base, without reading time facts.

        The base's faults and the added ones must come from this resolver's model.
        """
        faults = tuple(faults)
        self._check_events(base.causes, base.tasks, added=faults)
        return self._effect((*base.causes, *faults), tasks=base.tasks)

    def _on_base(self, base: EffectiveTimeCase, picks: tuple[Picked, ...], *, grouped: bool) -> CaseRows:
        """Resolve this model's own causes, as a planned case names them, on the base."""
        self._check_events(base.causes, base.tasks)
        return self._effect(base.causes, picks, grouped=grouped, tasks=base.tasks)

    def _check_detection(self, case: CaseRows) -> None:
        cut = self._consequences.forwarding_links(case.links) | {link for link, _ in case.edges}
        forwarding = self.model.links.column("forwards")
        live_ends = {
            node for link in cut if forwarding.value_at(link) for node in self._topology.rows(link)
        } - set(case.nodes)
        for node in sorted(live_ends):
            # The effective case identifies the live end that must report the loss.
            required_fact(self.model, self.model.nodes, node, "detection_time")

    def validate(self, faults: tuple[TimedFault, ...]) -> CaseRows:
        """Check facts read by these active faults and return their snapshot consequences."""
        self._check_events(faults)
        return self._failures(faults)

    def _failures(
        self, faults: tuple[TimedFault, ...], tasks: tuple[tuple[TimedTask, int], ...] = ()
    ) -> CaseRows:
        for fault in faults:
            if fault.start < fault.end:
                for pick in fault.causes:
                    _, (_, kind, row) = pick
                    if kind == "domains":
                        assert isinstance(row, int)
                        check_drop_target(self.model, pick, fact_place(self.model, self.model.domains, row))
        result = self._effect(faults, tasks=tasks)
        self._check_detection(result)
        return result

    def resolve(
        self,
        active: Iterable[TimedFault],
        *,
        tasks: Iterable[tuple[TimedTask, int]] = (),
        drains: Iterable[tuple[HealthGroup, int]] = (),
        capacities: Iterable[tuple[int, Number]] = (),
    ) -> EffectiveTimeCase:
        """Resolve active faults, tasks under way and groups that automation drains.

        Each task and group comes with the position of its phase, from 0. A task whose phase is `down` joins
        the failures. All other phases drain, and a hard drain wins over a soft one on the same element.
        `capacities` pairs the rows of links with the capacity they have now. Those that the model writes
        change nothing.
        """
        active, tasks, drains = tuple(active), tuple(tasks), tuple(drains)
        self._check_events(active, tasks, drains)
        changed = self._changed(capacities)
        failures = self._failures(active, tasks)
        state = PlanState()
        if drains or any(task.phases for task, _ in tasks):
            if self._drains is None:
                self._drains = DrainActions(self.model)
            state = self._drains.state(
                tuple((self._expand(task), task.phases[phase].drain) for task, phase in tasks if task.phases),
                reactions=tuple(
                    (self._expand(group), self._phases(group)[phase].drain) for group, phase in drains
                ),
            )
        return EffectiveTimeCase(
            failures,
            state,
            tuple(fault for fault in active if fault.start < fault.end),
            tasks,
            drains,
            model_identity(self.model),
            changed,
        )

    def _changed(self, capacities: Iterable[tuple[int, Number]]) -> tuple[tuple[int, int | Fraction], ...]:
        changed: dict[int, int | Fraction] = {}
        forwards = self._consequences.forwards
        for row, written in capacities:
            if type(row) is not int or not 0 <= row < len(forwards) or not forwards[row]:
                raise ValueError(f"capacities: {row!r} is not the row of a link that carries traffic")
            name = self.model.links.identity(row)
            if type(written) not in (int, float, Fraction) or not 0 < written < inf:
                raise ValueError(f"the capacity of {name!r} must be a number above zero, not {written!r}")
            amount = model_number(written)
            if changed.setdefault(row, amount) != amount:
                raise ValueError(f"capacities give {name!r} two values")
        links = self.model.links
        now = {row: link_capacity(links, row) for row in changed}
        other = tuple((row, amount) for row, amount in sorted(changed.items()) if amount != now[row])
        if other and ("links", "capacity") not in changing_fields(self.model.tables()):
            raise ValueError(
                f"no campaign of this model changes a capacity, as that of {links.identity(other[0][0])!r}"
            )
        for row, _ in other:
            if isinstance(now[row], Mapping):
                raise ValueError(
                    f"the capacity of {links.identity(row)!r} differs by direction, so no work changes it"
                )
        return other

    def _phases(self, group: HealthGroup) -> tuple[Phase, ...]:
        return self._reader.policies[group.policy].phases

    def _expand(self, item: TimedTask | HealthGroup) -> ExpandedTask:
        assert item.cause is not None and self._drains is not None
        if item.cause not in self._expanded:
            name, kind, target = item.cause
            self._expanded[item.cause] = self._drains.expand(name, cast(Target, kind), target)
        return self._expanded[item.cause]

    def _check_events(
        self,
        active: tuple[TimedFault, ...],
        tasks: tuple[tuple[TimedTask, int], ...] = (),
        drains: tuple[tuple[HealthGroup, int], ...] = (),
        *,
        added: tuple[TimedFault, ...] = (),
    ) -> None:
        """Refuse an event another model produced before its rows are read: rows are a model's own."""
        identity = model_identity(self.model)
        for kind, events in (("active fault", active), ("added fault", added)):
            # A caller can pass anything: its type is checked here, not assumed.
            for i, event in enumerate(cast(tuple[object, ...], events)):
                if not isinstance(event, TimedFault) or event.model != identity:
                    raise _foreign(f"{kind} {i}", getattr(event, "causes", event), "faults")
        for kind, plural, expected, pairs in (
            ("task", "tasks", TimedTask, tasks),
            ("drain", "groups", HealthGroup, drains),
        ):
            for i, pair in enumerate(cast(tuple[object, ...], pairs)):
                if not isinstance(pair, tuple) or len(cast(tuple[object, ...], pair)) != 2:
                    raise ValueError(f"{kind} {i} must pair one of the time request's {plural} with a phase")
                item, phase = cast(tuple[object, object], pair)
                if not isinstance(item, expected) or item.model != identity:
                    raise _foreign(f"{kind} {i}", getattr(item, "identity", item), plural)
                phases = item.phases if isinstance(item, TimedTask) else self._phases(item)
                # Work without phases has the position 0.
                if type(phase) is not int or not 0 <= phase < max(len(phases), 1):
                    raise ValueError(f"{kind} {i} {item.identity!r} has no phase {phase!r}")


def _foreign(event: str, what: object, plural: str) -> ValueError:
    return ValueError(
        f"{event} {what!r} comes from another model; take {plural} from this model's time request"
    )


def _causes(faults: Iterable[TimedFault]) -> tuple[tuple[Picked, ...], tuple[Picked, ...]]:
    """The causes active for some time, and among them those that also fail the groups they belong to."""
    ordinary: list[Picked] = []
    expanded: list[Picked] = []
    for fault in faults:
        if fault.start < fault.end:
            (expanded if fault.expand_groups else ordinary).extend(fault.causes)
    return tuple(ordinary), tuple(expanded)


def _targets(items: Iterable[TimedTask | HealthGroup]) -> tuple[Picked, ...]:
    """The elements of tasks or groups, as if each were down. A task without phases takes nothing."""
    return tuple(
        ("down", item.cause)
        for item in items
        if item.cause is not None and not (isinstance(item, TimedTask) and not item.phases)
    )


def _down(tasks: Iterable[tuple[TimedTask, int]]) -> tuple[Picked, ...]:
    """The elements of the tasks whose phase takes them down."""
    return _targets(task for task, phase in tasks if task.phases and task.phases[phase].down)


class KeyedCases:
    """Number cases by their authored causes: case 0 has none, then each new set of causes as it appears.

    Cases are not combined because their effects match: added causes can resolve them differently.
    """

    def __init__(self, consequences: Consequences, resolve: Callable[[tuple[Picked, ...]], CaseRows]) -> None:
        self._consequences = consequences
        self._resolve = resolve
        self.keys: dict[tuple[Picked, ...], int] = {}
        self.order: list[tuple[Picked, ...]] = []
        self.rows: list[CaseRows] = []
        self.causes: list[tuple[Cause, ...]] = []
        self.chances: list[Fraction] = []
        self.counts: list[int] = []
        self.traces: list[CaseTrace | None] = []
        self.trace_rows: list[CaseTraceRows | None] = []
        self.store(())

    def store(self, picks: tuple[Picked, ...]) -> int:
        """Return the case of these causes, adding it after the existing cases."""
        key = tuple(sorted(picks, key=pick_order))
        if (index := self.keys.get(key)) is not None:
            return index
        index = len(self.rows)
        self.keys[key] = index
        self.order.append(key)
        self.rows.append(self._resolve(key))
        self.causes.append(self._consequences.causes(cause for _, cause in key))
        self.chances.append(Fraction(0))
        self.counts.append(0)
        self.traces.append(None)
        self.trace_rows.append(None)
        return index

    def _weights(self, values: Sequence[Fraction | int]) -> tuple[CauseWeights, ...]:
        """Each case has one set of causes, which holds its whole weight."""
        return tuple(
            ((tuple(range(len(key))), value),) if value else ()
            for key, value in zip(self.order, values, strict=True)
        )

    def exact(self, study: StudyPlan | None) -> Cases:
        """Add every outcome with its chance; without a study the control has chance one."""
        for picked, chance in exact_picks(study) if study is not None else (((), Fraction(1)),):
            self.chances[self.store(picked)] += chance
        return pack_cases(
            self.rows,
            self.causes,
            chances=tuple(self.chances),
            cause_rows=tuple(self.order),
            cause_weights=self._weights(self.chances),
        )

    def draw(self, study: StudyPlan | None, iterations: int, seed: Seed) -> Iterator[int]:
        """Add each draw in order and yield its case."""
        draws = (
            draw_picks(study, iterations=iterations, seed=seed)
            if study is not None
            else ((0, ()) for _ in range(iterations))
        )
        for occurrence, (mode, picked) in enumerate(draws):
            index = self.store(picked)
            self.counts[index] += 1
            if self.traces[index] is None:
                self.traces[index] = (
                    occurrence,
                    mode,
                    tuple(self._consequences.cause(cause) for _, cause in picked),
                )
                self.trace_rows[index] = occurrence, mode, picked
            yield index

    def drawn(self) -> Cases:
        """Pack the drawn cases with their counts and first traces."""
        return pack_cases(
            self.rows,
            self.causes,
            occurrences=tuple(self.counts),
            traces=tuple(self.traces),
            cause_rows=tuple(self.order),
            trace_rows=tuple(self.trace_rows),
            cause_weights=self._weights(self.counts),
        )


def time_cases(
    resolver: TimeCaseResolver,
    time: TimeRequest,
    study: StudyPlan | None,
    iterations: int | None,
    seed: int | None,
    *,
    drawn_demand: bool = False,
) -> tuple[Cases, tuple[TimedRun, ...]]:
    """Retain authored causes and per-occurrence histories alongside the initial cases.

    With `drawn_demand` every draw is a run of its own, as with failure processes.
    """
    separate = drawn_demand or time.separate
    grouped = study is not None and study.expand_groups
    identity = model_identity(resolver.model)
    outages = tuple(outage for outage in time.outages if outage.start == 0)
    # Validate later outages by ordered boundary, without modelling detection or routing timers.
    later = sorted({t for fault in time.outages for t in (fault.start, fault.end) if 0 < t < time.horizon})
    at_zero = tuple(pick for outage in outages for pick in outage.causes)
    sources: dict[tuple[Picked, ...], SourceCase] = {}

    def plan(key: tuple[Picked, ...]) -> CaseRows:
        # The key remains the authored case. Its rows describe the actual state at zero, which is the
        # published source case together with the outages' picks.
        rows = resolver.validate((TimedFault(0, time.horizon, key, grouped, identity), *outages))
        sources[key] = SourceCase(tuple(dict.fromkeys(sorted((*key, *at_zero), key=pick_order))), rows)
        return rows

    keyed = KeyedCases(resolver._consequences, plan)  # pyright: ignore[reportPrivateUsage]

    def timed(
        case: int,
        initial: TimedFault,
        *,
        chance: Fraction | None = None,
        count: int | None = None,
        occurrence: int | None = None,
        control: bool = False,
    ) -> TimedRun:
        return TimedRun(
            case,
            initial,
            chance,
            count,
            occurrence,
            control,
            source=sources[initial.causes],
            seed=seed,
            model=identity,
        )

    def faults() -> list[TimedFault]:
        return [TimedFault(0, time.horizon, key, grouped, identity) for key in keyed.order]

    def validate_later(fault: TimedFault) -> None:
        for instant in later:
            active = tuple(outage for outage in time.outages if outage.start <= instant < outage.end)
            resolver.validate((fault, *active))

    runs: list[TimedRun] = []
    if iterations is None:
        cases = keyed.exact(study)
        for i, initial in enumerate(faults()):
            validate_later(initial)
            chance = keyed.chances[i]
            runs.append(timed(i, initial, chance=chance, control=not chance))
        return cases, tuple(runs)

    assert seed is not None
    for occurrence, i in enumerate(keyed.draw(study, iterations, seed)):
        if separate:
            runs.append(
                timed(
                    i,
                    TimedFault(0, time.horizon, keyed.order[i], grouped, identity),
                    count=1,
                    occurrence=occurrence,
                )
            )
    initial_faults = faults()
    for initial in initial_faults:
        validate_later(initial)
    if not separate:
        runs = [
            timed(i, fault, count=keyed.counts[i], control=not keyed.counts[i])
            for i, fault in enumerate(initial_faults)
        ]
    else:
        runs.insert(0, timed(0, initial_faults[0], count=0, control=True))
    return keyed.drawn(), tuple(runs)
