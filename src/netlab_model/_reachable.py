"""Which values the campaigns of a run can give to one element at the same time."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from itertools import chain, combinations
from math import prod
from typing import TypeVar

from ._records import Number

Values = tuple[int, ...]
# The campaigns that gave a field its values, the last one at the end. Empty for the value of the start.
_History = tuple[int, ...]
_T = TypeVar("_T")


@dataclass(frozen=True, slots=True)
class CampaignOnElement:
    """A campaign that can take an element. `set` pairs positions of fields and of their values.

    A stage that takes the element does its work with one of the `plans`. With `at_once` the first stage
    always takes it, by the first of them. A campaign without `rollbacks`, the plans that take its values
    back, never closes. Work of a campaign that is `judged` can also stand still while it is sick.
    """

    start: Number
    set: tuple[tuple[int, int], ...]
    plans: tuple[int, ...]
    at_once: bool
    rollbacks: tuple[int, ...]
    judged: bool


@dataclass(frozen=True, slots=True)
class _Mark:
    """What an open campaign does with the element. It has no plan until it takes the element."""

    plan: int | None = None
    closed: bool = False


@dataclass(frozen=True, slots=True)
class _State:
    marks: tuple[_Mark | None, ...]
    values: Values
    history: tuple[_History, ...]


def reachable_values(campaigns: Sequence[CampaignOnElement], initial: Values) -> frozenset[Values]:
    """All values that an element can have together in the orders that campaigns allow.

    Campaigns open in the order of their starts, and later ones win. One job at a time works on the element
    and sets all that its plan has to set there. Each job can wait, and so can the stages that take the
    element. The lengths of work and the state of other elements are not weighed.
    """
    # Fields that the same campaigns change in the same way always change together, so one stands for all.
    sets = [dict(campaign.set) for campaign in campaigns]
    alike: dict[tuple[int | None, ...], list[dict[int, int]]] = {}
    places: list[tuple[int, int]] = []
    for field, first in enumerate(initial):
        codes = {first: 0}
        pattern = tuple(codes.setdefault(own[field], len(codes)) if field in own else None for own in sets)
        group = alike.setdefault(pattern, [])
        places.append((list(alike).index(pattern), len(group)))
        group.append({code: value for value, code in codes.items()})
    joined = [
        replace(
            campaign, set=tuple((i, code) for i, codes in enumerate(alike) if (code := codes[k]) is not None)
        )
        for k, campaign in enumerate(campaigns)
    ]
    values = list(alike.values())
    return frozenset(
        tuple(values[group][member][found[group]] for group, member in places)
        for found in _visited(joined, (0,) * len(alike))
    )


def _visited(campaigns: Sequence[CampaignOnElement], initial: Values) -> set[Values]:
    element = _Element(campaigns, initial)
    begin = _State((None,) * len(campaigns), initial, ((),) * len(initial))
    every = prod(len({0, *(dict(c.set).get(field, 0) for c in campaigns)}) for field in range(len(initial)))
    found, seen, waiting = {initial}, {begin}, [begin]
    while waiting and len(found) < every:
        for state in map(element.settled, element.following(waiting.pop())):
            if state not in seen:
                seen.add(state)
                found.add(state.values)
                waiting.append(state)
    return found


class _Element:
    def __init__(self, campaigns: Sequence[CampaignOnElement], initial: Values) -> None:
        self.campaigns = campaigns
        self.initial = initial
        self.sets = [dict(campaign.set) for campaign in campaigns]

    def following(self, state: _State) -> Iterator[_State]:
        """The states that the next opening, choice of an element, rollback or job can give."""
        marks = state.marks
        starts = [c.start for c, mark in zip(self.campaigns, marks, strict=True) if mark is None]
        if starts:
            yield replace(state, marks=self._opened(marks, min(starts)))
        for k, mark in enumerate(marks):
            if mark is None or mark.closed:
                continue
            campaign = self.campaigns[k]
            if mark.plan is None:
                changed = [_Mark(plan) for plan in campaign.plans]
            else:
                changed = [replace(mark, closed=True)] if campaign.rollbacks else []
            for new in changed:
                yield replace(state, marks=(*marks[:k], new, *marks[k + 1 :]))
        yield from self._worked(state)

    def _opened(self, marks: Sequence[_Mark | None], start: Number) -> tuple[_Mark | None, ...]:
        """The marks when the campaigns of one start open, before any work begins at that moment."""
        return tuple(
            _Mark(campaign.plans[0] if campaign.at_once else None)
            if mark is None and campaign.start == start
            else mark
            for campaign, mark in zip(self.campaigns, marks, strict=True)
        )

    def _worked(self, state: _State) -> Iterator[_State]:
        """The state after each job that can run, for every choice of the campaigns that stand still."""
        owners: list[int | None] = [None] * len(self.initial)
        for k, mark in enumerate(state.marks):
            if mark is not None and mark.plan is not None and not mark.closed:
                for field in self.sets[k]:
                    owners[field] = k
        able = sorted({k for k in owners if k is not None and self.campaigns[k].judged})
        for still in chain.from_iterable(combinations(able, size) for size in range(len(able) + 1)):
            jobs: dict[int, _State] = {}
            for field, owner in enumerate(owners):
                for plan, value, history in self._work(state, field, owner, still):
                    done = jobs.get(plan, state)
                    jobs[plan] = replace(
                        done,
                        values=_put(done.values, field, value),
                        history=_put(done.history, field, history),
                    )
            yield from jobs.values()

    def _work(
        self, state: _State, field: int, owner: int | None, still: Sequence[int]
    ) -> Iterator[tuple[int, int, _History]]:
        """The plans that can work on a field, the value that each brings and the history it leaves."""
        history, now = state.history[field], state.values[field]
        if history and self._closed(state, history[-1]):
            source = history[-1]
            if owner is None or owner < source or owner in still:
                while history and self._closed(state, history[-1]):
                    history = history[:-1]
                value = self.sets[history[-1]][field] if history else self.initial[field]
                if value != now:
                    for plan in self.campaigns[source].rollbacks:
                        yield plan, value, history
                    return
        if owner is None or owner in still or self.sets[owner][field] == now:
            return
        mark = state.marks[owner]
        assert mark is not None and mark.plan is not None
        yield mark.plan, self.sets[owner][field], (*state.history[field], owner)

    def settled(self, state: _State) -> _State:
        """The state without what can no longer change a value."""

        def kept(history: _History) -> _History:
            result: list[int] = []
            for k in reversed(history):
                closed = self._closed(state, k)
                if not closed or not result:
                    result.append(k)
                if not closed and not self.campaigns[k].rollbacks:
                    break
            return tuple(reversed(result))

        history = tuple(map(kept, state.history))
        named = set(chain.from_iterable(history))
        marks = tuple(
            _Mark(closed=True) if mark is not None and mark.closed and k not in named else mark
            for k, mark in enumerate(state.marks)
        )
        return _State(marks, state.values, history)

    @staticmethod
    def _closed(state: _State, k: int) -> bool:
        mark = state.marks[k]
        return mark is not None and mark.closed


def _put(items: tuple[_T, ...], position: int, item: _T) -> tuple[_T, ...]:
    return (*items[:position], item, *items[position + 1 :])
