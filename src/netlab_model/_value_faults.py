"""Failures that follow the values campaigns set: whom they take, and what each run draws of them."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from fractions import Fraction
from itertools import accumulate, product
from math import isfinite, log
from random import Random
from types import MappingProxyType
from typing import TYPE_CHECKING, cast

import numpy as np

from ._campaigns import BoundCampaigns
from ._capacity_bounds import CapacityBounds
from ._columns import NumericColumn, State, ValueColumn, immutable
from ._consequences import Picked
from ._failures import FailureSet, pool_on, pool_weights, selection_of
from ._field_rules import ConditionPath
from ._holding import with_capacities
from ._integer_text import model_number
from ._link_directions import DirectedFailure, SelectedDirections
from ._random import Law, distribution_parameter, draw_value, log_weight, seeded_stream
from ._records import Entry, Number, Place, RecordValue, Refused, plain_value, refuse
from ._sections import changed_by, check_failure_pick, condition_reads, selection_conditions
from ._size import admit
from ._studies import StudyMode, StudyPlan, StudySet
from ._tables import LinkTable, Table
from ._time_facts import element_name, steady_state
from ._values import form_key, value_text

if TYPE_CHECKING:
    from ._model import Model
    from ._random import Distribution

Values = tuple[int, ...]


@dataclass(frozen=True, slots=True)
class TimedFault:
    """A fault active from `start` to `end`. `model` identifies the model that produced it.

    From `known_from` on both times are known. Without it the fault is seen only once it starts, and its end
    only when it comes.
    """

    start: Number
    end: Number
    causes: tuple[Picked, ...]
    expand_groups: bool = False
    model: str | None = dataclass_field(default=None, compare=False, repr=False)
    known_from: Number | None = None


@dataclass(frozen=True, slots=True)
class ValueFault:
    """A failure of one target that holds for some values of its fields. Its draws are made already.

    `carriers` has those values, each a tuple of positions in the `values` of every field of the request. With
    a `start` the target fails then, or later, when it first has such values, unless `lasts` is given: then
    only the values at `start` count. Without a `start` it fails `after` it has had them for that long. A
    failure that does not state how long it `lasts` ends when the target has other values.
    """

    target: int
    causes: tuple[Picked, ...]
    carriers: frozenset[Values]
    start: Number | None
    after: Number
    lasts: Number | None
    expand_groups: bool = False
    model: str | None = dataclass_field(default=None, compare=False, repr=False)

    def at(self, start: Number, end: Number) -> TimedFault:
        """The fault of the network while this failure lasts."""
        return TimedFault(start, end, self.causes, self.expand_groups, self.model)


@dataclass(frozen=True, slots=True)
class OutageForm:
    """When a failure that follows values begins and ends. A number is certain, and a law is drawn."""

    start: Number | None
    after: Number | Law
    lasts: Number | Law | None

    @property
    def drawn(self) -> bool:
        return isinstance(self.after, Law) or isinstance(self.lasts, Law)


@dataclass(frozen=True, slots=True)
class _Pick:
    """A failure set on the elements that can have one combination of values.

    `chances` has the chance of each, 0 or 1 where nothing is drawn. `count` of them are picked instead when
    it is given, each with the logarithm of its weight.
    """

    name: str
    targets: tuple[int, ...]
    causes: tuple[Picked, ...]
    chances: tuple[Fraction, ...] = ()
    count: int | None = None
    weights: tuple[float, ...] = ()

    @property
    def certain(self) -> bool:
        if self.count is not None:
            return self.count in (0, len(self.targets))
        return all(chance in (0, 1) for chance in self.chances)


@dataclass(frozen=True, slots=True)
class _Case:
    """One combination of the values that a policy reads."""

    label: tuple[str, ...]
    carriers: frozenset[Values]
    bounds: tuple[Fraction, ...]
    modes: tuple[tuple[_Pick, ...], ...]


@dataclass(frozen=True, slots=True)
class ValueSource:
    """One failure policy or set under one item of `outages`."""

    name: str
    form: OutageForm
    expand_groups: bool
    cases: tuple[_Case, ...]
    names: tuple[str, ...]

    @property
    def drawn(self) -> bool:
        return any(len(case.modes) > 1 for case in self.cases) or any(
            not pick.certain or self.form.drawn and bool(pick.targets)
            for case in self.cases
            for picks in case.modes
            for pick in picks
        )

    def causes(self) -> Iterator[Picked]:
        """Everything that the source can take."""
        for case in self.cases:
            for picks in case.modes:
                for pick in picks:
                    yield from pick.causes

    def faults(self, stream: Callable[..., Random] | None, identity: str | None) -> Iterator[ValueFault]:
        """The failures of one run, or without a stream those that nothing draws."""
        form = self.form
        for case in self.cases:
            modes = case.modes
            chosen = 0
            if len(modes) > 1:
                if stream is None:
                    continue
                point = Fraction(stream(self.name, *case.label, "mode").random()) * case.bounds[-1]
                chosen = next(i for i, bound in enumerate(case.bounds) if point < bound)
            named: Counter[str] = Counter()
            for pick in modes[chosen]:
                # A policy draws a set apart from other policies, and each time that it names the set.
                named[pick.name] += 1
                key = self.name, pick.name, str(named[pick.name]), *case.label
                if stream is None and (not pick.certain or form.drawn):
                    continue
                for i in _picked(pick, key, self.names, stream):
                    element = *key, self.names[pick.targets[i]]

                    def length(law: Number | Law, name: str, element: tuple[str, ...] = element) -> Number:
                        if not isinstance(law, Law):
                            return law
                        assert stream is not None
                        return draw_value(law, stream(*element, name))

                    yield ValueFault(
                        pick.targets[i],
                        (pick.causes[i],),
                        case.carriers,
                        form.start,
                        length(form.after, "after"),
                        None if form.lasts is None else length(form.lasts, "time_to_repair"),
                        self.expand_groups,
                        identity,
                    )


def _picked(
    pick: _Pick, key: tuple[str, ...], names: tuple[str, ...], stream: Callable[..., Random] | None
) -> Iterable[int]:
    if pick.count is not None:
        if pick.certain:
            return range(pick.count)
        assert stream is not None
        scores: list[tuple[float, int]] = []
        for i, target in enumerate(pick.targets):
            uniform = stream(*key, names[target], "any").random() or 2.0**-1074
            scores.append((log(-log(uniform)) - pick.weights[i], i))
        return sorted(i for _, i in sorted(scores)[: pick.count])
    found: list[int] = []
    for i, chance in enumerate(pick.chances):
        if 0 < chance < 1:
            assert stream is not None
            if stream(*key, names[pick.targets[i]], "probability").random() >= chance:
                continue
        if chance:
            found.append(i)
    return found


def run_value_faults(
    sources: Iterable[ValueSource], seed: int | None, occurrence: int | None, identity: str | None
) -> tuple[ValueFault, ...]:
    """Every failure by value in one run. Without an occurrence, those that nothing draws."""

    def stream(*names: str) -> Random:
        assert seed is not None and occurrence is not None
        return seeded_stream((seed, occurrence, ("values", *names)))

    drawn = None if occurrence is None else stream
    return tuple(fault for source in sources for fault in source.faults(drawn, identity))


def read_law(values: Mapping[str, RecordValue], what: str, place: Callable[[str], Place]) -> Number | Law:
    """A length of time that `outages` writes: its mean, or a law when it is drawn."""
    family = cast("Distribution", values.get("distribution", "exponential"))

    def refusal(rule: str, message: str, key: str) -> Refused:
        return refuse(rule, f"{what}: {message}", place(key))

    parameter = distribution_parameter(values, family, refusal)
    mean = model_number(cast(Number, values["mean"]))
    if family == "constant" or not mean:
        return mean
    law = Law(mean, family, parameter)
    try:
        usable = isfinite(draw_value(law, Random(0)))
    except (OverflowError, ValueError, ZeroDivisionError):
        usable = False
    if not usable:
        raise refusal("range", "the mean and the parameter cannot be drawn in binary64", "mean")
    return law


def follows(model: Model, study: StudyPlan, bound: BoundCampaigns) -> bool:
    """Whether any set of a policy reads a value that the question's campaigns change."""
    return any(_reads(item, bound) for mode in study.modes for item in mode.sets)


def _reads(item: StudySet, bound: BoundCampaigns) -> frozenset[str]:
    """The fields of the campaigns that decide what a set selects."""
    written = item.pick.written
    if written is None:
        return frozenset()
    kinds = {target.kind for target in bound.targets}
    changing = frozenset((kind, field.name) for kind in kinds for field in bound.fields)
    kind = item.pick.kind
    return frozenset(
        path
        for condition in selection_conditions(cast(dict[str, Entry], written.value), kind)
        for read in condition_reads(condition, kind)
        for path in changed_by(read, changing)
    )


def start_condition(
    model: Model, bound: BoundCampaigns, pick: FailureSet
) -> tuple[Entry, ConditionPath] | None:
    """A condition on attributes that takes other elements later in the run than at its start, if any.

    A question on the state of a run knows the capacities of that state, but attributes only from the start.
    """
    if pick.written is None:
        return None
    kind, body = pick.kind, selection_of(pick)
    found = followed_conditions(body, kind, bound, frozenset({"capacity"}))
    for condition, read in found:
        # The elements that the condition reads can have different values at one time.
        if read.relations:
            return condition, read
    if not found:
        return None
    names = {
        name
        for condition in selection_conditions(body, kind)
        for read in condition_reads(condition, kind)
        for name in changed_by(read, frozenset((kind, field.name) for field in bound.fields))
    }
    positions = [i for i, field in enumerate(bound.fields) if field.name in names]
    combinations = list(product(*(range(len(bound.fields[i].values)) for i in positions)))
    place = found[0][0].place
    admit(len(combinations), "combinations of values", place)
    reader = ValueReader(model, bound)
    taken = {
        values: set(map(int, pool_on(pick, reader.tables(kind, tuple(zip(positions, values, strict=True))))))
        for values in combinations
    }
    for number, target in enumerate(bound.targets):
        for values in combinations if target.kind == kind else ():
            chosen = list(zip(positions, values, strict=True))
            if any(value not in bound.reach[i][number] for i, value in chosen):
                continue
            first = tuple(
                value if bound.fields[i].name == "capacity" else bound.fields[i].initial[number]
                for i, value in chosen
            )
            if (target.row in taken[values]) != (target.row in taken[first]):
                return found[0]
    return None


def followed_conditions(
    body: Mapping[str, Entry], kind: str, bound: BoundCampaigns, without: frozenset[str] = frozenset()
) -> list[tuple[Entry, ConditionPath]]:
    """The conditions of a selection that read a field which the run changes, each with what it reads."""
    changing = frozenset(
        (target.kind, field.name)
        for field, reached in zip(bound.fields, bound.reach, strict=True)
        for target, reach in zip(bound.targets, reached, strict=True)
        if len(reach) > 1 and field.name not in without
    )
    return [
        (condition, read)
        for condition in selection_conditions(body, kind)
        for read in condition_reads(condition, kind)
        if changed_by(read, changing)
    ]


def unchanged_carriers(studies: Iterable[StudyPlan], bound: BoundCampaigns) -> set[tuple[str, int]]:
    """Elements outside the campaigns that a set already selects, and always will."""
    return {
        (item.pick.kind, int(row))
        for study in studies
        for mode in study.modes
        for item in mode.sets
        for row in item.pick.pool
        if (item.pick.kind, int(row)) not in bound.rows
    }


class ValueReader:
    """Read the sets of failure policies under each combination of the values that campaigns set."""

    def __init__(self, model: Model, bound: BoundCampaigns) -> None:
        self.model = model
        self.bound = bound
        self.names = tuple(
            f"{target.kind} {element_name(model.tables()[target.kind], target.row)}"
            for target in bound.targets
        )
        self._tables: dict[tuple[str, tuple[tuple[int, int], ...]], Mapping[str, Table]] = {}
        self._directions: SelectedDirections | None = None

    def source(self, study: StudyPlan, form: OutageForm, place: Place) -> ValueSource:
        fields = self.bound.fields
        reads: set[str] = set()
        for mode in study.modes:
            if mode.weight <= 0:
                continue
            for item in mode.sets:
                found = _reads(item, self.bound)
                if not found:
                    raise refuse(
                        "rule-refused",
                        f"Outage {study.name!r}: failure set {item.name!r} matches no field that the "
                        "campaigns set. Write its outage as an item of its own, with start",
                        place,
                        elements=(study.name, item.name),
                    )
                self._check_reads(item, place)
                reads |= found
        positions = tuple(i for i, field in enumerate(fields) if field.name in reads)
        sizes = [len(fields[i].values) for i in positions]
        count = 1
        for size in sizes:
            count *= size
        admit(count, "combinations of values", place)
        if bundles := self._changing_bundles():
            for mode in study.modes:
                for item in mode.sets if mode.weight > 0 else ():
                    if item.pick.kind == "links" and "capacity" in _reads(item, self.bound):
                        self._check_bundles(item, bundles, place)
        cases: list[_Case] = []
        weights = [Fraction(model_number(mode.weight)) for mode in study.modes if mode.weight > 0]
        for combination in product(*map(range, sizes)):
            able = tuple(
                target
                for target, reach in enumerate(zip(*(self.bound.reach[i] for i in positions), strict=True))
                if all(value in values for value, values in zip(combination, reach, strict=True))
            )
            if not able:
                continue
            chosen = tuple(zip(positions, combination, strict=True))
            modes = tuple(
                tuple(self._pick(mode, item, able, chosen, place) for item in mode.sets)
                for mode in study.modes
                if mode.weight > 0
            )
            if not any(pick.targets for picks in modes for pick in picks):
                continue
            cases.append(
                _Case(
                    tuple(f"{fields[i].name}={form_key(fields[i].forms[value])}" for i, value in chosen),
                    self._carriers(dict(chosen)),
                    tuple(accumulate(weights)),
                    modes,
                )
            )
        used = [mode for mode in study.modes if mode.weight > 0]
        for i, mode in enumerate(used):
            for j, item in enumerate(mode.sets):
                if item.pick.pick is None:
                    # Two elements can match at one time also when they have different values.
                    size = len({target for case in cases for target in case.modes[i][j].targets})
                    assert item.pick.written is not None
                    body = cast(dict[str, Entry], item.pick.written.value)
                    check_failure_pick(body, body[item.pick.kind], size, item.name)
        return ValueSource(study.name, form, study.expand_groups, tuple(cases), self.names)

    def _carriers(self, chosen: Mapping[int, int]) -> frozenset[Values]:
        """The values of every field that agree with those chosen."""
        axes = [
            (chosen[i],) if i in chosen else tuple(range(len(field.values)))
            for i, field in enumerate(self.bound.fields)
        ]
        return frozenset(product(*axes))

    def _check_reads(self, item: StudySet, place: Place) -> None:
        written = item.pick.written
        assert written is not None
        reads = (
            (condition, read)
            for condition in selection_conditions(cast(dict[str, Entry], written.value), item.pick.kind)
            for read in condition_reads(condition, item.pick.kind)
        )
        for condition, read in reads:
            if read.relations and any(
                changed_by(read, frozenset({(read.kind, field.name)})) for field in self.bound.fields
            ):
                raise refuse(
                    "release-1",
                    f"Failure set {item.name!r} matches {'.'.join(read.steps)!r} of another element, and a "
                    "campaign changes it. Match a field of the failing element itself",
                    condition.place,
                    place,
                    elements=(item.name,),
                )

    def _check_bundles(self, item: StudySet, bundles: frozenset[int], place: Place) -> None:
        """Refuse a set that takes a bundle by its capacity, which changes with the links in it."""
        links, body = self.model.links, selection_of(item.pick)
        # A campaign sets values on the links in a bundle, so all else about the bundle stays.
        always, ever = CapacityBounds(self.model.tables(), (), bundles).select("links", body)
        if found := [row for row in bundles if ever[row] and not always[row]]:
            bundle = links.identity(min(found))
            raise refuse(
                "release-1",
                f"Failure set {item.name!r} matches the capacity of {bundle!r}, the sum of links that a "
                f"campaign changes. Select those links, for example {links.addresses[min(found)] + '/**'!r}",
                next(
                    condition.place
                    for condition in selection_conditions(body, "links")
                    if any(read.field == "capacity" for read in condition_reads(condition, "links"))
                ),
                place,
                elements=(item.name, bundle),
            )

    def _changing_bundles(self) -> frozenset[int]:
        """The bundles that hold a link whose capacity a campaign changes."""
        parents = cast(NumericColumn, self.model.links.column("held_by")).ints
        bundles: set[int] = set()
        for field, reached in zip(self.bound.fields, self.bound.reach, strict=True):
            if field.name != "capacity":
                continue
            for target, reach in zip(self.bound.targets, reached, strict=True):
                if target.kind == "links" and len(reach) > 1:
                    row = int(parents[target.row])
                    while row >= 0 and row not in bundles:
                        bundles.add(row)
                        row = int(parents[row])
        return frozenset(bundles)

    def tables(self, kind: str, chosen: tuple[tuple[int, int], ...]) -> Mapping[str, Table]:
        """The tables of the model with the chosen values on every target of a kind."""
        key = kind, chosen
        if key not in self._tables:
            tables = self.model.tables()
            rows = [target.row for target in self.bound.targets if target.kind == kind]
            fields = self.bound.fields
            # A target that can lack a value lacks it in the model, whatever else stands in its place.
            values = {
                tuple(fields[i].name.split(".")[1:]): held
                for i, value in chosen
                if (held := fields[i].values[value]) is not None
            }
            table = tables[kind]
            if (amount := values.pop((), None)) is not None:
                table = with_capacities(cast(LinkTable, table), dict.fromkeys(rows, amount))
            self._tables[key] = {**tables, kind: _with_attributes(table, rows, values)}
        return self._tables[key]

    def _pick(
        self,
        mode: StudyMode,
        item: StudySet,
        able: tuple[int, ...],
        chosen: tuple[tuple[int, int], ...],
        place: Place,
    ) -> _Pick:
        pick, model = item.pick, self.model
        tables = self.tables(pick.kind, chosen)
        table = tables[pick.kind]
        assert pick.written is not None
        written = cast(dict[str, Entry], pick.written.value)
        rows = set(map(int, pool_on(pick, tables)))
        targets = [
            target
            for target in able
            if self.bound.targets[target].kind == pick.kind and self.bound.targets[target].row in rows
        ]
        pool = np.asarray([self.bound.targets[target].row for target in targets], dtype=np.int64)
        directed: Mapping[int, DirectedFailure] | None = None
        if (sender := written.get("from")) is not None:
            if self._directions is None:
                self._directions = SelectedDirections(model.links, model.nodes)
            directed = self._directions.resolve(pool, sender, plain_value(sender))
        effect = pick.effect or mode.effect
        causes: tuple[Picked, ...] = tuple(
            (effect, (item.name, pick.kind, int(row) if directed is None else directed[int(row)]))
            for row in pool
        )
        if pick.pick is None or not targets:
            return _Pick(item.name, tuple(targets), causes, (Fraction(1),) * len(targets))
        if pick.pick == "probability":
            if pick.amount == "steady_state":
                chances = tuple(map(Fraction, steady_state(model, table, map(int, pool))))
            else:
                chances = (Fraction(model_number(cast(Number, pick.amount))),) * len(targets)
            return _Pick(item.name, tuple(targets), causes, chances)
        if not isinstance(pick.amount, int):
            return _Pick(item.name, tuple(targets), causes, (Fraction(1),) * len(targets))
        weights: Sequence[Number] = (1,) * len(targets)
        if (by := written.get("weight_by")) is not None:
            # The values at the start weigh the elements, also in the field that they are matched by.
            weights = pool_weights(
                model,
                model.tables()[pick.kind],
                pool,
                cast(str, by.value),
                by,
                item.name,
                directed,
                self._directions,
            )
        kept = [i for i, weight in enumerate(weights) if weight > 0]
        if pick.amount > len(kept):
            values = " and ".join(
                f"{self.bound.fields[i].name} {value_text(self.bound.fields[i].values[value])}"
                for i, value in chosen
            )
            raise refuse(
                "range",
                f"Failure set {item.name!r} picks {pick.amount} elements, but only {len(kept)} can get "
                f"{values}",
                pick.written.place,
                place,
                elements=(item.name,),
            )
        return _Pick(
            item.name,
            tuple(targets[i] for i in kept),
            tuple(causes[i] for i in kept),
            count=pick.amount,
            weights=tuple(log_weight(weights[i]) for i in kept),
        )


def _with_attributes(
    table: Table, rows: Iterable[int], values: Mapping[tuple[str, ...], RecordValue]
) -> Table:
    """A table whose listed rows have other attributes."""
    if not values:
        return table
    column = table.get_column("attrs")
    if isinstance(column, ValueColumn):
        state, codes, pool = column.state.copy(), column.codes.copy(), list(column.pool)
        places = column.place
    else:
        size = len(table)
        state, codes = np.zeros(size, dtype=np.uint8), np.full(size, -1, dtype=np.int32)
        pool, places = [], immutable(np.full(size, -1, dtype=np.int64), np.int64)
    changed: dict[int, int] = {}
    for row in rows:
        code = int(codes[row])
        if code not in changed:
            attrs: Mapping[str, RecordValue] = {}
            if code >= 0:
                attrs = cast(Mapping[str, RecordValue], pool[code])
            for path, value in values.items():
                attrs = _assign(attrs, path, value)
            changed[code] = len(pool)
            pool.append(attrs)
        codes[row] = changed[code]
        state[row] = State.STATED
    # A rule may have stored single attributes beside the map. They would still hold the old values.
    bare = table._declaration("attrs", column=False, effective=False)  # pyright: ignore[reportPrivateUsage]
    return bare._with_fields(  # pyright: ignore[reportPrivateUsage]
        columns={
            "attrs": ValueColumn(immutable(state, np.uint8), places, immutable(codes, np.int32), tuple(pool))
        }
    )


def _assign(
    attrs: Mapping[str, RecordValue], path: tuple[str, ...], value: RecordValue
) -> Mapping[str, RecordValue]:
    key, *rest = path
    if rest:
        inner = attrs.get(key)
        value = _assign(inner if isinstance(inner, Mapping) else {}, tuple(rest), value)
    return MappingProxyType({**attrs, key: value})
