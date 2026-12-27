"""Optional outputs aligned to a result study's cases."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from operator import index
from types import MappingProxyType
from typing import TYPE_CHECKING, Generic, Literal, SupportsIndex, TypeVar, overload

import numpy as np
from numpy.typing import NDArray

from ._columns import immutable
from ._link_directions import check_sender

if TYPE_CHECKING:
    from ._answer_evidence import DeliveredByPathDelay

OutputPosition = tuple[int, int]
_Units = NDArray[np.int64]
_T = TypeVar("_T", covariant=True)


def case_index(case: SupportsIndex, name: str = "case") -> int:
    """Check a case or occurrence number: a whole number, never a truth value."""
    if isinstance(case, (bool, np.bool_)):
        raise ValueError(f"no {name} {case!r}")
    try:
        return index(case)
    except TypeError:
        raise ValueError(f"no {name} {case!r}") from None


def whole_count(value: object, label: str) -> int:
    """Check a count before it is used as a quantity or row index."""
    if not isinstance(value, SupportsIndex) or isinstance(value, (bool, np.bool_)):
        raise ValueError(f"{label} needs a nonnegative integer")
    number = index(value)
    if number < 0:
        raise ValueError(f"{label} needs a nonnegative integer")
    return number


def _check_position(position: OutputPosition) -> None:
    if len(position) != 2 or any(type(value) is not int or value < 0 for value in position):
        raise ValueError("output row position and expansion need nonnegative Python integers")


def all_python_ints(values: Iterable[object]) -> bool:
    """Object arrays must hold exact Python integers, excluding booleans and NumPy scalars."""
    return all(type(value) is int for value in values)


def check_counts(values: NDArray[np.int64] | NDArray[np.object_], shape: tuple[int, ...], label: str) -> None:
    if values.shape != shape:
        raise ValueError(f"{label} needs shape {shape}, got {values.shape}")
    if values.dtype.kind not in "iu" and (values.dtype.kind != "O" or not all_python_ints(values.flat)):
        raise ValueError(f"{label} needs whole counts")
    if (values < 0).any():
        raise ValueError(f"{label} needs nonnegative counts")


def _case_map(records: Mapping[SupportsIndex, _T], cases: tuple[int, ...] | range) -> dict[int, _T]:
    normalized = {case_index(key): value for key, value in records.items()}
    if len(normalized) != len(records):
        raise ValueError("duplicate case")
    for case in normalized:
        if case not in cases:
            raise ValueError(f"no case {case}")
    return normalized


@dataclass(frozen=True, slots=True)
class OutputUnavailable:
    """Why an output that was asked for does not apply to a row or case."""

    reason: str


@dataclass(frozen=True, slots=True)
class ForwardingFailure:
    """Why a case has no answer."""

    kind: str
    message: str
    in_source: bool = False


def check_failure(
    diagnostic: object, at: str, kinds: tuple[str, ...] = ("loss_iteration", "reaction")
) -> ForwardingFailure:
    """A typed forwarding failure of a known kind, with a message and a flag for where it arose."""
    if not isinstance(diagnostic, ForwardingFailure):
        raise ValueError(f"{at}: give a ForwardingFailure, not {diagnostic!r}")
    if diagnostic.kind not in kinds:
        raise ValueError(f"{at}: unknown forwarding failure kind {diagnostic.kind!r}")
    if type(diagnostic.message) is not str or not diagnostic.message.strip():
        raise ValueError(f"{at} needs a forwarding failure message")
    if type(diagnostic.in_source) is not bool:
        raise ValueError(f"{at}: in_source is True or False, not {diagnostic.in_source!r}")
    return diagnostic


@dataclass(frozen=True, slots=True)
class DirectedEdge:
    """A model link row and the node row it sends from."""

    link: int
    from_: int

    def __post_init__(self) -> None:
        check_sender(self.from_)


_Node = TypeVar("_Node", int, str)


def pool_sources(sources: Sequence[_Node], sender: _Node) -> frozenset[_Node]:
    """The source set is nonempty, has distinct members and contains its sender."""
    members = frozenset(sources)
    if not members or len(members) != len(sources):
        raise ValueError("pool ingress needs a nonempty set of distinct sources")
    if sender not in members:
        raise ValueError("pool ingress source must be in the pool")
    return members


def check_pool_ends(
    sources: Iterable[_Node], tail: _Node, row_sources: Iterable[_Node], row_destinations: Iterable[_Node]
) -> None:
    if not frozenset(sources) <= frozenset(row_sources):
        raise ValueError("pool ingress sources must belong to the row's sources")
    if tail not in row_destinations:
        raise ValueError("pool ingress tail must belong to the row's destinations")


def check_owning_pool(sources: Iterable[_Node], owner: Iterable[_Node] | None) -> None:
    if owner is None or frozenset(sources) != frozenset(owner):
        raise ValueError("pool ingress sources must equal the owning pool's source set")


@dataclass(frozen=True, slots=True)
class PoolIngress:
    """The entrance of one source to a source pool, for traffic to the node `tail`, as model rows."""

    sources: tuple[int, ...]
    source: int
    tail: int

    def __post_init__(self) -> None:
        whole_count(self.source, "pool ingress source")
        whole_count(self.tail, "pool ingress tail")
        sources = tuple(whole_count(row, "pool source row") for row in self.sources)
        object.__setattr__(self, "sources", tuple(sorted(pool_sources(sources, self.source))))


ResultEdge = DirectedEdge | PoolIngress


@dataclass(frozen=True, slots=True)
class MinCut:
    """The edges of a minimum cut in order. A cut without edges is a result too."""

    edges: tuple[ResultEdge, ...]


@dataclass(frozen=True, slots=True)
class TunnelHead:
    """The head of a tunnel: a node, or the nodes of a source pool, as model rows."""

    node: int | None = None
    sources: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class PairPlan:
    """The LSPs of a mesh from one head to one tail, for all the demands on them.

    `bandwidth` is what they are planned with together, or reserve in a `distributed_te` mesh.
    It is less than `design_demand` if some share fits on no path. Units of q.
    """

    head: TunnelHead
    tail: int
    design_demand: int
    tunnel_count: int
    tunnels_up: int
    bandwidth: int


@dataclass(frozen=True, slots=True)
class TunnelPlan:
    """The plan of the LSPs that one demand uses, for all the demands on them, in units of q.

    `total_reserved_bandwidth` alone is the part of this demand.
    """

    design_demand: int
    pairs: tuple[PairPlan, ...]
    total_reserved_bandwidth: int
    total_planned_bandwidth: int | None
    total_tunnel_cost: int | None
    headroom_penalty: int | None
    max_lossless_offer: int | None


@dataclass(frozen=True, slots=True)
class TunnelSource:
    """The traffic of one head, in units of q."""

    source: TunnelHead
    offered: int | None
    admitted: int
    delivered: int
    source_drops: int
    edge_drops: int


@dataclass(frozen=True, slots=True)
class TunnelFlow:
    """The traffic of one tunnel, in units of q."""

    entry_id: int
    head: TunnelHead
    status: Literal["up", "insufficient_bandwidth", "bound_exceeded", "failed", "blackholed"]
    assigned: int
    delivered: int
    total_edge_drops: int


@dataclass(frozen=True, slots=True)
class OutputRow(Generic[_T]):
    """An output of one pair, or of one leaf of a demand."""

    position: int
    expansion: int
    value: _T | OutputUnavailable

    def __post_init__(self) -> None:
        _check_position((self.position, self.expansion))


@dataclass(frozen=True, slots=True, eq=False)
class DenseReading:
    """A read-only direction × link reading in whole units of q."""

    values: _Units
    link_rows: tuple[int, ...]
    ingress: tuple[tuple[PoolIngress, int], ...] = ()

    def __post_init__(self) -> None:
        check_counts(self.values, (2, len(self.link_rows)), "dense reading")
        if self.values.dtype != np.dtype(np.int64):
            raise ValueError("dense reading needs int64 counts")
        if len(set(self.link_rows)) != len(self.link_rows):
            raise ValueError("dense reading link rows must be distinct")
        for row in self.link_rows:
            whole_count(row, "dense reading link row")
        for _, count in self.ingress:
            whole_count(count, "pool ingress units")
        if len({edge for edge, _ in self.ingress}) != len(self.ingress):
            raise ValueError("pool ingress directions must be distinct")
        object.__setattr__(self, "values", immutable(self.values, np.int64))

    def link(self, row: int) -> tuple[int, int]:
        """Read both directions of a model link row in endpoint column order."""
        if row not in self.link_rows:
            raise ValueError(f"link row {row} does not name a forwarding link")
        column = self.link_rows.index(row)
        return int(self.values[0, column]), int(self.values[1, column])


_DenseValue = DenseReading | tuple[OutputRow[DenseReading], ...] | OutputUnavailable
_Unavailable = OutputUnavailable | Mapping[OutputPosition, OutputUnavailable]
_Ingress = Mapping[OutputPosition | None, tuple[tuple[PoolIngress, int], ...]]


@dataclass(frozen=True, slots=True, eq=False)
class DenseOutput:
    """Units by stored case, optional output position, direction and link."""

    values: _Units
    cases: tuple[SupportsIndex, ...]
    link_rows: tuple[int, ...]
    positions: tuple[OutputPosition, ...] | None = None
    unavailable: Mapping[SupportsIndex, _Unavailable] = dataclass_field(
        default_factory=lambda: MappingProxyType({})
    )
    ingress: Mapping[SupportsIndex, _Ingress] = dataclass_field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        shape = (len(self.cases),)
        if self.positions is not None:
            shape += (len(self.positions),)
        expected = (*shape, 2, len(self.link_rows))
        if self.values.shape != expected:
            raise ValueError("dense values do not match the case, row, direction and link axes")
        if self.values.dtype.kind not in "iu":
            raise ValueError("dense values must have an integer dtype")
        check_counts(self.values, expected, "dense values")
        if (
            self.values.dtype.kind == "u"
            and self.values.size
            and int(self.values.max()) > np.iinfo(np.int64).max
        ):
            raise ValueError("dense values exceed int64")
        cases = tuple(map(case_index, self.cases))
        if any(case < 0 for case in cases) or len(set(cases)) != len(cases):
            raise ValueError("stored cases must be distinct nonnegative indices")
        if len(set(self.link_rows)) != len(self.link_rows):
            raise ValueError("forwarding link rows must be distinct")
        for row in self.link_rows:
            whole_count(row, "forwarding link row")
        if self.positions is not None:
            for position in self.positions:
                _check_position(position)
            if len(set(self.positions)) != len(self.positions):
                raise ValueError("output positions must be distinct")
        unavailable: dict[int, _Unavailable] = {}
        for key, reason in _case_map(self.unavailable, cases).items():
            if isinstance(reason, OutputUnavailable):
                unavailable[key] = reason
            else:
                for position in reason:
                    _check_position(position)
                if self.positions is None or not reason.keys() <= set(self.positions):
                    raise ValueError(f"unavailable result has an unknown output position at {key!r}")
                unavailable[key] = MappingProxyType(dict(reason))
        ingress: dict[int, _Ingress] = {}
        indices = {None} if self.positions is None else set(self.positions)
        for key, readings in _case_map(self.ingress, cases).items():
            for position in readings:
                if position is not None:
                    _check_position(position)
            if not readings.keys() <= indices:
                raise ValueError(f"ingress result has an unknown output position at {key!r}")
            for edges in readings.values():
                for _, units in edges:
                    whole_count(units, "ingress units")
                if len({edge for edge, _ in edges}) != len(edges):
                    raise ValueError("pool ingress directions must be distinct")
            ingress[key] = MappingProxyType(dict(readings))
        object.__setattr__(self, "cases", cases)
        object.__setattr__(self, "values", immutable(self.values, np.int64))
        object.__setattr__(self, "unavailable", MappingProxyType(unavailable))
        object.__setattr__(self, "ingress", MappingProxyType(ingress))

    def at(self, case: SupportsIndex) -> _DenseValue | None:
        """Return the reading of one case with the axes that this output has."""
        case = case_index(case)
        if case < 0:
            raise ValueError(f"no case {case}")
        if case not in self.cases:
            return None
        missing = self.unavailable.get(case)
        if isinstance(missing, OutputUnavailable):
            return missing
        values = self.values[self.cases.index(case)]
        ingress = self.ingress.get(case, {})
        if self.positions is None:
            return DenseReading(values, self.link_rows, ingress.get(None, ()))
        return tuple(
            OutputRow(
                *position,
                missing[position]
                if missing and position in missing
                else DenseReading(values[i], self.link_rows, ingress.get(position, ())),
            )
            for i, position in enumerate(self.positions)
        )


_Ragged = Mapping[SupportsIndex, tuple[OutputRow[_T], ...]]
EdgeDrops = tuple[tuple[ResultEdge, int], ...]
OutputValue = _DenseValue | tuple[OutputRow[object], ...] | ForwardingFailure | None
OUTPUT_NAMES = frozenset(
    {
        "residual",
        "edge_reservations",
        "min_cut",
        "saturated_boundary_edges",
        "cost_distribution",
        "delay_distribution",
        "plan",
        "by_tunnel",
        "by_source",
        "drops_by_edge",
    }
)


@dataclass(frozen=True, slots=True)
class CaseOutputs:
    """The optional outputs of a study by case."""

    case_count: int
    residual: DenseOutput | None = None
    edge_reservations: DenseOutput | None = None
    min_cut: _Ragged[MinCut] = dataclass_field(default_factory=lambda: MappingProxyType({}))
    saturated_boundary_edges: _Ragged[tuple[ResultEdge, ...]] = dataclass_field(
        default_factory=lambda: MappingProxyType({})
    )
    cost_distribution: _Ragged[object] = dataclass_field(default_factory=lambda: MappingProxyType({}))
    plan: _Ragged[TunnelPlan] = dataclass_field(default_factory=lambda: MappingProxyType({}))
    by_tunnel: _Ragged[tuple[TunnelFlow, ...]] = dataclass_field(default_factory=lambda: MappingProxyType({}))
    by_source: _Ragged[tuple[TunnelSource, ...]] = dataclass_field(
        default_factory=lambda: MappingProxyType({})
    )
    drops_by_edge: _Ragged[EdgeDrops] = dataclass_field(default_factory=lambda: MappingProxyType({}))
    failures: Mapping[SupportsIndex, ForwardingFailure] = dataclass_field(
        default_factory=lambda: MappingProxyType({})
    )
    delay_distribution: _Ragged[DeliveredByPathDelay] = dataclass_field(
        default_factory=lambda: MappingProxyType({})
    )

    def __post_init__(self) -> None:
        if type(self.case_count) is not int or self.case_count < 0:
            raise ValueError("case count must be a nonnegative integer")
        cases = range(self.case_count)
        for dense in (self.residual, self.edge_reservations):
            if dense is not None and (not all(case in cases for case in dense.cases)):
                raise ValueError("dense output axes do not match the study")
        for field in (
            "min_cut",
            "saturated_boundary_edges",
            "cost_distribution",
            "delay_distribution",
            "plan",
            "by_tunnel",
            "by_source",
            "drops_by_edge",
            "failures",
        ):
            records = getattr(self, field)
            normalized = _case_map(records, cases)
            object.__setattr__(self, field, MappingProxyType(normalized))

    @overload
    def read(
        self, name: Literal["min_cut"], case: SupportsIndex
    ) -> tuple[OutputRow[MinCut], ...] | ForwardingFailure | None: ...

    @overload
    def read(
        self, name: Literal["delay_distribution"], case: SupportsIndex
    ) -> tuple[OutputRow[DeliveredByPathDelay], ...] | ForwardingFailure | None: ...

    @overload
    def read(self, name: str, case: SupportsIndex) -> OutputValue: ...

    def read(self, name: str, case: SupportsIndex) -> OutputValue:
        """Return an output of a case, the failure of the case, or None if the output was not kept."""
        case = case_index(case)
        if not 0 <= case < self.case_count:
            raise ValueError(f"no case {case}")
        if name == "residual" or name == "edge_reservations":
            output = self.residual if name == "residual" else self.edge_reservations
            return None if output is None else self.failures.get(case) or output.at(case)
        if name not in OUTPUT_NAMES:
            raise ValueError(f"no output {name!r}")
        rows: _Ragged[object] = getattr(self, name)
        return (self.failures.get(case) if rows else None) or rows.get(case)
