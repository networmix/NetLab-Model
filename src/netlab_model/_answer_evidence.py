"""Static solver evidence kept alongside the module's demand and case tables."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Literal, overload

import numpy as np
import numpy.typing as npt

from ._columns import Absent
from ._result_outputs import (
    CaseOutputs,
    DenseReading,
    DirectedEdge,
    EdgeDrops,
    ForwardingFailure,
    OutputUnavailable,
)

Exact = int | Fraction


@dataclass(frozen=True, slots=True)
class InputBound:
    label: str
    amount: Exact
    q_upper_bound: Exact
    met: bool
    link: LinkEvidence | None = None
    demand: str | None = None
    question: str | None = None


@dataclass(frozen=True, slots=True)
class QuestionReference:
    question: str


@dataclass(frozen=True, slots=True)
class RosterReference:
    demands: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SplitBound:
    capacity: Exact
    nodes: int
    directed_links: int
    group: QuestionReference | RosterReference | None
    demands: int
    tunnels: int
    count: Exact
    q_upper_bound: Exact
    met: bool
    link: LinkEvidence | None = None
    capacity_label: str | None = None


@dataclass(frozen=True, slots=True)
class RangeConstraint:
    kind: Literal["capacity_sum", "cost_sum", "amount"]
    label: str
    tested_q: Exact
    units_value: int
    exclusive_limit: int
    met: bool
    link: LinkEvidence | None = None
    demand: str | None = None
    question: str | None = None


@dataclass(frozen=True, slots=True)
class WeightApproximation:
    """The largest relative error with which the solver rounded the weights of a split."""

    label: str
    max_relative_error: Exact


@dataclass(frozen=True, slots=True)
class UnitsReport:
    """How a static solver chose the quantum `q` and what limited the choice."""

    q: Exact
    mode: Literal["auto", "manual"]
    precision: Exact
    target_met: bool
    limited_by: Literal["input", "split_count", "range", "resolution_floor", "declared", "unbounded"]
    achieved_precision: Exact | None
    input_bound: InputBound | None
    split_bound: SplitBound | None
    range_limit: RangeConstraint | None
    augmented_capacity_sum_units: int
    augmented_cost_sum: int
    weight_approximations: tuple[WeightApproximation, ...]


@dataclass(frozen=True, slots=True)
class LinkEvidence:
    """A link by its row in the model, not by an index of the engine."""

    row: int


@dataclass(frozen=True, slots=True)
class DeadCap:
    destination: str
    router: str
    forwarding_group: str
    group: int
    cap: Exact


@dataclass(frozen=True, slots=True)
class MemberWeight:
    edge: DirectedEdge
    weight: int


@dataclass(frozen=True, slots=True)
class ProgrammedRouter:
    router: str
    members: tuple[MemberWeight, ...]


@dataclass(frozen=True, slots=True)
class SourceWeight:
    source: str
    nominal_physical: Exact
    weight: int


@dataclass(frozen=True, slots=True)
class ControllerTable:
    destination: str
    programmed: tuple[ProgrammedRouter, ...]
    source_weights: tuple[SourceWeight, ...] | None


@dataclass(frozen=True, slots=True)
class RowDelivery:
    """The units of one leaf or capacity pair, from the request to the delivery."""

    requested_units: int | None
    offered_units: int | None
    unadmitted_units: int | None
    total_cost: int | None
    admitted_units: int
    delivered_units: int
    source_drop_units: int
    edge_drop_units: int
    termination: str
    call_delivered_units: OutputUnavailable | int | None = None
    delivery_delta_units: OutputUnavailable | int | None = None
    call_source_drop_units: OutputUnavailable | int | None = None
    call_undelivered_units: OutputUnavailable | int | None | Absent = Absent()
    call_edge_drops: OutputUnavailable | EdgeDrops | None = None
    edge_drops: OutputUnavailable | EdgeDrops | None = None


@dataclass(frozen=True, slots=True)
class RowEvidence:
    """The evidence of one leaf or pair, in the order of the request, or of one leaf in a scale probe."""

    result: RowDelivery
    pool: tuple[int, ...] | None = None
    reference_request_units: int | None = None
    reference_shortfall_units: int | None = None
    shortfall_units: int | OutputUnavailable | None = None
    edge_flows: DenseReading | OutputUnavailable | None = None


@dataclass(frozen=True, slots=True, eq=False)
class PlacementRows(Sequence[RowEvidence]):
    """Column evidence in leaf order, with equal columns shared within a study."""

    delivery: Mapping[str, npt.NDArray[Any]]
    reference: npt.NDArray[np.signedinteger[Any]]
    shortfall: npt.NDArray[np.signedinteger[Any]]
    pools: tuple[tuple[int, ...] | None, ...]

    def __len__(self) -> int:
        return len(self.reference)

    @overload
    def __getitem__(self, index: int) -> RowEvidence: ...

    @overload
    def __getitem__(self, index: slice) -> tuple[RowEvidence, ...]: ...

    def __getitem__(self, index: int | slice) -> RowEvidence | tuple[RowEvidence, ...]:
        if isinstance(index, slice):
            return tuple(self[i] for i in range(*index.indices(len(self))))
        return RowEvidence(
            RowDelivery(
                **{
                    name: column[index].item() if isinstance(column[index], np.generic) else column[index]
                    for name, column in self.delivery.items()
                }
            ),
            self.pools[index],
            int(self.reference[index]),
            int(self.shortfall[index]),
        )


@dataclass(frozen=True, slots=True)
class PlacementTotals:
    """The sums of a placement over all its rows, in units of `q`."""

    reference_request_units: int
    delivered_units: int
    unadmitted_units: int
    source_drop_units: int
    edge_drop_units: int
    reference_shortfall_units: int
    delivery_ratio: Exact
    feasible: bool


@dataclass(frozen=True, slots=True)
class PathCostBin:
    cost: int
    physical_path_cost: int
    delivered_units: int


@dataclass(frozen=True, slots=True)
class MarginalCostBin:
    marginal_cost: int
    units: int


@dataclass(frozen=True, slots=True)
class DeliveredByPathCost:
    cost_domain: Literal["physical_network", "analysis_graph"]
    bins: tuple[PathCostBin, ...]
    kind: Literal["delivered_by_path_cost"] = "delivered_by_path_cost"


@dataclass(frozen=True, slots=True)
class PathDelayBin:
    delay: Exact
    delivered_units: int


@dataclass(frozen=True, slots=True)
class DeliveredByPathDelay:
    bins: tuple[PathDelayBin, ...]
    kind: Literal["delivered_by_path_delay"] = "delivered_by_path_delay"


@dataclass(frozen=True, slots=True)
class MarginalCurve:
    cost_domain: Literal["physical_network", "analysis_graph"]
    bins: tuple[MarginalCostBin, ...]
    kind: Literal["marginal_curve"] = "marginal_curve"


@dataclass(frozen=True, slots=True)
class RangeRefusal:
    label: str
    reason: Literal["amount", "capacity_sum"]
    message: str
    value: Exact
    q: Exact
    units: int


@dataclass(frozen=True, slots=True)
class ScaleProbe:
    """One factor that a scale search tried, and its outcome."""

    index: int
    scale: Exact
    outcome: Literal["feasible", "infeasible", "below_resolution", "range", "failed"]
    totals: PlacementTotals | None = None
    range_refusal: RangeRefusal | None = None
    failure: ForwardingFailure | None = None


@dataclass(frozen=True, slots=True)
class ProbeRows:
    """The placement of one probe of a scale search, with its rows and optional outputs."""

    index: int
    rows: tuple[RowEvidence, ...]
    outputs: CaseOutputs | None = None


@dataclass(frozen=True, slots=True)
class ScaleSearch:
    """How a solver reached a case's factor on the question's grid of whole multiples of resolution.

    `bound` is the solver's claim that no multiple above it fits: `None` when only `up_to` limits the search,
    when a probe that cannot be offered limits it, or when every multiple fits (`stop_reason` `unbounded`).
    """

    stop_reason: Literal["resolution", "up_to", "offer_range", "unbounded"]
    best_probe: int | None
    history: tuple[ScaleProbe, ...]
    probe_rows: tuple[ProbeRows, ...] | None = None
    bound: Exact | None = field(kw_only=True)


@dataclass(frozen=True, slots=True)
class CaseEvidence:
    """What a static solver reports for one case. None marks a reading that was not requested."""

    rows: Sequence[RowEvidence] | None = None
    totals: PlacementTotals | None = None
    dead_caps: tuple[DeadCap, ...] | OutputUnavailable | None = None
    edge_flows: DenseReading | OutputUnavailable | None = None
    search: ScaleSearch | None = None
    edge_reservations: DenseReading | OutputUnavailable | None = None
    residual: DenseReading | OutputUnavailable | None = None
    scope_totals: tuple[tuple[int, int, int, int], ...] | None = None


@dataclass(frozen=True, slots=True)
class DiscardedShare:
    label: str
    units: int
    reason: str


@dataclass(frozen=True, slots=True)
class StaticEvidence:
    """What a static solver reports for a whole question."""

    units_report: UnitsReport | OutputUnavailable
    controller: tuple[ControllerTable, ...] | None = None
    links: tuple[int, ...] | None = None
    discards: tuple[tuple[DiscardedShare, ...], ...] | None = None
