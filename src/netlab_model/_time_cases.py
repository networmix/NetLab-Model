"""Draw renewal faults and resolve the cases a simulator observes."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from fractions import Fraction
from heapq import merge
from math import exp, gamma, isfinite, log, log1p
from random import Random
from statistics import NormalDist
from typing import cast

from ._consequences import CaseRows, Cases, CaseTrace, Cause, Consequences, Picked, pack_cases, pick_order
from ._grammar import address_order
from ._integer_text import exact_number, model_number
from ._link_directions import DirectedFailure, LinkDirections
from ._maintenance import DrainActions, DrainTarget, PlanState
from ._model import Model
from ._question_reading import written_field
from ._random_stream import seeded_stream
from ._records import Number, refuse
from ._studies import StudyPlan, draw_picks, exact_picks
from ._time import (
    FailureProcess,
    TimedFault,
    TimedTask,
    TimeRequest,
    check_drop_target,
    check_producer,
    model_identity,
)
from ._time_facts import Duration, fact_place, required_fact

_NORMAL = NormalDist()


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


def _draw(spec: Duration, stream: Random) -> float:
    mean = float(spec.mean)
    if not isfinite(mean) or spec.mean > 0 and not mean:
        raise ValueError("unrepresentable mean")
    if spec.distribution == "constant" or not mean:
        return mean
    uniform = stream.random()
    while not uniform:
        uniform = stream.random()
    if spec.distribution == "lognormal":
        assert spec.parameter is not None
        sigma = float(spec.parameter)
        return exp(log(mean) - sigma * sigma / 2 + sigma * _NORMAL.inv_cdf(uniform))
    e = -log1p(-uniform)
    if spec.distribution == "weibull":
        assert spec.parameter is not None
        shape = float(spec.parameter)
        return (mean / gamma(1 + 1 / shape)) * e ** (1 / shape)
    return e * mean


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
            draw = _draw(duration, stream)
            end = binary_offset + draw
            # The binary64 clock must advance even when the published time is exact.
            if isfinite(end) and (end > binary_offset or duration.mean == 0):
                if not exact_clock:
                    return end
                step = duration.mean if duration.distribution == "constant" else draw
                exact_end = exact_number(offset) + exact_number(step)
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

    Two cases with the same failures and drains are the same state: equality leaves out `causes`, the active
    faults whose joint resolution gives `failures`, and the `tasks` and `mitigations` that give `drains`.
    """

    failures: CaseRows
    drains: PlanState
    causes: tuple[TimedFault, ...] = dataclass_field(default=(), compare=False)
    tasks: tuple[TimedTask, ...] = dataclass_field(default=(), compare=False)
    mitigations: tuple[TimedFault, ...] = dataclass_field(default=(), compare=False)
    # Which model's rows these are, as model equality compares models: what is written, so every table
    # the rows number. An equal model, such as the same file read again, reads them alike.
    # Only the empty state, which fits any model, needs none.
    model: str | None = dataclass_field(default=None, compare=False)


class TimeCaseResolver:
    """Resolve active causes after each change. Retain one resolver to reuse the network indices."""

    def __init__(self, model: Model) -> None:
        self.model = model
        self._consequences = Consequences(model)
        self._topology = LinkDirections(model.links, model.nodes)
        self._drains: DrainActions | None = None

    def mitigation_time(self, fault: TimedFault, index: int) -> Number | str:
        """Return the monitor time of the fault's cause at `index`, or 'never' if none is written.

        The fault must come from this resolver's model, as `resolve` requires. The monitor is read on the
        cause's originating element, not on a link that it drops indirectly.
        """
        self._check_events((), (), (fault,))
        if type(index) is not int or not 0 <= index < len(fault.causes):
            raise ValueError(f"mitigation_time: the fault has no cause {index!r}")
        return self._mitigation_time(fault.causes[index])

    def _mitigation_time(self, pick: Picked) -> Number | str:
        model = self.model
        _, (_, kind, row) = pick
        target = row.selected.link if isinstance(row, DirectedFailure) else row
        if kind == "domains":
            check_drop_target(model, pick, fact_place(model, model.domains, target))
        value = written_field(model.tables()[kind], target, "mitigation_time")
        return "never" if value in (None, "never") else model_number(cast(Number, value))

    def _effect(
        self, faults: Iterable[TimedFault], extra: tuple[Picked, ...] = (), *, grouped: bool = False
    ) -> CaseRows:
        ordinary: list[Picked] = []
        expanded: list[Picked] = []
        for fault in faults:
            if fault.start == fault.end:
                continue
            (expanded if fault.expand_groups else ordinary).extend(fault.causes)
        (expanded if grouped else ordinary).extend(extra)
        return self._consequences.resolve(ordinary, False, grouped=expanded)

    def on_base(self, base: EffectiveTimeCase, faults: Iterable[TimedFault]) -> CaseRows:
        """Resolve added faults together with the base's active faults, without reading time facts.

        The base's faults and the added ones must come from this resolver's model.
        """
        faults = tuple(faults)
        self._check_events(base.causes, (), (), added=faults)
        return self._effect((*base.causes, *faults))

    def _on_base(self, base: EffectiveTimeCase, picks: tuple[Picked, ...], *, grouped: bool) -> CaseRows:
        """Resolve this model's own causes, as a planned case names them, on the base."""
        self._check_events(base.causes, (), ())
        return self._effect(base.causes, picks, grouped=grouped)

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
        self._check_events(faults, (), ())
        return self._failures(faults)

    def _failures(self, faults: tuple[TimedFault, ...]) -> CaseRows:
        for fault in faults:
            if fault.start < fault.end:
                for pick in fault.causes:
                    if pick[0] == "drop":
                        self._mitigation_time(pick)
        result = self._effect(faults)
        self._check_detection(result)
        return result

    def resolve(
        self,
        active: Iterable[TimedFault],
        *,
        tasks: Iterable[TimedTask] = (),
        mitigations: Iterable[TimedFault] = (),
    ) -> EffectiveTimeCase:
        """Resolve active faults, tasks and monitors that have reached their mitigation time."""
        active = tuple(active)
        tasks = tuple(tasks)
        mitigations = tuple(mitigations)
        self._check_events(active, tasks, mitigations)
        failures = self._failures(active)
        active = tuple(fault for fault in active if fault.start < fault.end)
        active_tasks = tuple(task.actions for task in tasks)
        due = tuple(
            TimedFault(fault.start, fault.end, drops, fault.expand_groups)
            for fault in mitigations
            if (
                drops := tuple(
                    pick
                    for pick in fault.causes
                    if pick[0] == "drop" and self._mitigation_time(pick) != "never"
                )
            )
        )
        if not active_tasks and not due:
            return EffectiveTimeCase(
                failures, PlanState(), active, tasks, mitigations, model_identity(self.model)
            )
        if self._drains is None:
            self._drains = DrainActions(self.model)
        mitigation: set[DrainTarget] = set()
        if due:
            down = tuple(
                TimedFault(fault.start, fault.end, cuts, fault.expand_groups)
                for fault in active
                if (cuts := tuple(pick for pick in fault.causes if pick[0] == "down"))
            )
            case = self._effect((*down, *due))
            mitigation = self._drains.targets(case.drop_nodes, case.drop_links)
            mitigation.update(("links", link, node) for link, node in case.drop_edges)
        return EffectiveTimeCase(
            failures,
            self._drains.state(active_tasks, mitigation=mitigation),
            active,
            tasks,
            mitigations,
            model_identity(self.model),
        )

    def _check_events(
        self,
        active: tuple[TimedFault, ...],
        tasks: tuple[TimedTask, ...],
        mitigations: tuple[TimedFault, ...],
        *,
        added: tuple[TimedFault, ...] = (),
    ) -> None:
        """Refuse an event another model produced before its rows are read: rows are a model's own."""
        identity = model_identity(self.model)
        named: tuple[tuple[str, str, type[TimedFault | TimedTask], tuple[object, ...]], ...] = (
            ("active fault", "faults", TimedFault, active),
            ("task", "tasks", TimedTask, tasks),
            ("mitigation", "faults", TimedFault, mitigations),
            ("added fault", "faults", TimedFault, added),
        )
        for kind, plural, expected, events in named:
            # A caller can pass anything: its type is checked here, not assumed.
            for i, event in enumerate(cast(tuple[object, ...], events)):
                if not isinstance(event, expected) or event.model != identity:
                    what = event.identity if isinstance(event, TimedTask) else getattr(event, "causes", event)
                    raise ValueError(
                        f"{kind} {i} {what!r} comes from another model; take {plural} from this model's "
                        "time request"
                    )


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
        return index

    def exact(self, study: StudyPlan | None) -> Cases:
        """Add every outcome with its chance; without a study the control has chance one."""
        for picked, chance in exact_picks(study) if study is not None else (((), Fraction(1)),):
            self.chances[self.store(picked)] += chance
        return pack_cases(self.rows, self.causes, chances=tuple(self.chances))

    def draw(self, study: StudyPlan | None, iterations: int, seed: int) -> Iterator[int]:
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
            yield index

    def drawn(self) -> Cases:
        """Pack the drawn cases with their counts and first traces."""
        return pack_cases(self.rows, self.causes, occurrences=tuple(self.counts), traces=tuple(self.traces))


def time_cases(
    resolver: TimeCaseResolver,
    time: TimeRequest,
    study: StudyPlan | None,
    iterations: int | None,
    seed: int | None,
) -> tuple[Cases, tuple[TimedRun, ...]]:
    """Retain authored causes and per-occurrence histories alongside the initial cases."""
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
        if time.processes:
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
    if not time.processes:
        runs = [
            timed(i, fault, count=keyed.counts[i], control=not keyed.counts[i])
            for i, fault in enumerate(initial_faults)
        ]
    else:
        runs.insert(0, timed(0, initial_faults[0], count=0, control=True))
    return keyed.drawn(), tuple(runs)
