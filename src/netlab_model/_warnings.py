"""Structured diagnostics from successful model builds."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from fractions import Fraction
from typing import TYPE_CHECKING, Literal, cast

from ._columns import NumericColumn, State
from ._integer_text import model_number, number_text
from ._records import Place

if TYPE_CHECKING:
    from ._model import Model


@dataclass(frozen=True, slots=True)
class QuantityWarning:
    """An exact quantity larger than a related limit in the same unit."""

    code: Literal["traffic-exceeds-links", "power-max-below-power", "platform-too-small"]
    place: Place
    record: str
    amount: int | Fraction
    limit: int | Fraction
    unit: str

    @property
    def message(self) -> str:
        amount = f"{number_text(self.amount)} {self.unit}"
        limit = f"{number_text(self.limit)} {self.unit}"
        if self.code == "traffic-exceeds-links":
            return f"Node {self.record!r} offers {amount}, but its outgoing links carry {limit}"
        if self.code == "power-max-below-power":
            return f"Component {self.record!r} has typical power {amount} above maximum {limit}"
        return f"The links of node {self.record!r} need {amount}, above its platform capacity of {limit}"

    def __str__(self) -> str:
        return f"{self.place}: {self.message}"


def quantity_warnings(model: Model) -> Iterator[QuantityWarning]:
    components = model.components
    maximum = cast(NumericColumn, components.column("power_max"))
    typical = cast(NumericColumn, components.column("power"))
    both = (typical.state == State.STATED) & (maximum.state == State.STATED)
    for row in map(int, both.nonzero()[0]):
        power, limit = typical.value_at(row), maximum.value_at(row)
        if model_number(power) > model_number(limit):
            yield QuantityWarning(
                "power-max-below-power",
                model.place(int(maximum.place[row])),
                components.addresses[row],
                model_number(power),
                model_number(limit),
                "W",
            )

    demands = model.demands
    rates = cast(NumericColumn, demands.column("rate"))
    rows = [row for row in map(int, (rates.state == State.STATED).nonzero()[0]) if rates.value_at(row)]
    if not rows:
        return
    from ._demand_draws import demand_scales
    from ._placement import resolved_network

    sources = demands.relation("source")
    destinations = demands.relation("destination")
    constant = cast(NumericColumn, demands.effective("scale").value)
    profiles = demand_scales(demands, rows)
    offered: dict[int, Fraction] = defaultdict(Fraction)
    places: dict[int, int] = {}
    for index, row in enumerate(rows):
        start, end = sources.targets_at(row), destinations.targets_at(row)
        if len(start) != 1 or len(end) != 1 or start[0] == end[0]:
            continue
        if (profiles.drawn_by and profiles.drawn_by[index]) or (
            profiles.means_by and profiles.means_by[index]
        ):
            continue
        sender = int(start[0])
        offered[sender] += model_number(rates.value_at(row)) * model_number(constant.value_at(row))
        places.setdefault(sender, int(rates.place[row]))
    if not offered:
        return
    network = resolved_network(model)
    capacity: dict[int, Fraction] = defaultdict(Fraction)
    for row, (left, right) in enumerate(zip(network.a, network.b, strict=True)):
        if left == right:
            continue
        if int(left) in offered:
            capacity[int(left)] += model_number(network.capacity.from_a.value_at(row))
        if int(right) in offered:
            capacity[int(right)] += model_number(network.capacity.from_b.value_at(row))
    for node in sorted(offered):
        if offered[node] > capacity[node]:
            yield QuantityWarning(
                "traffic-exceeds-links",
                model.place(places[node]),
                model.nodes.addresses[node],
                offered[node],
                capacity[node],
                network.units.rate,
            )


@dataclass(frozen=True, slots=True)
class UnpairedEnd:
    """Coverage of one written end across the instances affected at that end."""

    end: int
    unmatched: int
    total: int
    examples: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class UnpairedLinkEnds:
    """A written link's shared variables leave some selected nodes without a pair."""

    place: Place
    record: str
    variables: tuple[str, ...]
    instances: int
    ends: tuple[UnpairedEnd, ...]
    code: str = field(default="unpaired-link-ends", init=False)

    def __str__(self) -> str:
        variables = ", ".join(f"${name}" for name in self.variables)
        ends: list[str] = []
        for end in self.ends:
            examples = ", ".join(end.examples)
            remaining = end.unmatched - len(end.examples)
            if remaining:
                examples += f" and {remaining} more"
            verb = "has" if end.unmatched == 1 else "have"
            ends.append(
                f"{end.unmatched} of {end.total} nodes at end {end.end} of link {self.record!r} "
                f"{verb} no match for {variables}: {examples}"
            )
        instances = f" ({self.instances} affected instances)" if self.instances > 1 else ""
        return f"{self.place}: " + "; ".join(ends) + instances
