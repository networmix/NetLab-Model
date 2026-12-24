"""Draw uncertain demand: one factor per draw for each record that states a drawn scale."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, cast

from ._columns import ReferenceColumn, State, ValueColumn
from ._integer_text import model_number
from ._random_stream import seeded_stream, unit_lognormal
from ._records import Number, Refused, refuse
from ._tables import Table

if TYPE_CHECKING:
    from ._forwarding import ForwardingModel
    from ._model import Model

Exact = int | Fraction


@dataclass(frozen=True, slots=True)
class DrawnScale:
    """The demand or demand set that states a drawn scale, and its sigma. Factors have mean one."""

    address: str
    sigma: Exact

    def factor(self, seed: int, draw: int) -> Exact:
        """The factor of one draw. Its stream reads the seed, the draw and this address only."""
        stream = seeded_stream((seed, draw, ("demands", self.address)))
        return model_number(unit_lognormal(stream, float(self.sigma)))


def drawn_scales(
    demands: Table, rows: Iterable[int]
) -> tuple[tuple[DrawnScale, ...], tuple[tuple[int, ...], ...]]:
    """List the drawn scales over these demands, and for each demand the ones that multiply it."""
    column = demands.column("scale")
    if not isinstance(column, ValueColumn):
        return (), ()
    holders = cast(ReferenceColumn, demands.column("holder")).targets
    found: dict[int, int] = {}
    scales: list[DrawnScale] = []
    multiplied: list[tuple[int, ...]] = []
    for row in map(int, rows):
        mine: list[int] = []
        while row >= 0:
            if column.state[row] == State.STATED and isinstance(
                value := cast(object, column.value_at(row)), Mapping
            ):
                if row not in found:
                    found[row] = len(scales)
                    sigma = cast(Mapping[str, Number], value)["sigma"]
                    scales.append(DrawnScale(demands.addresses[row], model_number(sigma)))
                mine.append(found[row])
            row = int(holders[row])
        multiplied.append(tuple(reversed(mine)))
    return tuple(scales), tuple(multiplied) if scales else ()


def draw_factors(
    model: Model, scales: tuple[DrawnScale, ...], iterations: int, seed: int
) -> tuple[tuple[Exact, ...], ...]:
    """The factors by case: case 0 has the mean demand, and case i + 1 is draw i."""

    def factor(scale: DrawnScale, draw: int) -> Exact:
        value = scale.factor(seed, draw)
        if not value:
            demands = model.demands
            row = int(demands.rows((scale.address,))[0])
            raise refuse(
                "range",
                f"Draw {draw + 1} of the scale of demand {scale.address!r} is positive but too small for the "
                f"64-bit calculation, which gives 0. The language sets no limit on sigma, now "
                f"{float(scale.sigma):g}. This calculation does",
                model.place(int(demands.column("scale").place[row])),
                elements=(scale.address,),
            )
        return value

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
