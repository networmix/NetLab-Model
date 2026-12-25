"""Lazy reads of a demand matrix on the run's clock."""

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING

from ._demand_draws import DemandScales, DrawCursor, checked_factor, multiply_factors
from ._integer_text import model_number
from ._random import Exact
from ._records import Number

if TYPE_CHECKING:
    from ._model import Model


Clock = tuple[Exact, Exact, tuple[Exact, Exact] | None]


def demand_clocks(profiles: DemandScales, *, mean: bool) -> dict[Clock, tuple[str, ...]]:
    series = list(profiles.means)
    grouped: dict[Clock, dict[str, None]] = {}
    if not mean:
        for scale in profiles.drawn:
            if scale.spread is not None:
                series.append((scale.address, scale.spread))
            if scale.redraw is not None:
                grouped.setdefault((0, scale.redraw.every, None), {})[scale.address] = None
    for address, profile in series:
        bounds = None if profile.repeats else (profile.start, profile.end)
        clock = (profile.start % profile.every, profile.every, bounds)
        grouped.setdefault(clock, {})[address] = None
    return {clock: tuple(addresses) for clock, addresses in grouped.items()}


def next_demand_change(clocks: Iterable[Clock], after: Exact, horizon: Exact) -> Exact | None:
    boundary = horizon
    for start, every, bounds in clocks:
        step = start + ((after - start) // every + 1) * every
        if bounds is not None:
            step = max(step, bounds[0])
            if step > bounds[1]:
                continue
        boundary = min(boundary, step)
    return boundary if boundary < horizon else None


class DemandTimeline:
    """The exact offers of a run over time, before exclusions and rounding."""

    def __init__(
        self,
        model: "Model",
        horizon: Number,
        base: Callable[[], tuple[Exact, ...]],
        profiles: DemandScales,
        sample: tuple[int, int] | None,
    ) -> None:
        self._model = model
        self._horizon = model_number(horizon)
        self._read_base = base
        self._base: tuple[Exact, ...] | None = None
        self._profiles = profiles
        self._sample = sample
        self._draws: tuple[DrawCursor, ...] | None = None
        self._clocks = demand_clocks(profiles, mean=sample is None)
        self._last: Exact | None = None
        self._until: Exact | None = None
        self._amounts: tuple[Exact, ...] = ()
        self._mean_matrices: dict[tuple[Exact, ...], tuple[Exact, ...]] = {}

    def _time(self, at: Number) -> Exact:
        instant = model_number(at)
        if not 0 <= instant < self._horizon:
            raise ValueError(f"Choose a demand time in [0, {self._horizon}), got {at}")
        return instant

    def next_change(self, after: Number) -> Exact | None:
        """The next moment after this one at which demand can change, or None before the horizon."""
        at = self._time(after)
        return next_demand_change(self._clocks, at, self._horizon)

    def changed_at(self, at: Number) -> tuple[str, ...]:
        """The addresses of the demands and sets whose scale can change at this moment, each once."""
        instant = self._time(at)
        return tuple(
            dict.fromkeys(
                address
                for (start, every, bounds), addresses in self._clocks.items()
                if (instant - start) % every == 0 and (bounds is None or bounds[0] <= instant <= bounds[1])
                for address in addresses
            )
        )

    def amounts(self, at: Number) -> tuple[Exact, ...]:
        """The exact offer of each demand at this moment, in the order of the request.

        A demand without leaves offers nothing, but its rate is given here too.
        """
        instant = self._time(at)
        if (
            self._last is not None
            and self._last <= instant
            and (self._until is None or instant < self._until)
        ):
            return self._amounts
        if self._base is None:
            self._base = self._read_base()
        profiles = self._profiles
        amounts = self._base
        if profiles.means:
            means = profiles.mean_factors(instant)
            if self._sample is not None:
                amounts = profiles.with_means(amounts, means)
            elif means in self._mean_matrices:
                amounts = self._mean_matrices[means]
            else:
                amounts = profiles.with_means(amounts, means)
                # Reuse a daily matrix while keeping memory independent of the horizon.
                if len(self._mean_matrices) == 64:
                    self._mean_matrices.pop(next(iter(self._mean_matrices)))
                self._mean_matrices[means] = amounts
        if (sample := self._sample) is not None and profiles.drawn:
            seed, draw = sample
            if self._draws is None:
                self._draws = tuple(DrawCursor(scale, seed, draw) for scale in profiles.drawn)
            factors: list[Exact] = []
            for cursor in self._draws:
                try:
                    value = cursor.factor(instant)
                except (OverflowError, ValueError):
                    value = 0
                factors.append(value or checked_factor(self._model, cursor.scale, draw, instant, value))
            amounts = multiply_factors(amounts, factors, profiles.drawn_by)
        self._amounts = amounts
        self._last, self._until = instant, self.next_change(instant)
        return amounts
