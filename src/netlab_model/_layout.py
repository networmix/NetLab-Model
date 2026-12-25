"""Allocate declaring populations and fill frozen columns."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from fractions import Fraction
from types import MappingProxyType
from typing import cast

import numpy as np
from numpy.typing import NDArray

from ._address_resolution import VariantLookup
from ._addressing import Addresses, Families, LinkAddresses, Pattern, Step, render
from ._columns import (
    AttrBundle,
    Column,
    CoordinateKind,
    Coordinates,
    Effective,
    ExactCoordinates,
    ExactValues,
    FlagColumn,
    Ints,
    NumberPath,
    NumericColumn,
    PackedAttributes,
    PlaceIndex,
    Relation,
    ScalarT,
    State,
    ValueColumn,
    absent_numbers,
    constant,
    flags,
    gather_rows,
    immutable,
    integers,
    pooled_places,
    references,
    value_column,
)
from ._flat import FlatRows
from ._grammar import HOLDS, KINDS, address_order
from ._members import Axis, AxisIndex, MemberSpace, coordinate_key
from ._projections import JoinedPool, Projection, TemplatePool, project
from ._records import (
    Entry,
    Number,
    Place,
    RecordValue,
    Refusal,
    Refused,
    Scalar,
    model_value_key,
    refuse,
)
from ._schema import derived, generic_fields
from ._size import admit, row_limit
from ._tables import LinkTable, Table


def extra_fields(
    fill: RowsFill,
    sizes: Ints,
    order: Ints,
    excluded: Iterable[str] = (),
    *,
    keep_entries: Sequence[str] = (),
) -> dict[str, Column]:
    kind = "links" if fill.kind == "link_members" else fill.kind
    names: set[str] = set()
    for group in fill.groups:
        names.update(group.body)
    names.difference_update(generic_fields())
    names.difference_update(HOLDS.get(kind, ()))
    names.difference_update(excluded)
    names.difference_update(derived(kind))
    return {name: fill.value(name, sizes, order, keep_entries=name in keep_entries) for name in sorted(names)}


def inherit_sources(fill: RowsFill, layout: Layout, field: str) -> Ints:
    source = np.full(fill.size, -1, dtype=np.int64)
    for group in fill.groups:
        entry = group.body.get(field)
        if entry is not None:
            source[group.rows] = np.arange(group.start, group.start + group.size)
        elif group.parent is not None:
            source[group.rows] = source[group.parent.rows].repeat(group.width)
    source = source[layout.order]
    defined = source >= 0
    source[defined] = layout.rank[source[defined]]
    return immutable(source, np.int64)


def nearest_sources(holders: Ints, sources: Ints) -> Ints:
    inherited = sources.copy()
    ancestor = holders.copy()
    pending = (inherited < 0) & (ancestor >= 0)
    while pending.any():
        targets = pending.nonzero()[0]
        resolved = inherited[ancestor[targets]]
        inherited[targets[resolved >= 0]] = resolved[resolved >= 0]
        ancestor[targets] = holders[ancestor[targets]]
        pending = (inherited < 0) & (ancestor >= 0)
    return immutable(inherited, np.int64)


def concat(arrays: Sequence[Ints]) -> Ints:
    if len(arrays) == 1:
        return arrays[0]
    return np.concatenate(arrays) if arrays else np.empty(0, dtype=np.int64)  # pyright: ignore[reportUnknownMemberType]


def rank_rows(ranks: Ints, rows: Ints) -> Ints:
    selected = ranks[rows]
    if (rows < 0).any():
        selected[rows < 0] = -1
    return selected


def union_blocks(arrays: Sequence[Ints], contexts: int, entry: Entry | None = None) -> Ints:
    if not arrays:
        return EMPTY
    if all(part.ndim == 1 or len(part) == 1 for part in arrays):
        joined = concat(tuple(part.ravel() for part in arrays))
        return np.unique(joined[joined >= 0])  # pyright: ignore[reportUnknownMemberType]
    if entry is not None:
        admit(contexts * sum(part.shape[-1] for part in arrays), "selection", entry.place)
    parts: list[Ints] = []
    for part in arrays:
        row = part.reshape(1, -1) if part.ndim == 1 else part
        if len(row) == 1:
            row = np.broadcast_to(row, (contexts, row.shape[1]))  # pyright: ignore[reportUnknownMemberType]
        parts.append(row)
    result = np.concatenate(parts, axis=1)  # pyright: ignore[reportUnknownMemberType]
    result.sort(axis=1)
    result[:, 1:][result[:, 1:] == result[:, :-1]] = -1
    return result


def stated_sources(places: Ints) -> Ints:
    present = places >= 0
    if not present.any():
        return constant(-1, len(places), np.int64)
    return immutable((np.arange(len(places)) + 1) * present - 1, np.int64)


def gather(values: Ints, rows: Ints) -> Ints:
    out = np.full(len(rows), -1, dtype=np.int64)
    chosen = rows >= 0
    out[chosen] = values[rows[chosen]]
    return immutable(out, np.int64)


EMPTY: Ints = immutable([], np.int64)


@dataclass(slots=True, eq=False)
class Population:
    """One declared record, or a family of them, repeated for each member of its holder."""

    name: str
    start: int
    size: int
    width: int
    counted: bool
    parent: Population | None
    entry: Entry
    body: Mapping[str, Entry]
    children: Mapping[str, Population] = field(default_factory=lambda: dict[str, Population]())
    incomplete: bool = False
    space: MemberSpace | None = None
    variants: list[Population] | tuple[()] = ()
    variant_lookup: VariantLookup | None = field(default=None, init=False)
    origin: Entry | None = None
    owner_kind: str = ""
    family_start: int = -1

    @property
    def rows(self) -> slice:
        return slice(self.start, self.start + self.size)

    @property
    def is_leaf(self) -> bool:
        return not any(child.size for child in self.children.values())

    def holders(self) -> Ints:
        if self.parent is None:
            return np.full(self.size, -1, dtype=np.int64)
        return np.arange(self.parent.start, self.parent.start + self.parent.size).repeat(self.width)


@dataclass(frozen=True, slots=True)
class RowBinding:
    axis: Axis
    source: str
    place: Place


def _column_place(group: Population, name: str) -> Place:
    expansion = group.body.get("expand")
    if expansion is not None and isinstance(expansion.value, dict):
        columns = expansion.value.get("vars")
        if columns is not None and isinstance(columns.value, dict) and name in columns.value:
            return columns.value[name].place
    return group.entry.place


def row_bindings(
    writer: Population | None, wanted: set[str], rows: Ints | None = None
) -> dict[str, RowBinding]:
    if not wanted or writer is None or not writer.size:
        return {}
    local = np.arange(writer.size, dtype=np.int64) if rows is None else rows
    chain: list[tuple[Population, Ints]] = []
    owner: Population | None = writer
    while owner is not None:
        chain.append((owner, local % owner.width))
        local = local // owner.width
        owner = owner.parent
    result: dict[str, RowBinding] = {}
    for group, coordinates in reversed(chain):
        if (space := group.space) is not None:
            for column, axis in zip(space.names, space.axes, strict=False):
                if column in wanted:
                    result[column] = RowBinding(
                        axis.take(coordinates), "column", _column_place(group, column)
                    )
            for alias, site in space.alias_places:
                if alias in wanted:
                    result[alias] = RowBinding(
                        space.binding_axis(alias).take(coordinates), "key_number", site
                    )
    return result


def empty_selection_members(group: Population, rows: Ints) -> tuple[str, ...]:
    present = (rows >= 0).any(axis=-1)
    if present.ndim == 0 or len(present) != group.size:
        present = np.asarray(present).reshape(-1).repeat(group.size // max(1, present.size))
    missing = np.flatnonzero(~present)  # pyright: ignore[reportUnknownMemberType]
    path = pattern_of(group)
    return tuple(sorted((render(path, int(row)) for row in missing), key=address_order))


def _check_nested_bindings(group: Population) -> None:
    space, parent = group.space, group.parent
    if space is None or parent is None or not group.size or not (space.names or space.aliases):
        return
    inherited = row_bindings(parent, set(space.names) | set(space.aliases))
    if not inherited:
        return
    local = row_bindings(group, set(inherited), np.arange(group.width, dtype=np.int64))
    conflicts: list[Refusal] = []
    for name in sorted(inherited):
        previous = inherited[name]
        current = local[name]
        if current.source != "key_number" or previous.source != "key_number":
            raise refuse(
                "binding-conflict",
                f"${name} is already bound by a holder",
                previous.place,
                current.place,
                elements=(f"${name}",),
            )
        for context in range(parent.size):
            before = previous.axis.value(context)
            for member in range(group.width):
                after = current.axis.value(member)
                if coordinate_key(before) != coordinate_key(after):
                    address = render(pattern_of(group), context * group.width + member)
                    conflicts.append(
                        Refusal(
                            "binding-conflict",
                            f"{address}: ${name} binds {before!r} and {after!r}",
                            (current.place,),
                            (address,),
                        )
                    )
    if conflicts:
        raise Refused(conflicts)


RelationOrder = Callable[[Population, str, Entry], int | None]


def pattern_of(population: Population | None) -> Pattern:
    path: list[Step] = []
    while population is not None:
        prefix, separator, name = population.name.rpartition("/")
        path.append((name, population.width, population.counted, population.space))
        if separator:
            path.append((prefix, 1, False, None))
        population = population.parent
    return tuple(reversed(path))


@dataclass(frozen=True, slots=True, eq=False)
class Layout:
    order: Ints
    rank: Ints
    addresses: Addresses
    families: Families
    coordinates: Coordinates
    holders: Ints


_EMPTY_CODES = immutable([], np.int32)
_EMPTY_STATES = immutable([], np.uint8)
_EMPTY_REAL = immutable([], np.float64)
_EMPTY_VALUE = ValueColumn(_EMPTY_STATES, EMPTY, _EMPTY_CODES, ())
_EMPTY_NUMERIC = NumericColumn(_EMPTY_STATES, EMPTY, _EMPTY_STATES, EMPTY, _EMPTY_REAL, MappingProxyType({}))
_EMPTY_COORDS = immutable(np.empty((0, 0), np.int64), np.int64)
_EMPTY_COORD_KINDS = immutable(np.empty((0, 0), np.uint8), np.uint8)
_EMPTY_LAYOUT = Layout(
    EMPTY,
    EMPTY,
    Addresses((), _EMPTY_CODES, EMPTY),
    Families((), ()),
    Coordinates(_EMPTY_CODES, _EMPTY_COORDS, _EMPTY_COORD_KINDS, _EMPTY_COORDS, MappingProxyType({}), ()),
    EMPTY,
)


class RowsFill:
    """Lay out the rows of one table from its declarations and fill its columns in address order."""

    def __init__(self, places: PlaceIndex, kind: str) -> None:
        self.kind = kind
        self.places = places
        self.groups: list[Population] = []
        self.size = 0
        self.roots: dict[str, Population] = {}
        self.flat: dict[int, FlatRows] = {}
        self.end_codes: dict[int, int] = {}

    def add_rows(self, entry: FlatRows, parent: Population | None) -> None:
        """Add a run of plain records, each with an address of its own.

        Their values and places stay in the columns that the run shares.
        """
        assert parent is None or parent.size == 1
        self.flat[len(self.groups)] = entry
        members = self.roots if parent is None else parent.children
        assert isinstance(members, dict)
        leaf: Mapping[str, Population] = MappingProxyType({})
        body: Mapping[str, Entry] = MappingProxyType({})
        for name in entry.names:
            group = Population(
                name, self.size, 1, 1, False, parent, entry, body, children=leaf, owner_kind=self.kind
            )
            self._check_size(group)
            self.groups.append(group)
            members[name] = group
            self.size += 1

    def declarations(self) -> Iterator[tuple[int, Population]]:
        """Yield each declaration with its position. A run of plain records comes once."""
        index = 0
        while index < len(self.groups):
            group = self.groups[index]
            yield index, group
            index += len(group.entry.names) if isinstance(group.entry, FlatRows) else 1

    def statement(self, code: int, field: str) -> Entry | None:
        group = self.groups[code]
        rows = group.entry
        if isinstance(rows, FlatRows) and field in rows.keys:
            offset = (
                group.start
                - (self.roots if group.parent is None else group.parent.children)[rows.names[0]].start
            )
            return Entry((), rows.mark(offset, field))
        return group.body.get(field)

    def end_place(self, code: int) -> int:
        if code not in self.end_codes:
            group = self.groups[code]
            rows = group.entry
            if isinstance(rows, FlatRows):
                offset = (
                    group.start
                    - (self.roots if group.parent is None else group.parent.children)[rows.names[0]].start
                )
                mark = self.places.end(rows, offset)
            else:
                mark = self.places.add(group.body["ends"].place)
            self.end_codes[code] = mark
        return self.end_codes[code]

    def _check_size(self, group: Population) -> None:
        if self.size + group.size > row_limit.get():
            groups = [*self.groups, group]
            _refuse_size(self.kind, groups, [group.size for group in groups], ("count", "expand"))

    def add(
        self,
        name: str,
        parent: Population | None,
        width: int,
        counted: bool,
        entry: Entry,
        body: Mapping[str, Entry],
        *,
        space: MemberSpace | None = None,
        origin: Entry | None = None,
    ) -> Population:
        size = width * (parent.size if parent is not None else 1)
        group = Population(
            name,
            self.size,
            size,
            width,
            counted,
            parent,
            entry,
            body,
            space=space,
            origin=origin,
            owner_kind=self.kind,
        )
        self._check_size(group)
        _check_nested_bindings(group)
        self.size += size
        self.groups.append(group)
        children = self.roots if parent is None else parent.children
        if self.kind != "link_members" or parent is None or parent.owner_kind == self.kind:
            assert isinstance(children, dict)
            if existing := children.get(name):
                if not existing.variants:
                    existing.variants = []
                existing.variants.append(group)
                existing.variant_lookup = None
            else:
                children[name] = group
        return group

    def blocks(
        self, values: Sequence[object], sizes: Ints, order: Ints, dtype: type[ScalarT]
    ) -> NDArray[ScalarT]:
        n = len(order)
        if not values:
            return immutable([], dtype)
        if any(isinstance(value, np.ndarray) for value in values):
            parts = [
                np.broadcast_to(np.asarray(value, dtype=dtype), (int(size),))  # pyright: ignore[reportUnknownMemberType]
                for value, size in zip(values, sizes, strict=True)
            ]
            buffer = np.concatenate(parts)  # pyright: ignore[reportUnknownMemberType]
            return immutable(buffer[order], dtype)
        if all(value == values[0] for value in values):
            return constant(values[0], n, dtype)
        return immutable(np.asarray(values, dtype=dtype).repeat(sizes)[order], dtype)

    def layout(self) -> Layout:
        if not self.groups:
            return _EMPTY_LAYOUT
        patterns = tuple(
            ((group.name, 1, False, None),)
            if isinstance(group.entry, FlatRows) and group.parent is None
            else pattern_of(group)
            for group in self.groups
        )
        depth = max(map(len, patterns), default=0)
        arities = [0] * depth
        for path in patterns:
            for level, (_, _, counted, space) in enumerate(path):
                arities[level] = max(arities[level], int(counted) if space is None else len(space.axes))
        offsets = [0]
        for arity in arities:
            offsets.append(offsets[-1] + 1 + arity)
        names = sorted({name for path in patterns for name, _, _, _ in path})
        name_rank = {name: i for i, name in enumerate(names)}
        n = self.size
        keys = np.full((offsets[-1], n), -1, dtype=np.int64)
        parent = np.empty(n, dtype=np.int64)
        local = np.empty(n, dtype=np.int64)
        groups = np.empty(n, dtype=np.int32)
        family = np.empty(n, dtype=np.int32)
        width = max(
            (int(group.counted) if group.space is None else len(group.space.axes) for group in self.groups),
            default=0,
        )
        coordinates = np.zeros((n, width), dtype=np.int64)
        kinds = np.zeros((n, width), dtype=np.uint8)
        coordinate_ranks = np.full((n, width), -1, dtype=np.int64)
        names_pool: dict[str, int] = {}
        exact_pool: dict[int, int] = {}
        encoded_axes: dict[AxisIndex, tuple[Ints, NDArray[np.uint8]]] = {}

        def fill_axis(axis: Axis, rows: Ints, col: int, target: slice) -> None:
            codes = axis.codes[rows]
            if isinstance(axis.values, range):
                coordinate_ranks[target, col] = codes
                coordinates[target, col] = codes + 1
                kinds[target, col] = CoordinateKind.INT64
                return
            assert axis.ranks is not None and axis.index is not None
            coordinate_ranks[target, col] = axis.ranks[codes]
            encoded = encoded_axes.get(axis.index)
            if encoded is None:
                values: list[int] = []
                tags: list[int] = []
                for value in axis.values:
                    if isinstance(value, str):
                        values.append(names_pool.setdefault(value, len(names_pool)))
                        tags.append(CoordinateKind.NAME)
                    elif -(2**63) <= value < 2**63:
                        values.append(value)
                        tags.append(CoordinateKind.INT64)
                    else:
                        values.append(exact_pool.setdefault(value, len(exact_pool)))
                        tags.append(CoordinateKind.EXACT)
                encoded = (np.asarray(values, dtype=np.int64), np.asarray(tags, dtype=np.uint8))
                encoded_axes[axis.index] = encoded
            coordinates[target, col] = encoded[0][codes]
            kinds[target, col] = encoded[1][codes]

        family_ends: list[int] = []
        family_patterns: list[Pattern] = []
        family_starts: dict[tuple[int, int], int] = {}
        family_start = 0
        for code, group in self.declarations():
            path = patterns[code]
            if isinstance(group.entry, FlatRows):
                count = len(group.entry.names)
                span = slice(group.start, group.start + count)
                local[span] = 0
                groups[span] = np.arange(code, code + count)
                family[span] = np.arange(family_start, family_start + count)
                if group.parent is not None:
                    parent[span] = group.parent.start
                    keys[0, span] = name_rank[group.parent.name]
                else:
                    parent[span] = -1
                keys[offsets[len(path) - 1], span] = [name_rank[name] for name in group.entry.names]
                family_ends.extend(range(family_start + 1, family_start + count + 1))
                family_patterns.extend(patterns[code : code + count])
                family_start += count
                continue
            nparents = 1 if group.parent is None else group.parent.size
            key = id(group.parent), id(group.origin or group.entry)
            if key not in family_starts:
                family_starts[key] = family_start
                family_start += nparents
                family_ends.append(family_start)
                family_patterns.append(path)
            group.family_start = family_starts[key]
            if (
                group.parent is None
                and not group.counted
                and group.space is None
                and group.size == 1
                and len(path) == 1
            ):
                pos = group.start
                local[pos] = 0
                groups[pos] = code
                parent[pos] = -1
                family[pos] = group.family_start
                keys[0, pos] = name_rank[path[0][0]]
                continue
            if group.size:
                index = np.arange(group.size)
                local[group.rows] = index
                groups[group.rows] = code
                parent[group.rows] = group.holders()
                family[group.rows] = index // group.width + family_starts[key]
                if group.space is not None:
                    rows = index % group.width
                    for i, axis in enumerate(group.space.axes):
                        fill_axis(axis, rows, i, group.rows)
                elif group.counted:
                    count_index = index % group.width
                    coordinates[group.rows, 0] = count_index + 1
                    kinds[group.rows, 0] = CoordinateKind.INT64
                    coordinate_ranks[group.rows, 0] = count_index
                for i, (name, member_count, counted, space) in reversed(list(enumerate(path))):
                    start = offsets[i]
                    keys[start, group.rows] = name_rank[name]
                    if space is not None:
                        for j, axis in enumerate(space.axes, start=1):
                            keys[start + j, group.rows] = axis.rank_column()[index % member_count]
                    elif counted:
                        keys[start + 1, group.rows] = index % member_count
                    if i:
                        index = index // member_count
        order = np.lexsort(keys[::-1]) if n else np.empty(0, dtype=np.int64)  # pyright: ignore[reportUnknownMemberType]
        rank = np.empty_like(order)
        rank[order] = np.arange(n)
        values = immutable(coordinates[order], np.int64)
        flags = immutable(kinds[order], np.uint8)
        frozen_coordinates = Coordinates(
            immutable(family[order], np.int32),
            values,
            flags,
            immutable(coordinate_ranks[order], np.int64),
            ExactCoordinates(values, flags, tuple(exact_pool)),
            tuple(names_pool),
        )
        holders = np.full(n, -1, dtype=np.int64)
        has_holder = parent[order] >= 0
        if self.kind != "link_members":
            holders[has_holder] = rank[parent[order][has_holder]]
        return Layout(
            order,
            rank,
            Addresses(patterns, immutable(groups[order], np.int32), immutable(local[order], np.int64)),
            Families(tuple(family_patterns), tuple(family_ends)),
            frozen_coordinates,
            immutable(holders, np.int64),
        )

    def sizes(self) -> Ints:
        return np.asarray([group.size for group in self.groups], dtype=np.int64)

    def field_inputs(
        self,
        name: str,
        inherit: bool = False,
    ) -> tuple[list[RecordValue | Projection | None], list[int]]:
        values: list[RecordValue | Projection | None] = []
        places: list[int] = []
        for index, group in self.declarations():
            if isinstance(group.entry, FlatRows):
                if (rows := self.flat.get(index)) is not None:
                    count = len(rows.names)
                    if name in rows.keys:
                        values.extend(rows.lengths if name == "length" else rows.attributes)
                        first = self.places.block(rows, name)
                        places.extend(range(first, first + count))
                    else:
                        values.extend([None] * count)
                        places.extend([-1] * count)
                continue
            current: Population | None = group
            entry = group.body.get(name)
            while inherit and entry is None and current is not None:
                current = current.parent
                if current is not None:
                    entry = current.body.get(name)
            values.append(None if entry is None or not group.size else project(entry, group, name))
            places.append(-1 if entry is None else self.places.add(entry.place))
        return values, places

    def _projected_scalars(self, name: str, value: Projection, place: int) -> tuple[list[Scalar], Ints]:
        site = self.places.place(place)
        if isinstance(value.values, TemplatePool):
            raise refuse("invalid-binding", f"{name} requires a scalar value", site)
        scalars: list[Scalar] = []
        codes, inverse = np.unique(value.codes, return_inverse=True)  # pyright: ignore[reportUnknownMemberType]
        for code in codes:
            slot = int(code)
            item = value.values[slot]
            origin = value.places[slot] if value.places else site
            if not isinstance(item, (str, int, float, bool)):
                raise refuse("invalid-binding", f"{name} requires a scalar value", origin)
            scalars.append(item)
        return scalars, inverse

    def numeric(
        self,
        name: str,
        sizes: Ints,
        order: Ints,
        default: int | None = None,
        *,
        inherit: bool = False,
    ) -> NumericColumn:
        if not self.groups:
            return _EMPTY_NUMERIC
        missing = State.ABSENT
        values, places = self.field_inputs(name, inherit)
        if default is None and all(place < 0 for place in places):
            return absent_numbers(len(order))
        integers: list[object] = []
        floats: list[object] = []
        paths: list[object] = []
        codes: list[object] = []
        states: list[object] = []
        pool: list[int | Fraction] = []

        def parts(value: Number | None) -> tuple[int, int, float, int, int]:
            if value is None:
                return NumberPath.NONE, 0, 0.0, -1, missing
            if isinstance(value, float):
                return NumberPath.BINARY64, 0, value, -1, State.STATED
            if isinstance(value, int) and -(2**63) <= value < 2**63:
                return NumberPath.INT64, value, 0.0, -1, State.STATED
            code = len(pool)
            pool.append(value)
            return NumberPath.EXACT, 0, 0.0, code, State.STATED

        for raw, place in zip(values, places, strict=True):
            if not isinstance(raw, Projection):
                path, integer, binary, exact, state = parts(default if raw is None else cast(Number, raw))
            else:
                options, local_codes = self._projected_scalars(name, raw, place)
                projected: list[tuple[int, int, float, int, int]] = []
                for scalar in options:
                    if isinstance(scalar, bool) or not isinstance(scalar, (int, float)):
                        raise refuse("invalid-binding", f"{name} requires a number", self.places.place(place))
                    projected.append(parts(scalar))
                path = np.asarray([value[0] for value in projected], dtype=np.uint8)[local_codes]
                integer = np.asarray([value[1] for value in projected], dtype=np.int64)[local_codes]
                binary = np.asarray([value[2] for value in projected], dtype=np.float64)[local_codes]
                exact = np.asarray([value[3] for value in projected], dtype=np.int32)[local_codes]
                state = State.STATED
            paths.append(path)
            integers.append(integer)
            floats.append(binary)
            codes.append(exact)
            states.append(state)
        return NumericColumn(
            self.blocks(states, sizes, order, np.uint8),
            self.blocks(places, sizes, order, np.int64),
            self.blocks(paths, sizes, order, np.uint8),
            self.blocks(integers, sizes, order, np.int64),
            self.blocks(floats, sizes, order, np.float64),
            ExactValues(self.blocks(codes, sizes, order, np.int32), tuple(pool))
            if pool
            else MappingProxyType({}),
        )

    def value(
        self,
        name: str,
        sizes: Ints,
        order: Ints,
        *,
        inherit: bool = False,
        keep_entries: bool = False,
        identity: Callable[[RecordValue], object] = model_value_key,
    ) -> ValueColumn:
        if not self.groups:
            return _EMPTY_VALUE
        values, places = self.field_inputs(name, inherit)
        missing = State.ABSENT
        if all(place < 0 for place in places):
            count = len(order)
            empty_codes = constant(-1, count, np.int32)
            return ValueColumn(
                constant(missing, count, np.uint8),
                constant(-1, count, np.int64),
                empty_codes,
                (),
                (empty_codes, ()) if keep_entries else None,
            )
        key = identity
        if self.flat and name == "attrs":
            # Records of a run can share an attribute dictionary, so its key is computed once. The input list
            # keeps the dictionaries alive, and so their ids distinct.
            known: dict[int, object] = {}

            def shared(value: RecordValue) -> object:
                slot = id(value)
                if slot not in known:
                    known[slot] = identity(value)
                return known[slot]

            key = shared
        column = value_column(
            (None if isinstance(value, Projection) else value for value in values), places, identity=key
        )
        if (
            not keep_entries
            and self.flat
            and (sizes == 1).all()
            and not any(isinstance(v, Projection) for v in values)
        ):
            return column.take(order)
        states = [missing if state == State.ABSENT else state for state in column.state.tolist()]
        codes: list[object] = list(column.codes.tolist())
        pools = [column.pool]
        ends = [len(column.pool)]
        for i, value in enumerate(values):
            if isinstance(value, Projection):
                codes[i] = value.codes + ends[-1]
                states[i] = State.STATED
                pools.append(value.values)
                ends.append(ends[-1] + len(value.values))
        entries = None
        if keep_entries:
            statements: list[Entry] = []
            entry_ids: list[int] = []
            for group in self.groups:
                if (statement := group.body.get(name)) is None:
                    entry_ids.append(-1)
                else:
                    entry_ids.append(len(statements))
                    statements.append(statement)
            entries = self.blocks(entry_ids, sizes, order, np.int32), tuple(statements)
        return ValueColumn(
            self.blocks(states, sizes, order, np.uint8),
            self.blocks(places, sizes, order, np.int64),
            self.blocks(codes, sizes, order, np.int32),
            column.pool if len(pools) == 1 else JoinedPool(tuple(pools), tuple(ends)),
            entries,
        )

    def flag(self, name: str, sizes: Ints, order: Ints) -> FlagColumn:
        values, places = self.field_inputs(name)
        written: list[object] = []
        for value, place in zip(values, places, strict=True):
            if isinstance(value, Projection):
                scalars, local_codes = self._projected_scalars(name, value, place)
                if not all(isinstance(scalar, bool) for scalar in scalars):
                    raise refuse("invalid-binding", f"{name} requires a flag", self.places.place(place))
                written.append(np.asarray(scalars, dtype=np.bool_)[local_codes])
            else:
                written.append(value is True)
        return flags(
            self.blocks(written, sizes, order, np.bool_),
            self.blocks(places, sizes, order, np.int64),
        )

    def record_places(self, sizes: Ints, order: Ints) -> Ints:
        marks: list[int] = []
        for index, group in self.declarations():
            if isinstance(group.entry, FlatRows):
                if (rows := self.flat.get(index)) is not None:
                    first = self.places.block(rows, "")
                    marks.extend(range(first, first + len(rows.names)))
            else:
                marks.append(self.places.add(group.entry.place))
        return self.blocks(marks, sizes, order, np.int64)

    def _attrs_places(
        self, entry: Entry, path: tuple[str, ...] = ()
    ) -> Iterator[tuple[tuple[str, ...], int]]:
        if path:
            yield path, self.places.add(entry.place)
        if isinstance(entry.value, dict):
            for key, value in entry.value.items():
                yield from self._attrs_places(value, (*path, key))

    def _statements(
        self, supplemental: dict[str, dict[int, tuple[int, ...]]], entry: Entry, path: str, group: int
    ) -> None:
        if entry.suppliers or entry.others:
            supplemental.setdefault(path, {})[group] = self.places.ordered(
                self.places.add(place)
                for statement in (entry, *entry.others)
                for place in (statement.place, *statement.suppliers)
            )
        if isinstance(entry.value, dict) and entry.agreement is None:
            for key, child in cast(Mapping[object, Entry], entry.value).items():
                if isinstance(key, str):
                    self._statements(supplemental, child, f"{path}.{key}", group)

    def freeze(
        self,
        layout: Layout,
        columns: Mapping[str, Column],
        *,
        effective: Mapping[str, Effective] | None = None,
        relations: Mapping[str, Relation] | None = None,
        wires: tuple[Table, Ints, Ints, Ints] | None = None,
    ) -> Table:
        sizes, order = self.sizes(), layout.order
        places = self.record_places(sizes, order) if wires is None else wires[2]
        addresses: Sequence[str] = layout.addresses
        coordinates = layout.coordinates
        holders = layout.holders
        code = immutable(np.arange(len(order)), np.int32)
        kind = self.kind
        attrs = (
            self.value("attrs", sizes, order)
            if wires is None
            else cast(ValueColumn, wires[0].column("attrs"))
        )

        bundles: dict[tuple[tuple[tuple[str, ...], int], ...], int] = {}
        attr_codes: list[int] = []
        maps: list[AttrBundle] = []
        starts: list[int] = []
        offsets: dict[tuple[str, ...], AttrBundle] = {}

        def ordinary(bundle: tuple[tuple[tuple[str, ...], int], ...]) -> int:
            code = bundles.setdefault(bundle, len(maps))
            if code == len(maps):
                maps.append(MappingProxyType(dict(bundle)))
                starts.append(0)
            return code

        protected = derived("links" if wires is not None else self.kind)
        written: set[str] = set()
        supplemental: dict[str, dict[int, tuple[int, ...]]] = {}

        for index, group in self.declarations():
            if isinstance(group.entry, FlatRows):
                if (rows := self.flat.get(index)) is not None:
                    if not rows.attributes:
                        attr_codes.extend([-1] * len(rows.names))
                    else:
                        mark = self.places.block(rows, "children")
                        for attributes in rows.attributes:
                            if not attributes:
                                attr_codes.append(ordinary(()))
                                continue
                            keys = tuple(attributes)
                            if keys not in offsets:
                                offsets[keys] = MappingProxyType({(k,): i for i, k in enumerate(keys)})
                            attr_codes.append(len(maps))
                            maps.append(offsets[keys])
                            starts.append(mark)
                            mark += len(keys)
                continue
            written.update(protected.intersection(group.body))
            for name, value in group.body.items():
                if name not in HOLDS.get(kind, ()) or value.agreement is not None:
                    self._statements(supplemental, value, name, index)
            if wires is None:
                entry = group.body.get("attrs")
                if entry is None:
                    attr_codes.append(-1)
                else:
                    bundle = tuple(self._attrs_places(entry))
                    attr_codes.append(ordinary(bundle))

        if wires is None:
            attr_place_codes = self.blocks(attr_codes, sizes, order, np.int32)
            attr_bundles = PackedAttributes(tuple(maps), tuple(starts)) if offsets else tuple(maps)
        else:
            members, by_member, _, holders = wires
            kind = "links"
            addresses = LinkAddresses(addresses, by_member)
            values = immutable(coordinates.coord[by_member], np.int64)
            kinds = immutable(coordinates.coord_kind[by_member], np.uint8)
            coordinates = Coordinates(
                immutable(coordinates.family[by_member], np.int32),
                values,
                kinds,
                immutable(coordinates.coord_rank[by_member], np.int64),
                ExactCoordinates(
                    values,
                    kinds,
                    coordinates.exact.pool if isinstance(coordinates.exact, ExactCoordinates) else (),
                ),
                coordinates.pool,
            )
            attrs = attrs.take(by_member)
            attr_place_codes = gather_rows(members._attr_place_codes, by_member)  # pyright: ignore[reportPrivateUsage]
            attr_bundles = members._attr_bundles  # pyright: ignore[reportPrivateUsage]
            code = immutable(by_member, np.int32)

        size = len(places)
        full_columns = {
            **columns,
            "address": ValueColumn(constant(State.STATED, size, np.uint8), places, code, layout.addresses),
            "place": integers(places, places),
            "holder": references(holders, places, kind, addresses),
            "attrs": attrs,
        }
        collisions = {name: self.value(name, sizes, order) for name in sorted(written - {"attrs"})}
        if wires is not None:
            collisions = {name: column.take(wires[1]) for name, column in collisions.items()}
        cls = LinkTable if wires is not None else Table
        agreed_places: dict[str, Relation] = {}
        for name, places_by_group in supplemental.items():
            pool = {places: index for index, places in enumerate(dict.fromkeys(places_by_group.values()))}
            codes = self.blocks(
                [
                    pool[places_by_group[index]] if index in places_by_group else -1
                    for index in range(len(sizes))
                ],
                sizes,
                order,
                np.int64,
            )
            if wires is not None:
                codes = codes[wires[1]]
            agreed_places[name] = pooled_places(tuple(pool), codes)
        table = cls(
            kind,
            addresses,
            layout.families,
            coordinates,
            MappingProxyType(full_columns),
            MappingProxyType(dict(effective or {})),
            MappingProxyType(dict(relations or {})),
            attr_bundles,
            attr_place_codes,
            MappingProxyType(collisions),
            MappingProxyType(agreed_places),
        )
        if effective is None or not agreed_places:
            return table
        updates: dict[str, Effective] = {}
        for name, value in effective.items():
            if name in agreed_places:
                sources = value.source.copy()
                sources[value.source_kind != KINDS.index(kind)] = -1
                updates[name] = replace(value, places=table._include_agreement(name, value.places, sources))  # pyright: ignore[reportPrivateUsage]
        return table._with_fields(effective=updates)  # pyright: ignore[reportPrivateUsage]


def _refuse_size(label: str, groups: Sequence[Population], counts: list[int], keys: tuple[str, ...]) -> None:
    """Name the family that adds the most rows, all its keyed parts together."""
    sizes: Counter[tuple[Population | None, str]] = Counter()
    for group, count in zip(groups, counts, strict=True):
        sizes[group.parent, group.name] += count
    largest = max(groups, key=lambda group: sizes[group.parent, group.name])
    site = next((largest.body[name] for name in keys if name in largest.body), largest.entry)
    path, parent = largest.name, largest.parent
    while parent is not None:
        path, parent = f"{parent.name}/{path}", parent.parent
    admit(sum(counts), f"{label} (largest family {path!r})", site.place, elements=(path,))


def block_relation(
    groups: Sequence[Population],
    operands: Sequence[Ints],
    places: Sequence[int | tuple[int, ...]],
    order: Ints,
    target_kind: str,
    name: str,
) -> Relation:
    """Repeat one declared target roster for each row made by its record."""
    if not groups:
        return Relation(immutable([0], np.int64), EMPTY, _EMPTY_STATES, _EMPTY_CODES, (), target_kind)
    counts = [
        group.size * len(rows) if rows.ndim == 1 else rows.size
        for group, rows in zip(groups, operands, strict=True)
    ]
    if sum(counts) > row_limit.get():
        _refuse_size(f"{groups[0].owner_kind} {name}", groups, counts, (name,))
    n = len(order)
    blocks: list[Ints] = []
    sizes = np.zeros(n, dtype=np.int64)
    for group, targets in zip(groups, operands, strict=True):
        if not targets.size:
            continue
        if targets.ndim == 2:
            valid = targets >= 0
            sizes[group.rows] = valid.sum(axis=1, dtype=np.int64)
            blocks.append(targets[valid])
        else:
            valid = targets[targets >= 0]
            sizes[group.rows] = len(valid)
            blocks.append(np.broadcast_to(valid, (group.size, len(valid))).ravel())  # pyright: ignore[reportUnknownMemberType]
    group_sizes = np.asarray([group.size for group in groups], dtype=np.int64)
    bundles = [place if isinstance(place, tuple) else (place,) if place >= 0 else () for place in places]
    pool: dict[tuple[int, ...], int] = {}
    codes = [pool.setdefault(bundle, len(pool)) for bundle in bundles]
    place_codes = np.asarray(codes, dtype=np.int64).repeat(group_sizes)[order]
    locations = pooled_places(tuple(pool), place_codes)
    positional = np.empty(n + 1, dtype=np.int64)
    offsets = np.empty_like(positional)
    positional[0] = offsets[0] = 0
    sizes.cumsum(out=positional[1:])
    sizes[order].cumsum(out=offsets[1:])
    total = int(offsets[-1])
    if total:
        start = positional[order] - offsets[:-1]
        picks = np.arange(total) + start.repeat(sizes[order])
        targets = np.concatenate(blocks)[picks]  # pyright: ignore[reportUnknownMemberType]
    else:
        targets = np.empty(0, dtype=np.int64)
    return Relation(
        immutable(offsets, np.int64),
        immutable(targets, np.int64),
        locations.state,
        locations.places,
        locations.pool,
        target_kind,
    )
