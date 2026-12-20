"""Check the shapes and row references of an assembled stored model."""

from collections.abc import Callable, Mapping
from dataclasses import fields
from typing import Any, cast

import numpy as np
from numpy.typing import NDArray

from ._columns import (
    Absent,
    Column,
    Coordinates,
    Effective,
    ExactCoordinates,
    ExactValues,
    FlagColumn,
    NumericColumn,
    PhysicalEndsColumn,
    PlaceTable,
    ReferenceColumn,
    Relation,
    State,
    ValueColumn,
)
from ._grammar import unbound_unit_refusal
from ._model import Model, Stated, Units
from ._records import RecordValue
from ._statements import first_empty_demand_selection
from ._tables import Table

_Array = NDArray[Any]
_At = Callable[[int, str], None]


class InvalidStoredForm(ValueError):
    """A failed stored-form check with a diagnostic for the modeller."""


def _rows(value: object, size: int, *, dimensions: int = 1) -> None:
    if not isinstance(value, np.ndarray):
        raise InvalidStoredForm("expected a row array")
    array = cast(_Array, value)
    if array.ndim != dimensions or len(array) != size:
        raise InvalidStoredForm(
            f"row array has shape {array.shape}, expected {size} rows in {dimensions} dimensions"
        )


def _limits(array: _Array) -> tuple[int, int]:
    if array.size == 0:
        return 0, -1
    if array.strides == (0,):
        value = int(array[0])
        return value, value
    return int(array.min()), int(array.max())


def _indices(array: _Array, size: int, *, missing: int = 0) -> int:
    if array.ndim != 1 or array.dtype.kind not in "iu":
        raise InvalidStoredForm("expected a one-dimensional array of integer indices")
    low, high = _limits(array)
    if low < missing or high >= size:
        raise InvalidStoredForm(
            f"indices range from {low} to {high}, expected indices from {missing} to {size - 1}"
        )
    return low


def _offsets(offsets: _Array, size: int) -> None:
    if offsets.ndim != 1 or offsets.dtype.kind not in "iu" or not len(offsets):
        raise InvalidStoredForm("expected a nonempty one-dimensional array of integer offsets")
    if offsets[0] != 0 or int(offsets[-1]) != size:
        raise InvalidStoredForm(
            f"offsets start at {offsets[0]} and end at {offsets[-1]}, expected 0 and {size}"
        )
    if offsets.strides != (0,) and (offsets[1:] < offsets[:-1]).any():
        raise InvalidStoredForm("offsets decrease")


def _check_table(table: Table, at: Callable[[str], None], place_count: int) -> None:
    at("_addresses")
    size = len(table)
    for name, expected in (
        ("_columns", Column),
        ("_written_collisions", Column),
        ("_effective", Effective),
        ("_relations", Relation),
        ("_agreed_places", Relation),
    ):
        at(name)
        records = cast(Mapping[str, object], getattr(table, name))
        for label, record in records.items():
            if not isinstance(record, expected):
                raise InvalidStoredForm(f"{label!r} must contain a {expected.__name__}")
            state = record.value.state if isinstance(record, Effective) else record.state
            _rows(state, size)
            # These columns expose provenance IDs as numeric values as well as places.
            if isinstance(record, NumericColumn) and label in {"place", "record_place"}:
                _rows(record.ints, size)
                _indices(record.ints, place_count)

    at("coordinates")
    coordinates: object = getattr(table, "coordinates")
    if not isinstance(coordinates, Coordinates):
        raise InvalidStoredForm("table must contain coordinates")
    _rows(coordinates.family, size)
    at("_attr_place_codes")
    _rows(table._attr_place_codes, size)  # pyright: ignore[reportPrivateUsage]
    bundles = table._attr_bundles  # pyright: ignore[reportPrivateUsage]
    _indices(table._attr_place_codes, len(bundles), missing=-1)  # pyright: ignore[reportPrivateUsage]
    at("_attr_bundles")
    for bundle in bundles:
        for place in bundle.values():
            _place(place, place_count)


def _place(place: int, size: int) -> None:
    if type(place) is not int or not 0 <= place < size:
        raise InvalidStoredForm(f"place id {place!r} is outside the {size} places")


def _check_column(
    column: Column, at: Callable[[str], None], place_count: int, targets: Mapping[str, int]
) -> None:
    at("state")
    rows = len(column.state)
    _rows(column.state, rows)
    _indices(column.state, len(State))
    at("place")
    _rows(column.place, rows)
    _indices(column.place, place_count, missing=-1)

    fields: tuple[str, ...] = ()
    if isinstance(column, NumericColumn):
        fields = ("path", "ints", "floats")
        if isinstance(column.exact, ExactValues):
            at("exact")
            _rows(column.exact.codes, rows)
    elif isinstance(column, ValueColumn):
        fields = ("codes",)
        if column.entries is not None:
            at("entries")
            _rows(column.entries[0], rows)
        if column.entry_places is not None:
            at("entry_places")
            for place in column.entry_places.values():
                _place(place, place_count)
    elif isinstance(column, PhysicalEndsColumn):
        fields = ("first", "second")
        for field in fields:
            at(field)
            _indices(cast(_Array, getattr(column, field)), len(column.addresses), missing=-1)
    elif isinstance(column, FlagColumn):
        fields = ("values",)
        if column.statements is not None:
            at("statements")
            _rows(column.statements.state, rows)
    elif isinstance(column, ReferenceColumn):
        at("targets")
        _rows(column.targets, rows)
        size = targets[column.target_kind]
        low = _indices(column.targets, size, missing=-1)
        if len(column.target_addresses) != size:
            at("_target_addresses")
            raise InvalidStoredForm(
                f"reference has {len(column.target_addresses)} target addresses, expected {size}"
            )
        at("targets")
        if low == -1 and ((column.targets == -1) & (column.state == State.STATED)).any():
            raise InvalidStoredForm("a stated reference cannot use the target -1")


def _check_relation(
    relation: Relation, at: Callable[[str], None], place_count: int, targets: Mapping[str, int]
) -> None:
    at("state")
    rows = len(relation.state)
    _rows(relation.state, rows)
    _indices(relation.state, len(State))
    at("places")
    _rows(relation.places, rows)
    _indices(relation.places, len(relation.pool), missing=-1)
    at("pool")
    for bundle in relation.pool:
        for place in bundle:
            _place(place, place_count)

    at("offsets")
    _rows(relation.offsets, rows + 1)
    flat = relation._targets  # pyright: ignore[reportPrivateUsage]
    packed = relation._packed  # pyright: ignore[reportPrivateUsage]
    if flat is not None:
        _offsets(relation.offsets, len(flat))
        at("_targets")
        _indices(flat, targets[relation.target_kind])
    if packed is not None:
        values, starts = packed
        at("_packed")
        _rows(starts, len(relation.pool) + 1)
        _offsets(starts, len(values))
        _indices(values, targets[relation.target_kind])
        at("offsets")
        _offsets(relation.offsets, int(relation.offsets[-1]))
        sizes = np.empty_like(starts)
        sizes[:-1] = starts[1:] - starts[:-1]
        sizes[-1] = 0
        if (relation.offsets[1:] - relation.offsets[:-1] != sizes[relation.places]).any():
            raise InvalidStoredForm("offsets do not describe the packed targets")
    elif flat is None:
        at("_targets")
        raise InvalidStoredForm("relation has no targets")


def check_structure(model: Model, records: list[object], place_at: _At) -> None:
    root = next(index for index, record in enumerate(records) if record is model)
    place_at(root, "_places")
    places: object = getattr(model, "_places")
    if not isinstance(places, PlaceTable):
        raise InvalidStoredForm("model must contain a place table")
    place_count = len(places.paths)
    counts = {"places": place_count}
    for name in model.kinds:
        table: object = getattr(model, name)
        place_at(root, name)
        if not isinstance(table, Table):
            raise InvalidStoredForm("model field must contain a table")
        counts[name] = len(table)

    for index, record in enumerate(records):

        def at(field: str) -> None:
            place_at(index, field)

        if isinstance(record, Table):
            _check_table(record, at, place_count)
        elif isinstance(record, Column):
            _check_column(record, at, place_count, counts)
        elif isinstance(record, Relation):
            _check_relation(record, at, place_count, counts)
        elif isinstance(record, Coordinates):
            at("family")
            rows = len(record.family)
            _rows(record.family, rows)
            for field in ("coord", "coord_kind", "coord_rank"):
                at(field)
                _rows(getattr(record, field), rows, dimensions=2)
            if isinstance(record.exact, ExactCoordinates):
                at("exact")
                _rows(record.exact.codes, rows, dimensions=2)
                _rows(record.exact.kinds, rows, dimensions=2)
        elif isinstance(record, Effective):
            rows = len(record.value.state)
            at("places")
            _rows(record.places.state, rows)
            for field in ("source", "source_kind"):
                at(field)
                _rows(getattr(record, field), rows)
        elif isinstance(record, PlaceTable):
            at("paths")
            rows = len(record.paths)
            for field in ("source", "line", "column"):
                at(field)
                _rows(getattr(record, field), rows)
            at("source")
            _indices(record.source, len(record.sources))
        elif isinstance(record, Units):
            for field in fields(record):
                unit: Stated[RecordValue] | Absent = getattr(record, field.name)
                if isinstance(unit, Stated) and (issue := unbound_unit_refusal(unit.value, unit.place)):
                    at(field.name)
                    raise InvalidStoredForm(f"units.{field.name}: {issue.message}")

    questions = model.questions
    demands = questions.get_relation("demands")
    if demands is not None:
        offsets = demands.offsets
        row = first_empty_demand_selection(offsets[:-1] < offsets[1:], demands.state == State.STATED)
        if row is not None:
            index = next(index for index, record in enumerate(records) if record is demands)
            place_at(index, "offsets")
            detail = f"question {questions.addresses[row]!r} demands finds nothing"
            code = int(demands.places[row])
            if code >= 0 and (marks := demands.pool[code]):
                detail += f" (selection at {model.place(marks[0])})"
            raise InvalidStoredForm(detail)
