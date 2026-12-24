"""Build studies from resolved failure records and network consequences."""

from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from fractions import Fraction
from heapq import nsmallest
from itertools import accumulate, combinations
from math import comb, inf, log, prod
from random import Random
from typing import cast

from ._columns import State
from ._consequences import (
    HEALTHY,
    CaseRows,
    Cases,
    CaseTraceRows,
    Cause,
    CauseWeights,
    Consequences,
    Picked,
    pack_cases,
    pick_order,
)
from ._failures import FailureEffect, FailureRecords, FailureSet
from ._integer_text import decimal_text, model_number
from ._random import Seed, log_weight, seeded_stream
from ._records import Entry, Number, Place, refuse
from ._schema import ASK, mapping
from ._tables import Table

_EXACT_CEILING = cast(int, mapping(ASK["question"])["exact_ceiling"])


@dataclass(frozen=True, slots=True)
class StudySet:
    name: str
    pick: FailureSet


@dataclass(frozen=True, slots=True)
class StudyMode:
    weight: Number
    sets: tuple[StudySet, ...]
    effect: FailureEffect = "down"


@dataclass(frozen=True, slots=True)
class StudyPlan:
    name: str
    modes: tuple[StudyMode, ...]
    expand_groups: bool


def plans(failures: Table, records: FailureRecords, owner: str, row: int) -> tuple[StudyPlan, ...]:
    studies = records.studies.get(owner)
    if studies is None or studies.state[row] != State.STATED:
        return ()
    sets: dict[int, StudySet] = {}
    return tuple(study_plan(failures, records, int(target), sets) for target in studies.targets_at(row))


def check_pools(studies: Iterable[StudyPlan]) -> None:
    for study in studies:
        for mode in study.modes:
            for item in mode.sets:
                _check_pool(item)


def study_plan(
    failures: Table, records: FailureRecords, row: int, sets: dict[int, StudySet] | None = None
) -> StudyPlan:
    """The modes of a failure policy, or of a set that is drawn by itself."""
    declared = failures.addresses
    known: dict[int, StudySet] = {} if sets is None else sets

    def named(row: int) -> StudySet:
        if row not in known:
            known[row] = StudySet(declared[row], records.sets[row])
        return known[row]

    name = declared[row]
    policy = records.policies.get(row)
    if policy is None:
        return StudyPlan(name, (StudyMode(1, (named(row),)),), False)
    modes = tuple(
        StudyMode(
            mode.weight,
            tuple(
                named(item) if isinstance(item, int) else StudySet(f"{name}/modes/[{i}]/failures/[{j}]", item)
                for j, item in enumerate(mode.failures)
            ),
            mode.effect,
        )
        for i, mode in enumerate(policy.modes)
    )
    return StudyPlan(name, modes, policy.expand_groups)


def _check_pool(item: StudySet) -> None:
    """Refuse to take or pick more elements than have the values that the question reads."""
    pick = item.pick
    if pick.written is None:
        return
    if not len(pick.pool):
        raise refuse(
            "selection-finds-nothing",
            f"Failure set {item.name!r}: no element matches the values that the question reads. A static "
            "question reads those at the start, and on the state of a run the capacities of that state",
            cast(dict[str, Entry], pick.written.value)[pick.kind].place,
            elements=(item.name,),
        )
    if pick.pick != "any" or not isinstance(pick.amount, int):
        return
    size = len(pick.pool) if pick.weights is None else sum(weight > 0 for weight in pick.weights)
    if pick.amount > size:
        raise refuse(
            "range",
            f"Failure set {item.name!r} picks {pick.amount} elements, but only {size} match the values "
            "that the question reads",
            pick.written.place,
            elements=(item.name,),
        )


def _count(pick: FailureSet) -> int:
    size = len(pick.pool)
    if pick.chances is not None:
        return 1 << sum(0 < chance < 1 for chance in pick.chances)
    if pick.pick == "probability":
        return 1 if pick.amount in (0, 1) else 1 << size
    if not isinstance(pick.amount, int):
        return 1
    if pick.weights is not None:
        size = sum(weight > 0 for weight in pick.weights)
    return comb(size, pick.amount)


def _outcome_count(study: StudyPlan) -> int:
    return sum(prod(_count(item.pick) for item in mode.sets) for mode in study.modes if mode.weight > 0)


def case_bound(study: StudyPlan, iterations: int | None) -> int:
    """The most cases that a study with these pools can have, case 0 included."""
    most = _outcome_count(study)
    if iterations is not None and most >= iterations:
        return iterations + 1
    if most > _EXACT_CEILING:
        return most + 1
    return len({(), *(tuple(sorted(picked, key=pick_order)) for picked, _ in exact_picks(study))})


def check_ceiling(
    studies: Sequence[StudyPlan], places: Callable[[StudyPlan], tuple[Place, ...]] | None = None
) -> None:
    for study in studies:
        total = _outcome_count(study)
        if total > _EXACT_CEILING:
            raise refuse(
                "not-implemented",
                f"study {study.name!r} has {decimal_text(total)} exact outcomes. "
                "Write iterations and seed for a drawn study",
                *(places(study) if places is not None else ()),
                elements=(study.name,),
            )


def _weighted(weights: tuple[Number, ...], count: int) -> Iterator[tuple[tuple[int, ...], Fraction]]:
    exact = {row: Fraction(model_number(weight)) for row, weight in enumerate(weights) if weight > 0}
    if count == len(exact) or len(set(exact.values())) == 1:
        chance = Fraction(1, comb(len(exact), count))
        for part in combinations(exact, count):
            yield part, chance
        return
    # Every order ending in a given last element arrives from the same smaller subset.
    # Its remaining weight is independent of the order used to reach that subset.
    total = sum(exact.values(), Fraction(0))
    previous: dict[tuple[int, ...], tuple[Fraction, Fraction]] = {(): (Fraction(1), total)}

    def outcomes(size: int) -> Iterator[tuple[tuple[int, ...], tuple[Fraction, Fraction]]]:
        for part in combinations(exact, size):
            chance = Fraction(0)
            remaining = total
            for i, row in enumerate(part):
                weight = exact[row]
                prefix_chance, prefix_remaining = previous[part[:i] + part[i + 1 :]]
                chance += prefix_chance * weight / prefix_remaining
                remaining -= weight
            yield part, (chance, remaining)

    for size in range(1, count):
        previous = dict(outcomes(size))
    for part, (chance, _) in outcomes(count):
        yield part, chance


def _outcomes(pick: FailureSet) -> Iterator[tuple[tuple[int, ...], Fraction]]:
    size = len(pick.pool)
    if pick.chances is not None:
        certain = {i for i, chance in enumerate(pick.chances) if chance == 1}
        open_ = {i: Fraction(chance) for i, chance in enumerate(pick.chances) if 0 < chance < 1}
        for count in range(len(open_) + 1):
            for part in combinations(open_, count):
                yield (
                    tuple(sorted(certain.union(part))),
                    prod((p if i in part else 1 - p for i, p in open_.items()), start=Fraction(1)),
                )
        return
    if _count(pick) == 1:
        if pick.pick == "probability" and pick.amount == 0:
            yield (), Fraction(1)
        elif pick.weights is not None:
            yield tuple(i for i, weight in enumerate(pick.weights) if weight > 0), Fraction(1)
        else:
            yield tuple(range(size)), Fraction(1)
        return
    if pick.pick == "probability":
        p = Fraction(model_number(cast(Number, pick.amount)))
        for count in range(size + 1):
            chance = p**count * (1 - p) ** (size - count)
            for part in combinations(range(size), count):
                yield part, chance
        return
    count = cast(int, pick.amount)
    if pick.weights is None:
        chance = Fraction(1, comb(size, count))
        for part in combinations(range(size), count):
            yield part, chance
    else:
        yield from _weighted(pick.weights, count)


def _chosen(item: StudySet, indices: Iterable[int], default: FailureEffect) -> Iterator[Picked]:
    for index in indices:
        row = int(item.pick.pool[index])
        target = row if item.pick.directed is None else item.pick.directed[row]
        yield item.pick.effect or default, (item.name, item.pick.kind, target)


def unique_pick(item: StudySet) -> tuple[Picked, ...] | None:
    """The one static outcome of a deterministic set, or None if it leaves a choice."""
    if _count(item.pick) != 1:
        return None
    ((selected, _),) = _outcomes(item.pick)
    return tuple(_chosen(item, selected, "down"))


def _product(
    pending: Sequence[StudySet], index: int, combined: list[Picked], chance: Fraction, effect: FailureEffect
) -> Iterator[tuple[list[Picked], Fraction]]:
    if index == len(pending):
        yield combined, chance
        return
    item = pending[index]
    size = len(combined)
    for selected, weight in _outcomes(item.pick):
        combined.extend(_chosen(item, selected, effect))
        yield from _product(pending, index + 1, combined, chance * weight, effect)
        del combined[size:]


def _mode_outcomes(mode: StudyMode, chance: Fraction) -> Iterator[tuple[list[Picked], Fraction]]:
    # Only independent factors above one branch here. The exact ceiling bounds their depth.
    variable: list[StudySet] = []
    fixed: list[Picked] = []
    for item in mode.sets:
        if _count(item.pick) == 1:
            ((selected, _),) = _outcomes(item.pick)
            fixed.extend(_chosen(item, selected, mode.effect))
        else:
            variable.append(item)
    yield from _product(variable, 0, fixed, chance, mode.effect)


def exact_picks(study: StudyPlan) -> Iterator[tuple[tuple[Picked, ...], Fraction]]:
    weights = [Fraction(model_number(mode.weight)) for mode in study.modes]
    total = sum(weights)
    for mode, weight in zip(study.modes, weights, strict=True):
        if weight:
            for chosen, chance in _mode_outcomes(mode, weight / total):
                yield tuple(chosen), chance


def exact_cases(study: StudyPlan, consequences: Consequences) -> Cases:
    chances = {HEALTHY: Fraction(0)}
    weights = _CauseWeights()
    for chosen, chance in exact_picks(study):
        case = consequences.resolve(chosen, study.expand_groups)
        chances[case] = chances.get(case, Fraction(0)) + chance
        weights.add(case, chosen, chance)
    order = sorted(chances)
    causes, cause_weights = weights.indexed(order)
    return pack_cases(
        order,
        [_display(consequences, picks) for picks in causes],
        chances=tuple(chances[case] for case in order),
        cause_rows=causes,
        cause_weights=cause_weights,
    )


def _display(consequences: Consequences, picks: Iterable[Picked]) -> tuple[Cause, ...]:
    return consequences.causes({cause for _, cause in picks})


class _CauseWeights:
    def __init__(self) -> None:
        self.weights: dict[CaseRows, dict[frozenset[Picked], Fraction | int]] = {}

    def add(self, case: CaseRows, chosen: tuple[Picked, ...], weight: Fraction | int) -> None:
        if weight:
            groups = self.weights.setdefault(case, {})
            key = frozenset(chosen)
            groups[key] = groups.get(key, 0) + weight

    def indexed(
        self, order: Sequence[CaseRows]
    ) -> tuple[tuple[tuple[Picked, ...], ...], tuple[CauseWeights, ...]]:
        causes: list[tuple[Picked, ...]] = []
        weights: list[CauseWeights] = []
        for case in order:
            groups = self.weights.get(case, {})
            picks = tuple(sorted({pick for group in groups for pick in group}, key=pick_order))
            indices = {pick: index for index, pick in enumerate(picks)}
            causes.append(picks)
            weights.append(
                tuple(
                    sorted(
                        (tuple(sorted(indices[pick] for pick in group)), weight)
                        for group, weight in groups.items()
                    )
                )
            )
        return tuple(causes), tuple(weights)


@dataclass(frozen=True, slots=True)
class _DrawRule:
    pool: range
    count: int | None = None
    probability: Fraction | None = None
    chances: tuple[Fraction, ...] | None = None
    positive: tuple[tuple[int, float], ...] | None = None

    @classmethod
    def from_pick(cls, pick: FailureSet) -> "_DrawRule":
        pool = range(len(pick.pool))
        if pick.chances is not None:
            return cls(pool, chances=tuple(map(Fraction, pick.chances)))
        if pick.pick == "probability":
            return cls(pool, probability=Fraction(model_number(cast(Number, pick.amount))))
        if not isinstance(pick.amount, int):
            return cls(pool)
        count = pick.amount
        if pick.weights is None:
            return cls(pool, count)
        positive = tuple((index, log_weight(weight)) for index, weight in enumerate(pick.weights) if weight)
        return cls(pool, count, positive=positive)

    def select(self, rng: Random) -> tuple[int, ...]:
        if self.probability is not None:
            return tuple(index for index in self.pool if rng.random() < self.probability)
        if self.chances is not None:
            return tuple(index for index, chance in enumerate(self.chances) if rng.random() < chance)
        if self.count is None:
            return tuple(self.pool)
        if self.positive is None:
            return tuple(sorted(rng.sample(self.pool, self.count)))
        # Store only scores to avoid a tracked tuple for each candidate.
        scores = [
            log(-log(uniform)) - log_weight if (uniform := rng.random()) else inf
            for _, log_weight in self.positive
        ]
        # Ties keep input order, which from_pick builds in ascending candidate index.
        selected = nsmallest(self.count, range(len(scores)), key=scores.__getitem__)
        return tuple(sorted(self.positive[position][0] for position in selected))


def draw_picks(
    study: StudyPlan,
    *,
    iterations: int,
    seed: Seed,
) -> Iterator[tuple[int, tuple[Picked, ...]]]:
    if not iterations:
        return
    intervals = tuple(accumulate(Fraction(model_number(mode.weight)) for mode in study.modes))
    total = intervals[-1]
    picks = {item.name: item.pick for mode in study.modes for item in mode.sets}
    rules = {name: _DrawRule.from_pick(pick) for name, pick in picks.items()}
    for draw_index in range(iterations):
        rng = seeded_stream((seed, draw_index))
        mode_index = bisect_right(intervals, Fraction(rng.random()) * total)
        mode = study.modes[mode_index]
        chosen = tuple(
            picked
            for item in mode.sets
            for picked in _chosen(item, rules[item.name].select(rng), mode.effect)
        )
        yield mode_index, chosen


def draw_cases(study: StudyPlan, consequences: Consequences, *, iterations: int, seed: Seed) -> Cases:
    """Sample a study and combine draws with the same resolved consequences."""
    counts = {HEALTHY: 0}
    weights = _CauseWeights()
    traces: dict[CaseRows, CaseTraceRows] = {}
    for draw_index, (mode_index, chosen) in enumerate(draw_picks(study, iterations=iterations, seed=seed)):
        case = consequences.resolve(chosen, study.expand_groups)
        counts[case] = counts.get(case, 0) + 1
        weights.add(case, chosen, 1)
        if case not in traces:
            traces[case] = draw_index, mode_index, chosen
    order = tuple(counts)
    causes, cause_weights = weights.indexed(order)
    trace_rows = tuple(traces.get(case) for case in order)
    return pack_cases(
        order,
        [_display(consequences, picks) for picks in causes],
        occurrences=tuple(counts.values()),
        traces=tuple(
            None
            if trace is None
            else (trace[0], trace[1], tuple(consequences.cause(cause) for _, cause in trace[2]))
            for trace in trace_rows
        ),
        cause_rows=causes,
        trace_rows=trace_rows,
        cause_weights=cause_weights,
    )


def draw_cases_apart(
    study: StudyPlan | None,
    consequences: Consequences,
    resolve: Callable[[tuple[Picked, ...]], CaseRows],
    iterations: int,
    seed: Seed,
) -> Cases:
    """Give each draw its own case after case 0, because no two draws have the same demand."""
    draws = (
        draw_picks(study, iterations=iterations, seed=seed)
        if study is not None
        else ((0, ()) for _ in range(iterations))
    )
    resolved: dict[tuple[Picked, ...], CaseRows] = {}

    def rows(picks: tuple[Picked, ...]) -> CaseRows:
        if picks not in resolved:
            resolved[picks] = resolve(picks)
        return resolved[picks]

    cases = [rows(())]
    causes: list[tuple[Picked, ...]] = [()]
    traces: list[tuple[int, int, tuple[Picked, ...]] | None] = [None]
    for draw, (mode, chosen) in enumerate(draws):
        key = tuple(sorted(set(chosen), key=pick_order))
        cases.append(rows(key))
        causes.append(key)
        traces.append((draw, mode, chosen))
    return pack_cases(
        cases,
        [consequences.causes({cause for _, cause in picks}) for picks in causes],
        occurrences=(0, *(1,) * iterations),
        traces=tuple(
            None
            if trace is None
            else (trace[0], trace[1], tuple(consequences.cause(cause) for _, cause in trace[2]))
            for trace in traces
        ),
        cause_rows=tuple(causes),
        trace_rows=tuple(traces),
        cause_weights=((), *(((tuple(range(len(picks))), 1),) for picks in causes[1:])),
    )
