"""Prepare the healthy demand pairs and split their whole units."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from json import dumps
from typing import TYPE_CHECKING, Literal, TypeVar, cast

import numpy as np

from ._arrays import array_views
from ._columns import Ints, NumericColumn, immutable
from ._integer_text import model_number, read_fraction
from ._records import MissingInput, Number, RecordValue, Refused, model_value_key, refuse
from ._traffic import EndLabels, label_spelling

if TYPE_CHECKING:
    from ._model import Model
    from ._placement import Request, RequestDemands

_Key = tuple[RecordValue, ...]
_End = TypeVar("_End", int, str)
EndGroups = dict[object, tuple[RecordValue | None, list[int]]]
_Reason = Literal["filtered", "self_pair"]
_MAX_UNITS = 2**63 - 1


@dataclass(frozen=True, slots=True)
class DemandFlow:
    """One flow of a demand between two groups of node rows, and its branch in the demand's tree."""

    sources: tuple[int, ...]
    targets: tuple[int, ...]
    branch: _Key = field(default=(), hash=False)


@dataclass(frozen=True, slots=True)
class DemandUnplaced:
    """A demand that has no flow, so that all of it is discarded, and the reason."""

    reason: _Reason


@dataclass(frozen=True, slots=True)
class DemandSplit:
    """An equal split of whole units. The first children get what is left over."""

    children: tuple[DemandTree, ...]


DemandTree = DemandFlow | DemandUnplaced | DemandSplit


@dataclass(frozen=True, slots=True)
class Leaf:
    """A flow's demand position, expansion and groups of model node rows."""

    demand: int
    expansion: int
    source: tuple[int, ...]
    destination: tuple[int, ...]


def flow_excused(
    sources: Iterable[_End], destinations: Iterable[_End], down: set[_End] | frozenset[_End]
) -> bool:
    """Tell whether a case excuses a flow: all its sources or all its destinations are among the nodes `down`.

    A placement does not offer such a flow. The ends and `down` are node rows, or node addresses.
    """
    return down.issuperset(sources) or down.issuperset(destinations)


def tree_flows(tree: DemandTree) -> Iterator[DemandFlow]:
    """The flows of a demand in tree order, without its unplaced shares."""
    if isinstance(tree, DemandFlow):
        yield tree
    elif isinstance(tree, DemandSplit):
        for child in tree.children:
            yield from tree_flows(child)


def demand_leaves(trees: tuple[DemandTree, ...]) -> tuple[Leaf, ...]:
    """Enumerate the resolved flows of each demand in tree order."""
    return tuple(
        Leaf(demand, expansion, flow.sources, flow.targets)
        for demand, tree in enumerate(trees)
        for expansion, flow in enumerate(tree_flows(tree))
    )


@array_views("demand", "source", "target")
@dataclass(frozen=True, slots=True, eq=False)
class ReplayPairs:
    """The pairs of ends of the demands in placement order, and the units of each demand."""

    demand: Ints
    source: Ints
    target: Ints
    branch: tuple[_Key, ...]
    expansion: tuple[int, ...]
    leaf_order: tuple[int, ...]
    reasons: tuple[_Reason | None, ...]
    _amounts: tuple[int | Fraction, ...]
    _positions: tuple[tuple[tuple[int, ...], ...], ...]
    _resolution: Literal["auto"] | int | Fraction
    _model: Model
    _rows: Ints
    _rate_places: Ints

    def demand_units(self, q: Number | None = None) -> tuple[int, ...]:
        """Return each demand's whole units before any split."""
        value = self._resolution if q is None else q
        if value == "auto":
            raise MissingInput(("q",))
        if value <= 0:
            raise ValueError("supply a positive q or write a positive units.resolution")
        quantum = read_fraction(value)
        return tuple(offer_units(amount, quantum) for amount in self._amounts)

    def discarded(self, q: Number | None = None) -> tuple[int, ...]:
        """Return the units of demands that make no pair."""
        return tuple(
            amount if reason else 0 for amount, reason in zip(self.demand_units(q), self.reasons, strict=True)
        )

    def units(self, q: Number | None = None) -> Ints:
        """Return each pair's whole units in placement order."""
        return self.split(self.demand_units(q))

    def split(self, totals: tuple[int, ...]) -> Ints:
        """Split precomputed demand totals in placement order."""
        units = [0] * len(self.demand)
        for index, (total, branches) in enumerate(zip(totals, self._positions, strict=True)):
            for amount, positions in zip(shares(total, len(branches)), branches, strict=True):
                if _exceeds_pair_range(amount, len(positions)):
                    raise _unit_range(self._model, int(self._rows[index]), int(self._rate_places[index]))
                for position, share in zip(positions, shares(amount, len(positions)), strict=True):
                    units[position] = share
        return immutable(units, np.int64)


def shares(total: int, count: int) -> Iterator[int]:
    """Split whole units with remainders assigned to the first recipients."""
    if count:
        each, extra = divmod(total, count)
        for index in range(count):
            yield each + (index < extra)


def _exceeds_pair_range(amount: int, pairs: int) -> bool:
    return amount > _MAX_UNITS * pairs


def offer_units(amount: int | Fraction, q: Fraction) -> int:
    """Round the exact offer up to whole units of q."""
    numerator, denominator = amount.as_integer_ratio()
    numerator *= q.denominator
    denominator *= q.numerator
    whole, remainder = divmod(numerator, denominator)
    return whole + bool(remainder)


def demand_amount(request: Request, index: int, factors: Sequence[int | Fraction] = ()) -> int | Fraction:
    """The exact offer of a demand: its mean, or one draw given the factors of the drawn scales."""
    demands = request.demands
    rate, scale = demands.rate.value_at(index), demands.scale[index]
    amount = model_number(rate) * model_number(scale) * request.scale
    if factors:
        for drawn in demands.drawn_by[index]:
            amount *= factors[drawn]
    return amount


def _unit_range(model: Model, demand: int, place: int, *, inherited_quantum: str | None = None) -> Refused:
    address = model.demands.addresses[demand]
    message = f"demand {address!r} asks too many whole units on one pair"
    if inherited_quantum is None:
        message += ". Choose a coarser units.resolution"
    else:
        message += f" at {inherited_quantum}. Rerun the scale search at a coarser resolution."
    return refuse(
        "range",
        message,
        model.place(place),
        elements=(address,),
    )


def end_groups(rows: Ints, labels: EndLabels | None) -> EndGroups:
    groups: EndGroups = {}
    for raw, label in zip(rows, (None,) * len(rows) if labels is None else labels, strict=True):
        row = int(raw)
        if labels is not None and label is None:
            continue
        key = None if label is None else model_value_key(label)
        groups.setdefault(key, (label, []))[1].append(row)
    return groups


def _label_order(label: RecordValue | None) -> tuple[int, int | Fraction | str]:
    if label is None:
        return 3, ""
    if isinstance(label, (int, float, Fraction)) and not isinstance(label, bool):
        return 0, model_number(label)
    if isinstance(label, str):
        return 1, label
    return 2, label_spelling(label)


def _display_label(label: RecordValue | None, rows: list[int], addresses: Sequence[str]) -> RecordValue:
    if label is not None:
        return label
    if len(rows) == 1:
        return addresses[rows[0]]
    return dumps([addresses[row] for row in rows], ensure_ascii=False, separators=(",", ":"))


def _all_nodes(groups: EndGroups) -> list[int]:
    return sorted(row for _, rows in groups.values() for row in rows)


def branch_ends(
    sources: EndGroups,
    targets: EndGroups,
    group_mode: object,
    addresses: Sequence[str],
) -> Iterator[tuple[_Key, list[int], list[int]]]:
    if not sources or not targets:
        return
    if None in sources and None in targets:
        yield (), _all_nodes(sources), _all_nodes(targets)
        return
    source_keys = sorted(sources, key=lambda key: _label_order(sources[key][0]))
    target_keys = sorted(targets, key=lambda key: _label_order(targets[key][0]))
    for source in source_keys:
        source_label, left = sources[source]
        for target in target_keys:
            target_label, right = targets[target]
            if group_mode == "per_group" and source != target:
                continue
            if group_mode == "group_pairwise" and source == target:
                continue
            labels: _Key = (
                (_display_label(source_label, left, addresses),)
                if group_mode == "per_group"
                else tuple(label for label in (source_label, target_label) if label is not None)
            )
            yield labels, left, right


def _demand_branches(
    columns: RequestDemands, index: int, addresses: Sequence[str]
) -> Iterator[tuple[_Key, list[int], list[int]]]:
    left = end_groups(columns.source.targets_at(index), columns.source_labels[index])
    right = end_groups(columns.destination.targets_at(index), columns.destination_labels[index])
    return branch_ends(left, right, columns.group_mode[index], addresses)


def demand_end_rows(columns: RequestDemands, index: int, addresses: Sequence[str]) -> Iterator[int]:
    """Rows of the ends that the demand's non-self flows actually use."""
    for _, sources, targets in _demand_branches(columns, index, addresses):
        if not (len(sources) == len(targets) == 1 and sources == targets):
            yield from sources
            yield from targets


def _demand_tree(request: Request, index: int) -> DemandTree:
    columns = request.demands
    pairwise = columns.mode[index] == "pairwise"
    branches: list[DemandTree] = []
    excluded: _Reason | None = None
    for key, sources, targets in _demand_branches(columns, index, request.model.nodes.addresses):
        if pairwise:
            flows = tuple(
                DemandFlow((source,), (target,), key)
                for source in sources
                for target in targets
                if source != target
            )
            if flows:
                branches.append(DemandSplit(flows))
                continue
        elif not (len(sources) == len(targets) == 1 and sources == targets):
            branches.append(DemandFlow(tuple(sources), tuple(targets), key))
            continue
        excluded = excluded or "self_pair"
    if not branches:
        return DemandUnplaced(excluded or "filtered")
    return branches[0] if len(branches) == 1 else DemandSplit(tuple(branches))


def prepare_demand_trees(request: Request) -> tuple[DemandTree, ...]:
    """Build each demand's healthy tree in request row order."""
    return tuple(_demand_tree(request, index) for index in range(len(request.demands.rows)))


def _table_supports_demand(request: Request, index: int) -> bool:
    columns = request.demands
    if columns.mode[index] == "pairwise":
        return True
    left, right = columns.source.targets_at(index), columns.destination.targets_at(index)
    if len(left) <= 1 and len(right) <= 1:
        return True
    return all(
        len(sources) == len(targets) == 1
        for _, sources, targets in branch_ends(
            end_groups(left, columns.source_labels[index]),
            end_groups(right, columns.destination_labels[index]),
            columns.group_mode[index],
            request.model.nodes.addresses,
        )
    )


def check_pair_ranges(request: Request) -> None:
    """Check pair ranges when the request has a fixed resolution."""
    resolution = request.network.units.resolution
    if resolution == "auto":
        return
    q = Fraction(resolution)
    ranges = request.offer_range()
    for index, (row, (_, largest)) in enumerate(zip(request.demands.rows, ranges, strict=True)):
        total = offer_units(largest, q)
        if total <= _MAX_UNITS or not _table_supports_demand(request, index):
            continue
        tree = _demand_tree(request, index)
        if isinstance(tree, DemandUnplaced):
            continue
        branches = tree.children if isinstance(tree, DemandSplit) else (tree,)
        for amount, branch in zip(shares(total, len(branches)), branches, strict=True):
            size = len(branch.children) if isinstance(branch, DemandSplit) else 1
            if _exceeds_pair_range(amount, size):
                raise _unit_range(
                    request.model,
                    int(row),
                    int(request.demands.rate.place[index]),
                    inherited_quantum=request.network.units.inherited_quantum_description,
                )


def prepare_pairs(request: Request) -> ReplayPairs:
    """Project the request's tree onto the recorded table's singleton walks."""
    columns = request.demands
    order = sorted(
        range(len(columns.rows)),
        key=lambda index: (columns.priority.value_at(index), int(columns.rows[index])),
    )
    demands: list[int] = []
    sources: list[int] = []
    targets: list[int] = []
    keys: list[_Key] = []
    expansions: list[int] = []
    reasons: list[_Reason | None] = [None] * len(order)
    positions: list[tuple[tuple[int, ...], ...]] = [()] * len(order)
    tree_order: list[tuple[int, ...]] = [()] * len(order)
    for index in order:
        row = int(columns.rows[index])
        if not _table_supports_demand(request, index):
            model = request.model
            demands_table = model.demands
            mode = int(demands_table.column("mode").place[row])
            if mode < 0:
                mode = int(cast(NumericColumn, demands_table.column("place")).ints[row])
            raise refuse(
                "missing-rule",
                "write mode: pairwise to replay a demand with several leaves on one end",
                elements=(demands_table.addresses[row],),
                missing_rule="write mode: pairwise to replay a demand with several leaves on one end",
                file_context=model._file_places((model.place(mode),)),  # pyright: ignore[reportPrivateUsage]
            )
        tree = request.demand_trees[index]
        if isinstance(tree, DemandUnplaced):
            reasons[index] = tree.reason
            continue
        branches = tree.children if isinstance(tree, DemandSplit) else (tree,)
        pairs: list[tuple[int, int, int, int, _Key]] = []
        for branch, group in enumerate(branches):
            for flow in tree_flows(group):
                (source,), (target,) = flow.sources, flow.targets
                pairs.append((source, target, branch, len(pairs), flow.branch))
        if len(branches) > 1:
            # Branch keys decide remainders. The walk orders pairs by their addresses.
            pairs.sort(key=lambda pair: pair[:3])
        branch_positions: list[list[int]] = [[] for _ in branches]
        leaf_positions = [0] * len(pairs)
        for source, target, branch, expansion, key in pairs:
            branch_positions[branch].append(len(demands))
            leaf_positions[expansion] = len(demands)
            demands.append(row)
            sources.append(source)
            targets.append(target)
            keys.append(key)
            expansions.append(expansion)
        positions[index] = tuple(map(tuple, branch_positions))
        tree_order[index] = tuple(leaf_positions)
    return ReplayPairs(
        immutable(demands, np.int64),
        immutable(sources, np.int64),
        immutable(targets, np.int64),
        tuple(keys),
        tuple(expansions),
        tuple(position for demand in tree_order for position in demand),
        tuple(reasons),
        tuple(demand_amount(request, index) for index in range(len(order))),
        tuple(positions),
        request.network.units.resolution,
        request.model,
        columns.rows,
        columns.rate.place,
    )
