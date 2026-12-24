"""Draw uncertain demand: one factor per draw for each record that states a drawn scale."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from math import exp, prod, sqrt
from random import Random
from statistics import NormalDist
from typing import TYPE_CHECKING, cast

from ._columns import Ints, ReferenceColumn, State, ValueColumn
from ._demand_series import DemandSeries, step_at
from ._integer_text import model_number
from ._random import Exact, Law, draw_value, seeded_stream
from ._records import Number, RecordValue, Refused, refuse
from ._tables import Table

if TYPE_CHECKING:
    from ._forwarding import ForwardingModel
    from ._model import Model


_NORMAL = NormalDist()


@dataclass(frozen=True, slots=True)
class Redraw:
    every: Exact
    correlation: Exact


@dataclass(frozen=True, slots=True)
class DrawnScale:
    """One lognormal scale on the demand or set that states it."""

    address: str
    sigma: Exact
    spread: DemandSeries | None = None
    redraw: Redraw | None = None
    at: Exact = 0
    gate: str | None = None
    before: bool = False

    def stream(self, seed: int, draw: int) -> Random:
        identity = ("demands", self.address) if self.gate is None else ("gate", self.gate, self.address)
        return seeded_stream((seed, draw, identity))

    def sigma_at(self, at: Exact, *, before: bool = False) -> Exact:
        return self.sigma if self.spread is None else self.spread.value(at, before=before)

    def factor(self, seed: int, draw: int) -> Exact:
        """Read the draw at the request's time with the original stream and arithmetic."""
        if self.redraw is None:
            sigma = self.sigma if self.spread is None else self.spread.value(self.at, before=self.before)
            law = Law(1, "lognormal", sigma)
            return model_number(draw_value(law, self.stream(seed, draw)))
        return DrawCursor(self, seed, draw).factor(self.at, before=self.before)


def _normal(stream: Random) -> float:
    uniform = stream.random()
    while not uniform:
        uniform = stream.random()
    return _NORMAL.inv_cdf(uniform)


class DrawCursor:
    """Keep only the most recent normal variate of one seeded trajectory."""

    def __init__(self, scale: DrawnScale, seed: int, draw: int) -> None:
        self.scale = scale
        self.seed = seed
        self.draw = draw
        self.stream = scale.stream(seed, draw)
        self.step = 0
        self.z = _normal(self.stream)
        self.rho = 1.0 if scale.redraw is None else float(scale.redraw.correlation)
        self.innovation = sqrt(1 - self.rho * self.rho)
        self.fixed_spread: tuple[float, float] | None = None

    def factor(self, at: Exact, *, before: bool = False) -> Exact:
        redraw = self.scale.redraw
        step = 0 if redraw is None else step_at(at, redraw.every, before=before)
        if self.innovation:
            if step < self.step:
                self.stream = self.scale.stream(self.seed, self.draw)
                self.step = 0
                self.z = _normal(self.stream)
            for _ in range(self.step, step):
                self.z = self.rho * self.z + self.innovation * _normal(self.stream)
            self.step = step
        z = -self.z if self.rho == -1 and step % 2 else self.z
        if self.scale.spread is None:
            if self.fixed_spread is None:
                sigma = float(self.scale.sigma)
                self.fixed_spread = sigma, -sigma * sigma / 2
            sigma, log_mean = self.fixed_spread
            return model_number(exp(log_mean + sigma * z))
        sigma = float(self.scale.spread.value(at, before=before))
        return model_number(exp(-sigma * sigma / 2 + sigma * z))


def multiply_factors(
    amounts: tuple[Exact, ...], factors: Sequence[Exact], by_demand: tuple[tuple[int, ...], ...]
) -> tuple[Exact, ...]:
    """Multiply one or more exact factors into each offer."""
    multiplied: list[Exact] = []
    for amount, indices in zip(amounts, by_demand, strict=True):
        if len(indices) == 1:
            amount *= factors[indices[0]]
        elif indices:
            amount *= prod(factors[i] for i in indices)
        multiplied.append(amount)
    return tuple(multiplied)


@dataclass(frozen=True, slots=True)
class DemandScales:
    drawn: tuple[DrawnScale, ...] = ()
    drawn_by: tuple[tuple[int, ...], ...] = ()
    means: tuple[tuple[str, DemandSeries], ...] = ()
    means_by: tuple[tuple[int, ...], ...] = ()

    @property
    def temporal(self) -> bool:
        return bool(self.means) or any(scale.spread or scale.redraw for scale in self.drawn)

    def mean_factors(self, at: Exact, *, before: bool = False) -> tuple[Exact, ...]:
        return tuple(series.value(at, before=before) for _, series in self.means)

    def with_means(self, amounts: tuple[Exact, ...], means: tuple[Exact, ...]) -> tuple[Exact, ...]:
        if not means:
            return amounts
        return multiply_factors(amounts, means, self.means_by)

    def check_coverage(
        self, model: Model, at: Exact, end: Exact | None = None, *, before: bool = False
    ) -> None:
        series = (*self.means, *((scale.address, scale.spread) for scale in self.drawn))
        for address, profile in series:
            if profile is not None and not profile.covers(at, end, before=before):
                interval = str(at) if end is None else f"[{at}, {end})"
                raise _scale_refusal(
                    model, address, f"needs {interval}, outside its series [{profile.start}, {profile.end})"
                )


_NO_PROFILES = DemandScales()


def _holding_rows(holders: Ints, row: int) -> Iterator[int]:
    while row >= 0:
        yield row
        row = int(holders[row])


def _written_scale(column: ValueColumn, row: int) -> Mapping[str, RecordValue] | None:
    if column.state[row] == State.STATED and isinstance(value := column.value_at(row), Mapping):
        return value
    return None


def has_drawn_scale(demands: Table, rows: Iterable[int]) -> bool:
    """Find whether a selected demand is drawn, without collecting its profile or any other draws."""
    column = demands.column("scale")
    if not isinstance(column, ValueColumn):
        return False
    holders = cast(ReferenceColumn, demands.column("holder")).targets
    seen: set[int] = set()
    for leaf in map(int, rows):
        for row in _holding_rows(holders, leaf):
            if row in seen:
                break
            seen.add(row)
            if (value := _written_scale(column, row)) is not None and "distribution" in value:
                return True
    return False


def demand_scales(demands: Table, rows: Iterable[int]) -> DemandScales:
    """Collect written profiles and the demands they multiply, in holding order."""
    column = demands.column("scale")
    if not isinstance(column, ValueColumn):
        return _NO_PROFILES
    holders = cast(ReferenceColumn, demands.column("holder")).targets
    found: dict[int, tuple[int | None, int | None]] = {}
    drawn: list[DrawnScale] = []
    means: list[tuple[str, DemandSeries]] = []
    drawn_by: list[tuple[int, ...]] = []
    means_by: list[tuple[int, ...]] = []
    for leaf in map(int, rows):
        draws: list[int] = []
        profiles: list[int] = []
        for row in _holding_rows(holders, leaf):
            if row not in found:
                random_index = mean_index = None
                if (value := _written_scale(column, row)) is not None:
                    address = demands.addresses[row]
                    mean = value
                    if "distribution" in value:
                        random_index = len(drawn)
                        drawn.append(_drawn_scale(address, value))
                        mean = value["mean"]
                    if isinstance(mean, Mapping):
                        mean_index = len(means)
                        means.append((address, DemandSeries.read(mean)))
                found[row] = random_index, mean_index
            random_index, mean_index = found[row]
            if random_index is not None:
                draws.append(random_index)
            if mean_index is not None:
                profiles.append(mean_index)
        drawn_by.append(tuple(reversed(draws)))
        means_by.append(tuple(reversed(profiles)))
    return DemandScales(
        tuple(drawn), tuple(drawn_by) if drawn else (), tuple(means), tuple(means_by) if means else ()
    )


def _drawn_scale(address: str, value: Mapping[str, RecordValue]) -> DrawnScale:
    sigma = value["sigma"]
    spread = DemandSeries.read(sigma) if isinstance(sigma, Mapping) else None
    raw = value.get("redraw")
    redraw = None
    if isinstance(raw, Mapping):
        redraw = Redraw(
            model_number(cast(Number, raw["every"])), model_number(cast(Number, raw["correlation"]))
        )
    return DrawnScale(
        address,
        model_number(cast(Number, sigma)) if spread is None else spread.values[0],
        spread=spread,
        redraw=redraw,
    )


def _scale_refusal(model: Model, address: str, problem: str) -> Refused:
    demands = model.demands
    row = int(demands.rows((address,))[0])
    return refuse(
        "range",
        f"Scale of demand {address!r} {problem}",
        model.place(int(demands.column("scale").place[row])),
        elements=(address,),
    )


def checked_factor(model: Model, scale: DrawnScale, draw: int, at: Exact, value: Exact) -> Exact:
    if value:
        return value
    raise _scale_refusal(
        model,
        scale.address,
        f"has draw {draw + 1} at {at}, outside the range of a positive 64-bit calculation. "
        "The language sets no limit on sigma",
    )


def draw_factors(
    model: Model, scales: tuple[DrawnScale, ...], iterations: int, seed: int
) -> tuple[tuple[Exact, ...], ...]:
    """The factors by case: case 0 has the mean demand, and case i + 1 is draw i."""

    def factor(scale: DrawnScale, draw: int) -> Exact:
        try:
            value = scale.factor(seed, draw)
        except (OverflowError, ValueError):
            value = 0
        return checked_factor(model, scale, draw, scale.at, value)

    return (
        (1,) * len(scales),
        *(tuple(factor(scale, draw) for scale in scales) for draw in range(iterations)),
    )


def _follows_offer(model: ForwardingModel) -> str | None:
    """Name the written choice that makes the paths or weights follow the offered volume."""
    if model.routing in {"distributed_te", "wcmp_controller"}:
        return "routing"
    if model.options.get("allocation") == "optimized":
        return "allocation"
    if model.options.get("tie_break") in {"higher_available_capacity", "higher_headroom"}:
        return "tie_break"
    return None


def check_drawn_forwarding(models: Iterable[tuple[ForwardingModel, DrawnScale]]) -> None:
    """Refuse forwarding for which the model does not say which demand its paths were computed for.

    Each forwarding comes with a drawn scale that can change the capacity it finds or the traffic it carries.
    """
    for model, scale in models:
        if model.routing == "centralized_te":
            if "traffic_matrix" not in model.options:
                raise _refusal(
                    "missing-rule",
                    f"Demand {scale.address!r} has a drawn scale. Write traffic_matrix: forecast if the "
                    "controller lays paths for the mean demand, or measured if it lays them for each draw",
                    model,
                    ("routing",),
                    scale,
                )
        elif (field := _follows_offer(model)) is not None:
            value = model.routing if field == "routing" else model.options[field]
            raise _refusal(
                "release-1",
                f"Demand {scale.address!r} has a drawn scale, and {field}: {value} chooses paths by the "
                "offered traffic. Use centralized_te with traffic_matrix, or paths that do not depend on it",
                model,
                (field,),
                scale,
            )


def _refusal(
    rule: str, message: str, model: ForwardingModel, path: tuple[str, ...], scale: DrawnScale
) -> Refused:
    return refuse(
        rule,
        message,
        model.place(path),
        elements=(scale.address,),
        missing_rule="traffic_matrix" if rule == "missing-rule" else None,
    )
