"""Build studies from resolved failure records and network consequences."""

from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from decimal import MAX_EMAX, MIN_EMIN, Context, Decimal
from fractions import Fraction
from heapq import nsmallest
from itertools import accumulate, combinations
from math import ceil, comb, prod
from random import Random
from typing import cast

import numpy as np
import numpy.typing as npt

from ._columns import State
from ._consequences import (
    HEALTHY,
    CaseRows,
    Cases,
    CaseTrace,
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


def least_picks(study: StudyPlan) -> Iterator[tuple[Picked, ...]]:
    """What each mode with a chance always takes, alone and with each element that it can also pick.

    Elements that only a larger pick takes together do not meet here.
    """
    for mode in study.modes:
        if mode.weight == 0:
            continue
        always: list[Picked] = []
        choices: list[Picked] = []
        for item in mode.sets:
            pick = item.pick
            if _count(pick) == 1:
                always.extend(_chosen(item, next(_outcomes(pick))[0], mode.effect))
                continue
            weights = pick.weights if pick.chances is None else pick.chances
            possible = (i for i in range(len(pick.pool)) if weights is None or weights[i] > 0)
            choices.extend(_chosen(item, possible, mode.effect))
        yield tuple(always)
        for choice in choices:
            yield (*always, choice)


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
        causes,
        chances=tuple(chances[case] for case in order),
        cause_weights=cause_weights,
    )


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


def _drawn_units(rng: Random, count: int) -> npt.NDArray[np.uint64]:
    """The next `count` values of `rng.random()`, each times 2**53, which makes them whole."""
    # random() joins the upper 27 and 26 bits of two 32-bit words, and randbytes() returns the same words.
    drawn = rng.randbytes(8 * count)
    words = np.frombuffer(drawn, dtype="<u4").astype(np.uint64)  # pyright: ignore[reportUnknownMemberType]
    upper, lower = words[::2] >> np.uint64(5), words[1::2] >> np.uint64(6)
    return (upper << np.uint64(26)) | lower


def _score(uniform: float, weight: Number) -> Decimal:
    """log(-log(uniform)) - log(weight) to 50 digits. `Decimal.ln` rounds alike on every machine."""
    if not uniform:
        return Decimal("Infinity")
    context = Context(prec=50, Emin=MIN_EMIN, Emax=MAX_EMAX)
    ratio = Fraction(model_number(weight))
    exact = context.divide(Decimal(ratio.numerator), Decimal(ratio.denominator))
    return context.subtract(
        context.ln(context.minus(context.ln(Decimal.from_float(uniform)))), context.ln(exact)
    )


@dataclass(frozen=True, slots=True, eq=False)
class _DrawRule:
    pool: range
    count: int | None = None
    bounds: npt.NDArray[np.uint64] | None = None
    """The least whole number of 2**-53 that is not below the chance of each element."""
    positive: tuple[int, ...] | None = None
    """The elements with a positive weight, in ascending order."""
    log_weights: npt.NDArray[np.float64] | None = None
    weights: tuple[Number, ...] = ()

    @classmethod
    def from_pick(cls, pick: FailureSet) -> "_DrawRule":
        pool = range(len(pick.pool))
        chances = pick.chances
        if chances is None and pick.pick == "probability":
            chances = (cast(Number, pick.amount),) * len(pool)
        if chances is not None:
            bounds = {chance: ceil(Fraction(model_number(chance)) * 2**53) for chance in set(chances)}
            return cls(pool, bounds=np.array([bounds[chance] for chance in chances], dtype=np.uint64))
        if not isinstance(pick.amount, int):
            return cls(pool)
        count = pick.amount
        if pick.weights is None:
            return cls(pool, count)
        positive = tuple(index for index, weight in enumerate(pick.weights) if weight)
        log_weights = np.array([log_weight(pick.weights[index]) for index in positive], dtype=np.float64)
        return cls(pool, count, positive=positive, log_weights=log_weights, weights=pick.weights)

    def select(self, rng: Random) -> tuple[int, ...]:
        if self.bounds is not None:
            return tuple((_drawn_units(rng, len(self.pool)) < self.bounds).nonzero()[0].tolist())
        if self.count is None:
            return tuple(self.pool)
        if self.positive is None or self.log_weights is None:
            return tuple(sorted(rng.sample(self.pool, self.count)))
        uniform = _drawn_units(rng, len(self.positive)) * 2.0**-53
        if not self.count:
            return ()
        with np.errstate(divide="ignore"):
            rough = np.log(-np.log(uniform)) - self.log_weights
        # Let W be the greatest |log weight|. As |log(-log(u))| is below 37, an error of n units in the last
        # place of each logarithm moves the distance of two scores by about 4.5e-16 * n * (38 + W). The margin
        # covers this for any n up to 50,000. NumPy tests this logarithm to 1 unit, and C libraries stay near
        # that.
        margin = 1e-9 * (1 + float(np.abs(self.log_weights).max()))
        ordered = rough.copy()
        ordered.partition(self.count - 1)
        near: list[int] = (rough <= ordered[self.count - 1] + margin).nonzero()[0].tolist()
        if len(near) > self.count:
            # Too close for floats, whose last digits depend on the machine. Ties keep input order.
            scores = {i: _score(float(uniform[i]), self.weights[self.positive[i]]) for i in near}
            near = nsmallest(self.count, near, key=scores.__getitem__)
        return tuple(sorted(self.positive[i] for i in near))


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
    traces: dict[CaseRows, CaseTrace] = {}
    for draw_index, (mode_index, chosen) in enumerate(draw_picks(study, iterations=iterations, seed=seed)):
        case = consequences.resolve(chosen, study.expand_groups)
        counts[case] = counts.get(case, 0) + 1
        weights.add(case, chosen, 1)
        if case not in traces:
            traces[case] = draw_index, mode_index, chosen
    order = tuple(counts)
    causes, cause_weights = weights.indexed(order)
    return pack_cases(
        order,
        causes,
        occurrences=tuple(counts.values()),
        traces=tuple(traces.get(case) for case in order),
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
    traces: list[CaseTrace | None] = [None]
    for draw, (mode, chosen) in enumerate(draws):
        key = tuple(sorted(set(chosen), key=pick_order))
        cases.append(rows(key))
        causes.append(key)
        traces.append((draw, mode, chosen))
    return pack_cases(
        cases,
        causes,
        occurrences=(0, *(1,) * iterations),
        traces=tuple(traces),
        cause_weights=((), *(((tuple(range(len(picks))), 1),) for picks in causes[1:])),
    )
