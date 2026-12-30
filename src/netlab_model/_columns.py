"""Immutable columns, relations and provenance storage."""

from __future__ import annotations

from array import array
from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from enum import IntEnum
from fractions import Fraction
from operator import index
from types import MappingProxyType
from typing import Any, ClassVar, SupportsIndex, TypeVar, cast

import numpy as np
from numpy.typing import NDArray

from ._arrays import array_views, frozen_array
from ._flat import FlatRows
from ._grammar import KINDS
from ._integer_text import model_number
from ._records import Entry, Index, Number, Place, RecordValue, model_value_key, owned_value, place_order

ScalarT = TypeVar("ScalarT", bound=np.generic)


RowsLike = Sequence[SupportsIndex] | NDArray[np.integer[Any]]


Ints = NDArray[np.int64]


def _within(rows: object, count: int, label: str) -> Ints | None:
    """An integer array of row numbers below `count` as it is; None when its entries need a check."""
    if not isinstance(rows, np.ndarray):
        return None
    array = cast(NDArray[np.generic], rows)
    if array.ndim != 1:
        raise ValueError(f"{label}: give row numbers in one dimension, not an array of shape {array.shape}")
    if array.dtype.kind not in "iu":
        return None
    picked = cast(Ints, array)
    return picked if not len(picked) or (0 <= int(picked.min()) and int(picked.max()) < count) else None


def take_positions(rows: object, count: int) -> NDArray[np.intp]:
    """Check the row numbers given to a gather, as `row_positions` does, and return them as indices.

    The indices are platform-wide integers, so arithmetic on them cannot wrap as a narrow type would.
    """
    picked = _within(rows, count, "take")
    return np.asarray(row_positions(rows, count, "take") if picked is None else picked, dtype=np.intp)


def row_positions(rows: object, count: int, label: str) -> list[int]:
    """Check the row numbers given to a read: whole numbers below `count`, in the caller's order."""
    if (picked := _within(rows, count, label)) is not None:
        return cast(list[int], picked.tolist())
    if not isinstance(rows, np.ndarray) and (
        isinstance(rows, (str, bytes, Set, Mapping)) or not isinstance(rows, Iterable)
    ):
        raise ValueError(f"{label}: give row numbers as an ordered sequence, not {rows!r}")
    positions: list[int] = []
    for i, row in enumerate(cast(Iterable[object], rows)):
        try:
            if isinstance(row, (bool, np.bool_)) or not isinstance(row, SupportsIndex):
                raise TypeError
            number = index(row)
        except TypeError:
            raise ValueError(f"{label}: position {i} holds {row!r}, not a row number") from None
        if not 0 <= number < count:
            raise ValueError(f"{label}: position {i} holds row {number}; the table has {count} rows")
        positions.append(number)
    return positions


def immutable(values: object, dtype: type[ScalarT]) -> NDArray[ScalarT]:
    return frozen_array(np.asarray(values, dtype=dtype))


class State(IntEnum):
    """Whether a cell of a column has a value."""

    ABSENT = 0
    STATED = 1


def effective_states(stated: NDArray[np.bool_]) -> NDArray[np.uint8]:
    """Return the state of each cell from a mask: stated where it is true, absent elsewhere."""
    return immutable(stated, np.uint8)


class NumberPath(IntEnum):
    """How a number is stored: as a 64-bit integer, a binary64 float or an exact number."""

    NONE = 0
    INT64 = 1
    BINARY64 = 2
    EXACT = 3


class CoordinateKind(IntEnum):
    """How an index of a member is stored: as a 64-bit integer, an exact integer or a name."""

    NONE = 0
    INT64 = 1
    EXACT = 2
    NAME = 3


@dataclass(frozen=True, slots=True)
class Absent:
    pass


_StoredPath = tuple[str | int | float | tuple[int], ...]


@dataclass(frozen=True, slots=True)
class _PathRun:
    start: int
    stop: int
    prefix: tuple[str, ...]
    names: tuple[str, ...]
    suffixes: tuple[_StoredPath, ...]
    skipped: int


def _path_at(paths: Sequence[_StoredPath], runs: Sequence[_PathRun], code: int) -> _StoredPath:
    index = bisect_right(runs, code, key=lambda run: run.start)
    if not index:
        return paths[code]
    run = runs[index - 1]
    if code >= run.stop:
        return paths[code - run.skipped]
    row, field = divmod(code - run.start, len(run.suffixes))
    return (*run.prefix, run.names[row], *run.suffixes[field])


@dataclass(frozen=True, slots=True)
class PackedPaths:
    """The key paths of places. A run of records shares one vector of names between its columns."""

    direct: tuple[_StoredPath, ...]
    runs: tuple[_PathRun, ...]

    def __len__(self) -> int:
        return len(self.direct) + self.runs[-1].skipped

    def __getitem__(self, code: int) -> _StoredPath:
        return _path_at(self.direct, self.runs, code)

    def __iter__(self) -> Iterator[_StoredPath]:
        start = 0
        for run in self.runs:
            stop = run.stop - run.skipped
            yield from self.direct[start:stop]
            for name in run.names:
                for suffix in run.suffixes:
                    yield (*run.prefix, name, *suffix)
            start = stop
        yield from self.direct[start:]


AttrBundle = Mapping[tuple[str, ...], int]


@dataclass(frozen=True, slots=True)
class PackedAttributes:
    """The place of each attribute by row. Rows with the same keys share a map of offsets."""

    maps: tuple[AttrBundle, ...]
    starts: tuple[int, ...]

    def __len__(self) -> int:
        return len(self.starts)

    def __getitem__(self, code: int) -> AttrBundle:
        first = self.starts[code]
        bundle = self.maps[code]
        return MappingProxyType({key: first + offset for key, offset in bundle.items()}) if first else bundle

    def __iter__(self) -> Iterator[AttrBundle]:
        return (self[i] for i in range(len(self)))

    def marks(self, path: tuple[str, ...]) -> Ints:
        return np.asarray(
            [
                first + offset if (offset := bundle.get(path)) is not None else -1
                for first, bundle in zip(self.starts, self.maps, strict=True)
            ],
            dtype=np.int64,
        )


@dataclass(frozen=True, slots=True)
class PlaceTable:
    sources: tuple[str, ...]
    source: NDArray[np.int32]
    line: NDArray[np.int64]
    column: NDArray[np.int64]
    paths: tuple[_StoredPath, ...] | PackedPaths

    def __getitem__(self, index: int) -> Place:
        if not 0 <= index < len(self.source):
            raise IndexError(index)
        path = tuple(Index(step[0]) if isinstance(step, tuple) else step for step in self.paths[index])
        return Place(
            self.sources[int(self.source[index])], int(self.line[index]), int(self.column[index]), path
        )

    def select(self, ids: RowsLike) -> tuple[Place, ...]:
        rows = take_positions(ids, len(self.source))
        sources: list[int] = self.source[rows].tolist()
        lines, columns = self.line[rows].tolist(), self.column[rows].tolist()
        return tuple(
            Place(
                self.sources[source],
                line,
                column,
                tuple(Index(step[0]) if isinstance(step, tuple) else step for step in self.paths[int(row)]),
            )
            for row, source, line, column in zip(rows, sources, lines, columns, strict=True)
        )


class PlaceIndex:
    def __init__(self, sources: Sequence[str]) -> None:
        self._sources = tuple(dict.fromkeys(sources))
        self._source_ids = {source: i for i, source in enumerate(self._sources)}
        self._indices: dict[Place, int] = {}
        self._paths: list[_StoredPath] = []
        self._runs: list[_PathRun] = []
        self._source = array("i")
        self._line = array("q")
        self._column = array("q")
        self._blocks: dict[tuple[int, str], int] = {}
        self._ends: dict[int, dict[int, int]] = {}

    def add(self, place: Place) -> int:
        code = self._indices.setdefault(place, len(self._source))
        if code == len(self._source):
            self._source.append(self._source_ids[place.source])
            self._line.append(place.line)
            self._column.append(place.column)
            self._paths.append(
                tuple((step.position,) if isinstance(step, Index) else step for step in place.key_path)
            )
        return code

    def end(self, rows: FlatRows, offset: int) -> int:
        """Return the place of the ends of one record in a run, adding it on first use.

        A record can ask for it again after its table changes its layout.
        """
        marks = self._ends.get(id(rows))
        if marks is None:
            marks = self._ends[id(rows)] = {}
        code = marks.setdefault(offset, len(self._source))
        if code == len(self._source):
            self._source.append(self._source_ids[rows.place.source])
            self._line.append(rows.place.line)
            self._column.append(rows.columns["ends"][offset] if rows.columns else 0)
            self._paths.append((*cast(tuple[str, ...], rows.place.key_path[:-1]), rows.names[offset], "ends"))
        return code

    def block(self, rows: FlatRows, field: str) -> int:
        """Reserve the places of one column of a run without building a Place for each. Return the first."""
        first = self._blocks.setdefault((id(rows), field), len(self._source))
        if first != len(self._source):
            return first
        prefix = rows.place.key_path[:-1]
        assert all(isinstance(step, str) for step in prefix)
        stem = cast(tuple[str, ...], prefix)
        if field == "children":
            start = len(self._paths)
            self._paths.extend(
                (*stem, name, "attrs", key)
                for name, attrs in zip(rows.names, rows.attributes, strict=True)
                for key in attrs
            )
            count = len(self._paths) - start
        else:
            suffixes: tuple[_StoredPath, ...]
            if field == "operands":
                suffixes = (("ends", (0,)), ("ends", (1,)))
            else:
                suffixes = ((field,),) if field else ((),)
            count = len(rows.names) * len(suffixes)
            stop = first + count
            self._runs.append(_PathRun(first, stop, stem, rows.names, suffixes, stop - len(self._paths)))
        self._source.extend(array("i", [self._source_ids[rows.place.source]]) * count)
        self._line.extend(array("q", [rows.place.line]) * count)
        if rows.columns is None:
            self._column.extend(array("q", [0]) * count)
        elif field == "operands":
            for a, b in zip(rows.columns["a"], rows.columns["b"], strict=True):
                self._column.append(a)
                self._column.append(b)
        elif count:
            self._column.extend(rows.columns[field])
        return first

    def place(self, code: int) -> Place:
        path = tuple(
            Index(step[0]) if isinstance(step, tuple) else step
            for step in _path_at(self._paths, self._runs, code)
        )
        return Place(self._sources[self._source[code]], self._line[code], self._column[code], path)

    def ordered(self, codes: Iterable[int], *, by_path: bool = False) -> tuple[int, ...]:
        if by_path:

            def key(code: int) -> tuple[int, tuple[tuple[int, int | float | str], ...], int, int]:
                source, line, column, path = place_order(self.place(code), self._source_ids)
                return source, path, line, column

            return tuple(sorted(set(codes), key=key))
        return tuple(sorted(set(codes), key=lambda code: place_order(self.place(code), self._source_ids)))

    def freeze(self) -> PlaceTable:
        return PlaceTable(
            self._sources,
            immutable(self._source, np.int32),
            immutable(self._line, np.int64),
            immutable(self._column, np.int64),
            PackedPaths(tuple(self._paths), tuple(self._runs)) if self._runs else tuple(self._paths),
        )


@array_views("state", "place")
@dataclass(frozen=True, slots=True, eq=False)
class Column:
    """A field of a table, with a state and a source place for each row."""

    state: NDArray[np.uint8]
    place: NDArray[np.int64]

    def value_at(self, row: int) -> object:
        """Return the stored value, or raise ValueError if the cell is not stated."""
        self._require_stated(row)
        raise NotImplementedError

    def _require_stated(self, row: int) -> None:
        state = self.state[row]
        if state != State.STATED:
            name = State.ABSENT.name if state == State.ABSENT else str(state)
            raise ValueError(f"row {row} has no stored value (state {name})")

    def decode(self, rows: RowsLike) -> list[object]:
        """Decode the requested rows, including absent cells."""
        result: list[object] = []
        for row in row_positions(rows, len(self.state), "decode"):
            state = self.state[row]
            if state == State.STATED:
                result.append(self.value_at(row))
            else:
                result.append(Absent())
        return result


@array_views("path", "ints", "floats")
@dataclass(frozen=True, slots=True, eq=False)
class NumericColumn(Column):
    """A column of numbers, each kept exactly as `path` says."""

    path: NDArray[np.uint8]
    ints: NDArray[np.int64]
    floats: NDArray[np.float64]
    exact: Mapping[int, int | Fraction]
    kind: ClassVar[str] = "number"

    def value_at(self, row: int) -> Number:
        self._require_stated(row)
        path = self.path[row]
        if path == NumberPath.INT64:
            return int(self.ints[row])
        if path == NumberPath.BINARY64:
            return float(self.floats[row])
        return self.exact[row]

    def values(self) -> Iterator[Number]:
        """Iterate numeric values of an entirely known column."""
        return (self.value_at(row) for row in range(len(self.path)))

    def take(self, rows: RowsLike) -> NumericColumn:
        """Return a numeric column for the requested rows in order."""
        rows = take_positions(rows, len(self.state))
        exact: Mapping[int, int | Fraction]
        if isinstance(self.exact, ExactValues):
            exact = ExactValues(gather_rows(self.exact.codes, rows), self.exact.pool)
        else:
            exact = MappingProxyType({})
        return NumericColumn(
            gather_rows(self.state, rows),
            gather_rows(self.place, rows),
            gather_rows(self.path, rows),
            gather_rows(self.ints, rows),
            gather_rows(self.floats, rows),
            exact,
        )


@array_views("codes")
@dataclass(frozen=True, slots=True, eq=False)
class ExactValues(Mapping[int, int | Fraction]):
    codes: NDArray[np.int32]
    pool: tuple[int | Fraction, ...]

    def __getitem__(self, row: int) -> int | Fraction:
        if 0 <= row < len(self.codes) and (code := int(self.codes[row])) >= 0:
            return self.pool[code]
        raise KeyError(row)

    def __iter__(self) -> Iterator[int]:
        return iter((self.codes >= 0).nonzero()[0].tolist())

    def __len__(self) -> int:
        return int((self.codes >= 0).sum())


def gather_rows(values: NDArray[ScalarT], rows: Ints) -> NDArray[ScalarT]:
    if len(values) and values.strides[0] == 0:
        return constant(values[0], len(rows), values.dtype.type)
    return immutable(values[rows], values.dtype.type)


def constant(value: object, size: int, dtype: type[ScalarT]) -> NDArray[ScalarT]:
    return np.broadcast_to(immutable([value], dtype), (size,))  # pyright: ignore[reportUnknownMemberType]


def integers(values: Ints, places: Ints) -> NumericColumn:
    size = len(places)
    return NumericColumn(
        constant(State.STATED, size, np.uint8),
        places,
        constant(NumberPath.INT64, size, np.uint8),
        values,
        constant(0, size, np.float64),
        MappingProxyType({}),
    )


def numbers(values: Sequence[Number], places: Ints) -> NumericColumn:
    """Pack a column of stated numbers. A fraction, or an integer outside int64, stays exact."""
    size = len(places)
    paths = np.full(size, NumberPath.INT64, dtype=np.uint8)
    ints = np.zeros(size, dtype=np.int64)
    floats = np.zeros(size, dtype=np.float64)
    codes = np.full(size, -1, dtype=np.int32)
    pool: list[int | Fraction] = []
    for row, value in enumerate(values):
        if isinstance(value, float):
            paths[row] = NumberPath.BINARY64
            floats[row] = value
        elif isinstance(value, int) and -(2**63) <= value < 2**63:
            ints[row] = value
        else:
            paths[row] = NumberPath.EXACT
            codes[row] = len(pool)
            pool.append(value)
    return NumericColumn(
        constant(State.STATED, size, np.uint8),
        places,
        immutable(paths, np.uint8),
        immutable(ints, np.int64),
        immutable(floats, np.float64),
        ExactValues(immutable(codes, np.int32), tuple(pool)) if pool else MappingProxyType({}),
    )


@array_views("codes", "entries")
@dataclass(frozen=True, slots=True, eq=False)
class ValueColumn(Column):
    """A column of written values such as texts, lists and maps."""

    codes: NDArray[np.int32]
    pool: Sequence[RecordValue]
    entries: tuple[NDArray[np.int32], tuple[Entry, ...]] | None = None
    entry_places: Mapping[Place, int] | None = None
    kind: ClassVar[str] = "value"

    def value_at(self, row: int) -> RecordValue:
        self._require_stated(row)
        return self.pool[int(self.codes[row])]

    def values(self) -> Iterator[RecordValue]:
        """Iterate values of an entirely stated column."""
        return (self.value_at(row) for row in range(len(self.codes)))

    def take(self, rows: RowsLike) -> ValueColumn:
        """Return a value column for the requested rows in order."""
        rows = take_positions(rows, len(self.state))
        entries = self.entries
        return ValueColumn(
            gather_rows(self.state, rows),
            gather_rows(self.place, rows),
            gather_rows(self.codes, rows),
            self.pool,
            None if entries is None else (gather_rows(entries[0], rows), entries[1]),
            self.entry_places,
        )

    def leaf_place(self, entry: Entry, path: Sequence[str]) -> int:
        """Return the place ID for a declared leaf, or -1 if the path is absent."""
        assert self.entry_places is not None
        for key in path:
            if not isinstance(entry.value, dict) or key not in entry.value:
                return -1
            entry = entry.value[key]
        return self.entry_places[entry.place]


def entry_places(
    entries: Iterable[Entry],
    places: PlaceIndex,
    prior: Mapping[Place, int] | None = None,
    *,
    nested: bool = False,
) -> Mapping[Place, int]:
    marks = {} if prior is None else dict(prior)
    add_entry_places(marks, entries, places, nested=nested)
    return MappingProxyType(marks)


def add_entry_places(
    marks: dict[Place, int], entries: Iterable[Entry], places: PlaceIndex, *, nested: bool = False
) -> None:
    """Record the place of each entry and of the entries inside it."""

    def visit(entry: Entry) -> None:
        marks[entry.place] = places.add(entry.place)
        if isinstance(entry.value, dict):
            for child in entry.value.values():
                visit(child)

    for entry in entries:
        if nested and isinstance(entry.value, dict):
            for child in entry.value.values():
                visit(child)
        else:
            visit(entry)


@array_views("first", "second")
@dataclass(frozen=True, slots=True, eq=False)
class PhysicalEndsColumn(Column):
    first: Ints
    second: Ints
    addresses: Sequence[str]
    kind: ClassVar[str] = "value"

    def value_at(self, row: int) -> tuple[str | Absent, str | Absent]:
        self._require_stated(row)
        a, b = int(self.first[row]), int(self.second[row])
        return (
            self.addresses[a] if a >= 0 else Absent(),
            self.addresses[b] if b >= 0 else Absent(),
        )


@array_views("values")
@dataclass(frozen=True, slots=True, eq=False)
class FlagColumn(Column):
    """A column of true and false."""

    values: NDArray[np.bool_]
    statements: Relation | None = None
    kind: ClassVar[str] = "flag"

    def value_at(self, row: int) -> bool:
        self._require_stated(row)
        return bool(self.values[row])

    def take(self, rows: RowsLike) -> FlagColumn:
        """Return a flag column for the requested rows in order."""
        rows = take_positions(rows, len(self.state))
        return FlagColumn(
            gather_rows(self.state, rows),
            gather_rows(self.place, rows),
            gather_rows(self.values, rows),
            None if self.statements is None else self.statements.take(rows),
        )


@array_views("targets")
@dataclass(frozen=True, slots=True, eq=False)
class ReferenceColumn(Column):
    """A column of references, as rows of the table `target_kind`."""

    targets: NDArray[np.int64]
    target_kind: str
    _target_addresses: Sequence[str]
    kind: ClassVar[str] = "reference"

    def value_at(self, row: int) -> str:
        self._require_stated(row)
        return self._target_addresses[int(self.targets[row])]

    @property
    def target_addresses(self) -> Sequence[str]:
        """Return the target table's addresses in row order."""
        return self._target_addresses


@array_views("offsets", "state", "places")
@dataclass(frozen=True, slots=True, eq=False, init=False)
class Relation:
    """A column with several rows of the table `target_kind` in each row."""

    offsets: Ints
    state: NDArray[np.uint8]
    places: NDArray[np.int32]
    pool: tuple[tuple[int, ...], ...]
    target_kind: str
    _targets: Ints | None = field(repr=False)
    _packed: tuple[Ints, Ints] | None = field(repr=False)

    def __init__(
        self,
        offsets: Ints,
        targets: Ints | None,
        state: NDArray[np.uint8],
        places: NDArray[np.int32],
        pool: tuple[tuple[int, ...], ...],
        target_kind: str,
        *,
        packed: tuple[Ints, Ints] | None = None,
    ) -> None:
        object.__setattr__(self, "offsets", offsets)
        object.__setattr__(self, "state", state)
        object.__setattr__(self, "places", places)
        object.__setattr__(self, "pool", pool)
        object.__setattr__(self, "target_kind", target_kind)
        object.__setattr__(self, "_targets", targets)
        object.__setattr__(self, "_packed", packed)

    @property
    def targets(self) -> Ints:
        """Return the target rows of all source rows, one source after another."""
        targets = self._targets
        if targets is None:
            assert self._packed is not None
            values, starts = self._packed
            # Rows can share a bundle of targets. It is repeated only here, for the flat view.
            sizes = self.offsets[1:] - self.offsets[:-1]
            picks = np.arange(int(self.offsets[-1])) + (starts[self.places] - self.offsets[:-1]).repeat(sizes)
            targets = immutable(values[picks], np.int64)
            object.__setattr__(self, "_targets", targets)
        return targets.view()

    def targets_at(self, row: int) -> NDArray[np.int64]:
        """Return the target rows of one source row."""
        if self._packed is not None:
            values, starts = self._packed
            code = int(self.places[row])
            return values[int(starts[code]) : int(starts[code + 1])] if code >= 0 else values[:0]
        return self.targets[int(self.offsets[row]) : int(self.offsets[row + 1])]

    def take(self, rows: RowsLike) -> Relation:
        """Return a relation for the requested source rows in order."""
        picked = take_positions(rows, len(self.offsets) - 1)
        lengths = self.offsets[picked + 1] - self.offsets[picked]
        offsets = np.empty(len(picked) + 1, dtype=np.int64)
        offsets[0] = 0
        lengths.cumsum(out=offsets[1:])
        targets = None
        if self._packed is None:
            local = np.arange(int(offsets[-1])) - offsets[:-1].repeat(lengths)
            index = self.offsets[picked].repeat(lengths) + local
            targets = immutable(self.targets[index], np.int64)
        return Relation(
            immutable(offsets, np.int64),
            targets,
            immutable(self.state[picked], np.uint8),
            immutable(self.places[picked], np.int32),
            self.pool,
            self.target_kind,
            packed=self._packed,
        )


def relation(
    rows: Iterable[Iterable[int] | NDArray[np.int64]],
    place_sets: Sequence[tuple[int, ...] | None],
    target_kind: str,
) -> Relation:
    offsets = [0]
    targets: list[int] = []
    pool: dict[tuple[int, ...], int] = {}
    codes: list[int] = []
    for items, places in zip(rows, place_sets, strict=True):
        targets.extend(int(item) for item in items)
        offsets.append(len(targets))
        codes.append(-1 if places is None else pool.setdefault(places, len(pool)))
    return Relation(
        immutable(offsets, np.int64),
        immutable(targets, np.int64),
        immutable([State.ABSENT if code < 0 else State.STATED for code in codes], np.uint8),
        immutable(codes, np.int32),
        tuple(pool),
        target_kind,
    )


@array_views("source", "source_kind")
@dataclass(frozen=True, slots=True, eq=False)
class Effective:
    """The value in force for each row, with the row and the kind of the element that supplied it."""

    value: Column
    source: NDArray[np.int64]
    places: Relation
    source_kind: NDArray[np.int32]


def absent_numbers(size: int) -> NumericColumn:
    return NumericColumn(
        constant(State.ABSENT, size, np.uint8),
        constant(-1, size, np.int64),
        constant(NumberPath.NONE, size, np.uint8),
        constant(0, size, np.int64),
        constant(0, size, np.float64),
        MappingProxyType({}),
    )


@dataclass(frozen=True, slots=True)
class Family:
    """The members of one record: the pattern of their addresses and the names of their index columns."""

    pattern: str
    arity: int
    columns: tuple[str, ...]


@array_views("family", "coord", "coord_kind", "coord_rank")
@dataclass(frozen=True, slots=True, eq=False)
class Coordinates:
    """The family of each row of a table and its indices within that family."""

    family: NDArray[np.int32]
    coord: NDArray[np.int64]
    coord_kind: NDArray[np.uint8]
    coord_rank: NDArray[np.int64]
    exact: Mapping[tuple[int, int], int]
    pool: tuple[str, ...]


@array_views("codes", "kinds")
@dataclass(frozen=True, slots=True, eq=False)
class ExactCoordinates(Mapping[tuple[int, int], int]):
    codes: Ints
    kinds: NDArray[np.uint8]
    pool: tuple[int, ...]

    def __getitem__(self, key: tuple[int, int]) -> int:
        if self.kinds[key] != CoordinateKind.EXACT:
            raise KeyError(key)
        return self.pool[int(self.codes[key])]

    def __iter__(self) -> Iterator[tuple[int, int]]:
        rows, axes = cast(tuple[Ints, Ints], (self.kinds == CoordinateKind.EXACT).nonzero())
        return iter(zip(cast(list[int], rows.tolist()), cast(list[int], axes.tolist()), strict=True))

    def __len__(self) -> int:
        return int((self.kinds == CoordinateKind.EXACT).sum())


def value_column(
    values: Iterable[RecordValue | None],
    place_ids: Sequence[int] | Ints,
    *,
    identity: Callable[[RecordValue], object] = model_value_key,
) -> ValueColumn:
    pool: list[RecordValue] = []
    indices: dict[object, int] = {}
    codes: list[int] = []
    for value in values:
        if value is None:
            codes.append(-1)
        else:
            code = indices.setdefault(identity(value), len(pool))
            if code == len(pool):
                pool.append(owned_value(value))
            codes.append(code)
    return ValueColumn(
        immutable([State.ABSENT if code < 0 else State.STATED for code in codes], np.uint8),
        immutable(place_ids, np.int64),
        immutable(codes, np.int32),
        tuple(pool),
    )


def flags(values: NDArray[np.bool_], places: Ints, *, derived: bool = False) -> FlagColumn:
    state = constant(State.STATED, len(places), np.uint8) if derived else immutable(places >= 0, np.uint8)
    return FlagColumn(state, places, values)


def references(
    values: Ints,
    places: Ints,
    kind: str,
    addresses: Sequence[str],
) -> ReferenceColumn:
    stated = values >= 0
    if stated.all():
        state = constant(State.STATED, len(values), np.uint8)
    elif stated.any():
        codes = np.full(len(values), State.ABSENT, dtype=np.uint8)
        codes[stated] = State.STATED
        state = immutable(codes, np.uint8)
        places = immutable((places + 1) * stated - 1, np.int64)
    else:
        state = constant(State.ABSENT, len(values), np.uint8)
        places = constant(-1, len(values), np.int64)
    return ReferenceColumn(
        state,
        places,
        values,
        kind,
        addresses,
    )


def source_kinds(kind: str, known: NDArray[np.bool_]) -> NDArray[np.int32]:
    kind_code = KINDS.index(kind)
    if not known.any():
        return constant(-1, len(known), np.int32)
    return immutable((kind_code + 1) * known - 1, np.int32)


def place_relation(places: Ints) -> Relation:
    known = places >= 0
    if not known.any():
        return Relation(
            constant(0, len(places) + 1, np.int64),
            immutable([], np.int64),
            constant(State.ABSENT, len(places), np.uint8),
            constant(-1, len(places), np.int32),
            (),
            "places",
        )
    offsets = np.empty(len(places) + 1, dtype=np.int64)
    offsets[0] = 0
    known.cumsum(out=offsets[1:])
    targets = places[known]
    distinct, indices = np.unique(targets, return_inverse=True)  # pyright: ignore[reportUnknownMemberType]
    codes = np.full(len(places), -1, dtype=np.int32)
    codes[known] = indices
    return Relation(
        immutable(offsets, np.int64),
        immutable(targets, np.int64),
        immutable(known, np.uint8),
        immutable(codes, np.int32),
        tuple(zip(distinct.tolist())),
        "places",
    )


def pooled_places(bundles: Sequence[tuple[int, ...]], codes: Ints, *, compact: bool = False) -> Relation:
    # The final zero-length bundle handles rows without a source (code -1).
    lengths = np.asarray([*(len(bundle) for bundle in bundles), 0], dtype=np.int64)
    sizes = lengths[codes]
    starts = lengths.cumsum() - lengths
    offsets = np.empty(len(codes) + 1, dtype=np.int64)
    offsets[0] = 0
    sizes.cumsum(out=offsets[1:])
    values = immutable([place for bundle in bundles for place in bundle], np.int64)
    packed = None
    targets = None
    if compact and int(offsets[-1]) > len(values):
        packed = values, immutable(starts, np.int64)
    else:
        picks = np.arange(int(offsets[-1])) + (starts[codes] - offsets[:-1]).repeat(sizes)
        targets = immutable(values[picks], np.int64)
    present = sizes > 0
    return Relation(
        immutable(offsets, np.int64),
        targets,
        immutable(present, np.uint8),
        immutable(np.where(present, codes, -1), np.int32),  # pyright: ignore[reportUnknownMemberType]
        tuple(bundles),
        "places",
        packed=packed,
    )


def mean_scale(written: NumericColumn | ValueColumn) -> NumericColumn:
    """Read the constant part of each scale. A mean series is multiplied when time is known."""
    if isinstance(written, NumericColumn):
        return written
    values: list[Number] = []
    for row, state in enumerate(written.state):
        value = written.value_at(row) if state == State.STATED else 1
        mean = value.get("mean", 1) if isinstance(value, Mapping) else value
        values.append(1 if isinstance(mean, Mapping) else cast(Number, mean))
    return replace(numbers(values, written.place), state=written.state)


def demand_scale(
    scale: NumericColumn | ValueColumn, holders: Ints, written_places: Relation | None = None
) -> Effective:
    """Multiply the scales of a demand and all its holding sets exactly, a drawn scale by its mean."""
    written = mean_scale(scale)
    size = len(holders)
    stated = written.state == State.STATED
    state = constant(State.STATED, size, np.uint8)
    if not stated.any():
        path = constant(NumberPath.INT64, size, np.uint8)
        factors = replace(written, ints=constant(1, size, np.int64), state=state, path=path)
        return Effective(
            factors, written.place, place_relation(written.place), source_kinds("demands", stated)
        )

    products: dict[int, tuple[int | Fraction, tuple[int, ...]]] = {-1: (1, ())}
    indices: dict[int | Fraction, int] = {}
    codes: list[int] = []
    provenance: list[tuple[int, ...] | None] = []
    sources: list[int] = []
    for row in range(size):
        pending: list[int] = []
        parent = row
        while parent not in products:
            pending.append(parent)
            parent = int(holders[parent])
        product, parts = products[parent]
        for item in reversed(pending):
            if stated[item]:
                product *= model_number(written.value_at(item))
                parts = (*parts, item)
            products[item] = product, parts
        codes.append(indices.setdefault(product, len(indices)))
        if written_places is None:
            provenance.append(tuple(int(written.place[part]) for part in parts) if parts else None)
        else:
            provenance.append(
                tuple(
                    dict.fromkeys(int(place) for part in parts for place in written_places.targets_at(part))
                )
                if parts
                else None
            )
        sources.append(parts[0] if len(parts) == 1 else -1)
    single = immutable(sources, np.int64)
    places = immutable(np.where(single >= 0, written.place[np.maximum(single, 0)], -1), np.int64)  # pyright: ignore[reportUnknownMemberType]
    factors = replace(
        written,
        state=state,
        place=places,
        path=constant(NumberPath.EXACT, size, np.uint8),
        exact=ExactValues(immutable(codes, np.int32), tuple(indices)),
    )
    return Effective(
        factors,
        single,
        relation((places or () for places in provenance), provenance, "places"),
        source_kinds("demands", single >= 0),
    )
