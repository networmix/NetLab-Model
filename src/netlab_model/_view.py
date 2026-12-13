"""Project the model's stated facts into its detailed view."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import cached_property
from hashlib import sha256
from typing import cast

import numpy as np

from ._columns import (
    Column,
    ExactValues,
    FlagColumn,
    Ints,
    NumberPath,
    NumericColumn,
    ReferenceColumn,
    State,
    ValueColumn,
)
from ._cost import link_hardware
from ._field_rules import equipment_reference
from ._grammar import bare_selection, value_position
from ._model import Model
from ._records import Entry, Place, RecordValue, Refusal, model_value_key, producer_entry, refuse
from ._schema import (
    HOLDS,
    READING,
    Cells,
    child_field,
    derived,
    expand,
    field,
    field_steps,
    kind_cells,
    mapping,
    names,
    relation_fields,
    view_sections,
)
from ._view_encoding import IndexedPairs, JsonValue, iter_json, text_token
from ._view_values import literal_address

_WITHOUT = frozenset(names(mapping(READING["view"])["without"]))


def _kept_reference(entry: Entry, position: Cells, path: str) -> str:
    target = str(position["target"]).split(".")[-1]
    wrapped = bare_selection(entry, (target,))
    operand = wrapped if wrapped is not None else entry
    if wrapped is not None and isinstance(operand.value, tuple) and len(operand.value) == 1:
        operand = operand.value[0]
    address = literal_address(operand)
    if address is None:
        raise refuse(
            "missing-rule",
            f"{path} has no view for this selection; write its address",
            *(entry.place,),
            missing_rule=f"{path} has no view for this selection; write its address",
        )
    return address


def _reference_cells(
    value: RecordValue,
    entry: Entry,
    position: Cells,
    path: str,
    carrier_keys: Mapping[str, str],
) -> RecordValue:
    position = value_position(position, entry)
    constructor = position.get("con")
    if equipment_reference(position):
        return value
    # Selections are stated values, not aliases for a single address.
    if constructor == "Ref":
        operand = (
            replace(entry, value=value, address=None)
            if isinstance(value, str) and value != entry.value
            else entry
        )
        return _kept_reference(operand, position, path)
    if constructor not in {"Record", "Map"} or not isinstance(value, Mapping):
        return value
    if not isinstance(entry.value, dict) or not value.keys() <= entry.value.keys():
        entry = _value_entry(value, entry.place)
    assert isinstance(entry.value, dict)
    key_type: Cells = expand(mapping(position["key"])) if constructor == "Map" else {}
    reference_key = key_type.get("con") == "Ref"
    projected: dict[str, RecordValue] = {}
    sources: dict[str, Place] = {}
    for key in sorted(value):
        item, child = value[key], entry.value[key]
        address = key
        if reference_key:
            address = literal_address(Entry(carrier_keys.get(key, key), child.place))
        if address is None:
            raise refuse(
                "missing-rule",
                f"{path} has no view for key {key!r}",
                *(child.place,),
                missing_rule=f"{path} has no view for key {key!r}",
            )
        fact = _reference_cells(item, child, child_field(position, key), f"{path}.{key}", carrier_keys)
        if address in projected and model_value_key(projected[address]) != model_value_key(fact):
            raise refuse(
                "missing-rule",
                f"{path} has two values for address {address!r}",
                *(sources[address], child.place),
                missing_rule=f"{path} has two values for address {address!r}",
            )
        projected[address] = fact
        sources[address] = child.place
    return projected


def _value_entry(value: RecordValue, place: Place) -> Entry:
    refusals: list[Refusal] = []
    entry = producer_entry(value, place, refusals)
    assert not refusals
    return entry


def _has_reference(position: Cells) -> bool:
    constructor = position.get("con")
    if constructor == "Ref" or position.get("view") == "end_address":
        return not equipment_reference(position)
    if constructor == "Record":
        return any(_has_reference(expand(mapping(item))) for item in mapping(position["fields"]).values())
    if constructor == "OneOf":
        return any(
            _has_reference(expand(mapping(part["type"])))
            for part in cast(list[Cells], position["alternatives"])
        )
    if constructor == "Map":
        return any(_has_reference(expand(mapping(position[key]))) for key in ("key", "value"))
    return False


@dataclass(frozen=True, slots=True)
class _Cell:
    path: tuple[str, ...]
    column: Column
    position: Cells
    written_reference: bool


def _cell_keys(cell: _Cell) -> tuple[Ints, ...]:
    """Equal keys imply equal stated facts on the two wire rows."""
    column = cell.column
    present = column.state == State.STATED
    if isinstance(column, ValueColumn) and not cell.written_reference:
        values = column.codes
    elif isinstance(column, ReferenceColumn):
        values = column.targets
    elif isinstance(column, FlagColumn):
        values = column.values
    elif isinstance(column, NumericColumn):
        values = column.ints
        if ((column.path != NumberPath.INT64) & present).any():
            exact = column.exact
            codes = exact.codes if isinstance(exact, ExactValues) else np.arange(len(present))
            bits = np.where(column.path == NumberPath.BINARY64, column.floats.view(np.int64), values)  # pyright: ignore[reportUnknownMemberType]
            values = np.where(column.path == NumberPath.EXACT, codes, bits)  # pyright: ignore[reportUnknownMemberType]
            return present.astype(np.int64), column.path.astype(np.int64), values
    else:
        # A written reference may have a different scope or bindings on each row.
        values = np.arange(len(present), dtype=np.int64)
    if present.all():
        return (values.astype(np.int64, copy=False),)
    return (
        present.astype(np.int64),
        np.where(present, values, 0).astype(np.int64, copy=False),  # pyright: ignore[reportUnknownMemberType]
    )


class _View:
    def __init__(self, model: Model) -> None:
        self.model = model
        self.tables = model.tables()
        self.members = model.link_members.addresses[:]
        self.nodes = model.nodes.addresses[:]
        self.ends = tuple(cast(ReferenceColumn, model.links.column(end)) for end in ("end_a", "end_b"))
        self.left, self.right = (end.targets for end in self.ends)
        self.forwards = cast(FlagColumn, model.links.column("forwards")).values
        self.owners = cast(ReferenceColumn, model.links.column("member")).targets
        self.boundaries = np.zeros(len(self.members) + 1, dtype=np.int64)
        np.bincount(self.owners, minlength=len(self.members)).cumsum(out=self.boundaries[1:])

    def records(self, kind: str) -> Iterator[JsonValue]:
        table = self.tables[kind]
        withheld = _WITHOUT | (derived(kind) - {"attrs"}) | HOLDS[kind] | set(relation_fields(kind))
        columns = [
            (field_steps(path), column, field(kind, path))
            for path, column in table._columns.items()  # pyright: ignore[reportPrivateUsage]
            if field_steps(path)[0] not in withheld and (column.state == State.STATED).any()
        ]
        columns.sort(key=lambda item: len(item[0]))
        projected = [
            _Cell(path, column, position, isinstance(column, ValueColumn) and _has_reference(position))
            for path, column, position in columns
        ]
        relations = [
            (name, table.relation(name))
            for name in relation_fields(kind)
            if table.get_relation(name) is not None
        ]

        if kind == "links":
            yield from self.link_records(projected)
            return
        addresses = self.nodes if kind == "nodes" else table.addresses
        for row, address in enumerate(addresses):
            result = self.stated_record(kind, row, projected)
            for name, relation in relations:
                if relation.state[row] == State.STATED:
                    targets = relation.targets_at(row)
                    target = self.tables[relation.target_kind]
                    result[name] = (
                        self.link_targets(targets)
                        if relation.target_kind == "links"
                        else self.nodes_at(targets)
                        if relation.target_kind == "nodes"
                        else target.address(targets)
                    )
            yield address, result

    def stated_record(self, kind: str, row: int, cells: Sequence[_Cell]) -> dict[str, JsonValue]:
        result: dict[str, JsonValue] = {}
        for cell in cells:
            column, path = cell.column, cell.path
            if column.state[row] != State.STATED:
                continue
            if cell.written_reference:
                assert isinstance(column, ValueColumn)
                value = self.reference_value(column, row, cell.position, path[-1], kind)
            else:
                value = cast(JsonValue, column.value_at(row))
            parent = result
            for step in path[:-1]:
                body = parent.get(step)
                # A leaf may be stated without its enclosing map being stated.
                copied = dict(cast(Mapping[str, JsonValue], body)) if isinstance(body, Mapping) else {}
                parent[step] = copied
                parent = copied
            parent[path[-1]] = value
        return result

    def nodes_at(self, rows: Ints) -> list[JsonValue]:
        return [self.nodes[row] for row in cast(list[int], rows.tolist())]

    def reference_value(
        self, column: ValueColumn, row: int, position: Cells, path: str, kind: str
    ) -> RecordValue:
        value = column.value_at(row)
        if (
            kind == "links"
            and path == "hardware"
            and isinstance(value, Mapping)
            and not isinstance(value.get("component"), str)
        ):
            canonical: dict[str, RecordValue] = {}
            for endpoint in (int(self.left[row]), int(self.right[row])):
                if (record := self.optics.get((row, endpoint))) is not None:
                    canonical[self.nodes[endpoint]] = record[0]
            return canonical
        site = self.model.place(int(column.place[row]))
        entry = None
        if column.entries is not None:
            codes, pool = column.entries
            if (code := int(codes[row])) >= 0:
                entry = pool[code]
        if entry is None:
            entry = _value_entry(value, site)
        carrier_keys: Mapping[str, str] = (
            self.model.links._bound_carrier_keys.get(row, {})  # pyright: ignore[reportPrivateUsage]
            if kind == "links"
            else {}
        )
        return _reference_cells(value, entry, position, path, carrier_keys)

    @cached_property
    def optics(self) -> dict[tuple[int, int], tuple[Mapping[str, RecordValue], tuple[str, ...]]]:
        return link_hardware(self.tables, self.model.place)

    def link_records(self, cells: Sequence[_Cell]) -> Iterator[JsonValue]:
        (wires_field,) = names(kind_cells("links")["view_only"])
        quoted_nodes = tuple(text_token(address) for address in self.nodes)
        groups: dict[str, list[_Cell]] = {}
        for cell in cells:
            groups.setdefault(cell.path[0], []).append(cell)

        by_member: list[tuple[list[_Cell], tuple[Ints, ...], list[bool]]] = []
        for group in groups.values():
            keys = tuple(key for cell in group for key in _cell_keys(cell))
            changes = np.zeros(len(self.owners), dtype=np.bool_)
            for key in keys:
                changes[1:] |= key[:-1] != key[1:]
            changes[self.boundaries[:-1][self.boundaries[:-1] < len(changes)]] = False
            varying = np.zeros(len(self.members), dtype=np.bool_)
            varying[self.owners[changes]] = True
            by_member.append((group, keys, varying.tolist()))

        for member, address in enumerate(self.members):
            start, stop = int(self.boundaries[member]), int(self.boundaries[member + 1])
            if start == stop:
                yield address, {wires_field: ()}
                continue
            uniform: list[_Cell] = []
            varying_cells: list[_Cell] = []
            code_columns: list[Ints] = []
            for group, keys, varying in by_member:
                if varying[member]:
                    varying_cells.extend(group)
                    code_columns.extend(key[start:stop] for key in keys)
                else:
                    uniform.extend(group)
            common = self.stated_record("links", start, uniform)
            tails: tuple[Ints, Sequence[Mapping[str, JsonValue]]] | None = None
            if varying_cells:
                _, first, codes = np.unique(  # pyright: ignore[reportUnknownMemberType]
                    np.stack(code_columns, axis=1),  # pyright: ignore[reportUnknownMemberType]
                    axis=0,
                    return_index=True,
                    return_inverse=True,  # pyright: ignore[reportUnknownMemberType]
                )
                variants = [self.stated_record("links", start + int(row), varying_cells) for row in first]
                repeated = {
                    key: value
                    for key, value in variants[0].items()
                    if all(
                        key in other
                        and model_value_key(cast(RecordValue, other[key]))
                        == model_value_key(cast(RecordValue, value))
                        for other in variants[1:]
                    )
                }
                common.update(repeated)
                for facts in variants:
                    for key in repeated:
                        del facts[key]
                if any(variants):
                    if not self.forwards[start]:
                        places = tuple(
                            dict.fromkeys(
                                self.model.place(int(site))
                                for cell in varying_cells
                                for site in cell.column.place[start:stop]
                                if site >= 0
                            )
                        )
                        raise refuse(
                            "missing-rule",
                            f"{address}: stated fields differ across the holder's pairs",
                            *places,
                            missing_rule=f"{address}: stated fields differ across the holder's pairs",
                        )
                    tails = cast(Ints, codes).ravel(), variants

            if self.forwards[start]:
                common[wires_field] = IndexedPairs(
                    quoted_nodes, self.left[start:stop], self.right[start:stop], tails
                )
            else:
                common[wires_field] = ()
            yield address, common

    def link_targets(self, rows: Ints) -> list[JsonValue]:
        result: list[JsonValue] = []
        start = 0
        while start < len(rows):
            row = int(rows[start])
            member = int(self.owners[row])
            end = start + 1
            while end < len(rows) and self.owners[int(rows[end])] == member:
                end += 1
            name = self.members[member]
            if end - start == self.boundaries[member + 1] - self.boundaries[member]:
                result.append(name)
            else:
                result.extend(
                    (name, self.nodes[int(self.left[wire])], self.nodes[int(self.right[wire])])
                    for wire in rows[start:end]
                )
            start = end
        return result


def view_digest(model: Model) -> str:
    """Return the SHA-256 of the detailed view's canonical UTF-8 JSON."""
    if (cached := model._view_digest) is not None:  # pyright: ignore[reportPrivateUsage]
        return cached
    view = _View(model)
    digest = sha256()
    chunks: list[str] = []
    size = 0
    for chunk in iter_json({kind: view.records(kind) for kind in view_sections()}):
        chunks.append(chunk)
        size += len(chunk)
        if size >= 65536:
            digest.update("".join(chunks).encode())
            chunks.clear()
            size = 0
    digest.update("".join(chunks).encode())
    value = "sha256:" + digest.hexdigest()
    object.__setattr__(model, "_view_digest", value)
    return value
