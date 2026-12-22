"""Coordinate spaces and keyed contributions of declaring records."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from math import prod
from typing import cast

import numpy as np
from numpy.typing import NDArray

from ._arrays import array_views, frozen_array
from ._columns import immutable
from ._grammar import address_text, expansion_coordinate, member_key, value_position
from ._integer_text import decimal_integer, number_repr
from ._records import (
    CountingForm,
    CrossedParameterOverlay,
    Entry,
    FrozenMap,
    IndexTerm,
    ParameterCrossing,
    Place,
    RecordValue,
    Refusal,
    Refused,
    StepIndex,
    compose,
    fields,
    mark_member_agreement,
    model_value_key,
    plain_value,
    refuse,
)
from ._schema import HOLDS, Cells, child_field, kind_cells, mapping, names
from ._schema import field as field_spec
from ._size import admit

IntArray = NDArray[np.int64]
Coordinate = int | str
CoordinateKey = tuple[int, int | str]


def _mark_defining_field(family: Entry, member: Entry, field: str, blueprint: str | None) -> None:
    mark_member_agreement(family, member, field, blueprint)
    if (
        isinstance(family.value, dict)
        and isinstance(member.value, dict)
        and not family.agreement
        and not member.agreement
    ):
        for key, value in member.value.items():
            if prior := family.value.get(key):
                _mark_defining_field(prior, value, field, blueprint)


def _member_value(
    family: Entry, member: Entry, spec: Cells, path: tuple[str, ...], issues: list[Refusal]
) -> Entry:
    if family.agreement == member.agreement == "union":
        return compose(family, member, path, refusals=issues)
    position = value_position(spec, member)
    constructor = position.get("con")
    if (
        constructor in {"Record", "Map", "Free"}
        and position.get("override") != "whole"
        and family.agreement == member.agreement
        and family.agreement not in {"opaque", "whole", "reference", "selection", "written-reference"}
        and family.alternative == member.alternative
        and isinstance(family.value, dict)
        and isinstance(member.value, dict)
    ):
        result = dict(family.value)
        for key, value in member.value.items():
            prior = result.get(key)
            leaf = position if constructor == "Free" else child_field(position, key)
            result[key] = value if prior is None else _member_value(prior, value, leaf, (*path, key), issues)
        return replace(family, value=result)
    if not family.others and model_value_key(plain_value(family)) == model_value_key(plain_value(member)):
        return compose(family, member, path, refusals=issues)
    return member


def _compose_member(
    family: Entry, member: Entry, kind: str, path: tuple[str, ...], issues: list[Refusal]
) -> Entry:
    family_fields, member_fields = fields(family, kind), fields(member, kind)
    result = dict(family_fields)
    producer = kind_cells(kind).get("authority") == "producer"
    for key, value in member_fields.items():
        prior = result.get(key)
        if prior is None:
            result[key] = value
            continue
        step = (*path, key)
        if (
            key in HOLDS.get(kind, ())
            and prior.agreement == value.agreement == "holding"
            and isinstance(prior.value, dict)
            and isinstance(value.value, dict)
        ):
            held = dict(prior.value)
            for name, record in value.value.items():
                before = held.get(name)
                held[name] = (
                    record if before is None else _compose_member(before, record, key, (*step, name), issues)
                )
            result[key] = replace(value, value=held)
            continue
        spec = field_spec(kind, key)
        if spec and not producer and not spec.get("defining"):
            result[key] = _member_value(prior, value, spec, step, issues)
        else:
            blueprint = family_fields.get("blueprint") if key == "params" else None
            name = blueprint.value if blueprint is not None and isinstance(blueprint.value, str) else None
            _mark_defining_field(prior, value, key, name)
            result[key] = compose(prior, value, step, refusals=issues)
    return replace(family, value=result)


def coordinate_key(value: Coordinate) -> CoordinateKey:
    if isinstance(value, int):
        return (0, value) if value >= 0 else (1, number_repr(value))
    text = value
    return (0, decimal_integer(text)) if text.isascii() and text.isdecimal() else (1, text)


@array_views("countable")
@dataclass(frozen=True, slots=True, eq=False)
class AxisIndex:
    keys: tuple[CoordinateKey, ...]
    ranks: dict[CoordinateKey, int]
    numbers: tuple[int, ...]
    consecutive: tuple[int, ...]
    countable: IntArray


@array_views("codes", "ranks")
@dataclass(frozen=True, slots=True, eq=False)
class Axis:
    values: Sequence[Coordinate]
    codes: IntArray
    ranks: IntArray | None
    index: AxisIndex | None = None
    places: tuple[Place, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "codes", frozen_array(self.codes))
        if self.ranks is not None:
            object.__setattr__(self, "ranks", frozen_array(self.ranks))
        if not isinstance(self.values, range) and self.index is None:
            index = _axis_index(self.values)
            object.__setattr__(self, "index", index)
            object.__setattr__(self, "ranks", immutable([index.ranks[key] for key in index.keys], np.int64))

    def rank_column(self) -> IntArray:
        return self.codes if self.ranks is None else immutable(self.ranks[self.codes], np.int64)

    def value(self, local: int) -> Coordinate:
        return self.values[int(self.codes[local])]

    def take(self, rows: IntArray) -> Axis:
        return replace(self, codes=self.codes[rows])


def _counting_codes(codes: IntArray, form: CountingForm | None) -> IntArray:
    if form is None:
        return codes
    if form.size > int(codes.max(initial=-1)):
        return codes if form.cyclic else np.zeros_like(codes)
    return codes % form.size if form.cyclic else codes // form.size


@dataclass(frozen=True, slots=True, eq=False)
class MemberSpace:
    names: tuple[str, ...]
    axes: tuple[Axis, ...]
    aliases: tuple[str, ...] = ()
    alias_places: tuple[tuple[str, Place], ...] = ()
    counting_aliases: tuple[tuple[str, CountingForm], ...] = ()
    count_suppliers: tuple[Place, ...] = ()
    _lookup: CoordinateLookup | None = field(default=None, init=False)
    _axis_rows: Mapping[int, tuple[IntArray, IntArray]] = field(
        default_factory=lambda: FrozenMap({}), init=False
    )

    @property
    def width(self) -> int:
        return len(self.axes[0].codes)

    def take(self, rows: IntArray) -> MemberSpace:
        return replace(self, axes=tuple(axis.take(rows) for axis in self.axes))

    def binding_axis(self, variable: str) -> Axis:
        axis = self.axes[-1]
        for name, form in self.counting_aliases:
            if variable == name:
                codes = _counting_codes(axis.codes, form)
                return Axis(range(1, int(codes.max(initial=-1)) + 2), codes, None)
        return axis

    def coordinate_lookup(self) -> CoordinateLookup:
        lookup = self._lookup
        if lookup is None:
            lookup = CoordinateLookup.make([self])
            object.__setattr__(self, "_lookup", lookup)
        return lookup

    def rows_in_axis(self, at: int, left: int, right: int) -> IntArray:
        cached = self._axis_rows.get(at)
        if cached is None:
            ranks = self.axes[at].rank_column()
            order = ranks.argsort(kind="stable")
            cached = (immutable(ranks[order], np.int64), immutable(order, np.int64))
            object.__setattr__(self, "_axis_rows", FrozenMap({**self._axis_rows, at: cached}))
        ranks, order = cached
        start = int(ranks.searchsorted(left))  # pyright: ignore[reportUnknownMemberType]
        stop = int(ranks.searchsorted(right))  # pyright: ignore[reportUnknownMemberType]
        return order[start:stop]


@array_views("keys", "order")
@dataclass(frozen=True, slots=True, eq=False)
class CoordinateLookup:
    """Search ordered tuples of axis ranks without walking their member rows."""

    keys: NDArray[np.void]
    order: IntArray

    @classmethod
    def make(cls, spaces: Sequence[MemberSpace]) -> CoordinateLookup:
        columns = [
            axes[0].rank_column() if len(axes) == 1 else np.concatenate([axis.rank_column() for axis in axes])  # pyright: ignore[reportUnknownMemberType]
            for axes in zip(*(space.axes for space in spaces), strict=True)
        ]
        keys = np.rec.fromarrays(columns)  # pyright: ignore[reportUnknownMemberType]
        order = keys.argsort(kind="stable")
        return cls(frozen_array(keys[order]), immutable(order, np.int64))

    def rows(self, ranks: tuple[int, ...]) -> IntArray:
        key = np.array(ranks, dtype=self.keys.dtype)
        left = int(self.keys.searchsorted(key, side="left"))  # pyright: ignore[reportUnknownMemberType]
        right = int(self.keys.searchsorted(key, side="right"))  # pyright: ignore[reportUnknownMemberType]
        return self.order[left:right]


def _coordinates(entry: Entry) -> tuple[Coordinate, ...]:
    assert isinstance(entry.value, tuple)
    coordinates: list[Coordinate] = []
    for item in entry.value:
        value = expansion_coordinate(item.value)
        if value is None:
            raise refuse("invalid-expand", f"invalid expansion coordinate {item.value!r}", item.place)
        coordinates.append(value)
    return tuple(coordinates)


def _coordinate_place(column: Entry, row: int) -> Place:
    assert isinstance(column.value, tuple)
    return column.value[row].place


def _axis_index(values: Sequence[Coordinate]) -> AxisIndex:
    keys = tuple(map(coordinate_key, values))
    ordered = sorted(set(keys))
    ranks = {key: i for i, key in enumerate(ordered)}
    numbers = tuple(cast(int, value) for kind, value in ordered if kind == 0)
    return AxisIndex(
        keys,
        FrozenMap(ranks),
        numbers,
        tuple(value - i for i, value in enumerate(numbers)),
        immutable([value for value in numbers if 0 < value < 2**63], np.int64),
    )


def count_axis(size: int) -> Axis:
    return Axis(range(1, size + 1), np.arange(size, dtype=np.int64), None)


def _allowed_count_shapes(position: Mapping[str, object]) -> tuple[str, ...]:
    return names(position["allowed"])


def _expansion(
    entry: Entry, *, count: Entry | None
) -> tuple[tuple[str, ...], list[tuple[Coordinate, ...]], bool]:
    body = fields(entry, "expand")
    bindings = fields(body["vars"], "expand vars")
    names = tuple(bindings)
    if not names:
        raise refuse("invalid-expand", "expand requires at least one coordinate column", entry.place)
    values = [_coordinates(binding) for binding in bindings.values()]
    lengths = [len(column) for column in values]
    mode = body.get("mode")
    zipped = mode is not None and mode.value == "zip"
    if zipped and len(set(lengths)) > 1:
        raise refuse("invalid-expand", "zip columns must have equal lengths", entry.place)
    if count is not None:
        beside = mapping(field_spec("nodes", "count")["beside_expand"])
        forms: set[str] = {"one_column"} if len(names) == 1 else set()
        if zipped:
            forms.add("zip")
        if not forms.intersection(_allowed_count_shapes(beside)):
            raise refuse(
                str(beside["refusal"]),
                "count with multiple expand columns requires zip",
                count.place,
                entry.place,
            )
    if zipped:
        seen_rows: dict[tuple[CoordinateKey, ...], int] = {}
        for second, row in enumerate(zip(*values, strict=True)):
            first = seen_rows.setdefault(tuple(map(coordinate_key, row)), second)
            if first != second:
                first_column = next(iter(bindings.values()))
                raise refuse(
                    "duplicate-member",
                    f"two expansion rows name {number_repr(row)}",
                    _coordinate_place(first_column, first),
                    _coordinate_place(first_column, second),
                    elements=(number_repr(first + 1), number_repr(second + 1)),
                )
    elif all(lengths):
        for i, column in enumerate(values):
            seen: dict[CoordinateKey, int] = {}
            for second, coordinate in enumerate(map(coordinate_key, column)):
                first = seen.setdefault(coordinate, second)
                if first != second:
                    raise refuse(
                        "duplicate-member",
                        f"two expansion values name one coordinate in {names[i]!r}",
                        _coordinate_place(bindings[names[i]], first),
                        _coordinate_place(bindings[names[i]], second),
                        elements=(number_repr(column[first]), number_repr(column[second])),
                    )
    return names, values, zipped


def check_expansion(entry: Entry, *, count: Entry | None, root: bool = False) -> None:
    if any(_has_grouped(statement) for statement in (entry, *entry.others)):
        signature = _written_expansion(entry, root)
        for other in entry.others:
            if signature != _written_expansion(other, root):
                missing = "agreement of different grouped expansions"
                raise refuse("stated-twice", missing, entry.place, other.place, missing_rule=missing)
        return
    shape = _expansion(entry, count=count)
    _agree_expansion(entry, shape, count=count)


def _has_grouped(entry: Entry) -> bool:
    return any(
        isinstance(column.value, dict)
        for column in fields(fields(entry, "expand")["vars"], "columns").values()
    )


def _root_selection(entry: Entry) -> RecordValue:
    if entry.address is not None and isinstance(entry.value, str):
        return entry.value.removeprefix("/")
    if isinstance(entry.value, dict):
        return {name: _root_selection(value) for name, value in entry.value.items()}
    if isinstance(entry.value, tuple):
        return tuple(_root_selection(value) for value in entry.value)
    return plain_value(entry)


def _written_expansion(entry: Entry, root: bool) -> object:
    body = fields(entry, "expand")
    mode = body.get("mode")
    return (
        "cartesian" if mode is None else mode.value,
        tuple(
            (name, model_value_key(_root_selection(column) if root else plain_value(column)))
            for name, column in fields(body["vars"], "columns").items()
        ),
    )


def _agree_expansion(
    entry: Entry, shape: tuple[tuple[str, ...], list[tuple[Coordinate, ...]], bool], *, count: Entry | None
) -> None:
    counted = count is not None
    key = _expansion_key(*shape, counted=counted) if entry.others else None
    for other in entry.others:
        shape = _expansion(other, count=count)
        if key != _expansion_key(*shape, counted=counted):
            raise refuse("stated-twice", "expansion declarations disagree", entry.place, other.place)


def _expand(name: str, entry: Entry, count: int | None, written_count: Entry | None) -> MemberSpace:
    shape = _expansion(entry, count=written_count)
    _agree_expansion(entry, shape, count=written_count)
    names, values, zipped = shape
    columns = fields(fields(entry, "expand")["vars"], "expand vars")
    places = [
        tuple(_coordinate_place(column, offset) for offset in range(len(values[i])))
        for i, column in enumerate(columns.values())
    ]
    lengths = [len(column) for column in values]
    size = lengths[0] if zipped else prod(lengths)
    sites = (entry.place,) if written_count is None else (entry.place, written_count.place)
    # An empty expansion still allocates its count, and a zero count its expansion.
    admit(max(size, 1) * (count or 1), f"family {name!r} expansion", *sites, elements=(name,))
    if zipped:
        rows = np.arange(size, dtype=np.int64)
        axes = tuple(
            Axis(column, rows, None, places=sites) for column, sites in zip(values, places, strict=True)
        )
    else:
        axes_parts: list[Axis] = []
        order = np.arange(size, dtype=np.int64)
        for i, column in enumerate(values):
            index = order // prod(lengths[i + 1 :]) % lengths[i] if size else order
            axes_parts.append(Axis(column, index, None, places=places[i]))
        axes = tuple(axes_parts)
    if count is not None:
        size = len(axes[0].codes)
        copies = np.tile(np.arange(count, dtype=np.int64), size)  # pyright: ignore[reportUnknownMemberType]
        axes = (
            *tuple(replace(axis, codes=axis.codes.repeat(count)) for axis in axes),
            Axis(range(1, count + 1), copies, None),
        )
    return MemberSpace(names, axes, count_suppliers=() if written_count is None else written_count.suppliers)


def _expansion_key(
    names: tuple[str, ...], columns: list[tuple[Coordinate, ...]], zipped: bool, *, counted: bool
) -> object:
    axes = [sorted(set(column), key=coordinate_key) for column in columns]
    if zipped:
        rows = sorted(zip(*columns, strict=True), key=lambda row: tuple(map(coordinate_key, row)))
        if len(rows) != prod(map(len, axes)) or (counted and len(axes) > 1):
            return names, "zip", tuple(rows)
    return names, "product", tuple(tuple(axis) for axis in axes)


def counting_coordinates(
    index: StepIndex, count: int | None, expanded: bool, entry: Entry, suppliers: tuple[Place, ...] = ()
) -> tuple[CountingForm, range] | None:
    if not isinstance(index, tuple):
        return None
    form = next((term for term in index if isinstance(term, CountingForm)), None)
    if form is None:
        return None
    text = address_text((False, (("", (form,)),)))
    if count is None:
        raise refuse("name-does-not-resolve", f"{text} requires a counted family", entry.place, *suppliers)
    if expanded:
        raise refuse(
            "missing-rule",
            "name the members by their coordinates; a counting form needs a family made by `count` alone",
            entry.place,
            *suppliers,
            missing_rule="counting over a family with a column and a count",
        )
    if len(index) != 1:
        raise refuse("index-arity", f"expected 1 index, got {len(index)}", entry.place, *suppliers)
    if not form.cyclic and count % form.size:
        raise refuse(
            "invalid-index",
            f"{text}: group size {form.size} does not divide count {count}",
            entry.place,
            *suppliers,
        )
    limit = min(form.size, count) if form.cyclic else count // form.size
    if isinstance(form.ordinal, int) and not 1 <= form.ordinal <= limit:
        raise refuse("name-does-not-resolve", f"counting form {text} does not occur", entry.place, *suppliers)
    return form, form.coordinates(count)


def counting_index(
    space: MemberSpace, index: StepIndex, entry: Entry
) -> tuple[Axis, range, CountingForm] | None:
    axis = space.axes[-1]
    width = len(axis.values) if isinstance(axis.values, range) else None
    result = counting_coordinates(index, width, bool(space.names), entry, space.count_suppliers)
    if result is None:
        return None
    form, coordinates = result
    return axis, coordinates, form


def axis_bounds(axis: Axis, term: IndexTerm, place: Entry, *, strict: bool = True) -> tuple[int, int]:
    assert not isinstance(term, CountingForm)
    if isinstance(term, str) and term.startswith("$"):
        raise refuse("unbound-variable", f"unbound coordinate {term}", place.place)
    lower, upper = term if isinstance(term, tuple) else (term, term)
    missing = None
    if isinstance(axis.values, range):
        if isinstance(lower, int) and isinstance(upper, int) and lower in axis.values:
            if upper in axis.values:
                return lower - 1, upper
            missing = axis.values.stop
        else:
            missing = lower
        left = right = 0
    else:
        lookup = axis.index
        assert lookup is not None
        if isinstance(term, tuple):
            left = bisect_left(lookup.numbers, term[0])
            right = bisect_right(lookup.numbers, term[1])
            if right - left != term[1] - term[0] + 1:
                end = bisect_right(lookup.consecutive, term[0] - left, left, right)
                missing = term[0] + end - left
        else:
            left = lookup.ranks.get(coordinate_key(term), -1)
            if left >= 0:
                return left, left + 1
            missing = term
            right = left
    if strict and missing is not None:
        named = missing if isinstance(missing, str) else number_repr(missing)
        raise refuse(
            "name-does-not-resolve", f"coordinate {named} does not resolve", place.place, elements=(named,)
        )
    return left, right


def axis_match(axis: Axis, term: IndexTerm, place: Entry, *, strict: bool = True) -> NDArray[np.bool_]:
    if term == "*":
        return np.ones(len(axis.codes), dtype=np.bool_)
    left, right = axis_bounds(axis, term, place, strict=strict)
    ranks = axis.rank_column()
    return (left <= ranks) & (ranks < right)


def scalar_ranks(space: MemberSpace, index: StepIndex, entry: Entry) -> tuple[int, ...] | None:
    terms = (index,) if isinstance(index, int) else index
    if terms is None or any(
        isinstance(term, (tuple, CountingForm))
        or term == "*"
        or (isinstance(term, str) and term.startswith("$"))
        for term in terms
    ):
        return None
    if len(terms) != len(space.axes):
        raise refuse("index-arity", f"expected {len(space.axes)} indices, got {len(terms)}", entry.place)
    return tuple(axis_bounds(axis, term, entry)[0] for axis, term in zip(space.axes, terms, strict=True))


def _index_bounds(
    space: MemberSpace, terms: tuple[IndexTerm, ...], entry: Entry, *, binding: bool
) -> dict[int, tuple[int, int]]:
    if len(terms) != len(space.axes):
        raise refuse("index-arity", f"expected {len(space.axes)} indices, got {len(terms)}", entry.place)
    return {
        at: axis_bounds(axis, term, entry)
        for at, (axis, term) in enumerate(zip(space.axes, terms, strict=True))
        if term != "*"
        and not (binding and isinstance(term, str) and term.startswith("$") and not space.names)
    }


def index_rows(space: MemberSpace, index: StepIndex, entry: Entry, *, binding: bool = False) -> IntArray:
    if (counting := counting_index(space, index, entry)) is not None:
        axis, coordinates, form = counting
        if isinstance(form.ordinal, str) and not binding:
            raise refuse("unbound-variable", f"unbound counting ordinal {form.ordinal}", entry.place)
        if len(axis.codes) == len(axis.values):
            if len(coordinates) <= 1:
                return np.asarray([member - 1 for member in coordinates], dtype=np.int64)
            return np.arange(coordinates.start - 1, coordinates.stop - 1, coordinates.step, dtype=np.int64)
        return index_mask(space, index, entry).nonzero()[0]
    ranks = scalar_ranks(space, index, entry)
    if ranks is None:
        if index is None:
            return np.arange(space.width, dtype=np.int64)
        terms = (index,) if isinstance(index, int) else index
        bounds = _index_bounds(space, terms, entry, binding=binding)
        if not bounds:
            return np.arange(space.width, dtype=np.int64)
        slices = {at: space.rows_in_axis(at, left, right) for at, (left, right) in bounds.items()}
        smallest = min(slices, key=lambda at: len(slices[at]))
        rows = slices[smallest]
        for at, (left, right) in bounds.items():
            if at != smallest:
                axis = space.axes[at]
                codes = axis.codes[rows]
                selected = codes if axis.ranks is None else axis.ranks[codes]
                rows = rows[(left <= selected) & (selected < right)]
        return np.sort(rows)  # pyright: ignore[reportUnknownMemberType]
    axis = space.axes[0]
    if len(ranks) == 1 and isinstance(axis.values, range) and space.width == len(axis.values):
        return np.asarray(ranks, dtype=np.int64)
    return space.coordinate_lookup().rows(ranks)


def index_mask(
    space: MemberSpace, index: StepIndex, entry: Entry, *, binding: bool = False
) -> NDArray[np.bool_]:
    if (counting := counting_index(space, index, entry)) is not None:
        axis, coordinates, _ = counting
        members = axis.codes + 1
        if len(coordinates) <= 1:
            return members == coordinates[0] if coordinates else np.zeros(len(members), dtype=np.bool_)
        return (
            (coordinates.start <= members)
            & (members < coordinates.stop)
            & ((members - coordinates.start) % coordinates.step == 0)
        )
    terms = (index,) if isinstance(index, int) else index
    result = np.ones(space.width, dtype=np.bool_)
    if terms is None:
        return result
    if len(terms) != len(space.axes):
        raise refuse("index-arity", f"expected {len(space.axes)} indices, got {len(terms)}", entry.place)
    for axis, term in zip(space.axes, terms, strict=True):
        if binding and isinstance(term, str) and term.startswith("$") and not space.names:
            continue
        result &= axis_match(axis, term, entry)
    return result


@dataclass(frozen=True, slots=True)
class Batch:
    name: str
    body: Entry
    width: int
    counted: bool
    space: MemberSpace | None
    family: Entry


@dataclass(frozen=True, slots=True)
class MemberPartition(Entry):
    """A composed member body with its separate, already partitioned coordinate space."""

    batch: Batch = field(kw_only=True)
    partition: int = field(kw_only=True)

    @classmethod
    def prepare(cls, batch: Batch, partition: int) -> MemberPartition:
        body = batch.body
        return cls(
            body.value,
            body.place,
            body.address,
            body.ends,
            body.others,
            body.agreement,
            batch=batch,
            partition=partition,
            suppliers=body.suppliers,
        )

    def step(self) -> tuple[str, StepIndex]:
        space = self.batch.space
        if space is None and self.batch.counted and self.batch.width:
            return self.batch.name, ((1, self.batch.width),)
        if space is None or not self.batch.width:
            return self.batch.name, None
        # Retain axes that are fixed throughout this partition. Variable axes
        # remain patterns and the partition identifies the exact holder at runtime.
        indices: list[IndexTerm] = []
        for axis in space.axes:
            codes = axis.codes
            if (codes == codes[0]).all():
                indices.append(axis.value(0))
            elif (
                isinstance(axis.values, range)
                and axis.values.step == 1
                and (codes[1:] == codes[:-1] + 1).all()
            ):
                indices.append((axis.values[int(codes[0])], axis.values[int(codes[-1])]))
            else:
                indices.append("*")
        return self.batch.name, tuple(indices)


@dataclass(frozen=True, slots=True)
class PendingFamily(Entry):
    """A grouped shape whose keyed declarations wait for its actual coordinates."""

    name: str = field(kw_only=True)
    record: Entry = field(kw_only=True)
    keyed: tuple[tuple[str, Entry], ...] = field(kw_only=True)
    instance: tuple[str, Place] | None = field(kw_only=True)
    inside: tuple[tuple[str, tuple[str, ...]], ...] = field(kw_only=True)


@dataclass(frozen=True, slots=True)
class ScopedOverlay(Entry):
    """A concrete holder path and the identities of its prepared ancestors."""

    partitions: tuple[int, ...] = field(kw_only=True)


def _overlay_partitions(
    name: str,
    original: Entry,
    space: MemberSpace,
    extras: Sequence[tuple[StepIndex, Entry]],
    refusals: list[Refusal],
    *,
    kind: str | None = None,
) -> Iterator[tuple[IntArray, Entry, tuple[tuple[str, Place, CountingForm | None], ...]]]:
    # A parameter step can contribute several narrower keyed writes. Check
    # its written axes against the whole family once before routing those writes.
    checks = dict.fromkeys(
        (crossing.index, crossing.place)
        for _, overlay in extras
        if isinstance(overlay, CrossedParameterOverlay)
        for crossing in overlay.crossings
        if crossing.index is not None
    )
    failures = len(refusals)
    for index, place in checks:
        terms = (index,) if isinstance(index, int) else index
        # Only literal coordinates can be checked before the keyed write resolves its bindings.
        terms = tuple("*" if isinstance(term, str) and term.startswith("$") else term for term in terms)
        try:
            probe = Entry({}, place)
            if counting_index(space, terms, probe) is None:
                _index_bounds(space, terms, probe, binding=False)
        except Refused as error:
            refusals.extend(error.refusals)
    if len(refusals) != failures:
        return

    contributors: list[tuple[Entry, tuple[tuple[str, CountingForm | None], ...]]] = []
    indexes: list[IntArray] = []
    codes: list[IntArray] = []
    matched: set[StepIndex] = set()
    unmatched: set[ParameterCrossing] = set()
    for terms, overlay in extras:
        try:
            variables = (
                tuple(
                    (stem[1:], term if isinstance(term, CountingForm) else None)
                    for term in terms
                    if isinstance(stem := term.ordinal if isinstance(term, CountingForm) else term, str)
                    and stem.startswith("$")
                )
                if isinstance(terms, tuple)
                else ()
            )
            if any(form is None for _, form in variables) and space.names:
                raise refuse(
                    "binding-not-allowed", "a keyed expanded member cannot bind a new variable", overlay.place
                )
            rows = index_rows(space, terms, overlay, binding=True)
            if not len(rows):
                if isinstance(overlay, CrossedParameterOverlay) and overlay.optional:
                    unmatched.update(overlay.crossings)
                    continue
                raise refuse("selection-finds-nothing", f"no member of {name!r} matches", overlay.place)
            matched.add(terms)
            codes.append(np.full(len(rows), len(contributors), dtype=np.int64))
            indexes.append(rows)
            contributors.append((overlay, variables))
        except Refused as error:
            refusals.extend(error.refusals)
    for crossing in unmatched:
        if matched.isdisjoint(crossing.alternatives):
            refusals.append(
                Refusal("selection-finds-nothing", f"no member of {name!r} matches", (crossing.place,))
            )
    if not indexes:
        yield np.arange(space.width), original, ()
        return
    members = np.concatenate(indexes)  # pyright: ignore[reportUnknownMemberType]
    order = members.argsort(kind="stable")
    covered_by = np.concatenate(codes)[order]  # pyright: ignore[reportUnknownMemberType]
    sizes = np.bincount(members, minlength=space.width)
    starts = sizes.cumsum() - sizes
    untouched = (sizes == 0).nonzero()[0]
    if len(untouched):
        yield untouched, original, ()
    for width in np.unique(sizes[sizes > 0]):  # pyright: ignore[reportUnknownMemberType]
        rows = (sizes == width).nonzero()[0]
        signatures, inverse = np.unique(  # pyright: ignore[reportUnknownMemberType]
            covered_by[starts[rows, None] + np.arange(int(width))],
            axis=0,
            return_inverse=True,
        )
        grouped = inverse.argsort(kind="stable")
        limits = np.r_[0, np.bincount(inverse).cumsum()]  # pyright: ignore[reportUnknownMemberType]
        for i, signature in enumerate(signatures):
            affected = rows[grouped[limits[i] : limits[i + 1]]]
            merged = original
            aliases: dict[str, tuple[Place, CountingForm | None]] = {}
            issues: list[Refusal] = []
            own: Entry | None = None
            crossed: list[Entry] = []
            for code in signature:
                statement, variables = contributors[int(code)]
                if kind is None:
                    merged = compose(merged, statement, (name,), refusals=issues)
                elif isinstance(statement, CrossedParameterOverlay):
                    crossed.append(statement)
                else:
                    own = statement if own is None else compose(own, statement, (name,), refusals=issues)
                for variable, form in variables:
                    prior = aliases.get(variable)
                    if prior is not None and prior[1] != form:
                        member_codes = space.axes[-1].codes[affected]
                        old = _counting_codes(member_codes, prior[1])
                        new = _counting_codes(member_codes, form)
                        if (old != new).any():
                            refusals.append(
                                Refusal(
                                    "binding-conflict",
                                    f"${variable} has two bindings",
                                    (prior[0], statement.place),
                                )
                            )
                    aliases[variable] = (statement.place, form)
            if own is not None and kind is not None:
                merged = _compose_member(merged, own, kind, (name,), issues)
            for parameter in crossed:
                merged = compose(merged, parameter, (name,), refusals=issues)
            if issues:
                for row in affected:
                    address = name + "".join(
                        f"[{axis.value(int(row))}]"
                        if isinstance(axis.value(int(row)), str)
                        else f"[{number_repr(axis.value(int(row)))}]"
                        for axis in space.axes
                    )
                    refusals.extend(replace(issue, elements=(address,)) for issue in issues)
            yield affected, merged, tuple((name, site, form) for name, (site, form) in aliases.items())


def _overlay_space(
    space: MemberSpace, rows: IntArray, aliases: tuple[tuple[str, Place, CountingForm | None], ...]
) -> MemberSpace:
    sites = dict(space.alias_places)
    forms = dict(space.counting_aliases)
    for name, site, form in aliases:
        sites[name] = site
        if form is not None:
            forms[name] = form
        else:
            forms.pop(name, None)
    return replace(
        space.take(rows),
        aliases=tuple(sites),
        alias_places=tuple(sites.items()),
        counting_aliases=tuple(forms.items()),
    )


def batches(records: Mapping[str, Entry], refusals: list[Refusal], kind: str) -> Iterator[Batch]:
    keyed: dict[str, list[tuple[StepIndex, Entry]]] = {}
    prepared: set[str] = set()
    indexed = [
        (family, index, value)
        for name, value in records.items()
        if not isinstance(value, MemberPartition)
        if (index := (parsed := member_key(name, value))[1]) is not None
        for family in (parsed[0],)
    ]
    if indexed:
        prepared = {entry.batch.name for entry in records.values() if isinstance(entry, MemberPartition)}
        for family, index, value in indexed:
            if family not in records and family not in prepared:
                refusals.append(
                    Refusal(
                        "name-does-not-resolve",
                        f"unknown member family {family!r}",
                        (value.place,),
                        (family,),
                    )
                )
            else:
                keyed.setdefault(family, []).append((index, value))

    by_partition: dict[int, list[tuple[StepIndex, Entry]]] = {}
    if keyed:
        # Keys left beside prepared partitions are concrete scopes added by
        # evaluation. Route them to the matching coordinate partition once.
        owners = {
            (
                entry.batch.name,
                tuple(coordinate_key(axis.value(row)) for axis in entry.batch.space.axes),
            ): entry.partition
            for entry in records.values()
            if isinstance(entry, MemberPartition)
            and entry.batch.name in keyed
            and entry.batch.space is not None
            for row in range(entry.batch.width)
        }
        counted = {
            entry.batch.name: entry
            for entry in records.values()
            if isinstance(entry, MemberPartition)
            and entry.batch.name in keyed
            and entry.batch.space is None
            and entry.batch.counted
        }
        for name, overlays in keyed.items():
            if name not in prepared:
                continue
            for index, statement in overlays:
                coords = (index,) if isinstance(index, int) else index or ()
                if all(
                    isinstance(coord, (str, int)) and coord != "*" and not str(coord).startswith("$")
                    for coord in coords
                ):
                    visible = tuple(coordinate_key(cast(Coordinate, coord)) for coord in coords)
                    partition = owners.get((name, visible))
                    implicit = counted.get(name)
                    if (
                        partition is None
                        and implicit is not None
                        and len(visible) == 1
                        and visible[0][0] == 0
                        and 1 <= cast(int, visible[0][1]) <= implicit.batch.width
                    ):
                        partition = implicit.partition
                    if partition is not None:
                        by_partition.setdefault(partition, []).append((index, statement))
                        continue
                refusals.append(
                    Refusal("name-does-not-resolve", f"no member of {name!r} matches", (statement.place,))
                )

    for name, original in records.items():
        if isinstance(original, MemberPartition):
            batch = original.batch
            if overlays := by_partition.get(original.partition):
                space = (
                    batch.space if batch.space is not None else MemberSpace((), (count_axis(batch.width),))
                )
                for rows, body, aliases in _overlay_partitions(
                    batch.name, original, space, overlays, refusals
                ):
                    selected = _overlay_space(space, rows, aliases)
                    yield replace(batch, body=body, width=len(rows), space=selected)
            else:
                yield replace(batch, body=original)
            continue
        if member_key(name, original)[1] is not None:
            continue
        try:
            body = fields(original, name)
            written = body.get("count")
            count = cast(int, written.value) if written is not None and written.value != "required" else None
            expand = body.get("expand")
            extras = keyed.get(name)
            suppliers = () if written is None else written.suppliers
            if expand is None and not extras and not suppliers:
                yield Batch(
                    name, original, count if count is not None else 1, written is not None, None, original
                )
                continue
            if expand is None:
                if count is None:
                    assert extras
                    raise refuse(
                        "name-does-not-resolve", f"{name!r} declares no indexed members", extras[0][1].place
                    )
                assert written is not None
                admit(count, f"family {name!r}", written.place, elements=(name,))
                space = MemberSpace((), (count_axis(count),), count_suppliers=suppliers)
            else:
                space = _expand(name, expand, count, written)
            partitions = _overlay_partitions(name, original, space, extras or (), refusals, kind=kind)
            for rows, entry, aliases in partitions:
                coordinates = _overlay_space(space, rows, aliases)
                yield Batch(name, entry, len(rows), True, coordinates, original)
        except Refused as error:
            refusals.extend(error.refusals)
