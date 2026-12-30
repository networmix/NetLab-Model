"""Engine-independent requests and answers for placement."""

from __future__ import annotations

import operator
from bisect import bisect_left
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from fractions import Fraction
from functools import cache, cached_property
from heapq import heapify, heappop, heappush
from itertools import chain, pairwise, product
from math import isfinite, prod
from types import MappingProxyType
from typing import Generic, Literal, Never, Self, SupportsIndex, TypeVar, cast, overload

import numpy as np
from numpy.typing import NDArray

from ._answer_evidence import (
    CaseEvidence,
    DeliveredByPathDelay,
    PathDelayBin,
    PlacementRows,
    RowEvidence,
    ScaleSearch,
    StaticEvidence,
    UnitsReport,
)
from ._answers_schema import Invalid, Object, PathKey, answer_field, read_time_study
from ._bgp import (
    BgpPlan,
    bgp_plan,
    check_bgp_pairs,
    check_protocol_domain,
    check_protocol_messages,
    check_settled_bgp,
    refuse_mesh_prepend,
)
from ._campaigns import campaign_outcomes, run_stages
from ._carriers import link_delays
from ._columns import (
    Absent,
    FlagColumn,
    NumberPath,
    NumericColumn,
    ReferenceColumn,
    Relation,
    RowsLike,
    State,
    ValueColumn,
    constant,
    immutable,
    integers,
    numbers,
    row_positions,
)
from ._consequences import HEALTHY, CaseRows, Cases, Consequences, Picked, certain_case, pack_cases
from ._controller import TunnelController, check_mesh_domain, tunnel_controller
from ._delay_bounds import (
    DelayRefusal,
    DelayWithin,
    DemandBound,
    ExactOrBounds,
    UnitsWithin,
    delay_counts,
    exceeds,
    fewer_at_wider_limit,
    late_share,
)
from ._demand_draws import (
    DemandScales,
    DrawnScale,
    check_drawn_forwarding,
    demand_scales,
    draw_factors,
    has_drawn_scale,
)
from ._demand_timeline import Clock, DemandTimeline, demand_clocks, next_demand_change
from ._flow_ends import read_flow_ends
from ._forwarding import ForwardingModel, RoutingDomain, capacity_forwarding, check_support_weights
from ._forwarding_walk import (
    RecordedOffers,
    ReplayAmounts,
    TableReplay,
    TableWalks,
    bind_offers,
    check_table_exclusions,
    prepare_walks,
    verify_offers,
)
from ._given_table import BoundTable, CaptureTargets, TableBindings, bind_time_captures, table_operand
from ._grammar import address_order
from ._holding import with_amounts
from ._installed import WidestPools, installed_plans
from ._integer_text import exact_number, model_number, number_text
from ._link_directions import DirectedLink, LinkColumn
from ._link_directions import pair as sending_pair
from ._loads import LoadRoster, LoadSizeLimit, bind_loads, check_roster, check_series_types
from ._maintenance import BASE, ActionTargets, PlanState, StateTask, plan_states
from ._model import Model, Results, Stated
from ._open_capacities import FullestReader, whole_amount
from ._projections import placed_entry
from ._question_reading import (
    DEMAND_BOUNDS,
    LOSS_BOUNDS,
    QUESTION_LIMITS,
    LimitName,
    QuestionLimit,
    question_reference,
    reference_place,
    resolve_question,
    written_bounds,
    written_entry,
    written_field,
)
from ._random import gate_seed
from ._records import (
    Entry,
    Index,
    MissingInput,
    Number,
    Place,
    RecordValue,
    Refusal,
    Refused,
    refuse,
    value_key,
)
from ._replay import (
    DemandFlow,
    DemandSplit,
    DemandTree,
    DemandUnplaced,
    Leaf,
    ReplayPairs,
    check_pair_ranges,
    demand_amount,
    demand_end_rows,
    demand_leaves,
    flow_excused,
    offer_units,
    prepare_demand_trees,
    prepare_pairs,
    shares,
)
from ._result_outputs import (
    OUTPUT_NAMES,
    CaseOutputs,
    DenseReading,
    EdgeDrops,
    ForwardingFailure,
    MinCut,
    OutputRow,
    OutputValue,
    PoolIngress,
    TunnelFlow,
    TunnelPlan,
    TunnelSource,
    all_python_ints,
    case_index,
    check_counts,
    check_failure,
    check_owning_pool,
    check_pool_ends,
    whole_count,
)
from ._routing import DemandForwardings, routing_domains
from ._scale_proof import (
    CaseDemand,
    NoLimit,
    ScaleDemand,
    ScaleOffer,
    SearchRefusal,
    check_search,
    least_scale,
    scale_offer,
    tree_ends,
)
from ._schema import ASK, derived, field_steps, mapping, names
from ._studies import (
    StudyPlan,
    case_bound,
    check_ceiling,
    check_pools,
    draw_cases,
    draw_cases_apart,
    exact_cases,
    least_picks,
    plans,
)
from ._table_studies import case_rows, study_tables
from ._tables import Table
from ._time import (
    TimeRequest,
    base_conflict,
    check_drop_target,
    check_producer,
    check_time_routing,
    model_identity,
    sources_over,
    time_request,
)
from ._time_cases import EffectiveTimeCase, KeyedCases, TimeCaseResolver, TimedRun, time_cases
from ._time_facts import fact_place, required_fact
from ._time_recovery import RecoveryTopology
from ._time_results import (
    MaintenanceFinish,
    TimeRunResult,
    TimeStudy,
    capture_names,
    leaf_key,
    maintenance_finish,
    own_time_run,
)
from ._traffic import EndLabels, group_label_reader
from ._value_faults import ValueFault, ValueSource, run_value_faults
from ._view import view_digest

_AMOUNTS = ("offered", "delivered", "lost_capacity", "lost_path", "excused")
_REPLAY_AMOUNTS = ("admitted", "unadmitted", "dropped")
# The per-demand replay quantities that a study and the answers document read.
_REPLAY_READINGS = ("offered", "delivered", "excused", *_REPLAY_AMOUNTS)
Exact = int | Fraction
_TrafficQuantity = Literal[
    "offered",
    "delivered",
    "lost_capacity",
    "lost_path",
    "excused",
    "admitted",
    "unadmitted",
    "dropped",
    "flow",
]
_Units = NDArray[np.int64]
_Counts = _Units | NDArray[np.object_]
_SelectedLoads = tuple[Mapping[int, _Units], ...]


_CountGrid = tuple[tuple[int, ...], ...]
_FlowPair = tuple[tuple[int, ...], tuple[int, ...]]


def _count_grid(values: _CountGrid) -> _Counts:
    if all(max(row, default=0) <= np.iinfo(np.int64).max for row in values):
        return immutable(values, np.int64)
    exact = np.asarray(values, dtype=np.object_)
    exact.setflags(write=False)
    return exact.view()


def _owned_load(counts: _Counts) -> _Counts:
    if counts.dtype == np.dtype(np.int64):
        result = immutable(counts, np.int64)
    elif counts.dtype == np.dtype(np.object_) and all_python_ints(counts.flat):
        result = counts.copy()
        result.setflags(write=False)
    else:
        raise ValueError("scope loads need whole counts")
    if (result < 0).any():
        raise ValueError("scope loads cannot be negative")
    return result


def _own_leaf_counts(values: _Counts) -> _Counts:
    if values.dtype == np.dtype(np.int64):
        return immutable(values, np.int64)
    if values.dtype != np.dtype(object) or not all_python_ints(values.flat):
        raise ValueError("leaf counts must use int64 or exact Python integers")
    exact = values.copy()
    exact.setflags(write=False)
    return exact.view()


@dataclass(frozen=True, slots=True)
class RequestUnits:
    """The units of rates and times, and what the model states for choosing the quantum."""

    rate: str = "Gb/s"
    resolution: Literal["auto"] | int | Fraction = "auto"
    precision: Number = Fraction(1, 1000)
    time: Literal["s", "ms"] = "s"
    _scale_answer: str | None = dataclass_field(default=None, kw_only=True, repr=False, compare=False)

    @property
    def inherited_quantum_description(self) -> str | None:
        """Name the quantum inherited from a scale answer, if any."""
        if self._scale_answer is None:
            return None
        return f"the quantum {self.resolution} of scale answer {self._scale_answer!r}"


@dataclass(frozen=True, slots=True, eq=False)
class DirectionalColumns:
    """Two columns in the order of a request's links, for sending from end `a` and from end `b`."""

    from_a: NumericColumn
    from_b: NumericColumn


@dataclass(frozen=True, eq=False)
class RequestNetwork:
    """The links that carry traffic, as rows of the model, with their ends, capacities, metrics and delays."""

    link_rows: _Units
    a: _Units
    b: _Units
    capacity: DirectionalColumns
    metric: DirectionalColumns
    leaves: _Units
    units: RequestUnits
    routing_domains: tuple[RoutingDomain, ...]
    _model: Model = dataclass_field(repr=False)
    node_local_repair: tuple[bool | None, ...] = ()
    node_switchover: tuple[bool | None, ...] = ()

    @cached_property
    def _delay_reading(self) -> tuple[DirectionalColumns, Mapping[DirectedLink, Refusal]]:
        model = self._model
        left, right, refusals = link_delays(
            model.links, model.nodes, model.physical, self.link_rows, model.place
        )
        return DirectionalColumns(left, right), refusals

    @property
    def delay(self) -> DirectionalColumns:
        """The one-way propagation delay of each direction. A direction in `delay_refusals` has no value."""
        return self._delay_reading[0]

    @property
    def delay_refusals(self) -> Mapping[DirectedLink, Refusal]:
        """The refusal for each direction whose delay the model does not give."""
        return self._delay_reading[1]

    def require_delay(self) -> DirectionalColumns:
        """Return `delay` if every direction has one, or raise the refusals of those that do not."""
        if self.delay_refusals:
            raise Refused(tuple(self.delay_refusals.values()))
        return self.delay

    def bind_loads(self, loads: bool | tuple[str, ...]) -> tuple[LoadRoster, ...] | None:
        """Resolve a load selection to the directions a time study records, its `TimeStudy.scopes`.

        `False` selects nothing and gives `None`. `True` selects both sides of every wire, and a tuple those
        of every wire at the listed link addresses, written exactly as the model's link rows give them.
        """
        return bind_loads(self._model, self, loads)


@dataclass(frozen=True, slots=True, eq=False)
class RequestDemands:
    """The demands in placement order, by priority and then address, with their ends and options."""

    rows: _Units
    source: Relation
    destination: Relation
    rate: NumericColumn
    priority: NumericColumn
    mode: tuple[object, ...]
    group_mode: tuple[object, ...]
    forwarding: tuple[int, ...]
    scale: tuple[Exact, ...]
    exclude: tuple[ActionTargets, ...]
    source_labels: tuple[EndLabels | None, ...] = ()
    destination_labels: tuple[EndLabels | None, ...] = ()
    drawn_scales: tuple[DrawnScale, ...] = ()
    drawn_by: tuple[tuple[int, ...], ...] = ()
    drawn_range: tuple[tuple[Exact, Exact], ...] = ()
    """The smallest and largest factor of each demand over every case of the question."""

    profiles: DemandScales | None = None


@dataclass(frozen=True, slots=True)
class RequestStudy:
    """The cases and settings of an exact or drawn study.

    With drawn demand every draw is a case, or a run of a time question. `demand_factors` gives the factor of
    each of the request's `demands.drawn_scales`, by case or by run.
    """

    name: str | None
    kind: Literal["exact", "drawn"]
    iterations: int | None
    seed: int | None
    cases: Cases
    state: int = 0
    time_runs: tuple[TimedRun, ...] = ()
    demand_factors: tuple[tuple[Exact, ...], ...] = ()


@dataclass(frozen=True, slots=True, eq=False)
class FlowRequest:
    """The ends of a maximum flow as node rows. `pairs` lists the pairs of a question with grouped ends."""

    source: _Units
    destination: _Units
    mode: Literal["combine", "pairwise"]
    exclude: ActionTargets
    pairs: tuple[_FlowPair, ...] | None = None


@dataclass(frozen=True, slots=True)
class InstalledBefore:
    """How another placement installs the forwarding that this request repeats on its own plan states."""

    question: str
    forwarding_models: tuple[ForwardingModel, ...]
    table: BoundTable | None
    domain: Mapping[str, RecordValue] | None = None


_CaseValue = TypeVar("_CaseValue")


@dataclass(frozen=True, eq=False)
class Request:
    """What a question asks of a solver, with the names of the model resolved to rows."""

    token: object
    model: Model
    question: str
    type: str
    solver: Literal["netgraph", "netlab-sim"]
    network: RequestNetwork
    studies: tuple[RequestStudy, ...]
    demands: RequestDemands
    forwarding_models: tuple[ForwardingModel, ...]
    forwarding: ForwardingModel | BoundTable | InstalledBefore | Mapping[str, RecordValue] | None
    states: tuple[PlanState, ...]
    scale_from: tuple[str, ...] = ()
    scale: Exact = 1
    flows: FlowRequest | None = None
    max_loss: tuple[DemandBound, ...] | None = None
    max_loss_ratio: tuple[DemandBound, ...] | None = None
    max_excused: tuple[DemandBound, ...] | None = None
    max_utilization: Exact | None = None
    domain: Mapping[str, RecordValue] | None = None
    time: TimeRequest | None = None
    base: EffectiveTimeCase | None = None
    replays: tuple[tuple[TableReplay, ...], ...] = dataclass_field(default=(), repr=False)
    delay_bounds: tuple[DemandBound, ...] = ()
    delay_percentile: Exact | None = None
    scale_resolution: Exact | None = None
    scale_up_to: Exact | None = None
    bgp: BgpPlan | None = None
    controller: TunnelController | None = None
    at: Exact | None = None
    before: bool = False

    @cached_property
    def demand_names(self) -> tuple[str, ...]:
        """The model addresses of the demands, in request order."""
        return tuple(self.model.demands.address(self.demands.rows))

    @cached_property
    def demand_trees(self) -> tuple[DemandTree, ...]:
        """How each of ``demands.rows`` is split into flows before any failure."""
        return prepare_demand_trees(self)

    @cached_property
    def _scale_demands(self) -> tuple[ScaleDemand, ...]:
        return tuple(
            (demand_amount(self, i), tree, tree_ends(tree)) for i, tree in enumerate(self.demand_trees)
        )

    @cached_property
    def pairs(self) -> ReplayPairs:
        """The pairs of ends of a placement or time question, before failures and drains."""
        if self.type not in {"placement", "loss_over_time"}:
            raise AttributeError("pairs are available on requests for placement or time")
        return prepare_pairs(self)

    @cached_property
    def scope_keys(self) -> tuple[ScopeKey, ...]:
        """The domain or mesh of each of `forwarding_models`, in their order.

        `Study.scopes` has domains before meshes, each kind in address order.
        """
        domains = self.model.domains.addresses
        return tuple(
            ("domain", domains[cast(int, forwarding.domain)])
            if forwarding.mesh is None
            else ("mesh", f"{domains[cast(int, forwarding.domain)]}/{forwarding.mesh}")
            for forwarding in self.forwarding_models
        )

    @cached_property
    def leaves(self) -> tuple[Leaf, ...]:
        """The leaves whose delivery the solver reports, demand by demand in the order of `demand_trees`."""
        return demand_leaves(self.demand_trees) if self.type in {"placement", "loss_over_time"} else ()

    def for_case(self, study_index: int, case_index: int) -> Request:
        """Return a request with one static case and case 0, to measure the case again."""
        if not 0 <= study_index < len(self.studies):
            raise ValueError("Choose a study from the request")
        study = self.studies[study_index]
        if self.type not in {"placement", "max_scale"} or not 0 <= case_index < len(study.cases.causes):
            raise ValueError("Choose a case of a placement or scale study")
        # Forwarding and placement use the healthy state at index zero.
        indices = (0,) if case_index == 0 else (0, case_index)
        cases = study.cases

        def chosen(values: tuple[_CaseValue, ...]) -> tuple[_CaseValue, ...]:
            return tuple(values[index] for index in indices) if values else values

        selected = pack_cases(
            [case_rows(cases, index) for index in indices],
            chosen(cases.causes),
            chances=chosen(cases.chances) if cases.chances is not None else None,
            occurrences=chosen(cases.occurrences) if cases.occurrences is not None else None,
            traces=chosen(cases.traces) if cases.traces is not None else None,
            cause_weights=chosen(cases.cause_weights),
        )
        replays = (chosen(self.replays[study_index]),) if self.replays else ()
        kept = replace(study, cases=selected, demand_factors=chosen(study.demand_factors))
        return replace(self, studies=(kept,), replays=replays)

    def case_amounts(self, study_index: int, case_index: int) -> tuple[Exact, ...]:
        """The exact offer of each demand in one case, before exclusions and rounding.

        A demand without leaves offers nothing, but its rate is given here too.
        """
        if self.time is not None and (self.demands.drawn_scales or self.demands.profiles):
            raise ValueError("A time question offers demand by run. Read run_amounts")
        return self._amounts(study_index, case_index)

    def run_amounts(self, study_index: int, run_index: int) -> tuple[Exact, ...]:
        """The exact offer of each demand at the start of one run, before exclusions and rounding.

        A demand without leaves offers nothing, but its rate is given here too.
        """
        self._demand_run(study_index, run_index)
        if self.demands.profiles is not None:
            return self.demand_timeline(study_index, run_index).amounts(0)
        return self._amounts(study_index, run_index)

    def _demand_run(self, study_index: int, run_index: int) -> TimedRun:
        if self.time is None:
            raise ValueError("Only a time question has runs. Read case_amounts")
        if not 0 <= study_index < len(self.studies):
            raise ValueError("Choose a study from the request")
        runs = self.studies[study_index].time_runs
        if not 0 <= run_index < len(runs):
            raise ValueError("Choose a run of the study")
        return runs[run_index]

    def demand_timeline(self, study_index: int, run_index: int, *, mean: bool = False) -> DemandTimeline:
        """Return a reader of the offers of one run over time, or of their means with `mean`."""
        run = self._demand_run(study_index, run_index)
        assert self.time is not None
        profiles = self.demands.profiles
        if profiles is None:
            return DemandTimeline(
                self.model,
                self.time.horizon,
                (lambda: self._mean_amounts()) if mean else (lambda: self._amounts(study_index, run_index)),
                DemandScales(),
                None,
            )
        sample = None
        if not mean and run.seed is not None and run.occurrence is not None:
            sample = run.seed, run.occurrence
        return DemandTimeline(self.model, self.time.horizon, self._mean_amounts, profiles, sample)

    @cached_property
    def _gate_clocks(self) -> dict[str, tuple[Clock, ...]]:
        if self.time is None:
            return {}
        clocks: dict[str, tuple[Clock, ...]] = {}
        questions = self.model.questions
        names = dict.fromkeys(name for plan in self.time.maintenance for name in plan.gate)
        for name in names:
            row = _question_row(self.model, name)
            selected = questions.relation("demands").targets_at(row)
            profiles = demand_scales(self.model.demands, selected)
            mean = written_field(questions, row, "iterations") is None
            clocks[name] = tuple(demand_clocks(profiles, mean=mean))
        return clocks

    def next_gate_change(self, questions: Iterable[str], after: Number) -> Exact | None:
        """The next moment after `after` at which demand of the named gate questions can change.

        It includes the draws of the questions themselves. The result is `None` if there is none before the
        horizon.
        """
        if self.time is None:
            raise ValueError("Only a time question has gate boundaries")
        instant, horizon = model_number(after), model_number(self.time.horizon)
        if instant >= horizon:
            return None
        clocks = dict.fromkeys(clock for name in questions for clock in self._gate_clocks[name])
        return next_demand_change(clocks, instant, horizon)

    def _mean_amounts(self) -> tuple[Exact, ...]:
        return tuple(demand_amount(self, i) for i in range(len(self.demands.rows)))

    def run_stages(self, study_index: int, run_index: int) -> tuple[tuple[tuple[int, ...], ...], ...]:
        """The targets of each stage of each campaign in one run, with those of the stages before it.

        They are positions in the request's `time.targets`, in the order the stage takes them. The control
        run has the stages of the first draw.
        """
        time, study, run = self._campaign_run(study_index, run_index)
        return run_stages(time.campaigns, study.seed, run.occurrence or 0)

    def run_value_faults(self, study_index: int, run_index: int) -> tuple[ValueFault, ...]:
        """The failures of one run that follow the values campaigns set, with every draw made.

        The control run has only those that nothing draws.
        """
        time, study, run = self._campaign_run(study_index, run_index)
        return run_value_faults(time.value_sources, study.seed, run.occurrence, time.model)

    def _campaign_run(self, study_index: int, run_index: int) -> tuple[TimeRequest, RequestStudy, TimedRun]:
        study = self.studies[study_index]
        if self.time is None or not 0 <= run_index < len(study.time_runs):
            raise ValueError("Choose a run of a time question")
        return self.time, study, study.time_runs[run_index]

    def _amounts(self, study_index: int, index: int) -> tuple[Exact, ...]:
        factors = self.studies[study_index].demand_factors
        chosen = factors[index] if factors else ()
        return tuple(demand_amount(self, i, chosen) for i in range(len(self.demands.rows)))

    def offer_range(self) -> tuple[tuple[Exact, Exact], ...]:
        """The smallest and largest offer of each demand over all cases, or at the opening of all runs.

        `for_case` keeps this range, so a solver that chooses its quantum from it measures one case in the
        same units as the whole question.
        """
        ranges = self.demands.drawn_range
        amounts = self._mean_amounts()
        if self.time is not None and (profiles := self.demands.profiles) is not None:
            amounts = profiles.with_means(amounts, profiles.mean_factors(0))
        if not ranges:
            return tuple((amount, amount) for amount in amounts)
        return tuple(
            (amount * least, amount * most) for amount, (least, most) in zip(amounts, ranges, strict=True)
        )

    @contextmanager
    def answering(self) -> Generator[None]:
        """Name this request's question, and whether it has a base, in a refusal raised within.

        A solver answers the request inside it, so `gate_refusal_reason` reads its refusal as one of `ask`.
        """
        try:
            yield
        except Refused as error:
            if error.context.origin is None:
                error.context.origin = (self.question, self.base is not None)
            raise

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Request):
            return NotImplemented

        # Detached snapshots can change a replay without changing the model declaration.
        def snapshots(replays: tuple[tuple[TableReplay, ...], ...]) -> tuple[BoundTable, ...]:
            return tuple(item.table for study in replays for item in study)

        def installed_table(forwarding: object) -> BoundTable | None:
            return forwarding.table if isinstance(forwarding, InstalledBefore) else None

        # The base's causes decide how added failures resolve, though they leave its equality alone.
        def base(request: Request) -> tuple[EffectiveTimeCase, tuple[object, ...]] | None:
            return None if request.base is None else (request.base, request.base.causes)

        return (
            self.model == other.model
            and self.question == other.question
            and self.scale == other.scale
            and self.at == other.at
            and self.before == other.before
            and snapshots(self.replays) == snapshots(other.replays)
            and installed_table(self.forwarding) == installed_table(other.forwarding)
            and base(self) == base(other)
        )

    __hash__ = None  # pyright: ignore[reportAssignmentType]


ScopeKey = tuple[Literal["domain", "mesh"], str]
LoadBasis = Literal["traffic", "wire"]


@dataclass(frozen=True, slots=True, eq=False)
class ResultStudy:
    """A solver's quantities and optional outputs for one study of the request, by case."""

    name: str | None
    status: tuple[str, ...]
    offered: _Counts
    delivered: _Counts
    lost_capacity: _Counts
    lost_path: _Counts
    excused: _Counts
    from_a: _Counts | None
    from_b: _Counts | None
    declared: tuple[int | float | Fraction, ...]
    resolved: tuple[int | float | Fraction, ...]
    discarded: tuple[int | float | Fraction, ...]
    discard_reason: tuple[str | None, ...]
    pairs: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = ()
    flow: _Units | None = None
    case_outputs: CaseOutputs | None = None
    kind: Literal["exact", "drawn"] = "exact"
    scale: tuple[Exact | None, ...] | None = None
    fullest: tuple[Fullest | None, ...] | None = None
    replay: tuple[ReplayAmounts, ...] | None = None
    tables: tuple[BoundTable, ...] = ()
    scope_from_a: _Counts | None = None
    scope_from_b: _Counts | None = None
    load_scopes: tuple[ScopeKey, ...] = ()
    leaves: tuple[Leaf, ...] = dataclass_field(kw_only=True)
    leaf_amounts: Mapping[str, _Counts] = dataclass_field(kw_only=True)
    state: int = dataclass_field(kw_only=True)
    evidence: tuple[CaseEvidence | None, ...] | None = dataclass_field(default=None, kw_only=True)
    delay_within: tuple[tuple[UnitsWithin | DelayRefusal, ...] | None, ...] | None = dataclass_field(
        default=None, kw_only=True
    )

    def __post_init__(self) -> None:
        if self.evidence is not None and len(self.evidence) != len(self.status):
            raise ValueError("answer evidence axes do not match the result study")
        if self.scale is not None:
            # The study owns its factors in case order; a later change to the caller's list is not read.
            if type(self.scale) not in (tuple, list):
                raise ValueError(
                    f"scale gives one factor or None per case, in case order, not {self.scale!r}"
                )
            object.__setattr__(self, "scale", tuple(self.scale))
        outputs = self.case_outputs
        if outputs is not None and outputs.case_count != len(self.status):
            raise ValueError("optional output axes do not match the result study")
        object.__setattr__(
            self,
            "leaf_amounts",
            MappingProxyType({name: _own_leaf_counts(values) for name, values in self.leaf_amounts.items()}),
        )


_ResultStudyT = TypeVar("_ResultStudyT", bound=ResultStudy | TimeStudy, covariant=True)


@dataclass(frozen=True, slots=True, eq=False)
class Result(Generic[_ResultStudyT]):
    """What a solver returns for the request with this token: its quantum and its studies."""

    token: object
    q: Fraction
    studies: tuple[_ResultStudyT, ...]
    native: object = None
    evidence: StaticEvidence | None = dataclass_field(default=None, kw_only=True)
    load_size_limit: LoadSizeLimit | None = dataclass_field(default=None, kw_only=True)
    selected_loads: _SelectedLoads | None = dataclass_field(default=None, kw_only=True, repr=False)


@dataclass(frozen=True, slots=True)
class CaseContext:
    """The model, question, plan state, study and case that a reading belongs to."""

    view_digest: str
    question: str
    state: tuple[StateTask, ...]
    study: str | None
    case: int


@dataclass(frozen=True, slots=True)
class Delivery:
    """The quantities of one leaf in a case, in whole units of `q`."""

    context: CaseContext
    leaf: Leaf
    demand: str
    q: Fraction
    rate_unit: str
    units: Mapping[str, int]


@dataclass(frozen=True, slots=True)
class Load:
    """The load of one scope, or of the whole placement, on one direction of a link."""

    context: CaseContext
    scope: ScopeKey | Literal["placement"]
    link: str
    from_: str
    to: str
    value: Exact
    rate_unit: str
    basis: Literal["traffic"] = dataclass_field(init=False, default="traffic")


@dataclass(frozen=True, slots=True, eq=False)
class Study:
    """One study of an answer in one plan state. Its readings take the number of a case."""

    _result: ResultStudy
    _request: Request
    _q: Fraction
    _view_digest: str
    _planned: RequestStudy

    def context(self, case: SupportsIndex) -> CaseContext:
        """Return the coordinates of a case. A failed case has them too."""
        return CaseContext(
            self._view_digest,
            self._request.question,
            self.state,
            self.name,
            self._index(case),
        )

    @property
    def name(self) -> str | None:
        """The address of the failure record, or None for an unnamed study."""
        return self._result.name

    @property
    def state(self) -> tuple[StateTask, ...]:
        """The maintenance tasks in force in this study."""
        return self._request.states[self._result.state].tasks

    @property
    def drained(self) -> Mapping[str, ActionTargets]:
        """What is drained in this study, under `soft` and `hard`."""
        state = self._request.states[self._result.state]
        return MappingProxyType({"soft": state.soft, "hard": state.exclude})

    @property
    def kind(self) -> Literal["exact", "drawn"]:
        """Whether the study is exact or drawn."""
        return self._result.kind

    @property
    def cases(self) -> Cases:
        """The failures and causes of each case, and the first draw behind each drawn one."""
        return self._planned.cases

    @property
    def chances(self) -> tuple[Fraction, ...] | None:
        """The exact probability of each case, or None for a drawn study."""
        return self.cases.chances

    @property
    def occurrences(self) -> tuple[int, ...] | None:
        """How often each case was drawn, or None for an exact study."""
        return self.cases.occurrences

    def failure(self, case: SupportsIndex) -> ForwardingFailure | None:
        """Return why a case has no answer, or None if it has one."""
        case = self._index(case)
        outputs = self._result.case_outputs
        return None if outputs is None else outputs.failures.get(case)

    def delay_within(self, case: SupportsIndex) -> tuple[DelayWithin | DelayRefusal, ...] | None:
        """Return the counts of each delay limit in a case, or None if the case has none."""
        case = self._index(case)
        grid = self._result.delay_within
        if grid is None or (entries := grid[case]) is None:
            return None
        return tuple(
            entry if isinstance(entry, DelayRefusal) else _delay_group(self._result, bound, case, entry)
            for bound, entry in zip(self._request.delay_bounds, entries, strict=True)
        )

    def fullest(self, case: SupportsIndex) -> Fullest | None:
        """Return the direction with the greatest share of its capacity in use, or None if none has any."""
        case = self._position(case)
        if self._result.fullest is None:
            raise ValueError("the study has no fullest directions")
        return self._result.fullest[case]

    def _index(self, case: SupportsIndex) -> int:
        index = case_index(case)
        if not 0 <= index < len(self._result.status):
            raise ValueError(f"no case {index}")
        return index

    def _position(self, case: SupportsIndex) -> int:
        case = self._index(case)
        if failure := self.failure(case):
            raise ValueError(failure.message)
        return case

    def _amounts(self, counts: _Counts | Sequence[int]) -> list[Exact]:
        return [whole_amount(int(count) * self._q) for count in counts]

    @property
    def scopes(self) -> tuple[ScopeKey, ...]:
        """The domains and then the meshes that carry demands, each kind in address order."""
        return tuple(sorted(self._request.scope_keys, key=lambda key: (key[0], address_order(key[1]))))

    @property
    def scope_of(self) -> tuple[int, ...]:
        """The position in `scopes` of the forwarding of each demand."""
        positions = {key: i for i, key in enumerate(self.scopes)}
        keys = self._request.scope_keys
        return tuple(positions[keys[i]] for i in self._request.demands.forwarding)

    def _scope_index(self, scope: ScopeKey) -> int:
        try:
            return self.scopes.index(scope)
        except ValueError as error:
            raise ValueError(f"no forwarding scope {scope!r}") from error

    @overload
    def value(
        self,
        name: Literal["scale"],
        case: SupportsIndex,
        *,
        as_float: Literal[False] = False,
        scope: None = None,
    ) -> Exact | None: ...

    @overload
    def value(
        self, name: Literal["scale"], case: SupportsIndex, *, as_float: Literal[True], scope: None = None
    ) -> float | None: ...

    @overload
    def value(
        self,
        name: _TrafficQuantity,
        case: SupportsIndex,
        *,
        as_float: Literal[False] = False,
        scope: None = None,
    ) -> list[Exact]: ...

    @overload
    def value(
        self, name: _TrafficQuantity, case: SupportsIndex, *, as_float: Literal[True], scope: None = None
    ) -> list[float]: ...

    @overload
    def value(
        self, name: _TrafficQuantity, case: SupportsIndex, *, as_float: bool, scope: None = None
    ) -> list[Exact] | list[float]: ...

    @overload
    def value(
        self, name: _TrafficQuantity, case: SupportsIndex, *, as_float: bool = False, scope: ScopeKey
    ) -> Exact | float: ...

    @overload
    def value(
        self, name: str, case: SupportsIndex, *, as_float: bool = False, scope: ScopeKey | None = None
    ) -> list[Exact] | list[float] | Exact | float | None: ...

    def value(
        self,
        name: str,
        case: SupportsIndex,
        *,
        as_float: bool = False,
        scope: ScopeKey | None = None,
    ) -> list[Exact] | list[float] | Exact | float | None:
        """Return the scale of a case, or a quantity for each demand or pair in the model's rate unit."""
        if name == "scale":
            factors = self._result.scale
            if factors is None:
                raise ValueError("this study did not search for a scale")
            if scope is not None:
                raise ValueError("a scale factor has no forwarding scope")
            factor = factors[self._index(case)]
            return float(factor) if as_float and factor is not None else factor
        if name in _REPLAY_AMOUNTS and (replayed := self._result.replay) is not None:
            case = self._position(case)
            replayed[case].check_quantity(name)
            values = self._amounts(replayed[case].demand[name])
        else:
            if name in _AMOUNTS:
                units = cast(_Counts, getattr(self._result, name))
            elif name == "flow" and self._result.flow is not None:
                units = self._result.flow
            else:
                raise ValueError(f"no quantity {name!r}")
            values = self._amounts(units[self._position(case)])
        if scope is not None:
            if name == "flow":
                raise ValueError("capacity pairs have no forwarding scope")
            wanted = self._scope_index(scope)
            value = sum(v for v, i in zip(values, self.scope_of, strict=True) if i == wanted)
            return float(value) if as_float else value
        return [float(value) for value in values] if as_float else values

    def search(self, case: SupportsIndex) -> ScaleSearch | None:
        """Return how the solver reached a case's scale, or None for a case that has no answer."""
        case = self._index(case)
        if self._result.scale is None:
            raise ValueError("this study did not search for a scale")
        evidence = None if self._result.evidence is None else self._result.evidence[case]
        return None if evidence is None else evidence.search

    def offer(self, case: SupportsIndex) -> ScaleOffer:
        """Return the rates that a case of a scale search offers and excuses at a scale of one."""
        case = self._index(case)
        if self._result.scale is None:
            raise ValueError("this study did not search for a scale")
        return scale_offer(scale_demands(self._request), case_down(self._planned, case))

    @property
    def leaves(self) -> tuple[Leaf, ...]:
        """The leaves that each demand of a placement is split into, in the order of the request."""
        return self._request.leaves

    def leaf_value(self, name: str, case: SupportsIndex) -> list[Exact]:
        """Return a quantity of a placement for each of `leaves`, in the model's rate unit."""
        case = self._position(case)
        if self._request.type != "placement":
            raise ValueError("leaf quantities require a placement")
        if (replayed := self._result.replay) is not None:
            replayed[case].check_quantity(name, (leaf.demand for leaf in self.leaves))
        counts = self._result.leaf_amounts
        if name not in counts:
            raise ValueError(f"no quantity {name!r}")
        return self._amounts(counts[name][case])

    def delivery(self, case: SupportsIndex) -> tuple[Delivery, ...]:
        """Return the delivery of a placement case, one row for each leaf."""
        case = self._position(case)
        if self._request.type != "placement":
            raise ValueError("delivery leaves require a placement")
        replayed = self._result.replay[case] if self._result.replay is not None else None
        quantities = {name: values[case] for name, values in self._result.leaf_amounts.items()}

        context = self.context(case)
        demands = self._request.model.demands.addresses
        return tuple(
            Delivery(
                context,
                leaf,
                demands[int(self._request.demands.rows[leaf.demand])],
                self._q,
                self._request.network.units.rate,
                MappingProxyType(
                    {
                        name: int(values[pos])
                        for name, values in quantities.items()
                        if name not in ("admitted", "unadmitted")
                        or replayed is not None
                        and replayed.admission[leaf.demand] == "controlled"
                    }
                ),
            )
            for pos, leaf in enumerate(self.leaves)
        )

    def table(self, case: SupportsIndex) -> str:
        """Return the name of the recorded table that a replay used in this case."""
        case = self._index(case)
        if not self._result.tables:
            raise ValueError("Select a table replay to read a recorded table")
        return self._result.tables[case].name

    def account(self, name: str) -> list[Exact]:
        """Return the declared, resolved or discarded rate of each demand, which no case changes."""
        if name not in ("declared", "resolved", "discarded"):
            raise ValueError(f"no demand account {name!r}")
        values = cast(tuple[Number, ...], getattr(self._result, name))
        return [whole_amount(exact_number(amount)) for amount in values]

    @property
    def discard_reasons(self) -> tuple[str | None, ...]:
        """Why all or part of each demand was discarded, or None if there is no such reason."""
        return self._result.discard_reason

    @property
    def pairs(self) -> tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]:
        """The addresses of the sources and destinations of each pair."""
        return self._result.pairs

    @overload
    def output(
        self, name: Literal["min_cut"], case: SupportsIndex
    ) -> tuple[OutputRow[MinCut], ...] | ForwardingFailure | None: ...

    @overload
    def output(
        self, name: Literal["delay_distribution"], case: SupportsIndex
    ) -> tuple[OutputRow[DeliveredByPathDelay], ...] | ForwardingFailure | None: ...

    @overload
    def output(
        self, name: Literal["plan"], case: SupportsIndex
    ) -> tuple[OutputRow[TunnelPlan], ...] | ForwardingFailure | None: ...

    @overload
    def output(
        self, name: Literal["by_tunnel"], case: SupportsIndex
    ) -> tuple[OutputRow[tuple[TunnelFlow, ...]], ...] | ForwardingFailure | None: ...

    @overload
    def output(
        self, name: Literal["by_source"], case: SupportsIndex
    ) -> tuple[OutputRow[tuple[TunnelSource, ...]], ...] | ForwardingFailure | None: ...

    @overload
    def output(
        self, name: Literal["drops_by_edge"], case: SupportsIndex
    ) -> tuple[OutputRow[EdgeDrops], ...] | ForwardingFailure | None: ...

    @overload
    def output(self, name: str, case: SupportsIndex) -> OutputValue: ...

    def output(self, name: str, case: SupportsIndex) -> OutputValue:
        """Return an optional output of a case, its failure, or None if the run did not keep the output."""
        case = self._index(case)
        if name not in OUTPUT_NAMES:
            raise ValueError(f"no output {name!r}")
        outputs = self._result.case_outputs
        return None if outputs is None else outputs.read(name, case)

    def loads(
        self,
        case: SupportsIndex,
        rows: RowsLike,
        *,
        pair: int | None = None,
        scope: ScopeKey | None = None,
        basis: LoadBasis = "traffic",
    ) -> list[dict[int, Exact]]:
        """Return for each requested link row the load from each of its sending nodes."""
        _load_basis(basis)
        case = self._position(case)
        network = self._request.network
        link_rows = network.link_rows
        indices = tuple(row_positions(rows, len(self._request.model.links), "loads"))
        selected = [bisect_left(link_rows, row) for row in indices]
        missing = [
            int(row)
            for row, i in zip(indices, selected, strict=True)
            if i >= len(link_rows) or link_rows[i] != row
        ]
        if missing:
            raise ValueError(f"rows do not name forwarding links: {missing}")
        if self._request.type != "max_flow":
            if pair is not None:
                raise ValueError("Read placement wire loads by forwarding scope, not by pair")
            left, right = self._result.scope_from_a, self._result.scope_from_b
            if left is None or right is None:
                raise ValueError(f"question {self._request.question!r} kept no public loads")
            if self._result.scale is not None and self._result.scale[case] is None:
                raise ValueError(f"case {case} has no scale, so it has no placement to read loads of")
            if scope is None:
                a = self._amounts(left[case][:, selected].sum(axis=0, dtype=object))
                b = self._amounts(right[case][:, selected].sum(axis=0, dtype=object))
            else:
                self._scope_index(scope)
                i = self._result.load_scopes.index(scope)
                a = self._amounts(left[case, i, selected])
                b = self._amounts(right[case, i, selected])
        else:
            if scope is not None:
                raise ValueError("capacity pairs have no forwarding scope")
            left, right = self._result.from_a, self._result.from_b
            if left is None or right is None:
                raise ValueError(f"question {self._request.question!r} kept no public loads")
            if self.pairs:
                if pair is None and len(self.pairs) == 1:
                    pair = 0
                if pair is None or not 0 <= pair < len(self.pairs):
                    raise ValueError("select a pair by its index in study.pairs")
                a = self._amounts(left[case, pair, selected])
                b = self._amounts(right[case, pair, selected])
            else:
                if pair is not None:
                    raise ValueError("this study has no pairs")
                a = self._amounts(left[case, selected])
                b = self._amounts(right[case, selected])
        return [
            {int(network.a[i]): first, int(network.b[i]): second}
            for i, first, second in zip(selected, a, b, strict=True)
        ]

    def loaded(
        self, case: SupportsIndex, *, basis: LoadBasis = "traffic"
    ) -> list[tuple[int, int, Exact, Exact]]:
        """Return the loaded directions of a replay, the largest load first.

        Each comes with its capacity before the failures of the case.
        """
        _load_basis(basis)
        if self._result.replay is None:
            raise ValueError("ordered directed loads require a table replay")
        network = self._request.network
        case = self._position(case)
        from_a, from_b = self._result.from_a, self._result.from_b
        assert from_a is not None and from_b is not None
        left, right = from_a[case], from_b[case]
        loaded = [
            (
                int(network.link_rows[i]),
                int(node),
                whole_amount(int(counts[i]) * self._q),
                model_number(capacity.value_at(i)),
            )
            for counts, ends, capacity in (
                (left, network.a, network.capacity.from_a),
                (right, network.b, network.capacity.from_b),
            )
            for i in map(int, counts.nonzero()[0])
            for node in (ends[i],)
        ]
        return sorted(loaded, key=lambda entry: (-entry[2], entry[0], entry[1]))

    def load_rows(
        self,
        case: SupportsIndex,
        rows: RowsLike,
        *,
        scope: ScopeKey | None = None,
        basis: LoadBasis = "traffic",
    ) -> tuple[Load, ...]:
        """Return the loads of a placement on the requested links, a row for each direction."""
        if self._request.type == "max_flow":
            raise ValueError("scope load rows require a placement")
        selected = tuple(row_positions(rows, len(self._request.model.links), "load_rows"))
        if len(set(selected)) != len(selected):
            raise ValueError("load rows require distinct forwarding link rows")
        loads = self.loads(case, selected, scope=scope, basis=basis)
        context = self.context(case)
        model = self._request.model
        unit = self._request.network.units.rate
        return tuple(
            Load(
                context,
                scope if scope is not None else "placement",
                model.links.addresses[link],
                model.nodes.addresses[a],
                model.nodes.addresses[b],
                load,
                unit,
            )
            for link, pair in zip(selected, loads, strict=True)
            for a, b in (tuple(pair), tuple(reversed(pair)))
            for load in (pair[a],)
        )


@dataclass(frozen=True, slots=True)
class Fullest:
    """The fullest direction in a case, with load and capacity in units of q.

    `ties` counts the other directions with the same share.
    """

    edge: tuple[int, int]
    load: int
    capacity: int
    ties: int


@dataclass(frozen=True, slots=True)
class Violation:
    """One limit that one case breaks.

    `key` is the limit's place in the written list, or None where the bound is a single number. `value` is a
    pair of the least and the greatest value if a delay limit was judged by bounds of the units in time.
    """

    state: tuple[StateTask, ...]
    study: str | None
    case: int
    bound: LimitName
    key: int | None
    edge: tuple[int, int] | None
    value: ExactOrBounds
    limit: Exact
    context: CaseContext = dataclass_field(kw_only=True)


class BoundRefused(Refused):
    """A question with limits, or a largest scale, has no answer because a case that counts has none.

    `studies` still has the readings of the other cases. `cases` gives the study and case of each failed
    reading.
    """

    def __init__(
        self,
        refusals: Sequence[Refusal],
        studies: tuple[Study, ...],
        cases: tuple[tuple[int, int], ...] = (),
    ) -> None:
        super().__init__(refusals)
        self.studies = studies
        self.cases = cases

    def __reduce__(self) -> tuple[type[Self], tuple[object, ...], dict[str, object]]:
        return (
            type(self),
            (self.refusals, ()),
            {key: value for key, value in self.__dict__.items() if key not in {"studies", "cases"}},
        )


_StudyT = TypeVar("_StudyT", bound=Study | TimeStudy, covariant=True)


@dataclass(frozen=True, slots=True, eq=False)
class Answer(Generic[_StudyT]):
    """A solver's result attached to its model and request, with the verdict on the question's limits."""

    question: str
    rate_unit: str
    q: Fraction
    studies: tuple[_StudyT, ...]
    verdict: Literal["held", "violated"] | None
    violating: tuple[Violation, ...]
    scalar: Exact | None = None
    native: object = None
    producer: str | None = None
    table: str | None = None
    view_digest: str = dataclass_field(kw_only=True)
    load_basis: Literal["traffic"] = dataclass_field(init=False, default="traffic")
    request: Request | None = dataclass_field(default=None, kw_only=True, repr=False)
    evidence: StaticEvidence | None = dataclass_field(default=None, kw_only=True)
    load_size_limit: LoadSizeLimit | None = dataclass_field(default=None, kw_only=True)
    selected_loads: _SelectedLoads | None = dataclass_field(default=None, kw_only=True, repr=False)

    @property
    def document_digest(self) -> str:
        """The digest of the text that `write_model` gives. The first reading writes the model."""
        if self.request is None:
            raise ValueError("document_digest reads an answer with its request")
        return self.request.model._answer_document_digest()  # pyright: ignore[reportPrivateUsage]

    def lost_by(self, field: str) -> tuple[tuple[Mapping[RecordValue | None, Exact] | None, ...], ...]:
        """The volume that each class of demand lost over the coverage of each run of a time answer.

        `field` names the class on a demand, such as `attrs.class` or `priority`. Demands that do not state it
        are under `None`. Rows follow the studies and their runs, with `None` for a run that measured nothing.
        """
        request = self.request
        if request is None or request.time is None:
            raise ValueError("lost_by reads an attached time answer")
        demands = request.model.demands
        read = group_label_reader(
            request.model.tables(), field, Place("lost_by"), "demands", allow_absent=True
        )
        labels: dict[object, RecordValue | None] = {}
        seen: dict[RecordValue | None, int] = {}
        for row in map(int, request.demands.rows):
            label = read(row)
            if isinstance(label, (Mapping, tuple)):
                raise refuse(
                    "invalid-condition",
                    f"{field!r} of demand {demands.addresses[row]!r} is not one value",
                    _record_place(request.model, demands, row),
                )
            other = seen.setdefault(label, row)
            if (type(label) is bool) != (type(labels.get(demands.addresses[other], label)) is bool):
                names = demands.addresses[other], demands.addresses[row]
                raise refuse(
                    "invalid-condition",
                    f"{field!r} is a flag on one of {names[0]!r} and {names[1]!r} and an equal number on the "
                    "other, which one mapping cannot tell apart. Write the classes as text",
                    _record_place(request.model, demands, other),
                    _record_place(request.model, demands, row),
                    elements=names,
                )
            labels[demands.addresses[row]] = label
        order = dict.fromkeys(labels.values())

        def lost(run: TimeRunResult) -> Mapping[RecordValue | None, Exact] | None:
            rows = [row for row in run.loss if row["period"] == run.covered]
            if not rows:
                return None
            volumes: dict[RecordValue | None, Exact] = dict.fromkeys(order, 0)
            for row in rows:
                volumes[labels[leaf_key(row)[0]]] += cast(Exact, row["volume"])
            return MappingProxyType(volumes)

        return tuple(tuple(lost(run) for run in cast(TimeStudy, study).runs) for study in self.studies)

    def maintenance_finish(self) -> tuple[MaintenanceFinish, ...]:
        """Return for each study in what share of its runs the maintenance met `finish_by`."""
        request = self.request
        if request is None or request.time is None or not request.time.maintenance:
            raise ValueError("maintenance_finish reads an attached time answer with maintenance")
        deadline = None if request.time.finish_by is None else exact_number(request.time.finish_by)
        return tuple(
            maintenance_finish(
                (
                    (
                        cast(Exact, timed.count if timed.chance is None else timed.chance),
                        run.tasks,
                        run.campaigns,
                    )
                    for timed, run in zip(planned.time_runs, cast(TimeStudy, study).runs, strict=True)
                    if not timed.control
                ),
                deadline,
            )
            for planned, study in zip(request.studies, self.studies, strict=True)
        )


def _load_basis(basis: LoadBasis) -> None:
    if basis == "wire":
        raise refuse(
            "missing-fact",
            "Reading wire load needs packet and overhead facts. Read loads in the model's traffic units.",
        )
    if basis != "traffic":
        raise ValueError(f"no load basis {basis!r}")


def _places(model: Model, ids: Iterable[SupportsIndex]) -> tuple[Place, ...]:
    return tuple(model.place(i) for i in map(operator.index, ids) if i >= 0)


def _exact_column(column: NumericColumn) -> NumericColumn:
    if (column.path != NumberPath.BINARY64).all():
        return column
    exact = numbers(
        [
            model_number(column.value_at(i)) if column.state[i] == State.STATED else 0
            for i in range(len(column.state))
        ],
        column.place,
    )
    return replace(exact, state=column.state)


def resolved_network(model: Model) -> RequestNetwork:
    """Return the network that a request of this model has, without asking a question."""
    links, nodes = model.links, model.nodes
    forwards = cast(FlagColumn, links.column("forwards")).values
    rows = immutable(forwards.nonzero()[0], np.int64)
    effective = links.get_effective("capacity")
    capacity = cast(LinkColumn, links.column("capacity") if effective is None else effective.value)
    a = cast(ReferenceColumn, links.column("end_a")).targets
    b = cast(ReferenceColumn, links.column("end_b")).targets
    leaves = immutable(cast(FlagColumn, nodes.column("is_leaf")).values.nonzero()[0], np.int64)
    metric = cast(LinkColumn, links.effective("metric").value)

    def split(column: LinkColumn) -> DirectionalColumns:
        if isinstance(column, NumericColumn):
            shared = _exact_column(column.take(rows))
            return DirectionalColumns(shared, shared)
        ends = nodes.addresses
        left: list[Number] = []
        right: list[Number] = []
        for row in map(int, rows):
            first, second = sending_pair(column.value_at(row), (ends[int(a[row])], ends[int(b[row])]))
            left.append(model_number(first))
            right.append(model_number(second))
        marks = immutable(column.place[rows], np.int64)
        return DirectionalColumns(numbers(left, marks), numbers(right, marks))

    resolution, precision = model.units.resolution, model.units.precision
    repair = nodes.get_column("local_repair")
    switchover = nodes.get_column("switchover")
    return RequestNetwork(
        rows,
        immutable(a[rows], np.int64),
        immutable(b[rows], np.int64),
        split(capacity),
        split(metric),
        leaves,
        RequestUnits(
            model.units.effective_rate,
            exact_number(cast(Number, resolution.value))
            if isinstance(resolution, Stated) and resolution.value != "auto"
            else "auto",
            model_number(cast(Number, precision.value))
            if isinstance(precision, Stated)
            else Fraction(1, 1000),
            model.units.effective_time,
        ),
        routing_domains(model),
        model,
        tuple(
            bool(repair.value_at(row)) if repair.state[row] == State.STATED else None
            for row in range(len(nodes))
        )
        if repair is not None
        else (None,) * len(nodes),
        tuple(
            bool(switchover.value_at(row)) if switchover.state[row] == State.STATED else None
            for row in range(len(nodes))
        )
        if switchover is not None
        else (None,) * len(nodes),
    )


def _with_capacities(network: RequestNetwork, capacities: Iterable[tuple[int, Exact]]) -> RequestNetwork:
    """The network with the capacities that work has installed."""
    changed = {bisect_left(network.link_rows, row): amount for row, amount in capacities}

    a, b = network.capacity.from_a, network.capacity.from_b
    left = with_amounts(a, changed)
    return replace(network, capacity=DirectionalColumns(left, left if a is b else with_amounts(b, changed)))


def _check_written(
    model: Model,
    table: Table,
    rows: _Units,
    role: str,
    label: str,
) -> None:
    allowed = frozenset(names(mapping(ASK[role])["consumed"]))
    ignored = derived(table.kind)
    collisions = table._written_collisions  # pyright: ignore[reportPrivateUsage]
    columns = table._columns  # pyright: ignore[reportPrivateUsage]
    for field, column in {**columns, **collisions}.items():
        is_tag = "attrs" in allowed and field_steps(field)[0] == "attrs"
        if field in collisions or (field not in ignored | allowed and not is_tag):
            stated = rows[column.state[rows] == State.STATED]
            if len(stated):
                row = int(stated[0])
                name = table.address([row])[0]

                raise refuse(
                    "missing-rule",
                    f"{label} {name!r} writes {field}, which no rule of this question reads: remove it",
                    *_places(model, [column.place[row]]),
                    elements=(name,),
                    missing_rule=f"{label} {name!r} writes {field}, which no rule of this question reads",
                )


def _request_values(column: ValueColumn, rows: _Units, default: object) -> tuple[object, ...]:
    codes = column.codes[rows]
    if not (codes >= 0).any():
        return (default,) * len(rows)
    distinct, inverse = np.unique(codes, return_inverse=True)  # pyright: ignore[reportUnknownMemberType]
    values = np.asarray([default if code < 0 else column.pool[int(code)] for code in distinct], dtype=object)
    return tuple(values[inverse].tolist())


_Exclusion = tuple[Place, ActionTargets]
_NO_EXCLUSION = ActionTargets()


def _exclusion_entries(targets: CaptureTargets, entry: Entry | None) -> tuple[_Exclusion, ...]:
    return (
        () if entry is None else tuple((part.place, targets.action(part)) for part in (entry, *entry.others))
    )


def _check_excluded_end(
    model: Model, kind: str, name: str, ends: Iterable[int], contributions: Sequence[_Exclusion]
) -> None:
    barred = {node for _, targets in contributions for node in targets.nodes}
    for node in ends:
        if node in barred:
            end = model.nodes.addresses[node]
            raise refuse(
                "rule-refused",
                f"{kind} {name!r} excludes its own end {end!r}. Exclude only nodes outside its ends",
                *dict.fromkeys(place for place, targets in contributions if node in targets.nodes),
                elements=(name, end),
            )


def _demand_exclusions(
    model: Model, demands: RequestDemands, column: ValueColumn, parent: _Units
) -> tuple[ActionTargets, ...]:
    targets = CaptureTargets.for_model(model)
    resolved: dict[int, tuple[_Exclusion, ...]] = {}

    def contributions(row: int) -> Iterator[_Exclusion]:
        while row >= 0:
            if row not in resolved:
                resolved[row] = _exclusion_entries(targets, placed_entry(column, row))
            yield from resolved[row]
            row = int(parent[row])

    result: list[ActionTargets] = []
    for index, row in enumerate(map(int, demands.rows)):
        written = tuple(contributions(row))
        value = targets.combine(target for _, target in written) if written else _NO_EXCLUSION
        if value.nodes:
            _check_excluded_end(
                model,
                "Demand",
                model.demands.addresses[row],
                demand_end_rows(demands, index, model.nodes.addresses),
                written,
            )
        result.append(value)
    return tuple(result)


def _demands(model: Model, rows: _Units) -> tuple[RequestDemands, bool]:
    table = model.demands
    parent = cast(ReferenceColumn, table.column("holder")).targets
    owners = rows
    current = rows
    while len(current):
        current = parent[current]
        current = np.unique(current[current >= 0])  # pyright: ignore[reportUnknownMemberType]
        owners = np.union1d(owners, current)  # pyright: ignore[reportUnknownMemberType]
    _check_written(model, table, rows, "leaf", "demand")
    sets = np.setdiff1d(owners, rows)  # pyright: ignore[reportUnknownMemberType]
    _check_written(model, table, sets, "set", "demand set")
    effective_priority = table.effective("priority")
    has_priority = effective_priority.source[rows] >= 0
    joint = names(ASK["joint"])
    if "priority_stated_for_all_or_none" in joint and has_priority.any() and not has_priority.all():
        unstated = rows[~has_priority]
        record = cast(NumericColumn, table.column("place")).ints
        raise Refused(
            tuple(
                Refusal(
                    "rule-refused",
                    f"demand {address!r}: write priority on this demand or its set "
                    "when another demand states it",
                    (model.place(record.item(row)),),
                    (address,),
                )
                for row, address in zip(unstated, table.address(unstated), strict=True)
            )
        )
    priority = cast(NumericColumn, effective_priority.value)
    if has_priority.any():
        if (priority.path[rows] == NumberPath.INT64).all():
            rows = rows[priority.ints[rows].argsort(kind="stable")]  # pyright: ignore[reportUnknownMemberType]
        else:
            selected = cast(list[int], rows.tolist())
            rows = np.asarray(sorted(selected, key=priority.value_at), dtype=np.int64)
    rows = immutable(rows, np.int64)
    request_priority = (
        priority.take(rows)
        if has_priority.any()
        else integers(constant(0, len(rows), np.int64), constant(-1, len(rows), np.int64))
    )
    scale = cast(NumericColumn, table.effective("scale").value)
    source_labels, target_labels = model._demand_labels  # pyright: ignore[reportPrivateUsage]
    absent = Absent()
    ungrouped = (None,) * len(rows)
    scales = demand_scales(table, rows)
    demands = RequestDemands(
        rows,
        table.relation("source").take(rows),
        table.relation("destination").take(rows),
        _exact_column(cast(NumericColumn, table.column("rate")).take(rows)),
        request_priority,
        _request_values(cast(ValueColumn, table.column("mode")), rows, absent),
        _request_values(cast(ValueColumn, table.column("group_mode")), rows, absent),
        (),
        tuple(model_number(scale.value_at(int(row))) for row in rows)
        if len(scale.exact)
        else (1,) * len(rows),
        (_NO_EXCLUSION,) * len(rows),
        tuple(source_labels.get(int(row)) for row in rows) if source_labels else ungrouped,
        tuple(target_labels.get(int(row)) for row in rows) if target_labels else ungrouped,
        scales.drawn,
        scales.drawn_by,
        profiles=scales if scales.temporal else None,
    )
    exclusion = cast(ValueColumn, table.column("exclude"))
    if (exclusion.state[owners] == State.STATED).any():
        return replace(demands, exclude=_demand_exclusions(model, demands, exclusion, parent)), True
    return demands, False


def _check_exclusion_forwarding(
    model: Model, demands: RequestDemands, models: tuple[ForwardingModel, ...]
) -> None:
    for demand, index, excluded in zip(demands.rows, demands.forwarding, demands.exclude, strict=True):
        if excluded != _NO_EXCLUSION and models[index].wcmp_controller is not None:
            name = model.demands.addresses[int(demand)]
            raise refuse(
                "not-implemented",
                f"Computed wcmp_controller cannot use exclude on demand {name!r}",
                models[index].place(("routing",)),
                elements=(name,),
            )


def _routing_protocol(policies: Iterable[ForwardingModel]) -> ForwardingModel | None:
    return next((policy for policy in policies if policy.routing in {"bgp", "open_r"}), None)


def _check_over_time(
    model: Model,
    question: str,
    network: RequestNetwork,
    demands: RequestDemands,
    policies: tuple[ForwardingModel, ...],
    scopes: DemandForwardings,
) -> None:
    """Refuse demand and forwarding that no time question can have, and name the question.

    A fact that the model could still state, such as a timer, is checked where it is read.
    """
    try:
        _check_time_support(model, network, demands, policies, scopes)
    except Refused as error:
        raise Refused(tuple(_about(question, one) for one in error.refusals)) from None


def _about(question: str, refusal: Refusal) -> Refusal:
    return replace(refusal, elements=(question, *refusal.elements))


def _check_time_support(
    model: Model,
    network: RequestNetwork,
    demands: RequestDemands,
    policies: tuple[ForwardingModel, ...],
    scopes: DemandForwardings,
) -> None:
    for demand, excluded in zip(demands.rows, demands.exclude, strict=True):
        if excluded != _NO_EXCLUSION:
            name = model.demands.addresses[int(demand)]
            raise refuse(
                "not-implemented",
                f"Time questions cannot use exclude on demand {name!r}. Ask a placement for it, or remove "
                "exclude and let the demand use any path",
                _record_place(model, model.demands, int(demand)),
                elements=(name,),
            )
    for policy in policies:
        if policy.headroom != 1:
            domain = model.domains.addresses[cast(int, policy.domain)]
            raise refuse(
                "not-implemented",
                f"Time questions cannot read headroom of {domain!r}: only a placement that computes its "
                "paths in each failure state does. Leave headroom out, or ask a placement",
                policy.place(("headroom",)),
                elements=(domain,),
            )
        check_time_routing(model, policy)
    meshes = tuple(policy for policy in policies if policy.mesh is not None)
    # LSPs run over the domain's own routing. The controller asks for it if the domain writes none.
    beneath = tuple(
        parent for row in check_mesh_domain(model, meshes) if (parent := scopes.defaults[row]) is not None
    )
    for policy in beneath:
        check_time_routing(model, policy)
    if (protocol := _routing_protocol((*policies, *beneath))) is not None:
        check_protocol_domain(model, network, protocol)


def _varying_forwarding(
    network: RequestNetwork,
    demands: RequestDemands,
    models: tuple[ForwardingModel, ...],
    changed_by: tuple[tuple[int, ...], ...],
) -> Iterator[tuple[ForwardingModel, int]]:
    """Each forwarding whose traffic, or the capacity left for it, depends on a varying scale.

    Drawn demand takes capacity from demand of its own priority and later ones, on links that both can reach.
    """
    parts = connected_parts(network)
    rows = range(len(demands.rows))
    priority = tuple(cast(int, demands.priority.value_at(i)) for i in rows)
    reach = tuple({parts[node] for node in map(int, demands.source.targets_at(i))} for i in rows)
    changing = tuple(i for i in rows if changed_by[i])
    for index, policy in enumerate(models):
        carried = tuple(i for i in rows if demands.forwarding[i] == index)
        source = next((i for i in carried if changed_by[i]), None)
        if source is None:
            source = next(
                (j for i in carried for j in changing if priority[j] <= priority[i] and reach[j] & reach[i]),
                None,
            )
        if source is not None:
            yield policy, changed_by[source][0]


def connected_parts(network: RequestNetwork) -> dict[int, int]:
    """Name for each node one node of the part of the network that its links connect it to."""
    parent = {node: node for node in map(int, network.leaves)}

    def root(node: int) -> int:
        while parent[node] != node:
            parent[node] = node = parent[parent[node]]
        return node

    for a, b in zip(map(int, network.a), map(int, network.b), strict=True):
        parent[root(a)] = root(b)
    return {node: root(node) for node in parent}


def _check_drawn_question(
    model: Model,
    row: int,
    network: RequestNetwork,
    demands: RequestDemands,
    models: tuple[ForwardingModel, ...],
    iterations: int | None,
) -> None:
    """Refuse a question that cannot read the drawn scale of its demands."""
    questions = model.questions
    question, question_type = questions.addresses[row], questions.column("type").value_at(row)
    drawn = demands.drawn_scales[0]
    place = _record_place(model, questions, row)
    elements = (question, drawn.address)
    selects = f"Question {question!r} selects demand with a drawn scale from {drawn.address!r}"
    if question_type == "max_scale":
        # It searches the mean demand, so it has nothing to draw except failures.
        if iterations is not None:
            raise refuse(
                "not-implemented",
                f"{selects}, and max_scale searches the mean demand. Remove iterations and seed",
                model.place(int(questions.column("iterations").place[row])),
                elements=elements,
            )
        return
    if iterations is None:
        raise refuse("presence", f"{selects}. Write iterations and seed", place, elements=elements)
    if written_field(questions, row, "forwarding") is not None:
        raise refuse(
            "not-implemented",
            f"{selects}, and forwarding takes the recorded paths of one demand. Remove forwarding",
            model.place(int(questions.column("forwarding").place[row])),
            elements=elements,
        )
    forwardings = tuple(
        (policy, demands.drawn_scales[index])
        for policy, index in _varying_forwarding(network, demands, models, demands.drawn_by)
    )
    check_drawn_forwarding(forwardings)
    if question_type != "loss_over_time":
        return
    for policy, scale in forwardings:
        if policy.options.get("traffic_matrix") == "forecast":
            raise refuse(
                "not-implemented",
                f"Demand {scale.address!r} has a drawn scale, and in a time question the controller lays "
                "paths for the traffic of the run. Write traffic_matrix: measured",
                policy.place(("traffic_matrix",)),
                elements=(question, scale.address),
            )


def _check_headroom(
    model: Model, row: int, models: tuple[ForwardingModel, ...], *, installed_before: bool
) -> None:
    """Refuse headroom where the model does not say which tunnels take the spare capacity first."""
    questions = model.questions
    for policy in models:
        if policy.headroom == 1:
            continue
        assert policy.domain is not None
        domain = model.domains.addresses[policy.domain]
        place = policy.place(("headroom",))
        if installed_before:
            raise refuse(
                "not-implemented",
                f"Question {questions.addresses[row]!r} cannot read headroom of {domain!r}: only a placement "
                "that computes its paths in each failure state does",
                place,
                elements=(questions.addresses[row], domain),
            )
        if other := next((m for m in models if m is not policy and m.domain == policy.domain), None):
            raise refuse(
                "not-implemented",
                f"Domain {domain!r} carries the demands of question {questions.addresses[row]!r} on several "
                "forwardings, and headroom does not say which of them takes the spare capacity first. "
                "Carry them on one forwarding or one mesh, or remove headroom",
                place,
                other.place(),
                elements=(questions.addresses[row], domain),
            )


def _record_place(model: Model, table: Table, row: int) -> Place:
    return model.place(int(cast(NumericColumn, table.column("place")).ints[row]))


def _study_place(model: Model, name: str) -> Place:
    table = model.failures
    row = int(table.rows((name,))[0])
    for field in ("any", "probability"):
        column = table.column(field)
        if column.state[row] == State.STATED:
            return model.place(int(column.place[row]))
    return _record_place(model, table, row)


def _study_places(model: Model, study: StudyPlan) -> tuple[Place, ...]:
    written = _study_place(model, study.name)
    # A replacement can also enlarge the pool rather than change the pick
    # size. Use the actual declarations of the selected rows for this check.
    counts = tuple(
        place
        for place, _, _, overridden in model._named_reads  # pyright: ignore[reportPrivateUsage]
        if overridden and place.key_path and place.key_path[-1] == "count"
    )
    if not counts:
        return (written,)
    tables = model.tables()
    pool_places = {
        model.place(int(code))
        for mode in study.modes
        if mode.weight > 0
        for item in mode.sets
        for code in np.unique(  # pyright: ignore[reportUnknownMemberType]
            tables[item.pick.kind].column("address").place[item.pick.pool]
        )
        if code >= 0
    }
    return (
        written,
        *(
            place
            for place in counts
            if any(
                place.source == origin.source
                and origin.key_path[: len(place.key_path) - 1] == place.key_path[:-1]
                for origin in pool_places
            )
        ),
    )


def _dependency(questions: Table, row: int, field: str) -> int | None:
    name = question_reference(questions, row, field)
    if name is None:
        return None
    referred = resolve_question(questions, row, name)
    assert referred is not None
    return referred


def question_dependencies(model: Model) -> Mapping[str, tuple[str, ...]]:
    """Map the address of each question to the questions that its `scale` and `forwarding` name."""
    table = model.questions
    groups = table.column("is_group")
    return MappingProxyType(
        {
            name: tuple(
                dict.fromkeys(
                    table.addresses[referred]
                    for field in ("scale", "forwarding")
                    if (referred := _dependency(table, row, field)) is not None
                )
            )
            for row, name in enumerate(table.addresses)
            if not groups.value_at(row)
        }
    )


def question_order(model: Model, names: Iterable[str] = ()) -> tuple[str, ...]:
    """Return the named questions, or all, each after those whose answers it needs.

    Where that leaves a choice, questions follow the order of their addresses.
    """
    table = model.questions
    selected = (names,) if isinstance(names, str) else tuple(names)
    groups = table.column("is_group")
    pending = (
        [_question_row(model, name) for name in selected]
        if selected
        else [row for row in range(len(table)) if not groups.value_at(row)]
    )
    needed: dict[int, int] = {}
    readers: dict[int, list[int]] = {}
    while pending:
        question = pending.pop()
        if question in needed:
            continue
        own_scale = _dependency(table, question, "scale")
        producer = _dependency(table, question, "forwarding")
        producer_scale = None if producer is None else _dependency(table, producer, "scale")
        prerequisites = {row for row in (own_scale, producer_scale) if row is not None}
        needed[question] = len(prerequisites)
        pending.extend(prerequisites)
        for prerequisite in prerequisites:
            readers.setdefault(prerequisite, []).append(question)

    ready = [(address_order(table.addresses[row]), row) for row, count in needed.items() if not count]
    heapify(ready)
    ordered: list[str] = []
    while ready:
        _, question = heappop(ready)
        ordered.append(table.addresses[question])
        for reader in readers.get(question, ()):
            needed[reader] -= 1
            if not needed[reader]:
                heappush(ready, (address_order(table.addresses[reader]), reader))
    # A question that others take a scale from is a search, and a search reads no other question.
    assert len(ordered) == len(needed)
    return tuple(ordered)


def _question_scale(
    model: Model,
    row: int,
    answers: Mapping[str, Answer[Study | TimeStudy]] | None,
    stated: tuple[Exact | None, Fraction] | None = None,
) -> tuple[Exact, tuple[str, ...], Fraction | None]:
    questions = model.questions
    raw = written_field(questions, row, "scale")
    dependency = _dependency(questions, row, "scale")
    if dependency is None:
        return (model_number(raw) if isinstance(raw, int | float | Fraction) else 1), (), None
    name = questions.addresses[dependency]
    if stated is not None and stated[0] is not None:
        return stated[0], (name,), stated[1]
    if answers is None or name not in answers:
        raise MissingInput((name,))
    prior = answers[name]
    if prior.question != name or prior.scalar is None:
        raise refuse(
            "invalid-question",
            f"Give a max_scale answer with a feasible scale for {name!r}",
            model.place(int(questions.column("scale").place[row])),
            elements=(name,),
        )
    if type(prior.q) not in (int, Fraction) or prior.q <= 0:
        raise refuse(
            "range",
            f"Give a max_scale answer with a positive exact quantum for {name!r}",
            model.place(int(questions.column("scale").place[row])),
            elements=(name,),
        )
    # The answer must search the grid the question states now: another step or bound finds another factor.
    grid = _scale_grid(model, dependency, _record_place(model, questions, dependency))
    searched = None if prior.request is None else (prior.request.scale_resolution, prior.request.scale_up_to)
    if searched != grid:
        found = "no request" if searched is None else _grid_text(*searched)
        raise refuse(
            "invalid-question",
            f"The answer given for {name!r} searched {found}; {name!r} states {_grid_text(*grid)}. "
            f"Ask {name!r} again",
            model.place(int(questions.column("scale").place[row])),
            elements=(name,),
        )
    return prior.scalar, (name,), Fraction(prior.q)


def _grid_text(resolution: Exact | None, up_to: Exact | None) -> str:
    return f"resolution {resolution}" + ("" if up_to is None else f" up to {up_to}")


def _question_row(model: Model, name: object) -> int:
    if not isinstance(name, str):
        raise refuse("invalid-question", "question names are addresses (text)")
    table = model.questions
    selected = table.rows((name,))
    if len(selected) != 1:
        places = model._file_places(_record_place(model, table, int(row)) for row in selected)  # pyright: ignore[reportPrivateUsage]
        raise refuse(
            "invalid-question",
            f"question address {name!r} must name one row",
            elements=(name,),
            file_context=places,
        )
    row = int(selected[0])
    if table.column("is_group").value_at(row):
        question = table.addresses[row]
        raise refuse(
            "invalid-question",
            f"ask each question that {question!r} holds",
            _record_place(model, table, row),
            elements=(question,),
        )
    return row


def ask(
    model: Model,
    name: object,
    *,
    answers: Mapping[str, Answer[Study | TimeStudy]] | None = None,
    results: Results | Sequence[Results] | None = None,
    base: EffectiveTimeCase | None = None,
    at: Number | None = None,
    before: bool = False,
) -> Request:
    """Build the request of a question, for the solver that `Request.solver` names.

    `answers` has the answers that the question takes its `scale` from, and `results` the recorded tables that
    the model does not hold. A gate asks a static question on the state of a run with `base`, at the time `at`
    of the run. With `before` it reads the demand just before `at`, as at the end of an interval.
    """
    asked = name
    try:
        offered = (results,) if isinstance(results, Results) else tuple(results or ())
        if not isinstance(name, str):
            raise refuse("invalid-question", "Pass a question address as text to ask(model, name)")
        row = _question_row(model, name)
        asked = model.questions.addresses[row]
        _check_base(model, row, base)
        return _question_request(model, row, answers, offered, base=base, runtime_at=at, before=before)
    except Refused as error:
        reported = model._report_named_refusals(error)  # pyright: ignore[reportPrivateUsage]
        # Gate evidence reads which question was asked, and whether on a base, from the refusal.
        reported.context.origin = (asked, base is not None) if isinstance(asked, str) else None
        if reported is error:
            raise
        raise reported from error


def ask_stated(model: Model, question: str, scale: Exact | None, q: Fraction) -> Request:
    """Build the request of a static question from an answer that states its `scale` and quantum `q`.

    Neither the answer that the question takes its scale from nor a table that the model lacks need be at
    hand. The request plans the studies and cases. It has no `replays`, so a table cannot be replayed on it.
    """
    return _question_request(model, _question_row(model, question), None, (), stated=(scale, q))


def _open_r_adjacencies(network: RequestNetwork, study: RequestStudy) -> RequestStudy:
    """Take both directions of a link down where one is, since Open/R then loses the adjacency.

    The causes and the drops of the study stay as they are.
    """
    cases = study.cases
    if not any(cases.edges):
        return study

    def both(edges: tuple[tuple[int, int], ...]) -> tuple[tuple[int, int], ...]:
        expanded = set(edges)
        for wire, _ in edges:
            i = bisect_left(network.link_rows, wire)
            if i < len(network.link_rows) and network.link_rows[i] == wire:
                expanded.update(((wire, int(network.a[i])), (wire, int(network.b[i]))))
        return tuple(sorted(expanded))

    return replace(study, cases=replace(cases, edges=tuple(map(both, cases.edges))))


def _settled_open_r(
    network: RequestNetwork, states: tuple[PlanState, ...]
) -> tuple[RequestNetwork, tuple[PlanState, ...]]:
    """Give both directions of a link the larger of their costs, drains included."""
    a, b = network.metric.from_a, network.metric.from_b
    costs = (
        a if a is b else numbers([max(x, y) for x, y in zip(a.values(), b.values(), strict=True)], a.place)
    )

    # A missing direction prevents adjacency even before any fault.
    # Keep both capacity columns intact for physical load reporting.
    unavailable = {
        int(wire)
        for i, wire in enumerate(network.link_rows)
        if network.capacity.from_a.value_at(i) == 0 or network.capacity.from_b.value_at(i) == 0
    }

    def settled(state: PlanState) -> PlanState:
        if unavailable:
            links = tuple(sorted(unavailable.union(state.exclude.links)))
            state = replace(state, exclude=replace(state.exclude, links=links))
        if not state.metric:
            return state
        # A drain only increases a cost. Its final directional values and
        # the healthy maximum therefore suffice even for a one-sided edit.
        changed: dict[int, int] = {}
        for wire, _, cost in state.metric:
            changed[wire] = max(cost, changed.get(wire, 0))
        metrics: list[tuple[int, int, int]] = []
        for wire, cost in sorted(changed.items()):
            index = bisect_left(network.link_rows, wire)
            maximum = max(cost, int(costs.value_at(index)))
            for sender in sorted((int(network.a[index]), int(network.b[index]))):
                metrics.append((wire, sender, maximum))
        return replace(state, metric=tuple(metrics))

    return replace(network, metric=DirectionalColumns(costs, costs)), tuple(map(settled, states))


def _alone_states(model: Model, time: TimeRequest) -> tuple[PlanState, ...]:
    """The state each task starts in when a question asks about it alone."""
    resolver = TimeCaseResolver(model)
    return tuple(
        resolver.resolve((), tasks=((task, 0),)).drains for plan in time.maintenance for task in plan.tasks
    )


def _check_base(model: Model, row: int, base: object) -> None:
    if base is None:
        return
    if not isinstance(base, EffectiveTimeCase):
        raise refuse("type", "ask: base must be an EffectiveTimeCase from TimeCaseResolver.resolve")
    # Rows are positions in one model: check whose they are before reading them.
    here = _record_place(model, model.questions, row)
    empty = not base.causes and base == EffectiveTimeCase(CaseRows(), PlanState())
    if not empty and base.model != model_identity(model):
        raise refuse(
            "invalid-question",
            "ask: the base was not resolved on this model; build it with TimeCaseResolver(model).resolve",
            here,
        )
    try:
        resolved = TimeCaseResolver(model).resolve(
            base.causes, tasks=base.tasks, drains=base.reactions, capacities=base.capacities
        )
    except ValueError as error:
        raise refuse("invalid-question", f"ask: the base's {error}", here) from None
    if resolved != base:
        raise refuse(
            "invalid-question",
            "ask: the base's failures, drains or capacities differ from the joint resolution of its causes, "
            "tasks and reactions; build the base with TimeCaseResolver.resolve",
        )


def _flow_request(model: Model, row: int) -> FlowRequest:
    ends = read_flow_ends(model.tables(), row, model.place)
    questions = model.questions
    question = questions.addresses[row]
    for end, rows in zip(("source", "destination"), ends.rows, strict=True):
        if not len(rows):
            grouping = questions.get_column(f"{end}_group_by")
            if grouping is not None and grouping.state[row] == State.STATED:
                guidance = f"select a leaf with a value for {end}.group_by"
                places = _places(model, (grouping.place[row],))
            else:
                guidance = f"select a leaf for {end}"
                relation = questions.relation(end)
                code = int(relation.places[row])
                places = _places(model, relation.pool[code]) if code >= 0 else ()
            places = model._file_places(places or (_record_place(model, questions, row),))  # pyright: ignore[reportPrivateUsage]
            raise refuse(
                "missing-rule",
                f"question {question!r}: {guidance}",
                elements=(question,),
                missing_rule=guidance,
                file_context=places,
            )
    pairs: tuple[_FlowPair, ...] | None = None
    if ends.grouped is not None:
        grouped: list[_FlowPair] = []
        for source, target in ends.branches(model.nodes.addresses):
            if ends.mode == "pairwise":
                grouped.extend(((s,), (t,)) for s in source for t in target)
            else:
                grouped.append((tuple(source), tuple(target)))
        pairs = tuple(grouped)
    exclusion = _NO_EXCLUSION
    if (entry := placed_entry(cast(ValueColumn, questions.column("exclude")), row)) is not None:
        targets = CaptureTargets.for_model(model)
        contributions = _exclusion_entries(targets, entry)
        exclusion = targets.combine(target for _, target in contributions)
        if exclusion.nodes:
            end_rows = (
                map(int, chain.from_iterable(ends.rows))
                if pairs is None
                else (node for pair in pairs for end in pair for node in end)
            )
            _check_excluded_end(model, "Question", question, end_rows, contributions)
    return FlowRequest(*ends.rows, ends.mode, exclusion, pairs)


def _demands_at(
    model: Model, row: int, rows: _Units, instant: Exact | None, *, before: bool = False
) -> tuple[RequestDemands, bool, tuple[Exact, ...]]:
    """The demand of a question at its time, whether it has exclusions, and its constant scales.

    A time question keeps its constant scales, since its means follow the clock of the run.
    """
    table = model.questions
    demands, has_exclusions = _demands(model, rows)
    profiles, constant = demands.profiles, demands.scale
    if profiles is not None and table.column("type").decode((row,))[0] != "loss_over_time":
        question = table.addresses[row]
        if instant is None:
            raise refuse(
                "presence",
                f"Question {question!r} selects demand that changes with time. Supply at",
                _record_place(model, table, row),
                elements=(question,),
            )
        profiles.check_coverage(model, instant, before=before)
        if profiles.means:
            means = profiles.mean_factors(instant, before=before)
            demands = replace(demands, scale=profiles.with_means(demands.scale, means))
    return demands, has_exclusions, constant


@dataclass(frozen=True, slots=True)
class PlannedDemands:
    """The demand of a question before its own `scale`, exclusions and rounding.

    `rates` has the exact rate of each row of `demands` at the mean of an uncertain scale: at the instant of a
    static question, or at the start of a time question. `timeline` has those of the run.
    """

    demands: RequestDemands
    rates: tuple[Exact, ...]
    timeline: DemandTimeline | None


def planned_demands(model: Model, question: str) -> PlannedDemands:
    """Read the demand that a question plans. It needs no answer that the question takes its `scale` from."""
    row = _question_row(model, question)
    table = model.questions
    if table.relation("demands").state[row] != State.STATED:
        raise refuse(
            "wrong-kind",
            f"planned_demands: question {question!r} states no demands",
            _record_place(model, table, row),
            elements=(question,),
        )
    at = cast(Number | None, written_field(table, row, "at"))
    demands, _, _ = _demands_at(
        model, row, table.relation("demands").targets_at(row), None if at is None else model_number(at)
    )

    def rates() -> tuple[Exact, ...]:
        return tuple(
            whole_amount(Fraction(model_number(demands.rate.value_at(i))) * Fraction(scale))
            for i, scale in enumerate(demands.scale)
        )

    if table.column("type").decode((row,))[0] != "loss_over_time":
        return PlannedDemands(demands, rates(), None)
    horizon = model_number(cast(Number, required_fact(model, table, row, "horizon")))
    profiles = demands.profiles or DemandScales()
    if demands.profiles is not None:
        profiles.check_coverage(model, 0, horizon)
    timeline = DemandTimeline(model, horizon, rates, profiles, None)
    return PlannedDemands(demands, timeline.amounts(0), timeline)


# What to ask instead of a time question that follows a placement with one of these fields.
_INSTEAD_OF_FOLLOWING = {
    "forwarding": "A run computes its own routes, and the routers keep the old ones until they react to a "
    "failure. Follow a placement without forwarding",
    "maintenance": "A run carries plans out in time. Write a loss_over_time question with this maintenance",
    "at": "A run goes through all moments. Write a loss_over_time question with the same demands",
}


def time_question_refusal(model: Model, question: str, causes: Iterable[Picked] = ()) -> Refusal | None:
    """Why no `loss_over_time` question can follow a case of this placement, or None if nothing rules it out.

    Such a question offers the same traffic, unchanged for the whole run, and starts from the forwarding that
    the placement computes. `ask` refuses the same demand and forwarding. A placement with `at` asks about one
    moment, and no time question follows it, also where the demand is constant.

    None does not promise that `ask` answers. It still refuses a model that lacks a fact, such as
    `detection_time`, or states one that the protocol cannot use, such as a delay of zero under Open/R.

    `causes` are what fails together in one case: the members of `Cases.causes` that one entry of
    `Cases.cause_weights` names. A case that several combinations give has an entry for each, so ask for one
    at a time. Without `causes`, only the placement is judged.
    """
    row = _question_row(model, question)
    table = model.questions

    def because(rule: str, message: str, place: Place, *elements: str) -> Refusal:
        return Refusal(rule, message, (place,), (table.addresses[row], *elements))

    if (kind := table.column("type").decode((row,))[0]) != "placement":
        place = _record_place(model, table, row)
        return because("wrong-kind", f"A time question can follow a placement, not {kind}", place)
    for field in ("forwarding", "maintenance", "at"):
        if written_field(table, row, field) is not None:
            return because(
                "invalid-question",
                f"A time question cannot follow a placement with {field}. {_INSTEAD_OF_FOLLOWING[field]}",
                fact_place(model, table, row, field),
            )
    if (scale := written_field(table, row, "scale")) not in (None, 1):
        factor = f"the answer of {scale!r}" if isinstance(scale, str) else number_text(cast(Number, scale))
        return because(
            "invalid-question",
            f"A time question has no scale. Multiply the scale of its demands by {factor} instead",
            fact_place(model, table, row, "scale"),
        )
    demands, _ = _demands(model, table.relation("demands").targets_at(row))
    varying = [scale.address for scale in demands.drawn_scales]
    if demands.profiles is not None:
        varying += [address for address, _ in demands.profiles.means]
    if varying:
        return because(
            "invalid-question",
            f"A time question follows constant demand, and the scale of {varying[0]!r} is drawn or changes "
            "with time. Write a loss_over_time question with the same demands: it reads such a scale",
            fact_place(model, model.demands, int(model.demands.rows((varying[0],))[0]), "scale"),
            varying[0],
        )
    scopes = DemandForwardings(model)
    try:
        policies, _ = scopes.resolve(demands.rows, demands.source)
    except Refused:
        # The model must first say what carries the demand. `ask` tells the placement so too.
        policies = ()
    try:
        _check_time_support(model, resolved_network(model), demands, policies, scopes)
        for pick in causes:
            check_drop_target(model, pick, fact_place(model, table, row, "failures"))
    except Refused as error:
        return _about(table.addresses[row], error.refusals[0])
    return None


def value_sources(
    model: Model,
    question: str,
    reach: Mapping[tuple[str, str], tuple[Iterable[str], Iterable[RecordValue]]],
) -> tuple[ValueSource, ...]:
    """The failures by value of a time question, for elements and values that its campaigns need not reach.

    `reach` gives addresses and values by section and field, such as `("nodes", "attrs.version")`. Each of
    those elements can have each of the values, as well as its own. A request's `time.value_sources` has only
    what its campaigns can bring. With one `reach`, the failures of two models can be compared.
    """
    row = _question_row(model, question)
    if model.questions.column("type").decode((row,))[0] != "loss_over_time":
        raise refuse(
            "wrong-kind",
            f"value_sources: {question!r} is not a time question",
            _record_place(model, model.questions, row),
            elements=(question,),
        )
    return sources_over(model, row, reach)


def question_limits(model: Model, question: str) -> tuple[QuestionLimit, ...]:
    """List the limits that a question states, in the order of `QUESTION_LIMITS` and of each written list."""
    row = _question_row(model, question)
    found: list[QuestionLimit] = []
    for field in QUESTION_LIMITS:
        value = written_field(model.questions, row, field)
        if value is None:
            continue
        if field not in DEMAND_BOUNDS:
            found.append(QuestionLimit(field, None, model_number(cast(Number, value)), None, None))
            continue
        for bound in written_bounds(model.tables(), row, field) or ():
            demands = None
            if bound.key is not None:
                demands = cast(tuple[Mapping[str, RecordValue], ...], value)[bound.key]["demands"]
            found.append(QuestionLimit(field, bound.key, bound.limit, demands, bound.rows))
    return tuple(found)


def _check_separate_networks(request: Request, planned: Sequence[StudyPlan], place: Place) -> None:
    """Refuse demands in networks that no link joins if a failure or work can take out an end of one.

    The traffic of that end is then excused, or a drain leaves it in place, which reads as if nothing were
    lost where the networks are planes that carry the same traffic. Whoever writes `max_excused`, for any
    demand, knows of excused traffic. What a set can pick decides, so the outcome depends on no draw.
    """
    model, timing = request.model, request.time
    if request.max_excused is not None or request.base is not None:
        return
    if not planned and timing is None and all(state == BASE for state in request.states):
        return
    part = connected_parts(request.network)
    if len(set(part.values())) < 2:
        return
    offering = _offering(request)
    # A flow of several leaves can move between the networks that hold them.
    # Only one inside a network counts.
    inside = [
        leaf
        for leaf in demand_leaves(request.demand_trees)
        if leaf.demand in offering
        and len({part.get(node) for node in (*leaf.source, *leaf.destination)}) == 1
    ]
    networks = {part.get(leaf.source[0]) for leaf in inside}
    if len(networks) < 2:
        return
    ends = {node for leaf in inside for node in (*leaf.source, *leaf.destination)}
    for cause, verb, nodes in _taken_out(model, request.states, timing, planned):
        if ends.isdisjoint(nodes):
            continue
        for leaf in inside:
            if not flow_excused(leaf.source, leaf.destination, nodes):
                continue
            node = model.nodes.addresses[min(nodes.intersection((*leaf.source, *leaf.destination)))]
            demand = model.demands.addresses[int(request.demands.rows[leaf.demand])]
            advice = {
                "placement": ", or write max_excused to judge them together",
                "max_scale": " and take the smaller scale",
            }.get(request.type, "")
            raise refuse(
                "invalid-question",
                f"Question {request.question!r} has demands in {len(networks)} networks that no link joins, "
                f"and {cause} can {verb} {node}, an end of demand {demand!r}. "
                "No traffic moves from one network to another. If they carry the same traffic, as backbone "
                "planes do, write demands between sites that enter all of them. "
                f"If they are separate, ask about each in its own question{advice}",
                place,
                elements=(request.question, demand, node),
            )


def _offering(request: Request) -> set[int]:
    """The demands that can offer traffic, all scales included. A drawn factor is always positive."""
    possible = {i for i in range(len(request.demands.rows)) if demand_amount(request, i)}
    profiles = request.demands.profiles
    if request.time is None or profiles is None or not profiles.means:
        return possible
    # What is zero for certain must not keep the loop reading to the horizon.
    silent = {j for j, (_, series) in enumerate(profiles.means) if not any(series.values)}
    possible = {i for i in possible if silent.isdisjoint(profiles.means_by[i])}
    timeline = request.demand_timeline(0, 0, mean=True)
    at: Exact | None = 0
    offering: set[int] = set()
    while at is not None and offering != possible:
        offering.update(i for i, amount in enumerate(timeline.amounts(at)) if amount)
        at = timeline.next_change(at)
    return offering


def _taken_out(
    model: Model, states: Sequence[PlanState], timing: TimeRequest | None, planned: Sequence[StudyPlan]
) -> Iterator[tuple[str, str, set[int]]]:
    """Each failure and work that a question can meet, what it does, and the nodes it does that to."""
    consequences = Consequences(model)

    def down(picks: Iterable[Picked], expand_groups: bool = False) -> set[int]:
        return consequences.effects(picks, expand_groups)[0].nodes

    for state in states:
        plans = " and ".join(dict.fromkeys(f"maintenance {task[0]!r}" for task in state.tasks))
        yield plans, "drain", {*state.exclude.nodes, *state.soft.nodes}
        yield plans, "take down", down(state.down)
    for study in planned:
        for picks in least_picks(study):
            yield f"failures {study.name!r}", "take down", down(picks, study.expand_groups)
    if timing is None:
        return
    for fault in timing.outages:
        yield "an outage", "take down", down(fault.causes, fault.expand_groups)
    for source in timing.value_sources:
        for pick in source.causes():
            yield f"outage {source.name!r}", "take down", down((pick,), source.expand_groups)
    for process in timing.processes:
        cause = ("down", ("random_failures", process.kind, process.row))
        yield "random_failures", "take down", down((cause,))
    for plan in timing.maintenance:
        for task in plan.tasks:
            if task.cause is not None and task.phases:
                yield f"maintenance {plan.name!r}", "take out", down((("down", task.cause),))


def _question_request(
    model: Model,
    row: int,
    answers: Mapping[str, Answer[Study | TimeStudy]] | None,
    results: Sequence[Results],
    *,
    base: EffectiveTimeCase | None = None,
    runtime_at: Number | None = None,
    before: bool = False,
    stated: tuple[Exact | None, Fraction] | None = None,
) -> Request:
    table = model.questions
    question = table.addresses[row]
    question_type = cast(str, table.column("type").decode((row,))[0])
    question_place = _record_place(model, table, row)

    def written(key: str) -> RecordValue | None:
        return written_field(table, row, key)

    iterations = cast(int | None, written("iterations"))
    seed = cast(int | None, written("seed"))
    if base is not None:
        if question_type == "loss_over_time":
            raise refuse(
                "invalid-question",
                f"Question {question!r} is a time question; base applies to a static question",
                question_place,
                elements=(question,),
            )
        if (conflict := base_conflict(model, row)) is not None:
            field, at = conflict
            message = (
                f"Question {question!r} gets its time from the run. Remove at"
                if field == "at"
                else f"Question {question!r} writes {field}; a question asked on a base writes no "
                "maintenance, forwarding.from or scale from another question"
            )
            raise refuse("invalid-question", message, at, elements=(question,))

    authored_at = written("at")
    if runtime_at is not None and (
        base is None
        or type(runtime_at) not in (int, float, Fraction)
        or isinstance(runtime_at, float)
        and not isfinite(runtime_at)
        or runtime_at < 0
    ):
        raise refuse(
            "invalid-question",
            f"Question {question!r} needs a nonnegative time on a base",
            question_place,
            elements=(question,),
        )
    if before and (runtime_at is None or runtime_at <= 0):
        raise refuse(
            "invalid-question",
            f"Question {question!r} needs a positive time for a left limit",
            question_place,
            elements=(question,),
        )
    instant = (
        None
        if runtime_at is None and authored_at is None
        else model_number(cast(Number, authored_at) if runtime_at is None else runtime_at)
    )

    demand_relation = table.relation("demands")
    if question_type != "max_flow" and demand_relation.state[row] == State.ABSENT:
        raise refuse(
            "presence",
            f"question {question!r} must state demands. Write demands: '**' to select every demand",
            question_place,
            elements=(question,),
        )
    demand_rows = demand_relation.targets_at(row)
    written_forwarding = written("forwarding")
    scale, scale_from, scale_q = _question_scale(model, row, answers, stated)
    scale_question = scale_from[0] if scale_from else None
    raw_utilization = written("max_utilization")
    max_utilization = None if raw_utilization is None else model_number(cast(Number, raw_utilization))
    scale_resolution, scale_up_to = (
        _scale_grid(model, row, question_place) if question_type == "max_scale" else (None, None)
    )
    bound = None
    table_case = HEALTHY
    domain = None
    operand = None
    bindings = None
    if isinstance(written_forwarding, Mapping) and "table" in written_forwarding:
        operand = table_operand(model, row)
        bindings = TableBindings(model, results)
        if isinstance(operand.value, str) and (stated is None or bindings.has(operand)):
            bound = bindings.bind(bindings.read(operand))
            table_case = bound.capture.down
        domain = cast(Mapping[str, RecordValue] | None, written_forwarding.get("domain"))
    network = resolved_network(model)
    if base is not None and base.capacities:
        network = _with_capacities(network, base.capacities)
    if scale_q is not None:
        resolution = network.units.resolution
        if resolution != "auto" and resolution != scale_q:
            raise refuse(
                "range",
                f"Scale answer quantum {scale_q} differs from units.resolution {resolution}",
                model.place(int(table.column("scale").place[row])),
                elements=(question, *scale_from),
            )
        network = replace(
            network,
            units=replace(
                network.units,
                resolution=scale_q,
                _scale_answer=scale_question if resolution == "auto" else None,
            ),
        )
    delay_percentile = None
    if written("max_delay") not in (None, ()):
        delay_percentile = _delay_percentile(table, row)
        network.require_delay()
    flow = _flow_request(model, row) if question_type == "max_flow" else None
    demands, has_exclusions, constant_scales = _demands_at(model, row, demand_rows, instant, before=before)
    profiles = demands.profiles
    if demands.drawn_scales:
        if base is not None and iterations is None and question_type == "placement":
            demands = replace(demands, drawn_scales=(), drawn_by=())
        elif instant is not None or base is not None:
            demands = replace(
                demands,
                drawn_scales=tuple(
                    replace(scale, at=instant or 0, before=before) for scale in demands.drawn_scales
                ),
            )

    max_loss, max_loss_ratio, max_excused, delay_bounds = (
        _demand_bounds(model, row, demands.rows, field) for field in DEMAND_BOUNDS
    )
    models: tuple[ForwardingModel, ...] = ()
    scopes = DemandForwardings(model) if len(demands.rows) else None
    if scopes is not None:
        models, indices = scopes.resolve(demands.rows, demands.source)
        demands = replace(demands, forwarding=indices)
    if demands.drawn_scales:
        _check_drawn_question(model, row, network, demands, models, iterations)
    drawn_scales = demands.drawn_scales if question_type == "placement" else ()
    forwarding: ForwardingModel | BoundTable | InstalledBefore | Mapping[str, RecordValue] | None = None
    if operand is not None:
        assert isinstance(written_forwarding, Mapping)
        forwarding = written_forwarding if bound is None else bound
    elif flow is not None:
        forwarding = capacity_forwarding(question_place)

    if (producer := _dependency(table, row, "forwarding")) is not None:
        producer_name = table.addresses[producer]
        producer_scale, producer_scale_from, _ = _question_scale(model, producer, answers, stated)
        at = model.place(int(table.column("forwarding").place[row]))
        forwarding_place = reference_place(table, row, "forwarding", at)
        if producer_scale != scale:
            raise refuse(
                "invalid-question",
                f"forwarding.from on {question!r}: {producer_name!r} uses a different scale; "
                "use the same effective scale",
                forwarding_place,
                elements=(question, producer_name),
            )
        if profiles is not None and profiles.means:
            producer_at = cast(Number | None, written_field(table, producer, "at"))
            if producer_at is None:
                raise refuse(
                    "invalid-question",
                    f"forwarding.from on {question!r}: supply at for {producer_name!r}",
                    forwarding_place,
                    elements=(question, producer_name),
                )
            producer_time = model_number(producer_at)
            profiles.check_coverage(model, producer_time)
            producer_scales = profiles.with_means(constant_scales, profiles.mean_factors(producer_time))
            if scale and any(
                demand_scale != producer_demand_scale and demands.rate.value_at(i)
                for i, (demand_scale, producer_demand_scale) in enumerate(
                    zip(demands.scale, producer_scales, strict=True)
                )
            ):
                raise refuse(
                    "invalid-question",
                    f"forwarding.from on {question!r}: {producer_name!r} uses different demand offers; "
                    "choose times with the same effective offers",
                    forwarding_place,
                    elements=(question, producer_name),
                )
        scale_from = tuple(dict.fromkeys((*scale_from, *producer_scale_from)))
        prior_forwarding = written_field(table, producer, "forwarding")
        captured = None
        ingress_domain = None
        if isinstance(prior_forwarding, Mapping):
            operand_from = table_operand(model, producer)
            if not isinstance(operand_from.value, str):
                raise refuse(
                    "invalid-question", "Use one table for the producing placement", operand_from.place
                )
            producer_bindings = TableBindings(model, results)
            if stated is None or producer_bindings.has(operand_from):
                captured = producer_bindings.bind(producer_bindings.read(operand_from))
            ingress_domain = cast(Mapping[str, RecordValue] | None, prior_forwarding.get("domain"))
        forwarding = (
            prior_forwarding
            if isinstance(prior_forwarding, Mapping) and captured is None
            else InstalledBefore(producer_name, models, captured, ingress_domain)
        )

    computes = forwarding is None or isinstance(forwarding, InstalledBefore) and forwarding.table is None
    policies = models if computes else ()
    if question_type == "loss_over_time":
        if scopes is not None:
            _check_over_time(model, question, network, demands, policies, scopes)
    elif has_exclusions and computes:
        _check_exclusion_forwarding(model, demands, models)
    if question_type not in {"max_scale", "loss_over_time"}:
        _check_headroom(model, row, policies, installed_before=isinstance(forwarding, InstalledBefore))
    mesh = next((policy for policy in policies if policy.mesh is not None), None)
    records = model._failure_records  # pyright: ignore[reportPrivateUsage]
    planned = plans(model.failures, records, "questions", row)
    if base is not None and base.capacities:
        place = _record_place(model, table, row)
        planned = installed_plans(model, model.tables(), planned, base.capacities, place)
    check_pools(planned)
    timing = time_request(model, row, planned) if question_type == "loss_over_time" else None
    if timing is not None and profiles is not None:
        profiles.check_coverage(model, 0, model_number(timing.horizon))
        if profiles.means and any(policy.routing == "centralized_te" for policy in policies):
            for policy, index in _varying_forwarding(network, demands, policies, profiles.means_by):
                if policy.routing == "centralized_te" and policy.options.get("traffic_matrix") != "measured":
                    address = profiles.means[index][0]
                    raise refuse(
                        "not-implemented",
                        f"Demand {address!r} changes over time. Write traffic_matrix: measured",
                        policy.place(("traffic_matrix",)),
                        elements=(question, address),
                    )
    controller = None if timing is None else tunnel_controller(model, row, timing, policies)
    # LSPs run over the domain's own routing, even if no demand uses it directly.
    beneath: tuple[ForwardingModel, ...] = ()
    if controller is not None:
        beneath = (controller.forwarding,)
    elif timing is None and scopes is not None:
        parents = (scopes.defaults[cast(int, p.domain)] for p in policies if p.mesh is not None)
        beneath = tuple(parent for parent in parents if parent is not None)
    protocol = _routing_protocol((*policies, *beneath))
    bgp = None
    if protocol is not None:
        if timing is None:
            check_protocol_domain(model, network, protocol)
        else:
            check_protocol_messages(model, network, protocol)
        if timing is None and protocol.routing == "open_r" and mesh is not None and protocol in policies:
            raise refuse(
                "not-implemented",
                "Ask for open_r and mesh forwarding in separate questions",
                protocol.place(("routing",)),
                mesh.place(),
            )
        if protocol.routing == "bgp":
            if timing is None:
                check_settled_bgp(
                    model,
                    (*policies, protocol),
                    question_place,
                    kept=isinstance(forwarding, InstalledBefore),
                    excluding=has_exclusions,
                    delay_limited=bool(delay_bounds),
                )
            bgp = bgp_plan(model, network, protocol, timed=timing is not None)

    if timing is not None:
        if iterations is None:
            check_ceiling(planned, lambda study: _study_places(model, study))
        resolver = TimeCaseResolver(model)
        timed: list[RequestStudy] = []
        for plan in planned or (None,):
            scales = demands.drawn_scales
            cases, runs = time_cases(resolver, timing, plan, iterations, seed, drawn_demand=bool(scales))
            factors: tuple[tuple[Exact, ...], ...] = ()
            if scales:
                assert iterations is not None and seed is not None
                # The control is the first run, as the healthy case is the first case.
                factors = draw_factors(model, scales, iterations, seed)
            timed.append(
                RequestStudy(
                    None if plan is None else plan.name,
                    "exact" if iterations is None else "drawn",
                    iterations,
                    seed,
                    cases,
                    time_runs=runs,
                    demand_factors=factors,
                )
            )
        studies = tuple(timed)
    elif base is not None:
        studies = _based_studies(model, planned, iterations, seed, base, drawn_scales)
    elif planned or drawn_scales:
        studies = _failure_studies(model, planned, iterations, seed, drawn_scales)
    else:
        studies = (RequestStudy(None, "exact", None, None, certain_case(table_case)),)
    maintenance = written("maintenance")
    column = table.get_column("maintenance")
    place = question_place if maintenance is None or column is None else model.place(int(column.place[row]))
    if base is not None:
        bases = (base.drains,)
    elif timing is None:
        bases = plan_states(
            model, maintenance, question, place, statement=written_entry(table, row, "maintenance")
        )
    else:
        bases = _alone_states(model, timing) if timing.task_alone else (BASE,)
    if maintenance is None and not planned and bound is not None and base is None:
        bases = (PlanState(exclude=bound.capture.hard, soft=bound.capture.soft),)
    if mesh is not None and bgp is None:
        for state in bases:
            if state.as_path_prepend or state.link_as_path_prepend:
                refuse_mesh_prepend(model, mesh, state)
    if (
        maintenance is not None
        and iterations is None
        and any(len(bases) * len(study.cases.causes) > 1_000_000 for study in studies)
    ):
        raise refuse(
            "not-implemented",
            f"Question {question!r} takes more than one million maintenance states times "
            "exact failure cases. Write a lower max_unavailable on a domain, "
            "select each task alone with {plan: {any: 1}}, "
            "or write iterations and seed for drawn failures",
            place,
            elements=(question,),
        )
    by_state = [
        _state_studies(model, planned, iterations, seed, state.down, drawn_scales) if state.down else studies
        for state in bases
    ]
    if timing is None and protocol is not None and protocol.routing == "open_r":
        network, bases = _settled_open_r(network, bases)
        # A table installed before the fault still uses the original physical directions.
        if forwarding is None:
            by_state = [tuple(_open_r_adjacencies(network, study) for study in rows) for rows in by_state]
    studies = tuple(
        study if maintenance is None else replace(study, state=index)
        for index, rows in enumerate(by_state)
        for study in rows
    )
    if demands.drawn_scales:
        demands = replace(demands, drawn_range=_drawn_range(demands.drawn_by, studies))
    request = Request(
        object(),
        model,
        question,
        question_type,
        "netlab-sim" if timing is not None else "netgraph",
        network,
        studies,
        demands,
        models,
        forwarding,
        bases,
        scale_from=scale_from,
        scale=scale,
        flows=flow,
        max_loss=max_loss,
        max_loss_ratio=max_loss_ratio,
        max_excused=max_excused,
        max_utilization=max_utilization,
        domain=domain,
        time=timing,
        base=base,
        delay_bounds=delay_bounds or (),
        delay_percentile=delay_percentile,
        scale_resolution=scale_resolution,
        scale_up_to=scale_up_to,
        bgp=bgp,
        controller=controller,
        at=instant,
        before=before,
    )
    _check_separate_networks(request, planned, question_place)
    if bgp is not None and timing is None:
        check_bgp_pairs(request, question_place)
    if any(policy.routing == "pinned" and "edge_weights" in policy.options for policy in policies):
        for leaf in demand_leaves(request.demand_trees):
            check_support_weights(model, models[demands.forwarding[leaf.demand]], frozenset(leaf.destination))
    if question_type in {"placement", "loss_over_time"}:
        check_pair_ranges(request)
        if scale_question is not None and any(policy.admission == "none" for policy in models):
            _check_pooled_scale(request, row, scale_question)
    if stated is not None:
        return request
    if operand is not None:
        assert bindings is not None
        # An ingress is refused at the question's forwarding, and a missing row at its table.
        ingress = model._table_ingress.get(row, ())  # pyright: ignore[reportPrivateUsage]
        forwarding_place = model.place(int(table.column("forwarding").place[row]))
        missing_place = operand.place
        tables = (
            tuple((bound,) * len(study.cases.causes) for study in studies)
            if bound is not None
            else study_tables(bindings, operand, studies, bases)
        )
    elif isinstance(forwarding, InstalledBefore) and forwarding.table is not None:
        assert producer is not None
        # The producer's table and ingress walk the consumer's cases, refused at the consumer's `from`.
        at = model.place(int(table.column("forwarding").place[row]))
        forwarding_place = missing_place = reference_place(table, row, "forwarding", at)
        ingress = tuple(
            replace(selection, place=forwarding_place)
            for selection in model._table_ingress.get(producer, ())  # pyright: ignore[reportPrivateUsage]
        )
        tables = tuple((forwarding.table,) * len(study.cases.causes) for study in studies)
    else:
        return request
    captures: dict[str, tuple[TableWalks | None, RecordedOffers | None]] = {}
    walks: dict[tuple[str, CaseRows, ActionTargets], TableWalks] = {}

    def walk(snapshot: BoundTable, case: CaseRows, hard: ActionTargets) -> TableWalks:
        key = snapshot.name, case, hard
        if key not in walks:
            walks[key] = prepare_walks(
                request, snapshot, ingress, forwarding_place, missing_place, case, hard
            )
        return walks[key]

    def prepare(snapshot: BoundTable, study: RequestStudy, index: int) -> TableReplay:
        with snapshot.selected():
            if snapshot.name not in captures:
                check_table_exclusions(request, snapshot, ingress, forwarding_place)
                offers = snapshot.offer_entry()
                captures[snapshot.name] = (
                    (walk(snapshot, snapshot.capture.down, snapshot.capture.hard), None)
                    if offers is None
                    else (None, bind_offers(request, offers))
                )
            capture, offers = captures[snapshot.name]
            hard = bases[study.state].exclude
            target = walk(snapshot, case_rows(study.cases, index), hard)
            return TableReplay(snapshot, capture, offers, target)

    return replace(
        request,
        replays=tuple(
            tuple(prepare(snapshot, study, i) for i, snapshot in enumerate(table_rows))
            for study, table_rows in zip(studies, tables, strict=True)
        ),
    )


def _drawn_study(
    model: Model,
    plan: StudyPlan | None,
    consequences: Consequences,
    resolve: Callable[[tuple[Picked, ...]], CaseRows],
    iterations: int | None,
    seed: int | None,
    scales: tuple[DrawnScale, ...],
    gated: bool = False,
) -> RequestStudy:
    """Draw the demand of each case together with its failures, if the question has any."""
    assert iterations is not None and seed is not None
    root = gate_seed(seed) if gated else seed
    return RequestStudy(
        None if plan is None else plan.name,
        "drawn",
        iterations,
        seed,
        draw_cases_apart(plan, consequences, resolve, iterations, root),
        demand_factors=draw_factors(model, scales, iterations, root),
    )


def _failure_studies(
    model: Model,
    planned: tuple[StudyPlan, ...],
    iterations: int | None,
    seed: int | None,
    scales: tuple[DrawnScale, ...],
) -> tuple[RequestStudy, ...]:
    if iterations is None:
        check_ceiling(planned, lambda study: _study_places(model, study))
    consequences = Consequences(model)
    if scales:
        return tuple(
            _drawn_study(
                model,
                plan,
                consequences,
                lambda picks, grouped=plan is not None and plan.expand_groups: consequences.resolve(
                    picks, grouped
                ),
                iterations,
                seed,
                scales,
            )
            for plan in planned or (None,)
        )
    if iterations is None:
        return tuple(
            RequestStudy(plan.name, "exact", None, None, exact_cases(plan, consequences)) for plan in planned
        )
    assert seed is not None
    return tuple(
        RequestStudy(
            plan.name,
            "drawn",
            iterations,
            seed,
            draw_cases(plan, consequences, iterations=iterations, seed=seed),
        )
        for plan in planned
    )


def _based_studies(
    model: Model,
    planned: tuple[StudyPlan, ...],
    iterations: int | None,
    seed: int | None,
    base: EffectiveTimeCase,
    scales: tuple[DrawnScale, ...],
) -> tuple[RequestStudy, ...]:
    """Key each study's cases by their causes and resolve each outcome together with the base's faults."""
    if iterations is None:
        check_ceiling(planned, lambda study: _study_places(model, study))
    resolver = TimeCaseResolver(model)

    def on_base(picks: tuple[Picked, ...], grouped: bool) -> CaseRows:
        return resolver._on_base(base, picks, grouped=grouped)  # pyright: ignore[reportPrivateUsage]

    consequences = resolver._consequences  # pyright: ignore[reportPrivateUsage]
    return _keyed_studies(model, planned, iterations, seed, consequences, on_base, scales, gated=True)


def _state_studies(
    model: Model,
    planned: tuple[StudyPlan, ...],
    iterations: int | None,
    seed: int | None,
    down: tuple[Picked, ...],
    scales: tuple[DrawnScale, ...],
) -> tuple[RequestStudy, ...]:
    """The studies of a state in which work has taken elements down. Failures come on top of it."""
    consequences = Consequences(model)

    def on_state(picks: tuple[Picked, ...], grouped: bool) -> CaseRows:
        if grouped:
            return consequences.resolve(down, False, grouped=picks)
        return consequences.resolve((*down, *picks), False)

    return _keyed_studies(model, planned, iterations, seed, consequences, on_state, scales)


def _keyed_studies(
    model: Model,
    planned: tuple[StudyPlan, ...],
    iterations: int | None,
    seed: int | None,
    consequences: Consequences,
    resolve_picks: Callable[[tuple[Picked, ...], bool], CaseRows],
    scales: tuple[DrawnScale, ...],
    gated: bool = False,
) -> tuple[RequestStudy, ...]:
    """Number each study's cases by their own causes. Case 0 has none and reads the state alone.

    A gated question decides during a run, so its draws are apart from those of every run.
    """
    studies: list[RequestStudy] = []
    for plan in planned or (None,):
        grouped = plan is not None and plan.expand_groups

        def resolve(key: tuple[Picked, ...], grouped: bool = grouped) -> CaseRows:
            return resolve_picks(key, grouped)

        if scales:
            studies.append(_drawn_study(model, plan, consequences, resolve, iterations, seed, scales, gated))
            continue
        keyed = KeyedCases(resolve)
        name = None if plan is None else plan.name
        if iterations is None:
            studies.append(RequestStudy(name, "exact", None, None, keyed.exact(plan)))
            continue
        assert seed is not None
        for _ in keyed.draw(plan, iterations, gate_seed(seed) if gated else seed):
            pass
        studies.append(RequestStudy(name, "drawn", iterations, seed, keyed.drawn()))
    return tuple(studies)


@dataclass(frozen=True, slots=True)
class GateCoordinates:
    # How many cases each study has, or at most has if its failure sets depend on the state of the run.
    cases: Mapping[str | None, int]
    states: tuple[tuple[StateTask, ...], ...]
    volumes: Mapping[str, Mapping[int | None, Exact]]
    max_utilization: Exact | None
    delay_keys: tuple[int | None, ...]
    delay_percentile: Exact | None


def _case_counts(
    model: Model, planned: tuple[StudyPlan, ...], iterations: int | None, seed: int | None
) -> dict[str | None, int]:
    """Count each study's cases as a based ask numbers them: by authored causes, which no base changes.

    No outcome is resolved, so a case that needs a base's faults to resolve, such as a drop of the last
    carrier, counts as it was measured.
    """
    if iterations is None:
        check_ceiling(planned, lambda study: _study_places(model, study))
    counts: dict[str | None, int] = {}
    for plan in planned:
        keyed = KeyedCases(lambda _: CaseRows())
        if iterations is None:
            keyed.exact(plan)
        else:
            assert seed is not None
            for _ in keyed.draw(plan, iterations, gate_seed(seed)):
                pass
        counts[plan.name] = len(keyed.order)
    return counts


def gate_coordinates(model: Model, question: str, time: TimeRequest | None = None) -> GateCoordinates:
    """Bind the written axes and bounds of a question asked on a base, without resolving a case.

    `time` is the question whose run asks it. Without it links have their capacities at the start.
    """
    table = model.questions
    row = _question_row(model, question)
    records = model._failure_records  # pyright: ignore[reportPrivateUsage]
    planned = plans(model.failures, records, "questions", row)
    pools = WidestPools(model, model.tables(), time)
    widest = [pools.plan(plan) for plan in planned]
    planned = tuple(plan for plan, _ in widest)
    check_pools(planned)
    iterations = cast(int | None, written_field(table, row, "iterations"))
    selected = table.relation("demands").targets_at(row)
    drawn = (
        iterations is not None
        and table.column("type").value_at(row) == "placement"
        and has_drawn_scale(model.demands, selected)
    )
    cases: Mapping[str | None, int] = (
        # Each draw is a case of its own after the healthy one.
        dict.fromkeys((plan.name for plan in planned) if planned else (None,), (iterations or 0) + 1)
        if drawn
        else {
            **_case_counts(
                model,
                tuple(plan for plan, varies in widest if not varies),
                iterations,
                cast(int | None, written_field(table, row, "seed")),
            ),
            **{plan.name: case_bound(plan, iterations) for plan, varies in widest if varies},
        }
        if planned
        else {None: 1}
    )
    maintenance = written_field(table, row, "maintenance")
    statement = written_entry(table, row, "maintenance")
    place = _record_place(model, table, row) if statement is None else statement.place
    states = plan_states(model, maintenance, question, place, statement=statement)
    limits = {
        field: {bound.key: bound.limit for bound in written_bounds(model.tables(), row, field) or ()}
        for field in DEMAND_BOUNDS
    }
    utilization = written_field(table, row, "max_utilization")
    delay_keys = tuple(limits.pop("max_delay"))
    return GateCoordinates(
        cases,
        tuple(state.tasks for state in states),
        MappingProxyType(limits),
        None if utilization is None else model_number(cast(Number, utilization)),
        delay_keys,
        _delay_percentile(table, row) if delay_keys else None,
    )


def _check_pooled_scale(request: Request, row: int, scale_question: str) -> None:
    model = request.model
    for leaf in request.leaves:
        scope = request.demands.forwarding[leaf.demand]
        if request.forwarding_models[scope].admission == "none" and (
            len(leaf.source) > 1 or len(leaf.destination) > 1
        ):
            demand = model.demands.addresses[int(request.demands.rows[leaf.demand])]
            _, name = request.scope_keys[scope]
            raise refuse(
                "not-implemented",
                f"Pooled demand {demand!r} uses admission: none on {name!r} "
                f"and scale from {scale_question!r}. Write a literal scale or use controlled admission",
                model.place(int(model.questions.column("scale").place[row])),
                elements=(demand, name, scale_question),
            )


def _eligible(study: RequestStudy, case: int) -> bool:
    weight = study.cases.occurrences if study.kind == "drawn" else study.cases.chances
    return case == 0 or weight is not None and weight[case] > 0


def _scale_grid(model: Model, row: int, place: Place) -> tuple[Exact, Exact | None]:
    """Read the grid of a max_scale answer: the whole multiples of resolution, at most up_to."""
    table = model.questions
    question = table.addresses[row]
    written = written_field(table, row, "resolution")
    if written is None:
        raise refuse(
            "presence",
            f"question {question!r} must state resolution, the step of its scale factors",
            place,
            elements=(question,),
        )
    resolution = model_number(cast(Number, written))
    written = written_field(table, row, "up_to")
    if written is None:
        return resolution, None
    up_to = model_number(cast(Number, written))
    if (Fraction(up_to) / resolution).denominator != 1:
        raise refuse(
            "range",
            f"question {question!r}: up_to {up_to} is not a whole multiple of resolution {resolution}",
            model.place(int(table.column("up_to").place[row])),
            elements=(question,),
        )
    return resolution, up_to


def scale_demands(request: Request) -> tuple[ScaleDemand, ...]:
    """The offer of each demand at a factor of one, its flows, and the nodes at their ends."""
    return request._scale_demands  # pyright: ignore[reportPrivateUsage]


def case_down(planned: RequestStudy, case: int) -> frozenset[int]:
    """The nodes that a case takes down."""
    return frozenset(map(int, planned.cases.nodes.targets_at(case)))


def check_scale(request: Request, planned: RequestStudy, study: ResultStudy, q: Fraction, label: str) -> None:
    """Refuse factors off the question's grid and any case whose search does not prove its factor."""
    if request.type != "max_scale":
        if study.scale is not None:
            raise ValueError(f"{label} gives scale factors to a {request.type} question")
        return
    resolution, up_to = request.scale_resolution, request.scale_up_to
    assert resolution is not None
    if study.scale is None or len(study.scale) != len(study.status):
        raise ValueError(f"{label}: max_scale must give one factor per case")
    demands = scale_demands(request)
    for case, factor in enumerate(study.scale):
        if study.status[case] != "ok":
            if factor is not None:
                raise ValueError(f"{label} case {case} has no answer but gives scale {factor!r}")
            continue
        demand = CaseDemand(resolution, up_to, q, demands, case_down(planned, case))
        if factor is not None:
            exact = factor
            if (
                type(factor) not in (int, Fraction)
                or exact <= 0
                or (Fraction(exact) / resolution).denominator != 1
            ):
                raise ValueError(
                    f"{label} case {case}: scale {factor!r} is no positive whole multiple of "
                    f"resolution {resolution}"
                )
            if up_to is not None and exact > up_to:
                raise ValueError(f"{label} case {case}: scale {factor} is above up_to {up_to}")
        evidence = None if study.evidence is None else study.evidence[case]
        if evidence is None or evidence.search is None:
            raise ValueError(
                f"{label} case {case}: a max_scale case gives its search, which proves its scale"
            )
        try:
            check_search(
                evidence.search,
                factor,
                q,
                totals=evidence.totals,
                placement=evidence.rows is not None,
                demand=demand,
            )
        except SearchRefusal as error:
            raise ValueError(f"{label} case {case}: {error}") from None


def _delay_percentile(table: Table, row: int) -> Exact:
    value = written_field(table, row, "delay_percentile")
    return 100 if value is None else model_number(cast(Number, value))


def _demand_bounds(model: Model, row: int, rows: _Units, field: str) -> tuple[DemandBound, ...] | None:
    bounds = written_bounds(model.tables(), row, field)
    if bounds is None:
        return None
    positions = {int(demand): i for i, demand in enumerate(rows)}
    return tuple(
        DemandBound(bound.key, bound.limit, tuple(sorted(positions[demand] for demand in bound.rows)))
        for bound in bounds
    )


def loss_limits(request: Request) -> tuple[tuple[LimitName, tuple[DemandBound, ...]], ...]:
    """The limits on lost and excused traffic by field, in the order of `QUESTION_LIMITS`."""
    return tuple(
        (name, cast("tuple[DemandBound, ...] | None", getattr(request, name)) or ()) for name in LOSS_BOUNDS
    )


def _bound_verdict(
    request: Request,
    result: Result[ResultStudy],
    readings: tuple[Study, ...],
) -> tuple[Literal["held", "violated"] | None, tuple[Violation, ...]]:
    utilization = request.max_utilization
    percentile = request.delay_percentile
    loss_bounds = loss_limits(request)
    if not any(bounds for _, bounds in loss_bounds) and utilization is None and percentile is None:
        return None, ()
    violations: list[Violation] = []
    failures: list[Refusal] = []
    failed_cases: list[tuple[int, int]] = []
    model = request.model
    questions = model.questions

    @cache
    def question_row() -> int:
        return int(questions.rows((request.question,))[0])

    for i, (reading, planned, study) in enumerate(
        zip(readings, request.studies, result.studies, strict=True)
    ):
        state = reading.state
        for case in range(len(study.status)):
            if not _eligible(planned, case):
                continue
            context = f"question {request.question!r}, state {state!r}, study {study.name!r}, case {case}"
            diagnostic = reading.failure(case)
            message = None if diagnostic is None else diagnostic.message
            delays = reading.delay_within(case) if message is None else None
            if delays is not None:
                for entry in delays:
                    if isinstance(entry, DelayRefusal):
                        demand = model.demands.addresses[int(request.demands.rows[entry.demand])]
                        here = _record_place(model, questions, question_row())
                        places = model._file_places((here,))  # pyright: ignore[reportPrivateUsage]
                        failures.append(
                            Refusal(
                                "engine-refused",
                                f"{context}, demand {demand!r}: {entry.kind}: {entry.message}",
                                places,
                            )
                        )
                if any(isinstance(entry, DelayRefusal) for entry in delays):
                    failed_cases.append((i, case))
                    continue
            if message is not None:
                here = _record_place(model, questions, question_row())
                places = model._file_places((here,))  # pyright: ignore[reportPrivateUsage]
                failures.append(Refusal("engine-refused", f"{context}: {message}", places))
                failed_cases.append((i, case))
                continue
            for name, bounds in loss_bounds:
                for bound in bounds:
                    offered, delivered, excused = (
                        sum(int(counts[case, i]) for i in bound.positions)
                        for counts in (study.offered, study.delivered, study.excused)
                    )
                    value = whole_amount(
                        late_share(delivered, offered)
                        if name == "max_loss_ratio"
                        else result.q * (excused if name == "max_excused" else offered - delivered)
                    )
                    if value > bound.limit:
                        violations.append(
                            Violation(
                                state,
                                study.name,
                                case,
                                name,
                                bound.key,
                                None,
                                value,
                                bound.limit,
                                context=reading.context(case),
                            )
                        )
            if utilization is not None:
                if study.fullest is None:
                    raise ValueError("a utilization bound requires the fullest direction per case")
                if (fullest := study.fullest[case]) is not None:
                    value = whole_amount(Fraction(fullest.load, fullest.capacity))
                    if value > utilization:
                        violations.append(
                            Violation(
                                state,
                                study.name,
                                case,
                                "max_utilization",
                                None,
                                fullest.edge,
                                value,
                                utilization,
                                context=reading.context(case),
                            )
                        )
            if percentile is not None:
                assert delays is not None
                limit = 1 - Fraction(percentile, 100)
                for entry in delays:
                    assert isinstance(entry, DelayWithin)
                    late = late_share(entry.within, entry.offered)
                    if exceeds(late, limit):
                        violations.append(
                            Violation(
                                state,
                                study.name,
                                case,
                                "max_delay",
                                entry.key,
                                None,
                                late,
                                limit,
                                context=reading.context(case),
                            )
                        )
    if failures:
        raise BoundRefused(failures, readings, tuple(failed_cases))
    return ("violated" if violations else "held"), tuple(violations)


def _answer_scale(request: Request, result: Result[ResultStudy], readings: tuple[Study, ...]) -> Exact | None:
    """The smallest factor over the cases that count. A case with no answer leaves the maximum unknown.

    A case in which every multiple fits limits nothing and takes no part. When no case is limited, the
    question has no largest scale.
    """
    if request.type != "max_scale":
        return None
    judged: list[tuple[str | None, Exact | None]] = []
    failures: list[Refusal] = []
    failed_cases: list[tuple[int, int]] = []
    for i, (expected, study, reading) in enumerate(
        zip(request.studies, result.studies, readings, strict=True)
    ):
        values = study.scale
        if values is None or len(values) != len(study.status):
            raise ValueError("max_scale must give one factor per case")
        for case, factor in enumerate(values):
            if not _eligible(expected, case):
                continue
            if (diagnostic := reading.failure(case)) is not None:
                context = f"question {request.question!r}, state {reading.state!r}, study {study.name!r}"
                way_out = "; write up_to or a coarser resolution" if diagnostic.kind == "search" else ""
                failures.append(
                    _engine_refusal(request, f"{context}, case {case}: {diagnostic.message}{way_out}")
                )
                failed_cases.append((i, case))
                continue
            evidence = cast(tuple[CaseEvidence, ...], study.evidence)[case]
            judged.append((cast(ScaleSearch, evidence.search).stop_reason, factor))
    if failures:
        raise BoundRefused(failures, readings, tuple(failed_cases))
    try:
        return least_scale(judged)
    except NoLimit:
        unlimited = _engine_refusal(
            request,
            f"question {request.question!r}: every multiple of resolution fits in each case it judges, so "
            "there is no largest scale; write up_to to bound it",
        )
        raise Refused([replace(unlimited, rule="invalid-question")]) from None


def _engine_refusal(request: Request, message: str) -> Refusal:
    model = request.model
    questions = model.questions
    here = _record_place(model, questions, int(questions.rows((request.question,))[0]))
    return Refusal("engine-refused", message, model._file_places((here,)))  # pyright: ignore[reportPrivateUsage]


def _check_loss_balance(
    amounts: Mapping[str, _Counts],
    failed: NDArray[np.bool_],
    label: str,
    injected: Literal["offered", "admitted"],
) -> None:
    lost = np.subtract(amounts[injected], amounts["delivered"], dtype=object)
    causes = np.add(amounts["lost_capacity"], amounts["lost_path"], dtype=object)
    mismatch = (~failed[:, None]) & (lost != causes)
    if mismatch.any():
        case, pos = np.unravel_index(int(mismatch.argmax()), mismatch.shape)
        raise ValueError(
            f"{label} case {case} leaf {pos} loses {lost[case, pos]} but its causes count {causes[case, pos]}"
        )


def _failed_cases(study: ResultStudy) -> NDArray[np.bool_]:
    failed = np.array([status != "ok" for status in study.status], dtype=bool)
    if study.case_outputs is not None:
        for case in study.case_outputs.failures:
            failed[case] = True
    return failed


def _delay_group(study: ResultStudy, bound: DemandBound, case: int, within: UnitsWithin) -> DelayWithin:
    delivered = sum(int(study.delivered[case, position]) for position in bound.positions)
    offered = sum(int(study.offered[case, position]) for position in bound.positions)
    return DelayWithin(bound.key, bound.limit, within, delivered, offered)


def _checked_delay_bins(
    readings: tuple[OutputRow[DeliveredByPathDelay], ...],
    leaves: Mapping[tuple[int, int], int],
    delivered: _Counts,
    where: str,
) -> tuple[OutputRow[DeliveredByPathDelay], ...]:
    seen: set[tuple[int, int]] = set()
    checked: list[OutputRow[DeliveredByPathDelay]] = []
    for output in readings:
        position = output.position, output.expansion
        if position not in leaves or position in seen:
            raise ValueError(f"{where} delay distribution must name each delivery leaf once")
        seen.add(position)
        reading = output.value
        if not isinstance(reading, DeliveredByPathDelay) or reading.kind != "delivered_by_path_delay":
            raise ValueError(f"{where} needs delivered-by-path-delay bins")
        bins: list[PathDelayBin] = []
        previous: Exact = -1
        for entry in reading.bins:
            if type(entry.delay) not in (int, Fraction) or entry.delay <= previous or entry.delay < 0:
                raise ValueError(f"{where} path delays must be exact, nonnegative, distinct and ascending")
            units = whole_count(entry.delivered_units, f"{where} delay bin units")
            if not units:
                raise ValueError(f"{where} a delay bin must deliver units")
            bins.append(PathDelayBin(entry.delay, units))
            previous = entry.delay
        if sum(entry.delivered_units for entry in bins) != int(delivered[leaves[position]]):
            raise ValueError(f"{where} delay bins must sum to the leaf's delivered units")
        checked.append(OutputRow(*position, DeliveredByPathDelay(tuple(bins))))
    if len(seen) != len(leaves):
        raise ValueError(f"{where} delay distribution must name each delivery leaf once")
    return tuple(checked)


def _attach_delay(request: Request, planned: RequestStudy, study: ResultStudy, label: str) -> ResultStudy:
    grid = study.delay_within
    bounds = request.delay_bounds
    histograms: Mapping[SupportsIndex, tuple[OutputRow[DeliveredByPathDelay], ...]] = (
        study.case_outputs.delay_distribution if study.case_outputs is not None else {}
    )
    if not bounds and grid is None and not histograms:
        return study
    if grid is not None and (not bounds or len(grid) != len(study.status)):
        raise ValueError(f"{label} delay_within must match the request's case and bound axes")
    if histograms:
        if request.type != "placement":
            raise ValueError(f"{label} delay distribution requires a placement")
        request.network.require_delay()
    late_limit = 1 - Fraction(request.delay_percentile or 100, 100)
    failed = _failed_cases(study)
    nested = len({bound.positions for bound in bounds}) < len(bounds)
    leaves = {(leaf.demand, leaf.expansion): i for i, leaf in enumerate(request.leaves)}
    checked: list[tuple[UnitsWithin | DelayRefusal, ...] | None] = []
    distributions: dict[SupportsIndex, tuple[OutputRow[DeliveredByPathDelay], ...]] = {}
    for case in range(len(study.status)):
        where = f"{label} case {case}"
        bins = None
        if case in histograms:
            if failed[case]:
                raise ValueError(f"{where} failed case cannot carry a delay distribution")
            bins = _checked_delay_bins(histograms[case], leaves, study.leaf_amounts["delivered"][case], where)
            distributions[case] = bins
        entries = None if grid is None else grid[case]
        if entries is None:
            if bounds and not failed[case] and _eligible(planned, case):
                raise ValueError(f"{where} requires delay_within for every bound group")
            checked.append(None)
            continue
        if failed[case] or len(entries) != len(bounds):
            raise ValueError(f"{where} delay_within must match the bound groups of a measured case")
        normalized: list[UnitsWithin | DelayRefusal] = []
        for bound, entry in zip(bounds, entries, strict=True):
            if isinstance(entry, DelayRefusal):
                demand = whole_count(entry.demand, f"{where} refused demand")
                if (
                    entry.kind not in ("ambiguous", "not-covered")
                    or demand not in bound.positions
                    or not isinstance(cast(object, entry.message), str)
                    or not entry.message.strip()
                ):
                    raise ValueError(f"{where} invalid delay refusal for group {bound.key!r}")
                if bins is not None:
                    raise ValueError(f"{where} a delay distribution contradicts a bound refusal")
                normalized.append(DelayRefusal(entry.kind, demand, entry.message))
                continue
            group = _delay_group(study, bound, case, entry)
            try:
                within, _, offered = delay_counts(group.within, group.delivered, group.offered)
            except ValueError as error:
                raise ValueError(f"{where} delay_within for group {bound.key!r}: {error}") from error
            if bins is not None and within != sum(
                entry.delivered_units
                for output in bins
                if output.position in bound.positions and isinstance(output.value, DeliveredByPathDelay)
                for entry in output.value.bins
                if entry.delay <= bound.limit
            ):
                raise ValueError(
                    f"{where} delay_within disagrees with the delay bins for group {bound.key!r}"
                )
            if _eligible(planned, case) and exceeds(late_share(within, offered), late_limit) is None:
                raise ValueError(
                    f"{where} delay_within for group {bound.key!r}: these bounds leave the limit undecided; "
                    "give a DelayRefusal of kind 'ambiguous'"
                )
            normalized.append(within)
        if nested:
            counts = [
                (bound.positions, bound.limit, within)
                for bound, within in zip(bounds, normalized, strict=True)
                if not isinstance(within, DelayRefusal)
            ]
            if (fewer := fewer_at_wider_limit(counts)) is not None:
                raise ValueError(
                    f"{where} delay_within: fewer units are within {counts[fewer][1]} than within a tighter "
                    "limit on the same demands"
                )
        checked.append(tuple(normalized))
    outputs = study.case_outputs
    if distributions:
        assert outputs is not None
        outputs = replace(outputs, delay_distribution=distributions)
    return replace(study, delay_within=tuple(checked) if grid is not None else None, case_outputs=outputs)


def _planned_admission(item: TableReplay) -> tuple[str, ...]:
    # Recorded offers are sent as recorded; a walked capture admits as each demand's forwarding does.
    modes = item.target.admission
    return ("none",) * len(modes) if item.offers is not None else modes


def _placement_grids(request: Request, study: ResultStudy, label: str) -> NDArray[np.bool_]:
    """Check a placement study's leaves, its leaf grids and its own demand counts; return its failed cases."""
    leaves = request.leaves
    if study.leaves != leaves:
        raise ValueError(f"{label} delivery leaves do not match request-tree identities")
    amounts = study.leaf_amounts
    names: tuple[str, ...] = _AMOUNTS if study.replay is None else (*_AMOUNTS, *_REPLAY_AMOUNTS)
    if set(amounts) != set(names):
        raise ValueError(f"{label} must keep each placement leaf quantity: {', '.join(names)}")
    failed = _failed_cases(study)
    for name in names:
        counts = amounts[name]
        if counts.shape != (len(study.status), len(leaves)):
            raise ValueError(f"{label} has the wrong leaf axes for {name}")
        if (counts < 0).any() or counts[failed].any():
            raise ValueError(f"{label} has negative or failed-case counts for leaf {name}")
    shape = (len(study.status), len(request.demands.rows))
    for name in _AMOUNTS:
        demand = cast(_Counts, getattr(study, name))
        if demand.shape != shape:
            raise ValueError(f"{label} has the wrong demand axes for {name}")
        check_counts(demand, shape, f"{label} demand {name}")
    return failed


def _demand_positions(request: Request) -> list[list[int]]:
    """The leaf positions of each demand."""
    positions: list[list[int]] = [[] for _ in request.demands.rows]
    for i, leaf in enumerate(request.leaves):
        positions[leaf.demand].append(i)
    return positions


def _check_replay_q(request: Request, q: Fraction) -> None:
    """Refuse a quantum other than the one a replayed table records offers at; name the first such case."""
    for index, planned in enumerate(request.replays):
        expected = request.studies[index]
        for case, item in enumerate(planned):
            if item.offers is not None and q != item.offers.q:
                raise ValueError(
                    f"Question {request.question!r} result study {index} ({expected.name!r}, "
                    f"state {expected.state}) case {case} answers at q {q}; table {item.table.name!r} "
                    f"records its offers at q {item.offers.q}"
                )


def _planned_record(
    item: TableReplay | None, study: ResultStudy, case: int, at: str
) -> tuple[TableReplay, ReplayAmounts]:
    """Refuse a case that gives another table, no record or another admission."""
    if item is None:
        raise ValueError(f"{at} answers by table replay, but the replay plan has no such case")
    table = item.table
    got = study.tables[case] if case < len(study.tables) else None
    if got != table:
        given = "no table" if got is None else f"another table {got.name!r}"
        raise ValueError(f"{at} gives {given}; its replay plan replays {table.name!r}")
    replayed = () if study.replay is None else study.replay
    record = replayed[case] if case < len(replayed) else None
    if record is None:
        raise ValueError(f"{at} is answered without replaying {table.name!r}")
    admission = _planned_admission(item)
    if record.admission != admission:
        raise ValueError(
            f"{at} replays with admission {record.admission!r}; its replay plan admits {admission!r}"
        )
    return item, record


def _record_counts(record: ReplayAmounts, demand_count: int, at: str) -> dict[str, tuple[int, ...]]:
    """Read a record's counts by demand, each checked as a whole count before it is converted."""
    missing = [name for name in _REPLAY_READINGS if name not in record.demand]
    if missing:
        raise ValueError(f"{at} replay amounts lack {', '.join(missing)}")
    counts: dict[str, tuple[int, ...]] = {}
    for name in (*_AMOUNTS, *_REPLAY_AMOUNTS):
        if name not in record.demand:
            continue
        given = cast(object, record.demand[name])
        if not isinstance(given, tuple):
            raise ValueError(
                f"{at} replay {name} needs a tuple of counts by demand, not {type(given).__name__}"
            )
        values = cast(tuple[object, ...], given)
        if len(values) != demand_count:
            raise ValueError(
                f"{at} replay {name} gives {len(values)} demand positions; the request has {demand_count}"
            )
        counts[name] = tuple(
            whole_count(value, f"{at} replay {name} demand {i}") for i, value in enumerate(values)
        )
    return counts


def _check_replay_case(
    request: Request,
    study: ResultStudy,
    item: TableReplay,
    counts: Mapping[str, tuple[int, ...]],
    positions: Sequence[Sequence[int]],
    failed: bool,
    at: str,
    case: int,
) -> None:
    """Refuse a record that disagrees with the study or its leaves, or leaves that depart from the table."""
    leaf = {name: study.leaf_amounts[name][case] for name in (*_AMOUNTS, *_REPLAY_AMOUNTS)}
    for name, values in counts.items():
        given = list(values)
        if name in _AMOUNTS:
            counted = [int(value) for value in cast(_Counts, getattr(study, name))[case]]
            if given != counted:
                raise ValueError(f"{at} replay {name} {given} disagrees with the study's {name} {counted}")
        summed = [int(leaf[name][list(columns)].sum(dtype=object)) for columns in positions]
        if given != summed:
            raise ValueError(f"{at} replay {name} {given} disagrees with its leaves' {name} {summed}")
    offered, admitted, unadmitted, delivered, dropped = (
        leaf[name] for name in ("offered", "admitted", "unadmitted", "delivered", "dropped")
    )
    # Each leaf admits or leaves unadmitted what it offers, and delivers or drops what it admits.
    unbalanced = (offered - admitted != unadmitted) | (admitted - delivered != dropped)
    if unbalanced.any():
        k = int(unbalanced.argmax())
        o, a, u, d, p = (int(values[k]) for values in (offered, admitted, unadmitted, delivered, dropped))
        if o - a != u:
            raise ValueError(f"{at} leaf {k} offers {o} units, but admits {a} and leaves {u} unadmitted")
        raise ValueError(f"{at} leaf {k} admits {a} units, but delivers {d} and drops {p}")
    offers = item.offers
    if offers is None or failed:
        return
    # Recorded offers are sent whole. A pair that the case leaves unsent excuses its offer instead.
    for k, pair in enumerate(request.pairs.leaf_order):
        units = offers.units[pair]
        sent = item.target.walks[pair] is not None
        expected, state = ((units, 0), "offered") if sent else ((0, units), "excused")
        given_units = (int(offered[k]), int(leaf["excused"][k]))
        if given_units != expected:
            raise ValueError(
                f"{at} leaf {k} offers {given_units[0]} and excuses {given_units[1]} units; table "
                f"{item.table.name!r} records {units} units, {state} in this case"
            )
        if unadmitted[k]:
            raise ValueError(
                f"{at} leaf {k} leaves {int(unadmitted[k])} of its {units} recorded units unadmitted; "
                f"table {item.table.name!r} sends its recorded offers whole"
            )


def _check_replays(request: Request, study: ResultStudy, index: int, label: str) -> None:
    """Refuse a study whose cases do not replay as planned, or that replays without a plan.

    Each case is checked in full before the next, so the first case that departs is the one named.
    """
    where = f"Question {request.question!r} {label}"
    if not request.replays:
        if study.tables or study.replay is not None:
            raise ValueError(f"{where} case 0 answers by table replay, but the request has no replay plan")
        return
    planned = request.replays[index]
    replayed = () if study.replay is None else study.replay
    demand_count = len(request.demands.rows)
    positions = _demand_positions(request)
    failed: NDArray[np.bool_] | None = None
    for case in range(max(len(planned), len(study.tables), len(replayed))):
        at = f"{where} case {case}"
        item, record = _planned_record(planned[case] if case < len(planned) else None, study, case, at)
        counts = _record_counts(record, demand_count, at)
        if failed is None:
            # The study's own grids are read once a case has a record to compare with them.
            failed = _placement_grids(request, study, label)
        _check_replay_case(request, study, item, counts, positions, bool(failed[case]), at, case)


def _check_fullest(
    request: Request, study: ResultStudy, index: int, reader: FullestReader, label: str
) -> None:
    """Refuse fullest directions that the loads and capacities of their cases contradict."""
    assert study.fullest is not None
    if len(study.fullest) != len(study.status):
        raise ValueError(f"{label} needs a fullest direction, or None, for each case")
    planned = request.studies[index]
    drained = request.states[planned.state].exclude
    for case, (status, stated) in enumerate(zip(study.status, study.fullest, strict=True)):
        at = f"{label} case {case}"
        if status == "ok":
            loads, units = _case_loads(study, case), reader.left(case_rows(planned.cases, case), drained)
            if loads is not None:
                reader.check_loads(loads, units, at)
            reader.check(stated, loads, units, at)
        elif stated is not None:
            raise ValueError(f"{at} failed but has a fullest direction")


def _case_loads(study: ResultStudy, case: int) -> _Counts | None:
    """The units on each direction of a case, or None if the result kept no loads."""
    if study.from_a is not None and study.from_b is not None:
        sides = study.from_a[case], study.from_b[case]
    elif study.scope_from_a is not None and study.scope_from_b is not None:
        sides = tuple(
            grid[case].sum(axis=0, dtype=object) for grid in (study.scope_from_a, study.scope_from_b)
        )
    else:
        return None
    loads = np.empty(2 * len(sides[0]), dtype=object)
    loads[::2], loads[1::2] = sides
    return loads


def _drawn_range(
    drawn_by: tuple[tuple[int, ...], ...], studies: tuple[RequestStudy, ...]
) -> tuple[tuple[Exact, Exact], ...]:
    """The smallest and largest product of each demand's factors over every case or run."""
    cases = tuple(factors for study in studies for factors in study.demand_factors)
    if not cases:
        return ()
    products = ([prod(factors[i] for i in drawn) for factors in cases] for drawn in drawn_by)
    return tuple((min(values), max(values)) for values in products)


def _check_drawn_offers(request: Request, index: int, study: ResultStudy, q: Fraction) -> None:
    """Refuse a result that did not offer the demand of each draw. Only a completed case has amounts."""
    planned = request.studies[index]
    if not planned.demand_factors and (request.demands.profiles is None or request.type != "placement"):
        return
    label = f"result study {index} ({planned.name!r}, state {planned.state})"
    for case, status in enumerate(study.status):
        if status != "ok":
            continue
        for i, amount in enumerate(request.case_amounts(index, case)):
            # A demand with no flow offers nothing.
            units = 0 if isinstance(request.demand_trees[i], DemandUnplaced) else offer_units(amount, q)
            given = int(study.offered[case, i]) + int(study.excused[case, i])
            if given != units:
                name = request.model.demands.addresses[int(request.demands.rows[i])]
                raise ValueError(
                    f"{label} case {case} offers and excuses {given} units of demand {name!r}; "
                    f"this draw has {units}. The solver must read each case's demand from the request"
                )


def _attach_leaves(request: Request, study: ResultStudy, label: str) -> ResultStudy:
    amounts = study.leaf_amounts
    if request.type != "placement":
        if study.leaves != request.leaves:
            raise ValueError(f"{label} delivery leaves do not match request-tree identities")
        if amounts:
            raise ValueError(f"{label} has leaf quantities outside a placement")
        return study
    failed = _placement_grids(request, study, label)
    replayed = study.replay
    demand_amounts: dict[str, _Counts] = {name: cast(_Counts, getattr(study, name)) for name in _AMOUNTS}
    if replayed is not None:
        # `_check_replays` has checked each case's record against the plan, the study and its leaves.
        for name in _REPLAY_AMOUNTS:
            demand_amounts[name] = _count_grid(tuple(case.demand[name] for case in replayed))
    positions = _demand_positions(request)
    if study.evidence is not None:
        for i, evidence in enumerate(study.evidence):
            if evidence is None:
                continue
            rows = evidence.rows
            if rows is not None:
                delivered = amounts["delivered"][i]
                matches = (
                    np.array_equal(rows.delivery["delivered_units"], delivered)  # pyright: ignore[reportUnknownMemberType]
                    if isinstance(rows, PlacementRows)
                    else all(
                        whole_count(row.result.delivered_units, "leaf delivered units") == count
                        for row, count in zip(rows, delivered)
                    )
                )
                if len(rows) != len(request.leaves) or not matches:
                    raise ValueError(f"{label} delivery evidence disagrees with attached leaf quantities")
            if evidence.totals is not None and whole_count(
                evidence.totals.delivered_units, "total delivered units"
            ) != sum(map(int, demand_amounts["delivered"][i])):
                raise ValueError(f"{label} delivery totals disagree with attached demand quantities")
    # In a replay, unadmitted traffic never starts on the recorded forwarding.
    injected = "offered" if replayed is None else "admitted"
    # The demands are the sums of these leaves, which the loop below compares.
    _check_loss_balance(amounts, failed, label, injected)
    for name, counts in amounts.items():
        demand = demand_amounts[name]
        for pos, columns in enumerate(positions):
            if len(columns) == 1:
                total = counts[:, columns[0]]
            else:
                total = counts[:, columns].sum(axis=1, dtype=object)
            if not (total == demand[:, pos]).all():
                raise ValueError(f"{label} leaf {name} does not sum to demand position {pos}")
    return replace(
        study,
        offered=_own_leaf_counts(demand_amounts["offered"]),
        delivered=_own_leaf_counts(demand_amounts["delivered"]),
        lost_capacity=_own_leaf_counts(demand_amounts["lost_capacity"]),
        lost_path=_own_leaf_counts(demand_amounts["lost_path"]),
        excused=_own_leaf_counts(demand_amounts["excused"]),
    )


def time_direction_rows(
    request: Request, directions: Iterable[Mapping[str, RecordValue]], what: str
) -> tuple[tuple[int, int], ...]:
    """The link and sender rows of directions that a time run names, without ambiguity and in their order."""
    links, nodes = request.model.links, request.model.nodes.addresses
    network = request.network
    found: list[tuple[int, int]] = []
    for direction in cast(Iterable[Mapping[str, str]], directions):
        name = direction["link"].removeprefix("/")
        sender = direction["from"].removeprefix("/")
        receiver = direction["to"].removeprefix("/") if "to" in direction else None
        try:
            rows = links.rows((name,))
        except Refused as error:
            raise ValueError(f"Time run {what} names no request wire {direction['link']!r}") from error
        has_wire = False
        match = None
        for row in map(int, rows):
            i = bisect_left(network.link_rows, row)
            if i == len(network.link_rows) or network.link_rows[i] != row or links.addresses[row] != name:
                continue
            has_wire = True
            a, b = int(network.a[i]), int(network.b[i])
            if sender == nodes[a] and receiver in (None, nodes[b]):
                start = a
            elif sender == nodes[b] and receiver in (None, nodes[a]):
                start = b
            else:
                continue
            if match is not None:
                raise ValueError(f"Time run {what} {dict(direction)!r} names several request wires. Write to")
            match = row, start
        if not has_wire:
            raise ValueError(f"Time run {what} names no request wire {direction['link']!r}")
        if match is None:
            raise ValueError(
                f"Time run {what} {dict(direction)!r} has no sending end with the requested endpoints"
            )
        found.append(match)
    return tuple(found)


def _unavailable_captures(run: TimeRunResult, reasons: Mapping[str, str]) -> TimeRunResult:
    if run.tables_at is None:
        return run
    captures = tuple(
        MappingProxyType({"instant": row["instant"], "reason": reasons[name]})
        if "table" in row and (name := cast(str, row["table"]).removeprefix("/")) in reasons
        else row
        for row in run.tables_at
    )
    return replace(run, tables_at=captures)


def _with_campaigns(request: Request, run: TimeRunResult, here: PathKey) -> TimeRunResult:
    """Fill in the rows of campaigns and values that a simulator leaves for the module to derive."""
    assert request.time is not None
    if (
        not request.time.campaigns
        or run.campaigns
        or run.values
        or run.run["status"] == "incomplete_baseline"
    ):
        return run
    with answer_field((*here, "events")):
        campaigns, values, _ = campaign_outcomes(request.time, run.events, run.covered[1])
    return replace(run, campaigns=campaigns, values=values)


def bind_time_runs(
    request: Request,
    planned: RequestStudy,
    runs: tuple[TimeRunResult, ...],
    here: PathKey,
    view: str,
    document: str,
    *,
    check_topology: bool = True,
) -> tuple[TimeRunResult, ...]:
    """Match the runs of a time result with those of the request, and check what each states about itself."""
    assert request.time is not None
    tasks = request.states[planned.state].tasks
    task = tasks[0] if tasks else None
    coordinates = {(run.case, run.occurrence, run.control): run for run in planned.time_runs}
    by_run: dict[tuple[int, int | None, bool], TimeRunResult] = {}
    meta = {
        "horizon": request.time.horizon,
        "quiet_time": request.time.quiet_time,
        "time_unit": request.time.unit,
        "rate_unit": request.network.units.rate,
        "precision": request.network.units.precision,
        "controller": None if request.controller is None else request.controller.record(),
    }
    demand_names = request.demand_names
    leaves = {(demand_names[leaf.demand], leaf.expansion) for leaf in request.leaves}
    recovery_topology = (
        RecoveryTopology(request.model, connected_parts(request.network))
        if check_topology and any(run.recovery is not None for run in runs)
        else None
    )
    for i, run in enumerate(runs):
        point = (*here, "runs", i)
        context = run.context
        for field, expected_value in (
            ("model", {"digest": view, "document_digest": document}),
            ("question", request.question),
            ("study", planned.name),
            ("task", task),
        ):
            actual = context.get(field)
            if (value_key(actual) if actual is not None else None) != (
                value_key(expected_value) if expected_value is not None else None
            ):
                with answer_field((*point, "context", field)):
                    raise ValueError(f"time run {field} does not match the request")
        at = (
            cast(int, context["case"]),
            cast(int | None, context.get("occurrence")),
            context.get("control") is True,
        )
        if at not in coordinates or at in by_run:
            with answer_field((*point, "context")):
                raise ValueError(f"unexpected or duplicate time run coordinate {at!r}")
        for field, expected_value in meta.items():
            if run.run.get(field) != expected_value:
                with answer_field((*point, "run", field)):
                    raise ValueError(f"time run {field} does not match the request")
        if run.covered[1] > 0:
            demands = tuple(row["demand"] for row in run.downtime if row["period"] == run.covered)
            if demands != demand_names or any(row["demand"] not in demand_names for row in run.downtime):
                with answer_field((*point, "downtime")):
                    raise ValueError("Time run downtime does not follow the request demand order")
            if {leaf_key(row) for row in run.loss if row["period"] == run.covered} != leaves or any(
                leaf_key(row) not in leaves for row in run.loss
            ):
                with answer_field((*point, "loss")):
                    raise ValueError("Time run leaf rows do not match the request")
            if any(leaf_key(row) not in leaves for row in run.delivery or ()):
                with answer_field((*point, "delivery")):
                    raise ValueError("Time run leaf rows do not match the request")
        if run.recovery is not None and recovery_topology is not None:

            def bad_recovery(message: str, *path: str | Index) -> Never:
                place = Place(
                    "answers",
                    key_path=tuple(Index(key) if isinstance(key, int) else key for key in (*point, *path)),
                )
                raise refuse("invalid-result", message, place)

            recovery_topology.check(run.recovery, run.events, bad_recovery)
        by_run[at] = run
    if by_run.keys() != coordinates.keys():
        with answer_field((*here, "runs")):
            raise ValueError(
                f"Missing time run coordinates {tuple(key for key in coordinates if key not in by_run)!r}"
            )
    return tuple(by_run[key] for key in coordinates)


def check_time_input(
    request: Request,
    planned: RequestStudy,
    study: TimeStudy,
    q: Fraction,
    here: PathKey,
    view: str,
    document: str,
) -> tuple[Results, tuple[TimeRunResult, ...]]:
    """Check the form of a time result, and then compare it with its request."""
    with answer_field((*here[:2], "q")):
        _exact_q(q)
    checked = read_time_study(tuple(run.record() for run in study.runs), study.records, here)
    with answer_field((*here[:2], "q")):
        _request_q(request, q)
    with answer_field((*here, "scopes")):
        check_roster(request.network, study.scopes)
    for i, run in enumerate(study.runs):
        with answer_field((*here, "runs", i, "loads")):
            check_series_types(run.loads)
    # A row does not write its load series. Return it before the runs take their planned order.
    runs = tuple(
        replace(run, loads=supplied.loads)
        for run, supplied in zip(checked.time_runs, study.runs, strict=True)
    )
    runs = bind_time_runs(request, planned, runs, here, view, document)
    return checked, runs


def check_time_request_runs(
    request: Request,
    planned: RequestStudy,
    runs: tuple[TimeRunResult, ...],
    q: Fraction,
    here: PathKey,
    records: Mapping[str, RecordValue],
) -> None:
    """Compare rates, loss bounds, snapshots and demand changes with the request."""
    study_index = next(i for i, study in enumerate(request.studies) if study is planned)
    profiled = request.demands.profiles is not None
    offers: _TimeOffers | None = None
    for i, run in enumerate(runs):
        path = (*here, "runs", i)
        timeline = request.demand_timeline(study_index, i) if profiled else None
        if run.delivery:
            with answer_field((*path, "delivery")):
                if timeline is not None:
                    _check_profile_offers(request, timeline, run, q)
                else:
                    factors = planned.demand_factors[i] if planned.demand_factors else ()
                    _check_run_offers(request, factors, run, q)
        with answer_field((*path, "events")):
            _check_demand_events(timeline, run)
        if (run.delivery is not None or not run.loss) and not run.tables_at:
            continue
        if offers is None:
            offers = _TimeOffers(request, q)
        amounts = request.run_amounts(study_index, i) if timeline is None else ()
        if run.delivery is None:
            for j, loss in enumerate(run.loss):
                start, end = cast(tuple[Exact, Exact], loss["period"])
                at, maximum = start, 0
                key = leaf_key(loss)
                while at < end:
                    rates = offers.at(amounts if timeline is None else timeline.amounts(at))
                    until = end if timeline is None else min(end, timeline.next_change(at) or end)
                    maximum += rates.get(key, 0) * (until - at)
                    at = until
                if cast(Exact, loss["volume"]) > q * maximum:
                    raise Invalid(
                        (*path, "loss", j, "volume"), "loss exceeds the integral of the leaf's offer"
                    )
        for j, capture in enumerate(run.tables_at or ()):
            if "table" not in capture:
                continue
            name = cast(str, capture["table"]).removeprefix("/")
            at = cast(Exact, capture["instant"])
            expected = offers.at(amounts if timeline is None else timeline.amounts(at))
            snapshot = cast(Object, records[name])
            offers.check_capture(snapshot["offers"], expected, (*path, "tables_at", j, "table"))


_LeafUnits = dict[tuple[str, int], int]


def _time_leaf_units(tree: DemandTree, units: int) -> Iterator[int]:
    if isinstance(tree, DemandFlow):
        yield units
    elif isinstance(tree, DemandSplit):
        for child, share in zip(tree.children, shares(units, len(tree.children)), strict=True):
            yield from _time_leaf_units(child, share)


class _TimeOffers:
    """Reuse the split of each distinct set of offers and the parsed capture rows."""

    def __init__(self, request: Request, q: Fraction) -> None:
        self.trees = request.demand_trees
        self.names = request.demand_names
        self.q = q
        nodes = request.model.nodes.addresses
        self.sources = {
            (self.names[leaf.demand], leaf.expansion, nodes[node])
            for leaf in request.leaves
            for node in leaf.source
        }
        self.expected: dict[tuple[Exact, ...], _LeafUnits] = {}
        self.written: dict[int, _LeafUnits] = {}
        self.checked: set[tuple[int, int]] = set()

    def at(self, amounts: tuple[Exact, ...]) -> _LeafUnits:
        if amounts not in self.expected:
            self.expected[amounts] = {
                (name, expansion): units
                for name, tree, amount in zip(self.names, self.trees, amounts, strict=True)
                for expansion, units in enumerate(_time_leaf_units(tree, offer_units(amount, self.q)))
            }
        return self.expected[amounts]

    def check_capture(self, written: Object, expected: _LeafUnits, here: PathKey) -> None:
        key = id(written), id(expected)
        if key in self.checked:
            return
        if id(written) not in self.written:
            sources: set[tuple[str, int, str]] = set()
            totals: _LeafUnits = {}
            for row in written["rows"]:
                leaf = row["demand"].removeprefix("/"), row["expansion"]
                for source in row["sources"]:
                    one = *leaf, source["node"].removeprefix("/")
                    if one in sources:
                        raise Invalid(here, "capture lists the same source of a demand expansion twice")
                    sources.add(one)
                    totals[leaf] = totals.get(leaf, 0) + source["units"]
            if sources != self.sources:
                raise Invalid(here, "the capture's demand expansions and sources differ from the request")
            self.written[id(written)] = totals
        if self.written[id(written)] != expected:
            raise Invalid(
                here, "the capture's offered units by source differ from the request at this offset"
            )
        self.checked.add(key)


def _check_demand_events(timeline: DemandTimeline | None, run: TimeRunResult) -> None:
    """Compare the demand changes that a run records with those of its timeline."""
    events: dict[Exact, set[str]] = {}
    for event in run.events:
        if event["kind"] == "demand_change":
            at = cast(Exact, event["instant"])
            element = cast(Mapping[str, str], event["element"])
            address = element["demand"].removeprefix("/")
            addresses = events.setdefault(at, set())
            if address in addresses:
                raise ValueError(f"duplicate demand_change for {address!r} at {at}")
            addresses.add(address)
    if timeline is not None and run.covered[1] > 0:
        at = timeline.next_change(0)
        while at is not None and at < run.covered[1]:
            expected = set(timeline.changed_at(at))
            if events.pop(at, set()) != expected:
                raise ValueError(f"demand_change at {at} must name {', '.join(sorted(expected))}")
            at = timeline.next_change(at)
    if events:
        raise ValueError(f"unexpected demand_change at {min(events)}")


def _run_offers(run: TimeRunResult) -> Iterator[tuple[str, Exact, Exact, Exact]]:
    """What the leaves of each demand offer and excuse together: the demand, a start, an end and the rate.

    Leaves of one demand can have rows over different intervals.
    """
    changes: dict[str, dict[Exact, tuple[Exact, int]]] = {}
    for row in run.delivery or ():
        offered = cast(Exact, row["offered"]) + cast(Exact, row["excused"])
        steps = changes.setdefault(leaf_key(row)[0], {})
        for at, sign in zip(cast(tuple[Exact, Exact], row["interval"]), (1, -1), strict=True):
            rate, rows = steps.get(at, (0, 0))
            steps[at] = rate + sign * offered, rows + sign
    for name, steps in changes.items():
        rate, rows = 0, 0
        for start, end in pairwise(sorted(steps)):
            rate, rows = rate + steps[start][0], rows + steps[start][1]
            if rows:
                yield name, start, end, rate


def _check_profile_offers(
    request: Request, timeline: DemandTimeline, run: TimeRunResult, q: Fraction
) -> None:
    """Check the recorded offers against every offer of the trajectory within their interval."""
    positions = {address: i for i, address in enumerate(request.demand_names)}
    amounts: dict[Exact, tuple[Exact, ...]] = {}
    for name, start, end, offered in _run_offers(run):
        i, at = positions[name], start
        while at < end:
            if at not in amounts:
                amounts[at] = tuple(timeline.amounts(at))
            expected = (
                0
                if isinstance(request.demand_trees[i], DemandUnplaced)
                else q * offer_units(amounts[at][i], q)
            )
            if offered != expected:
                raise ValueError(
                    f"the run offers and excuses {offered} of demand {name!r} at {at}; "
                    f"its trajectory has {expected}"
                )
            at = timeline.next_change(at) or end


def _check_run_offers(request: Request, factors: tuple[Exact, ...], run: TimeRunResult, q: Fraction) -> None:
    """Check constant and drawn offers against the request."""
    expected = {
        # A demand with no flow offers nothing.
        name: Fraction(0)
        if isinstance(request.demand_trees[i], DemandUnplaced)
        else q * offer_units(demand_amount(request, i, factors), q)
        for i, name in enumerate(request.demand_names)
    }
    for name, _, _, offered in _run_offers(run):
        if offered != expected[name]:
            source = "its draw" if factors else "the request"
            raise ValueError(
                f"the run offers and excuses {offered} of demand {name!r}; {source} has {expected[name]}. "
                "The solver must read the demand of each run from the request"
            )


def _exact_q(q: object, owner: str = "a result") -> Fraction:
    if type(q) not in (int, Fraction) or cast(Fraction, q) <= 0:
        raise ValueError(f"{owner} requires a positive exact q, not {q!r}")
    return Fraction(cast(Fraction, q))


def _request_q(request: Request, q: Fraction) -> Fraction:
    """Refuse a quantum other than the fixed or inherited one; an automatic resolution takes any."""
    units = request.network.units
    if units.resolution != "auto" and q != units.resolution:
        origin = units.inherited_quantum_description or f"units.resolution {units.resolution}"
        raise ValueError(f"Result quantum {q} differs from {origin}")
    return q


def check_time_producers(model: Model, request: Request) -> None:
    """Refuse a time request or planned run that another model produced, before any of its rows is read.

    The request is the model's own, but its time request, network and runs are separate values that can be
    swapped.
    """
    assert request.time is not None
    where = f"question {request.question!r}"
    check_producer(request.time.model, model, f"{where}: the time request")
    network = model_identity(request.network._model)  # pyright: ignore[reportPrivateUsage]
    check_producer(network, model, f"{where}: the network")
    for i, study in enumerate(request.studies):
        for k, run in enumerate(study.time_runs):
            check_producer(run.model, model, f"{where}: study {i} ({study.name!r}) run {k}")


def bind_size_limit(answer: Answer[TimeStudy]) -> LoadSizeLimit | None:
    """Give an answer's size limit the coordinates it names, the question's own or one of its runs'."""
    limit = answer.load_size_limit
    if limit is None:
        return None
    if not isinstance(cast(object, limit), LoadSizeLimit):
        raise ValueError(f"load_size_limit: expected a LoadSizeLimit, not {type(limit).__name__}")
    runs = tuple(run for study in answer.studies for run in study.runs)
    if any(study.scopes is not None for study in answer.studies) or any(
        run.loads is not None for run in runs
    ):
        raise ValueError("a time answer holds either load series or the size limit they exceeded")
    question: Mapping[str, RecordValue] = {
        "model": {"digest": answer.view_digest, "document_digest": answer.document_digest},
        "question": answer.question,
    }
    named = value_key(limit.context)
    for context in (question, *(run.context for run in runs)):
        if value_key(context) == named:
            return replace(limit, context=context)
    raise ValueError("the load size limit names neither this question nor one of its runs")


def _attach_time(
    model: Model,
    request: Request,
    result: Result[TimeStudy],
    *,
    checked_input: bool = True,
) -> Answer[TimeStudy]:
    # The projector consumes attached answers and owns their document boundary.
    from ._answers import check_attached_time

    check_time_producers(model, request)
    if result.evidence is not None:
        raise ValueError("a time result carries no static evidence")
    view = view_digest(model)
    document = model._answer_document_digest()  # pyright: ignore[reportPrivateUsage]
    rate = request.network.units.rate
    attached: list[TimeStudy] = []
    for i, (supplied, planned) in enumerate(zip(result.studies, request.studies, strict=True)):
        here: PathKey = ("answers", 0, "result", "studies", i)
        place = Place("<time capture>")
        verified_records = None
        if checked_input:
            checked, runs = check_time_input(request, planned, supplied, result.q, here, view, document)
            (verified,) = checked.time_studies
            verified_records = verified.records
            bindings = TableBindings(model, (checked,))
            tables = (
                (bindings.bind(bindings.read(Entry(name, place))), cast(Mapping[str, RecordValue], row))
                for name, row in verified.records.items()
            )
        else:
            runs = bind_time_runs(
                request,
                planned,
                tuple(map(own_time_run, supplied.runs)),
                here,
                view,
                document,
                check_topology=False,
            )
            with answer_field((*here, "scopes")):
                check_roster(request.network, supplied.scopes)
            for j, run in enumerate(runs):
                with answer_field((*here, "runs", j, "loads")):
                    check_series_types(run.loads)
            tables = bind_time_captures(model, supplied.records, capture_names(runs), place)
        reasons: dict[str, str] = {}
        records: dict[str, RecordValue] = {}
        bound_records: dict[str, BoundTable] = {}
        checked_offers: dict[int, Entry] = {}
        for snapshot, row in tables:
            name = snapshot.name
            offers = snapshot.offer_entry()
            if offers is None:
                raise refuse("invalid-result", f"Recorded forwarding table {name!r} lacks its source offers")
            if id(offers) not in checked_offers:
                quantum, _, _ = verify_offers(request, offers)
                if quantum != result.q:
                    raise ValueError("Timed forwarding capture quantum does not match the result quantum")
                checked_offers[id(offers)] = offers
            # Binding failures reject the result. A table that cannot be walked only makes this capture
            # unavailable.
            try:
                prepare_walks(
                    request, snapshot, (), place, place, snapshot.capture.down, snapshot.capture.hard
                )
            except Refused as error:
                reasons[name] = "\n".join(issue.message for issue in error.refusals)
            else:
                bound_records[name] = snapshot
                records[name] = row
        if verified_records is not None:
            check_time_request_runs(request, planned, runs, result.q, here, verified_records)
        if reasons:
            runs = tuple(_unavailable_captures(run, reasons) for run in runs)
        runs = tuple(_with_campaigns(request, run, (*here, "runs", j)) for j, run in enumerate(runs))
        attached.append(
            TimeStudy(
                runs,
                MappingProxyType(records),
                bound_records=MappingProxyType(bound_records),
                scopes=supplied.scopes,
            )
        )
    answer = Answer(
        request.question,
        rate,
        Fraction(result.q),
        tuple(attached),
        None,
        (),
        native=result.native,
        request=request,
        view_digest=view,
        load_size_limit=result.load_size_limit,
    )
    answer = replace(answer, load_size_limit=bind_size_limit(answer))
    if checked_input:
        check_attached_time(model, request, answer, view)
    return answer


def attach_sim_result(model: Model, request: Request, result: Result[TimeStudy]) -> Answer[TimeStudy]:
    """Attach the in-process Sim result on NetLab's own solve path."""
    if request.model is not model or result.token is not request.token or request.solver != "netlab-sim":
        raise ValueError("time result belongs to another request")
    if result.selected_loads is not None:
        raise ValueError("selected loads require a computed placement")
    _request_q(request, _exact_q(result.q))
    return _attach_time(model, request, result, checked_input=False)


@overload
def attach(model: Model, request: Request, result: Result[ResultStudy]) -> Answer[Study]: ...


@overload
def attach(model: Model, request: Request, result: Result[TimeStudy]) -> Answer[TimeStudy]: ...


@overload
def attach(
    model: Model, request: Request, result: Result[ResultStudy | TimeStudy]
) -> Answer[Study | TimeStudy]: ...


def attach(
    model: Model, request: Request, result: Result[ResultStudy | TimeStudy]
) -> Answer[Study | TimeStudy]:
    """Check a solver's result against the request that it answers, and return the answer."""
    if request.model is not model:
        raise ValueError("request belongs to another model")
    if result.token is not request.token:
        raise ValueError("result belongs to another request")
    if result.selected_loads is not None and (request.type != "placement" or request.replays):
        raise ValueError("selected loads require a computed placement")
    if request.solver != "netlab-sim":
        if result.load_size_limit is not None:
            raise ValueError("only a time result carries a load size limit")
        q = _exact_q(result.q)
        # A recorded table's quantum names the case that departs before the units' fixed quantum.
        _check_replay_q(request, q)
        result = replace(result, q=_request_q(request, q))
        report = None if result.evidence is None else result.evidence.units_report
        if isinstance(report, UnitsReport) and _exact_q(report.q, "a units report") != result.q:
            raise ValueError(f"units report quantum {report.q} differs from the result quantum {result.q}")
    if len(result.studies) != len(request.studies):
        i = min(len(result.studies), len(request.studies))
        if i < len(request.studies):
            missing = request.studies[i]
            raise ValueError(f"missing result study {i} ({missing.name!r}, state {missing.state})")
        extra = result.studies[i]
        detail = f" ({extra.name!r}, state {extra.state})" if isinstance(extra, ResultStudy) else ""
        raise ValueError(f"unexpected result study {i}{detail}")
    if request.solver == "netlab-sim":
        if not all(isinstance(study, TimeStudy) for study in result.studies):
            raise ValueError("a time request requires TimeStudy results")
        return _attach_time(model, request, cast(Result[TimeStudy], result))
    if not all(isinstance(study, ResultStudy) for study in result.studies):
        raise ValueError("a snapshot request requires ResultStudy results")
    return _attach_static(model, request, cast(Result[ResultStudy], result))


def capacity_pairs(request: Request) -> tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]:
    """The addresses of the sources and destinations of each pair that a `max_flow` question asks for."""
    flow = request.flows
    assert flow is not None
    nodes = request.model.nodes
    if flow.pairs is not None:
        return tuple(
            (tuple(nodes.address(sources)), tuple(nodes.address(destinations)))
            for sources, destinations in flow.pairs
        )
    sources, destinations = tuple(nodes.address(flow.source)), tuple(nodes.address(flow.destination))
    if flow.mode == "combine":
        return ((sources, destinations),)
    return tuple(((s,), (d,)) for s, d in product(sources, destinations))


def _attach_capacity(request: Request, study: ResultStudy, label: str) -> ResultStudy:
    pairs = capacity_pairs(request)
    if study.pairs != pairs:
        raise ValueError(f"{label} capacity pairs do not match the request")
    shape = len(study.status), len(pairs)
    if study.flow is None:
        raise ValueError(f"{label} needs delivered counts by case and pair")
    check_counts(study.flow, shape, f"{label} flow")
    diagonal = [i for i, (sources, destinations) in enumerate(pairs) if sources == destinations]
    if study.flow[:, diagonal].any():
        raise ValueError(f"{label} a diagonal pair has zero capacity")
    a, b = study.from_a, study.from_b
    if (a is None) != (b is None):
        raise ValueError(f"{label} pair loads need both directions")
    if a is not None and b is not None:
        dimensions = (*shape, len(request.network.link_rows))
        check_counts(a, dimensions, f"{label} forward pair loads")
        check_counts(b, dimensions, f"{label} reverse pair loads")
        if a[:, diagonal].any() or b[:, diagonal].any():
            raise ValueError(f"{label} diagonal pair loads must be zero")
        a, b = _owned_load(a), _owned_load(b)
    if study.evidence is not None:
        links = {int(row): i for i, row in enumerate(request.network.link_rows)}
        for i, evidence in enumerate(study.evidence):
            if evidence is None or evidence.rows is None:
                continue
            rows = evidence.rows
            if len(rows) != len(pairs) or any(
                whole_count(row.result.delivered_units, "pair delivered units") != count
                for row, count in zip(rows, study.flow[i], strict=True)
            ):
                raise ValueError(f"{label} delivery evidence disagrees with attached pair flow")
            for j, row in enumerate(rows):
                dense = row.edge_flows
                if isinstance(dense, DenseReading):
                    if j in diagonal and (dense.values.any() or any(units for _, units in dense.ingress)):
                        raise ValueError(f"{label} diagonal pair flows must be zero")
                    if a is not None and b is not None:
                        for k, wire in enumerate(dense.link_rows):
                            if (column := links.get(wire)) is not None and (
                                a[i, j, column] != dense.values[0, k] or b[i, j, column] != dense.values[1, k]
                            ):
                                raise ValueError(f"{label} edge flows disagree with attached pair loads")
    return replace(study, flow=_owned_load(study.flow), from_a=a, from_b=b)


def _check_bound_evidence(request: Request, study: ResultStudy, here: PathKey) -> None:
    if study.evidence is None and study.case_outputs is None:
        return

    def entrances(raw: object) -> Iterator[PoolIngress]:
        if isinstance(raw, PoolIngress):
            yield raw
        elif isinstance(raw, DenseReading):
            yield from (edge for edge, _ in raw.ingress)
        elif isinstance(raw, tuple):
            for entry in cast(tuple[object, ...], raw):
                yield from entrances(entry)

    if request.type == "max_flow":
        nodes = {name: i for i, name in enumerate(request.model.nodes.addresses)}
        ends = tuple(
            (tuple(nodes[node] for node in ss), tuple(nodes[node] for node in ds)) for ss, ds in study.pairs
        )
        positions = {(i, 0): pair for i, pair in enumerate(ends)}
    else:
        leaves = request.leaves if request.type == "placement" else demand_leaves(request.demand_trees)
        ends = tuple((leaf.source, leaf.destination) for leaf in leaves)
        positions = {(leaf.demand, leaf.expansion): pair for leaf, pair in zip(leaves, ends, strict=True)}

    def check(
        raw: object,
        pair: tuple[tuple[int, ...], tuple[int, ...]],
        path: PathKey,
        row: RowEvidence | None,
    ) -> None:
        seen: set[PoolIngress] = set()
        for edge in entrances(raw):
            with answer_field(path):
                if edge in seen:
                    raise ValueError("pool ingress directions must be distinct")
                seen.add(edge)
                check_pool_ends(edge.sources, edge.tail, *pair)
                if row is not None:
                    check_owning_pool(edge.sources, row.pool)

    def rows(values: Sequence[RowEvidence], path: PathKey) -> None:
        if isinstance(values, PlacementRows):
            return  # These columns carry no directional evidence.
        for i, (row, pair) in enumerate(zip(values, ends)):
            at = (*path, i)
            check(row.edge_flows, pair, (*at, "edge_flows", "pool_ingress"), row)
            for field in ("edge_drops", "call_edge_drops"):
                check(getattr(row.result, field), pair, (*at, "result", field), row)

    def outputs(
        values: CaseOutputs | None, case: int, path: PathKey, evidence: Sequence[RowEvidence] | None
    ) -> None:
        if values is None:
            return
        if values.edge_reservations is None and not values.drops_by_edge.get(case):
            return
        owners = dict(zip(positions, evidence or ()))
        if values.edge_reservations is not None:
            for position, reading in values.edge_reservations.ingress.get(case, {}).items():
                if position is not None and (pair := positions.get(position)) is not None:
                    check(
                        reading,
                        pair,
                        (*path, *position, "edge_reservations", "pool_ingress"),
                        owners.get(position),
                    )
        for output in values.drops_by_edge.get(case, ()):
            position = (output.position, output.expansion)
            if (pair := positions.get(position)) is not None:
                check(output.value, pair, (*path, *position, "edge_drops"), owners.get(position))

    for i, evidence in enumerate(study.evidence or ()):
        if evidence is None:
            continue
        at = (*here, "cases", i)
        if evidence.rows is not None:
            rows(evidence.rows, (*at, "rows" if request.type != "max_flow" else "pairs"))
        if (search := evidence.search) is not None:
            for j, probe in enumerate(search.probe_rows or ()):
                path = (*at, "probe_rows", j, "rows")
                rows(probe.rows, path)
                outputs(probe.outputs, 0, path, probe.rows)

    if study.case_outputs is not None:
        for i in range(study.case_outputs.case_count):
            evidence = study.evidence[i] if study.evidence is not None else None
            outputs(study.case_outputs, i, (*here, "cases", i, "rows"), evidence.rows if evidence else None)


def _check_failures(study: ResultStudy, label: str, kinds: tuple[str, ...]) -> None:
    """Check that each case without an answer has one diagnostic of its kind, and no answered case has one."""
    failures: Mapping[SupportsIndex, ForwardingFailure] = (
        {} if study.case_outputs is None else study.case_outputs.failures
    )
    for case, status in enumerate(study.status):
        diagnostic = failures.get(case)
        if status == "ok":
            if diagnostic is not None:
                raise ValueError(f"{label} case {case} is ok but carries a forwarding failure")
            continue
        if diagnostic is None:
            raise ValueError(f"{label} case {case} failed without a forwarding failure")
        diagnostic = check_failure(diagnostic, f"{label} case {case}", kinds)
        if status not in ("failed", diagnostic.kind):
            raise ValueError(f"{label} case {case} has status {status!r} and a {diagnostic.kind} failure")


def _attach_static(model: Model, request: Request, result: Result[ResultStudy]) -> Answer[Study]:
    scope_keys = request.scope_keys
    attached: list[ResultStudy] = []
    fullest: FullestReader | None = None
    for i, (study, expected_study) in enumerate(zip(result.studies, request.studies, strict=True)):
        label = f"result study {i} ({expected_study.name!r}, state {expected_study.state})"
        if type(study.state) is not int or not 0 <= study.state < len(request.states):
            raise ValueError(f"{label} has an invalid maintenance state {study.state!r}")
        if (study.name, study.kind, study.state) != (
            expected_study.name,
            expected_study.kind,
            expected_study.state,
        ):
            raise ValueError(
                f"{label} expects {(expected_study.name, expected_study.kind, expected_study.state)!r}, "
                f"got {(study.name, study.kind, study.state)!r}"
            )
        case_count = len(expected_study.cases.causes)
        if len(study.status) != case_count:
            raise ValueError(f"{label} expects {case_count} cases")
        # A max_scale case whose search could not finish fails with kind search.
        kinds = ("loss_iteration", "reaction", *(("search",) if request.type == "max_scale" else ()))
        _check_failures(study, label, kinds)
        _check_replays(request, study, i, label)
        check_scale(request, expected_study, study, result.q, label)
        study = _attach_leaves(request, study, label)
        if request.type == "max_flow":
            study = _attach_capacity(request, study, label)
        study = _attach_delay(request, expected_study, study, label)
        _check_bound_evidence(request, study, ("answers", 0, "result", "studies", len(attached)))
        attached.append(study)
        a, b = study.scope_from_a, study.scope_from_b
        if a is None and b is None and not study.load_scopes:
            if request.type != "max_flow" and (study.from_a is not None or study.from_b is not None):
                raise ValueError("placement loads require every forwarding scope")
            continue
        if (
            request.type == "max_flow"
            or a is None
            or b is None
            or len(study.load_scopes) != len(scope_keys)
            or set(study.load_scopes) != set(scope_keys)
        ):
            raise ValueError("scope loads must identify every forwarding scope of the request once")
        expected = (len(study.status), len(scope_keys), len(request.network.link_rows))
        if a.shape != expected or b.shape != expected:
            raise ValueError("scope load axes do not match the request")
        if study.scale is not None:
            unsolved = [case for case, factor in enumerate(study.scale) if factor is None]
            if a[unsolved].any() or b[unsolved].any():
                raise ValueError(f"{label} gives loads to a case that has no scale")
        for supplied, scoped in ((study.from_a, a), (study.from_b, b)):
            if supplied is not None and (
                supplied.shape != expected[:1] + expected[2:]
                or not (supplied == scoped.sum(axis=1, dtype=object)).all()
            ):
                raise ValueError("scope loads do not sum to aggregate forwarding loads")
        attached[-1] = replace(
            attached[-1],
            scope_from_a=_owned_load(a),
            scope_from_b=_owned_load(b),
            from_a=None if study.from_a is None else _owned_load(study.from_a),
            from_b=None if study.from_b is None else _owned_load(study.from_b),
        )
    for i, study in enumerate(attached):
        _check_drawn_offers(request, i, study, result.q)
        if study.fullest is not None:
            fullest = fullest or FullestReader(model, request.network, result.q)
            _check_fullest(
                request, study, i, fullest, f"result study {i} ({study.name!r}, state {study.state})"
            )
    view = view_digest(model)
    readings = tuple(
        Study(study, request, result.q, view, planned)
        for study, planned in zip(attached, request.studies, strict=True)
    )
    result = replace(result, studies=tuple(attached))
    selected = None
    if result.selected_loads is not None:
        dimensions = len(scope_keys), len(request.network.link_rows), 2
        scope_members = tuple(
            [demand for demand, scope in enumerate(request.demands.forwarding) if scope == i]
            for i in range(len(scope_keys))
        )
        maps: list[Mapping[int, _Units]] = []
        for study, coverage in zip(attached, result.selected_loads, strict=True):
            full_a, full_b = study.scope_from_a, study.scope_from_b
            order = [study.load_scopes.index(scope) for scope in scope_keys] if full_a is not None else []
            cases: dict[int, _Units] = {}
            for case, values in coverage.items():
                if type(case) is not int or not 0 <= case < len(study.status) or study.status[case] != "ok":
                    raise ValueError("selected loads require a measured case")
                if values.shape != dimensions or values.dtype != np.dtype(np.int64) or (values < 0).any():
                    raise ValueError("selected loads need nonnegative counts by scope, wire and direction")
                if (
                    full_a is not None
                    and full_b is not None
                    and (
                        (values[..., 0] != full_a[case, order]).any()
                        or (values[..., 1] != full_b[case, order]).any()
                    )
                ):
                    raise ValueError("selected loads differ from the full loads of the same case")
                for i, members in enumerate(scope_members):
                    if values[i].any() and not study.offered[case, members].any():
                        raise ValueError("a scope with no offered units carries no load")
                cases[case] = immutable(values, np.int64)
            maps.append(MappingProxyType(cases))
        selected = tuple(maps)
    verdict, violating = _bound_verdict(request, result, readings)
    table = request.forwarding if isinstance(request.forwarding, BoundTable) else None
    snapshots = tuple(snapshot for study in result.studies for snapshot in study.tables)
    producers = {snapshot.producer for snapshot in snapshots}
    return Answer(
        request.question,
        request.network.units.rate,
        result.q,
        readings,
        verdict,
        violating,
        _answer_scale(request, result, readings),
        result.native,
        next(iter(producers)) if len(producers) == 1 else None,
        None if table is None else table.name,
        request=request,
        evidence=result.evidence,
        selected_loads=selected,
        view_digest=view,
    )


def forwarding_records(
    answer: Answer[Study], names: Mapping[tuple[int, int], str], *, producer: str | None = None
) -> dict[str, RecordValue]:
    """Return the tables of a replay's answer as recorded results.

    `names` gives the name of the table of each (study index, case index).
    """
    snapshots = [
        ((study_index, i), table)
        for study_index, study in enumerate(answer.studies)
        for i, table in enumerate(study._result.tables)  # pyright: ignore[reportPrivateUsage]
    ]
    if not snapshots:
        raise refuse("not-implemented", "Use a replay answer to record forwarding snapshots")
    missing = tuple(f"{study}/{case}" for (study, case), _ in snapshots if (study, case) not in names)
    if missing:
        raise MissingInput(missing)
    records: dict[str, RecordValue] = {}
    for key, table in snapshots:
        name = names[key]
        if name in records:
            raise ValueError(f"Write a distinct result name for each snapshot; {name!r} is used twice")
        records[name] = table.record(producer)
    return {"results": records}
