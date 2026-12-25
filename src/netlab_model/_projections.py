"""Project explicitly bound column values into a record's stored fields."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import TYPE_CHECKING, cast, overload

import numpy as np

from ._arrays import array_views
from ._columns import Ints, ValueColumn, constant, immutable
from ._grammar import address_text, projected_entry, supplied_value, value_position
from ._members import Axis
from ._records import (
    AddressParts,
    Entry,
    FrozenMap,
    Place,
    RecordValue,
    Refused,
    SegmentNames,
    member_agreement_message,
    model_value_key,
    owned_value,
    plain_value,
    referenced_variables,
    refuse,
    require_binding_role,
)
from ._schema import Cells, child_field, expand, mapping
from ._schema import field as field_spec

if TYPE_CHECKING:
    from ._layout import Population


@array_views("codes")
@dataclass(frozen=True, slots=True)
class Projection:
    values: Sequence[RecordValue]
    codes: Ints
    places: tuple[Place, ...] = ()


def _explicit_axis(group: Population | None, name: str, leaf: Entry) -> Axis:
    from ._layout import row_bindings

    bound = row_bindings(group, {name}).get(name)
    if bound is not None and bound.source == "column":
        return bound.axis
    if bound is not None:
        require_binding_role(bound.source, "whole_scalar", leaf.place, name)
    raise refuse(
        "unbound-variable",
        f"unbound variable ${name}. Define it in `vars` or bind it in an `expand.vars` column",
        leaf.place,
    )


def _lookup(value: RecordValue, path: tuple[str, ...]) -> RecordValue | None:
    for key in path:
        if not isinstance(value, Mapping) or key not in value:
            return None
        value = value[key]
    return value


Occurrence = tuple[str | int, ...]


@dataclass(frozen=True, slots=True)
class BoundAddress:
    parts: AddressParts
    axes: Mapping[str, Axis]

    def __post_init__(self) -> None:
        object.__setattr__(self, "axes", FrozenMap(self.axes))

    def at(self, row: int) -> str:
        return address_text(self.parts, {name: axis.value(row) for name, axis in self.axes.items()})


def _render(
    value: RecordValue,
    axes: Mapping[Occurrence, Axis],
    addresses: Mapping[Occurrence, BoundAddress],
    row: int,
    path: Occurrence,
) -> RecordValue:
    if isinstance(value, str):
        if address := addresses.get(path):
            return address.at(row)
        axis = axes.get(path)
        return value if axis is None else axis.value(row)
    if isinstance(value, Mapping):
        return MappingProxyType(
            {key: _render(item, axes, addresses, row, (*path, key)) for key, item in value.items()}
        )
    if isinstance(value, Sequence):
        return tuple(_render(item, axes, addresses, row, (*path, i)) for i, item in enumerate(value))
    return value


class _Pool(Sequence[RecordValue]):
    @overload
    def __getitem__(self, index: int) -> RecordValue: ...

    @overload
    def __getitem__(self, index: slice) -> Sequence[RecordValue]: ...

    def __getitem__(self, index: int | slice) -> RecordValue | Sequence[RecordValue]:
        if isinstance(index, slice):
            return tuple(self.at(i) for i in range(*index.indices(len(self))))
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        return self.at(index)

    def at(self, index: int) -> RecordValue:
        raise NotImplementedError


@dataclass(frozen=True, slots=True)
class TemplatePool(_Pool):
    template: RecordValue
    axes: Mapping[Occurrence, Axis]
    addresses: Mapping[Occurrence, BoundAddress]
    size: int
    path: Occurrence = ()

    def __len__(self) -> int:
        return self.size

    def at(self, index: int) -> RecordValue:
        return _render(self.template, self.axes, self.addresses, index, self.path)

    def field(self, path: tuple[str, ...]) -> Projection | None:
        value = _lookup(self.template, path)
        if value is None:
            return None
        occurrence = (*self.path, *path)
        axis = self.axes.get(occurrence)
        if axis is not None:
            return Projection(axis.values, axis.codes, axis.places)
        if not any(key[: len(occurrence)] == occurrence for key in (*self.axes, *self.addresses)):
            return Projection((value,), constant(0, self.size, np.int64))
        return Projection(
            TemplatePool(value, self.axes, self.addresses, self.size, occurrence),
            immutable(np.arange(self.size), np.int64),
        )


@dataclass(frozen=True, slots=True)
class JoinedPool(_Pool):
    parts: tuple[Sequence[RecordValue], ...]
    ends: tuple[int, ...]

    def __len__(self) -> int:
        return self.ends[-1] if self.ends else 0

    def at(self, index: int) -> RecordValue:
        group = bisect_right(self.ends, index)
        start = self.ends[group - 1] if group else 0
        return self.parts[group][index - start]


def placed_value(entry: Entry, value: RecordValue) -> Entry:
    """Return the entry with a member's own value and the places where its parts are written."""
    if isinstance(entry.value, dict):
        body = cast(Mapping[str, RecordValue], value)
        return replace(entry, value={key: placed_value(part, body[key]) for key, part in entry.value.items()})
    if isinstance(entry.value, tuple):
        values = cast(Sequence[RecordValue], value)
        if entry.agreement == "union" and entry.others:
            statements: list[Entry] = []
            offset = 0
            for part in (entry, *entry.others):
                assert isinstance(part.value, tuple)
                end = offset + len(part.value)
                statements.append(placed_value(replace(part, others=()), values[offset:end]))
                offset = end
            assert offset == len(values)
            return replace(statements[0], others=tuple(statements[1:]))
        return replace(
            entry,
            value=tuple(placed_value(part, item) for part, item in zip(entry.value, values, strict=True)),
        )
    return replace(entry, value=value, address=None) if value != entry.value else entry


def placed_entry(column: ValueColumn, row: int) -> Entry | None:
    if column.entries is None:
        return None
    codes, entries = column.entries
    code = int(codes[row])
    if code < 0:
        return None
    entry = entries[code]
    return placed_value(entry, column.value_at(row)) if isinstance(column.pool, JoinedPool) else entry


def bind_placed_entries(column: ValueColumn) -> ValueColumn:
    """Store the bindings of the members in their entries before an assignment replaces the shared pool."""
    if column.entries is None or not isinstance(column.pool, JoinedPool):
        return column
    before, _ = column.entries
    ids = before.copy()
    entries: list[Entry] = []
    seen: dict[tuple[int, int], int] = {}
    for row, original in enumerate(before.tolist()):
        if original < 0:
            continue
        key = original, int(column.codes[row])
        if key not in seen:
            entry = placed_entry(column, row)
            assert entry is not None
            seen[key] = len(entries)
            entries.append(entry)
        ids[row] = seen[key]
    return replace(column, entries=(immutable(ids, np.int32), tuple(entries)))


def project(
    entry: Entry, group: Population | None, name: str = "", *, kind: str = ""
) -> RecordValue | Projection:
    if entry.agreement == "candidate":
        return plain_value(entry)
    if not entry.others and not isinstance(entry.value, (dict, tuple)):
        if not isinstance(entry.value, str) or "$" not in entry.value:
            return entry.value
    if (
        name == "attrs"
        and not entry.others
        and isinstance(entry.value, dict)
        and all(
            not leaf.others and isinstance(leaf.value, str) and "$" not in leaf.value
            for leaf in entry.value.values()
        )
    ):
        return plain_value(entry)
    axes: dict[Occurrence, Axis] = {}
    addresses: dict[Occurrence, BoundAddress] = {}
    axis_bindings: dict[str, Axis] = {}
    kind = group.owner_kind if group is not None else kind
    size = 1 if group is None else group.size

    def validate(axis: Axis, item: Entry, key: str, position: Cells) -> None:
        if not position:
            return
        from ._resolution import population_address

        codes, first = np.unique(axis.codes, return_index=True)  # pyright: ignore[reportUnknownMemberType]
        for code, row in zip(codes, first, strict=True):
            index = int(code)
            origin = axis.places[index] if axis.places else item.place
            try:
                supplied_value(kind, key, Entry(axis.values[index], origin), position)
            except Refused as error:
                assert group is not None
                address = population_address(group, int(row))
                raise Refused([replace(issue, elements=(address,)) for issue in error.refusals]) from error

    def check_agreement(item: Entry) -> None:
        first = project(replace(item, others=()), group)
        for other in item.others:
            second = project(other, group)
            if not equal(first, second, size):
                raise refuse(
                    "stated-twice",
                    member_agreement_message("bound values disagree at a member", item.place, other.place),
                    item.place,
                    other.place,
                )

    def read(item: Entry, key: str, position: Cells, path: Occurrence) -> None:
        if item.others and item.agreement not in {"union", "whole", "reference", "expansion"}:
            check_agreement(item)
        value = item.value
        if item.address is not None:
            if isinstance(value, str) and referenced_variables(item):
                from ._resolution import address_bindings

                addresses[path] = BoundAddress(item.address, address_bindings(group, item))
            return
        if isinstance(value, str) and value.startswith("$"):
            variable = value[1:]
            axis = axis_bindings.get(variable)
            if axis is None:
                original = _explicit_axis(group, variable, item)
                axis = axis_bindings[variable] = replace(original, codes=immutable(original.codes, np.int64))
            axes[path] = axis
            validate(axis, item, key, position)
        elif isinstance(value, dict):
            position = value_position(position, item)
            for child, field in value.items():
                part = (
                    expand(mapping(position["value"]))
                    if position.get("con") == "Map"
                    else child_field(position, child)
                )
                read(
                    field,
                    f"{key}.{child}" if part and position.get("con") != "Map" else key,
                    part,
                    (*path, child),
                )
        elif isinstance(value, tuple):
            position = value_position(position, item)
            part = expand(mapping(position["item"])) if position.get("con") == "Seq" else position
            for index, field in enumerate(value):
                read(field, key, part, (*path, index))

    position: Cells = field_spec(kind, name) if name else {}
    rendered = projected_entry(entry, position)
    if rendered.agreement == "union" and rendered.others:
        items = tuple(
            leaf
            for statement in (rendered, *rendered.others)
            for leaf in (
                statement.value if isinstance(statement.value, tuple) else (replace(statement, others=()),)
            )
        )
        rendered = replace(rendered, value=items, others=())
    read(rendered, name, position, ())
    value = rendered.names if isinstance(rendered, SegmentNames) else plain_value(rendered)
    if not axes and not addresses:
        return value
    if (axis := axes.get(())) is not None:
        return Projection(axis.values, axis.codes, axis.places)
    return Projection(
        TemplatePool(owned_value(value), MappingProxyType(axes), MappingProxyType(addresses), size),
        immutable(np.arange(size), np.int64),
    )


def equal(left: RecordValue | Projection, right: RecordValue | Projection, size: int) -> bool:
    if not isinstance(left, Projection) and not isinstance(right, Projection):
        return model_value_key(left) == model_value_key(right)

    # Build no member objects; compare only the rows whose statements need agreement.
    def value_at(projected: RecordValue | Projection, row: int) -> RecordValue:
        if isinstance(projected, Projection):
            return projected.values[int(projected.codes[row])]
        return projected

    return all(
        model_value_key(value_at(left, row)) == model_value_key(value_at(right, row)) for row in range(size)
    )


def project_path(pool: Sequence[RecordValue], path: tuple[str, ...]) -> Projection:
    parts = pool.parts if isinstance(pool, JoinedPool) else (pool,)
    chunks: list[Sequence[RecordValue]] = []
    ends: list[int] = []
    mapping: list[Ints] = []
    size = 0
    for part in parts:
        if isinstance(part, TemplatePool):
            projected = part.field(path)
            options = () if projected is None else projected.values
            codes = np.full(len(part), -1, dtype=np.int64) if projected is None else projected.codes + size
        else:
            literals: list[RecordValue] = []
            indices: list[int] = []
            for value in part:
                item = _lookup(value, path)
                if item is None:
                    indices.append(-1)
                else:
                    indices.append(size + len(literals))
                    literals.append(item)
            options = tuple(literals)
            codes = immutable(indices, np.int64)
        size += len(options)
        chunks.append(options)
        ends.append(size)
        mapping.append(codes)
    codes = np.concatenate(mapping) if mapping else np.empty(0, dtype=np.int64)  # pyright: ignore[reportUnknownMemberType]
    return Projection(JoinedPool(tuple(chunks), tuple(ends)), immutable(codes, np.int64))
