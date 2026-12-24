"""Capacity arithmetic over the established link holding relation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from fractions import Fraction
from typing import cast

import numpy as np

from ._columns import (
    Effective,
    ExactValues,
    FlagColumn,
    Ints,
    NumberPath,
    NumericColumn,
    PlaceIndex,
    Relation,
    State,
    ValueColumn,
    immutable,
    pooled_places,
    source_kinds,
    value_column,
)
from ._integer_text import model_number
from ._layout import gather, nearest_sources, stated_sources
from ._link_directions import (
    Amount,
    LinkColumn,
    LinkDirections,
    by_sender,
    capacity_pair,
    pair,
    resolved_maps,
)
from ._records import Number, RecordValue, Refusal, Refused
from ._tables import LinkTable, Table
from ._time_facts import link_capacity

_Amount = int | Fraction


def capacity_presence(links: LinkTable, places: PlaceIndex) -> list[Refusal]:
    """Require written capacity on forwarding links and forbid it on holders."""
    forwards = cast(FlagColumn, links.column("forwards")).values
    capacity = links.column("capacity")
    stated = capacity.state == State.STATED
    forbidden = (~forwards & stated).nonzero()[0]
    result = [
        Refusal(
            "rule-refused",
            "A holder writes no capacity. Its capacity is the sum of what it holds",
            (places.place(int(capacity.place[row])),),
            (links.identity(int(row)),),
        )
        for row in forbidden
    ]
    via = links.column("via")
    runs_over = links.relation("runs_over").offsets
    no_carrier = runs_over[1:] == runs_over[:-1]
    for row in map(int, (forwards & stated & (via.state == State.STATED) & no_carrier).nonzero()[0]):
        raw = via.value_at(row)
        if (
            has_capacity(capacity.value_at(row))
            and isinstance(raw, Mapping)
            and raw
            and all(type(value) is int and value == 0 for value in cast(Mapping[str, object], raw).values())
        ):
            result.append(
                Refusal(
                    "rule-refused",
                    "Write at least one positive circuit count or set capacity to zero",
                    (places.place(int(via.place[row])),),
                    (links.identity(row),),
                )
            )
    missing = (forwards & ~stated).nonzero()[0]
    records = cast(NumericColumn, links.column("place")).ints
    by_place: dict[int, list[str]] = {}
    for row in map(int, missing):
        by_place.setdefault(int(records[row]), []).append(links.identity(row))
    return result + [
        Refusal(
            "presence",
            "Write capacity on this forwarding link",
            (places.place(place),),
            tuple(identities),
        )
        for place, identities in by_place.items()
    ]


def has_capacity(value: object) -> bool:
    if isinstance(value, Mapping):
        return any(v != 0 for v in cast(Mapping[str, object], value).values())
    return value != 0


def holder_sum(capacity: NumericColumn, held: Ints, sums: Mapping[int, _Amount]) -> _Amount:
    """Add already resolved child capacities in exact model units."""
    total: _Amount = 0
    for child in map(int, held):
        total += sums[child] if child in sums else model_number(capacity.value_at(child))
    return total


def with_amounts(capacity: NumericColumn, sums: Mapping[int, _Amount]) -> NumericColumn:
    """The column with exact amounts on the given rows."""
    states, kinds, ints = capacity.state.copy(), capacity.path.copy(), capacity.ints.copy()
    codes = (
        capacity.exact.codes.copy()
        if isinstance(capacity.exact, ExactValues)
        else np.full(len(states), -1, dtype=np.int32)
    )
    pool = list(capacity.exact.pool) if isinstance(capacity.exact, ExactValues) else []
    stored = {value: index for index, value in enumerate(pool)}
    for row, value in sums.items():
        states[row] = State.STATED
        if -(2**63) <= value < 2**63 and (isinstance(value, int) or value.denominator == 1):
            kinds[row] = NumberPath.INT64
            ints[row] = int(value)
        else:
            kinds[row] = NumberPath.EXACT
            code = stored.setdefault(value, len(pool))
            if code == len(pool):
                pool.append(value)
            codes[row] = code
    return replace(
        capacity,
        state=immutable(states, np.uint8),
        path=immutable(kinds, np.uint8),
        ints=immutable(ints, np.int64),
        exact=ExactValues(immutable(codes, np.int32), tuple(pool)),
    )


def with_capacities(links: LinkTable, values: Mapping[int, RecordValue]) -> LinkTable:
    """The links with other effective capacities on the given rows. A holder gets no new sum by itself."""
    held = links.effective("capacity")
    column = held.value
    if isinstance(column, NumericColumn):
        changed = with_amounts(column, cast(Mapping[int, _Amount], values))
    else:
        assert isinstance(column, ValueColumn)
        codes, pool = column.codes.copy(), list(column.pool)
        for row, value in values.items():
            codes[row] = len(pool)
            pool.append(value)
        changed = replace(column, codes=immutable(codes, np.int32), pool=tuple(pool))
    bare = links._declaration("capacity", column=False, effective=False)  # pyright: ignore[reportPrivateUsage]
    return cast(
        LinkTable,
        bare._with_fields(  # pyright: ignore[reportPrivateUsage]
            columns={"capacity": changed}, effective={"capacity": replace(held, value=changed)}
        ),
    )


def raised(links: LinkTable, more: Mapping[int, _Amount]) -> LinkTable:
    """The links with these amounts more in each direction. A holder gets no new sum by itself."""
    column = cast(LinkColumn, links.effective("capacity").value)

    def plus(value: RecordValue, amount: _Amount) -> RecordValue:
        if isinstance(value, Mapping):
            return {end: model_number(cast(Number, held)) + amount for end, held in value.items()}
        return model_number(cast(Number, value)) + amount

    return with_capacities(links, {row: plus(column.value_at(row), amount) for row, amount in more.items()})


def with_installed(links: LinkTable, amounts: Mapping[int, _Amount]) -> LinkTable:
    """The links once some have another capacity, one for both directions, and their holders' sums."""
    parents = cast(NumericColumn, links.column("held_by")).ints
    more: dict[int, _Amount] = {}
    for row, amount in amounts.items():
        change = amount - cast(_Amount, link_capacity(links, row))
        while row >= 0:
            more[row] = more.get(row, 0) + change
            row = int(parents[row])
    return raised(links, more)


def effective_capacity(
    links: LinkTable, nodes: Table, members: Table, places: PlaceIndex, refusals: list[Refusal]
) -> Effective:
    capacity = links.column("capacity")
    assert isinstance(capacity, (NumericColumn, ValueColumn))
    forwards = cast(FlagColumn, links.column("forwards")).values
    parents = cast(NumericColumn, links.column("held_by")).ints
    children = (parents >= 0).nonzero()[0]
    children = children[parents[children].argsort(kind="stable")]
    offsets = np.bincount(parents[children], minlength=len(links)).cumsum()
    offsets = np.concatenate((np.zeros(1, dtype=np.int64), offsets))  # pyright: ignore[reportUnknownMemberType]
    stated = capacity.state == State.STATED
    known = stated.copy()
    statements = links._statement_places("capacity", capacity.place)  # pyright: ignore[reportPrivateUsage]
    sums: dict[int, _Amount] = {}
    mapped: dict[int, RecordValue] = {}
    directions = LinkDirections(links, nodes) if isinstance(capacity, ValueColumn) else None
    if isinstance(capacity, ValueColumn):
        assert directions is not None
        mapped = resolved_maps(capacity, "capacity", directions, members, places.place, refusals)
        for row in map(int, np.flatnonzero(stated)):  # pyright: ignore[reportUnknownMemberType]
            if isinstance(capacity.value_at(row), Mapping) and row not in mapped:
                known[row] = False
    sum_places: dict[int, tuple[int, ...]] = {}

    def marks(row: int) -> tuple[int, ...]:
        return sum_places[row] if row in sum_places else tuple(map(int, statements.targets_at(row)))

    # Holding precedes what it holds in table order.
    for row in map(int, (~forwards).nonzero()[0][::-1]):
        held = children[offsets[row] : offsets[row + 1]]
        if not known[held].all():
            continue
        if isinstance(capacity, NumericColumn):
            sums[row] = holder_sum(capacity, held, sums)
        else:
            assert directions is not None
            try:
                mapped[row] = directed_sum(row, held, capacity, mapped, directions, places, statements)
            except Refused as error:
                refusals.extend(error.refusals)
                continue
        sum_places[row] = places.ordered(code for child in map(int, held) for code in marks(child))
        known[row] = True

    if isinstance(capacity, NumericColumn):
        value = with_amounts(capacity, sums) if sums else capacity
    else:
        value = value_column(
            (
                mapped[row] if row in mapped else capacity.value_at(row) if known[row] else None
                for row in range(len(links))
            ),
            capacity.place,
        )
    if sum_places:
        pool = list(statements.pool)
        codes = {bundle: i for i, bundle in enumerate(pool)}
        index = statements.places.astype(np.int64)
        for row, bundle in sum_places.items():
            code = codes.setdefault(bundle, len(pool))
            if code == len(pool):
                pool.append(bundle)
            index[row] = code
        statements = pooled_places(tuple(pool), index, compact=False)
    sources = np.arange(len(links), dtype=np.int64)
    sources[~stated] = -1
    return Effective(
        value,
        immutable(sources, np.int64),
        statements,
        source_kinds("links", stated),
    )


def directed_sum(
    row: int,
    held: Ints,
    capacity: ValueColumn,
    values: Mapping[int, RecordValue],
    directions: LinkDirections,
    places: PlaceIndex,
    statements: Relation,
) -> RecordValue:
    left: Amount = 0
    right: Amount = 0
    has_map = False
    for child in map(int, held):
        raw = values[child] if child in values else capacity.value_at(child)
        a, b = capacity_pair(raw, directions.names(child))
        has_map |= isinstance(raw, Mapping)
        if a != b:
            mark = next(iter(statements.targets_at(child)), capacity.place[child])
            if mark < 0:
                mark = cast(NumericColumn, directions.links.column("place")).ints[child]
            if directions.align(row, child, places.place(int(mark))):
                a, b = b, a
        left += a
        right += b
    return by_sender(directions.names(row), (left, right)) if has_map else cast(RecordValue, left)


def effective_metric(
    links: LinkTable, nodes: Table, members: Table, places: PlaceIndex, refusals: list[Refusal]
) -> Effective:
    metric = cast(ValueColumn, links.column("metric"))
    directions = LinkDirections(links, nodes)
    maps = resolved_maps(metric, "metric", directions, members, places.place, refusals)
    parents = cast(NumericColumn, links.column("held_by")).ints
    sources = nearest_sources(parents, stated_sources(metric.place))
    values: list[RecordValue | None] = []
    for row, source in enumerate(map(int, sources)):
        if source < 0:
            values.append(1)
        elif row == source:
            raw = metric.value_at(row)
            values.append(maps.get(row) if isinstance(raw, Mapping) else raw)
        else:
            parent = int(parents[row])
            raw = values[parent]
            if isinstance(raw, Mapping):
                a, b = pair(raw, directions.names(parent))
                try:
                    if a != b and directions.align(parent, row, places.place(int(metric.place[source]))):
                        a, b = b, a
                except Refused as error:
                    refusals.extend(error.refusals)
                    values.append(None)
                    continue
                raw = by_sender(directions.names(row), (a, b))
            values.append(raw)
    statements = links._statement_places("metric", metric.place)  # pyright: ignore[reportPrivateUsage]
    return Effective(
        value_column(values, gather(metric.place, sources)),
        sources,
        pooled_places(statements.pool, gather(statements.places.astype(np.int64), sources)),
        source_kinds("links", sources >= 0),
    )
