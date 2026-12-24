"""What the failure sets of a static question draw from, on the capacities that campaigns install in a run."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import replace
from fractions import Fraction
from typing import cast

import numpy as np

from ._columns import Ints, NumericColumn, immutable
from ._failures import FailureSet, drawn_rows, pool_on, reads_field, with_pool
from ._field_rules import condition_path
from ._holding import raised, with_installed
from ._records import Entry, Place, Refused, match_leaves
from ._selection import _all_targets, filter_rows  # pyright: ignore[reportPrivateUsage]
from ._studies import StudyPlan, StudySet
from ._tables import LinkTable, Table
from ._time import TimeRequest
from ._time_facts import Places, check_drawn_together

_Exact = int | Fraction
_Tables = Mapping[str, Table]
_Mask = np.ndarray[tuple[int], np.dtype[np.bool_]]

# A bundle whose links change by many different amounts can have a great many sums. Past this number of them
# it counts as one that any condition can match.
_SUMS = 256


def _reads_capacity(item: StudySet) -> bool:
    return reads_field(item.pick, "links", "capacity")


def installed_plans(
    model: Places,
    tables: _Tables,
    planned: tuple[StudyPlan, ...],
    capacities: Iterable[tuple[int, _Exact]],
    place: Place,
) -> tuple[StudyPlan, ...]:
    """The studies with the sets that match a capacity read on the capacities that links have now."""
    if not any(_reads_capacity(item) for plan in planned for mode in plan.modes for item in mode.sets):
        return planned
    now = {**tables, "links": with_installed(cast(LinkTable, tables["links"]), dict(capacities))}

    def on_state(item: StudySet) -> StudySet:
        if not _reads_capacity(item):
            return item
        return replace(item, pick=with_pool(model, tables, item.pick, pool_on(item.pick, now), item.name))

    result: list[StudyPlan] = []
    for plan in planned:
        modes = tuple(replace(mode, sets=tuple(map(on_state, mode.sets))) for mode in plan.modes)
        for mode in modes:
            steady: dict[str, list[tuple[Iterable[int], Place]]] = {}
            for item in mode.sets:
                if item.pick.chances is not None:
                    # The check tells sets apart by their places.
                    written = item.pick.written
                    at = replace(place) if written is None else written.place
                    steady.setdefault(item.pick.kind, []).append((map(int, item.pick.pool), at))
            for kind, sets in steady.items():
                check_drawn_together(model, tables[kind], sets)
        result.append(replace(plan, modes=modes))
    return tuple(result)


class WidestPools:
    """The studies of a gate question with every element that a set can draw from in some state of a run.

    The state that was asked is not known here. A wider pool has at least as many cases, so the cases of these
    studies bound those of every state.
    """

    def __init__(self, model: Places, tables: _Tables, time: TimeRequest | None) -> None:
        self._model, self._tables = model, tables
        self._links = cast(LinkTable, tables["links"])
        more = {} if time is None else _increases(self._links, time)
        self._open = {row for row, amounts in more.items() if amounts is None}
        known = {row: amounts for row, amounts in more.items() if amounts is not None}
        self._steps: list[tuple[frozenset[int], _Tables]] = []
        for i in range(max(map(len, known.values()), default=0)):
            step = {row: amounts[i] for row, amounts in known.items() if i < len(amounts)}
            self._steps.append((frozenset(step), {**tables, "links": raised(self._links, step)}))
        self._sets: dict[int, tuple[StudySet, bool]] = {}

    def plan(self, plan: StudyPlan) -> tuple[StudyPlan, bool]:
        """The widest form of a study, and whether its pools can change in the run."""
        sets = [[self._widest(item) for item in mode.sets] for mode in plan.modes]
        modes = tuple(
            replace(mode, sets=tuple(item for item, _ in found))
            for mode, found in zip(plan.modes, sets, strict=True)
        )
        return replace(plan, modes=modes), any(varies for found in sets for _, varies in found)

    def _widest(self, item: StudySet) -> tuple[StudySet, bool]:
        if not (self._steps or self._open) or not _reads_capacity(item):
            return item, False
        if (known := self._sets.get(id(item.pick))) is None:
            always, ever = (self._links_drawn if item.pick.kind == "links" else self._domains_drawn)(
                item.pick
            )
            varies = always != ever
            known = (self._with(item, ever) if varies else item), varies
            self._sets[id(item.pick)] = known
        return known

    def _with(self, item: StudySet, rows: set[int]) -> StudySet:
        def on(chosen: Sequence[int]) -> FailureSet:
            pool = immutable(np.asarray(chosen, dtype=np.int64), np.int64)
            return with_pool(self._model, self._tables, item.pick, pool, item.name)

        able: list[int] = []
        for row in sorted(rows):
            try:
                on((row,))
            except Refused:
                # The question is refused where the set draws from this one, for example for want of a weight.
                continue
            able.append(row)
        # Without a pick word each state has one element.
        return replace(item, pick=on(able[:1] if item.pick.pick is None else able))

    def _links_drawn(self, pick: FailureSet) -> tuple[set[int], set[int]]:
        """The links that match in every state, and those that match in some."""
        always = set(map(int, pool_on(pick, self._tables)))
        ever = set(always)
        for rows, tables in self._steps:
            found = set(map(int, pool_on(pick, tables)))
            always -= rows - found
            ever |= rows & found
        if self._open:
            always -= self._open
            ever |= self._open.intersection(map(int, pool_on(pick, self._tables, match=False)))
        return always, ever

    def _domains_drawn(self, pick: FailureSet) -> tuple[set[int], set[int]]:
        """The domains that match in every state by the capacities of their links, and those in some."""
        assert pick.written is not None
        body = cast(dict[str, Entry], pick.written.value)
        chosen = {key: body[key] for key in (pick.kind, "match") if key in body}
        selection = replace(pick.written, value=chosen)
        sure, possible = self._selected(selection, pick.kind)
        return set(map(int, sure.nonzero()[0])), set(map(int, possible.nonzero()[0]))

    def _selected(self, entry: Entry, kind: str) -> tuple[_Mask, _Mask]:
        """What a selection takes in every state, and in some."""
        if isinstance(entry.value, tuple) and entry.value:
            return _either([self._selected(item, kind) for item in entry.value])
        if not isinstance(entry.value, dict) or "match" not in entry.value and kind not in entry.value:
            mask = np.zeros(len(self._tables[kind]), dtype=np.bool_)
            mask[drawn_rows(kind, {kind: entry}, self._tables)] = True
            return mask, mask
        inside = entry.value.get(kind, Entry("**", entry.place))
        sure, possible = self._selected(inside, kind)
        if (condition := entry.value.get("match")) is not None:
            always, ever = self._meets(condition, kind)
            sure, possible = sure & always, possible & ever
        return sure, possible

    def _meets(self, condition: Entry, kind: str) -> tuple[_Mask, _Mask]:
        """Which elements meet a condition in every state, and in some."""
        if isinstance(condition.value, tuple):
            return _either([self._meets(branch, kind) for branch in condition.value])
        table = self._tables[kind]
        rest: dict[str, Entry] = {}
        sure = possible = np.ones(len(table), dtype=np.bool_)
        for path, rule in match_leaves(condition, kind=kind):
            read = condition_path(kind, path)
            if (read.kind, read.field) != ("links", "capacity"):
                rest[path] = rule
                continue
            kinds = [kind, *(receiver.target for _, receiver in read.relations)]
            masks = self._matches(rule)
            for holder, (head, _) in reversed(list(zip(kinds, read.relations, strict=False))):
                relation = self._tables[holder].get_relation(head)
                assert relation is not None
                masks = [_all_targets(relation, mask, rule) for mask in masks]
            sure, possible = sure & masks[0], possible & masks[1]
        if rest:
            rows: Ints = np.arange(len(table), dtype=np.int64)
            met = np.zeros(len(table), dtype=np.bool_)
            met[filter_rows(self._tables, table, rows, {"match": replace(condition, value=rest)})] = True
            sure, possible = sure & met, possible & met
        return sure, possible

    def _matches(self, rule: Entry) -> list[_Mask]:
        """Whether the capacity of each link meets a condition in every state, and in some."""

        def meets(tables: _Tables) -> _Mask:
            links = tables["links"]
            mask = np.zeros(len(links), dtype=np.bool_)
            rows: Ints = np.arange(len(links), dtype=np.int64)
            mask[filter_rows(tables, links, rows, {"match": Entry({"capacity": rule}, rule.place)})] = True
            return mask

        sure = meets(self._tables)
        possible = sure.copy()
        for rows, tables in self._steps:
            at, found = sorted(rows), meets(tables)
            sure[at] &= found[at]
            possible[at] |= found[at]
        at = sorted(self._open)
        sure[at], possible[at] = False, True
        return [sure, possible]


def _either(parts: Sequence[tuple[_Mask, _Mask]]) -> tuple[_Mask, _Mask]:
    sure, possible = parts[0]
    for always, ever in parts[1:]:
        sure, possible = sure | always, possible | ever
    return sure, possible


def _increases(links: LinkTable, time: TimeRequest) -> dict[int, tuple[_Exact, ...] | None]:
    """By how much each link and bundle can stand above its start, or None for too many sums."""
    values: dict[int, set[_Exact]] = {}
    for campaign in time.campaigns:
        for position, value in campaign.set:
            field = time.fields[position]
            if field.name == "capacity":
                for target in campaign.targets:
                    start = cast(_Exact, field.values[field.initial[target]])
                    amounts = values.setdefault(time.targets[target].row, {0})
                    amounts.add(cast(_Exact, field.values[value]) - start)
    parents = cast(NumericColumn, links.column("held_by")).ints
    sums: dict[int, set[_Exact] | None] = {}
    for link, amounts in values.items():
        if len(amounts) == 1:
            continue
        for row in _upwards(parents, link):
            held = sums.get(row, {0})
            if held is not None:
                held = {a + b for a in held for b in amounts}
            sums[row] = held if held is not None and len(held) <= _SUMS else None
    return {row: None if held is None else tuple(sorted(held)) for row, held in sums.items()}


def _upwards(parents: Ints, row: int) -> Iterator[int]:
    while row >= 0:
        yield row
        row = int(parents[row])
