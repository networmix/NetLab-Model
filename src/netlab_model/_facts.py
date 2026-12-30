"""Combine rule assignments with facts on the selected rows."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from fractions import Fraction
from types import MappingProxyType
from typing import cast

import numpy as np
from numpy.typing import NDArray

from ._addressing import Addresses
from ._agreement import equal_rows
from ._columns import (
    Column,
    Effective,
    ExactValues,
    FlagColumn,
    Ints,
    NumberPath,
    NumericColumn,
    PlaceIndex,
    ReferenceColumn,
    State,
    ValueColumn,
    add_entry_places,
    constant,
    demand_scale,
    effective_states,
    entry_places,
    flags,
    immutable,
    pooled_places,
    references,
    relation,
    source_kinds,
)
from ._equipment_tables import with_equipment_places
from ._field_rules import Receiver, equipment_fields, equipment_reference, receiver
from ._grammar import DIRECTIONAL_FIELDS, equipment_leaves, projected_value, supplied_value, value_position
from ._holding import effective_metric
from ._integer_text import model_number, number_repr
from ._layout import concat, gather, nearest_sources, stated_sources, union_blocks
from ._link_directions import as_values
from ._members import Axis
from ._projections import bind_placed_entries
from ._records import (
    CompositionConflict,
    Entry,
    Place,
    RecordValue,
    Refusal,
    Refused,
    component_agreement_advice,
    compose,
    member_agreement_message,
    model_value_key,
    owned_value,
    plain_value,
    producer_entry,
    refuse,
)
from ._schema import Cells, field, field_steps
from ._sections import check_location, equipment_assignment, one_reference, segments_column
from ._selection import select_entry
from ._size import admit
from ._statements import check_question_demand_selection
from ._tables import LinkTable, Table

_RULE_ROSTERS = frozenset({("questions", "demands"), ("physical", "segments")})


def _stated(column: Column, rows: Ints) -> NDArray[np.uint8]:
    states = column.state.copy()
    states[rows] = State.STATED
    return immutable(states, np.uint8)


def _numeric(
    column: NumericColumn, rows: Ints, value: int | float | Fraction, marks: Ints, states: object
) -> NumericColumn:
    kinds, ints, floats = column.path.copy(), column.ints, column.floats
    exact = column.exact
    if isinstance(value, float) and value.is_integer():
        value = cast(int, model_number(value))
    if isinstance(value, float):
        kinds[rows] = NumberPath.BINARY64
        updated = floats.copy()
        updated[rows] = value
        floats = immutable(updated, np.float64)
    elif isinstance(value, int) and -(2**63) <= value < 2**63:
        kinds[rows] = NumberPath.INT64
        updated_ints = ints.copy()
        updated_ints[rows] = value
        ints = immutable(updated_ints, np.int64)
    else:
        codes = (
            exact.codes.copy() if isinstance(exact, ExactValues) else np.full(len(marks), -1, dtype=np.int32)
        )
        pool = list(exact.pool) if isinstance(exact, ExactValues) else []
        if value not in pool:
            pool.append(value)
        codes[rows] = pool.index(value)
        exact = ExactValues(immutable(codes, np.int32), tuple(pool))
        kinds[rows] = NumberPath.EXACT
    return NumericColumn(
        immutable(states, np.uint8),
        marks,
        immutable(kinds, np.uint8),
        ints,
        floats,
        exact,
    )


def _empty(table: Table, path: str) -> Column:
    position = field(table.kind, path)
    size = len(table)
    marks = constant(-1, size, np.int64)
    state = constant(State.ABSENT, size, np.uint8)
    if position.get("type") in {"number", "integer"}:
        return NumericColumn(
            state,
            marks,
            constant(NumberPath.NONE, size, np.uint8),
            constant(0, size, np.int64),
            constant(0, size, np.float64),
            MappingProxyType({}),
        )
    if position.get("type") == "flag":
        return flags(constant(False, size, np.bool_), marks)
    codes = constant(-1, size, np.int32)
    return ValueColumn(state, marks, codes, (), (codes, ()) if position.get("distinct") else None)


def _record_column(table: Table, head: str) -> Column:
    """The column of the record that a rule writes a part of. A rule can be first to state the record."""
    column = table.get_column(head)
    if column is not None:
        return column
    codes = constant(-1, len(table), np.int32)
    state = constant(State.ABSENT, len(table), np.uint8)
    return ValueColumn(state, constant(-1, len(table), np.int64), codes, (), (codes, ()))


class _PlaceSets:
    """The statement places of a column's rows while statements are added to it.

    A row has a bundle of the places that state its value, and a mark: the first place of its bundle.
    """

    def __init__(self, table: Table, path: str, column: Column) -> None:
        effective = table.get_effective(path)
        prior = table._statement_places(path, column.place) if effective is None else effective.places  # pyright: ignore[reportPrivateUsage]
        self.bundles = list(prior.pool)
        self._keys = {bundle: i for i, bundle in enumerate(self.bundles)}
        self.codes = cast(Ints, prior.places.copy())
        self.codes[column.place < 0] = -1
        self.marks = column.place
        self._added = False

    def add(self, rows: Ints, place: int, places: PlaceIndex) -> None:
        """Add one statement's place to the bundle of each of its rows."""
        before = self.marks[rows]
        for old in np.unique(before):  # pyright: ignore[reportUnknownMemberType]
            selected = rows[before == old]
            if old >= 0:
                for code in np.unique(self.codes[selected]):  # pyright: ignore[reportUnknownMemberType]
                    previous = (int(old),) if code < 0 else self.bundles[int(code)]
                    self._put(selected[self.codes[selected] == code], places.ordered((*previous, place)))
            else:
                self._put(selected, (place,))
        if self._added:
            self.marks[rows] = [self.bundles[code][0] for code in self.codes[rows].tolist()]
        else:
            # The first statement also moves the mark of every other row to the first place of its bundle.
            first = np.asarray([bundle[0] if bundle else -1 for bundle in self.bundles], dtype=np.int64)
            self.marks = np.array(gather(first, self.codes))
            self._added = True

    def _put(self, rows: Ints, bundle: tuple[int, ...]) -> None:
        code = self._keys.setdefault(bundle, len(self.bundles))
        if code == len(self.bundles):
            self.bundles.append(bundle)
        self.codes[rows] = code


def _effective(
    table: Table,
    column: Column,
    path: str,
    mask: Ints,
    bundles: Sequence[tuple[int, ...]],
) -> Effective:
    position = field(table.kind, path)
    sources = stated_sources(column.place)
    mark_codes = mask
    marks = pooled_places(bundles, mask)
    if table.kind == "demands" and path == "scale":
        assert isinstance(column, (NumericColumn, ValueColumn))
        holders = cast(ReferenceColumn, table.column("holder")).targets
        return demand_scale(column, holders, marks)
    value = column
    known = column.state == State.STATED
    kinds = source_kinds(table.kind, sources >= 0)
    if position.get("held"):
        holders = cast(ReferenceColumn, table.column("holder")).targets
        sources = nearest_sources(holders, sources)
        mark_codes = gather(mask, sources)
        marks = pooled_places(bundles, mark_codes)
        known = sources >= 0
        kinds = source_kinds(table.kind, known)
        places = gather(column.place, sources)
        state = effective_states(known)
        if isinstance(column, ReferenceColumn):
            targets = gather(column.targets, sources)
            value = replace(column, targets=targets, place=places, state=state)
        elif isinstance(column, NumericColumn):
            value = replace(column.take(np.maximum(sources, 0)), state=state, place=places)
        elif isinstance(column, ValueColumn):
            codes = gather(column.codes.astype(np.int64), sources)
            value = replace(column, codes=immutable(codes, np.int32), state=state, place=places)
    if path == "metric" and isinstance(value, NumericColumn):
        default = ~known
        if default.any():
            value = _numeric(
                value,
                immutable(default.nonzero()[0], np.int64),
                cast(int, position["default"]),
                value.place,
                constant(State.STATED, len(table), np.uint8),
            )
        known = np.ones(len(table), dtype=np.bool_)
    return Effective(value, sources, marks, kinds)


def _conflict_message(
    kind: str, identity: str, path: str, old: object, new: object, sites: tuple[Place, ...]
) -> str:
    message = f"{identity}: conflicting statements for {path}: {number_repr(old)} and {number_repr(new)}"
    if equipment_reference(field(kind, path)):
        if len(sites) == 2:
            message = member_agreement_message(message, sites[0], sites[1])
        message += component_agreement_advice(path, identity, sites)
    return message


def _compare(
    table: Table,
    column: Column,
    path: str,
    rows: Ints,
    value: RecordValue,
    statement: Entry,
    places: PlaceIndex,
) -> None:
    conflicts: list[Refusal] = []
    # The members of a family get their value from one place, and one refusal stands for all of them.
    seen: set[object] = set()
    wanted = model_value_key(value)
    stated = rows[column.state[rows] == State.STATED]
    for row in stated:
        old = column.value_at(int(row))
        if (key := model_value_key(cast(RecordValue, old))) != wanted:
            if (fault := (column.place.item(row), key)) in seen:
                continue
            seen.add(fault)
            identity = table.identity(int(row)) if isinstance(table, LinkTable) else table.addresses[int(row)]
            sites = tuple(dict.fromkeys((places.place(column.place.item(row)), statement.place)))
            conflicts.append(
                Refusal(
                    "stated-twice",
                    _conflict_message(table.kind, identity, path, old, value, sites),
                    sites,
                    (identity,),
                )
            )
    if conflicts:
        raise Refused(conflicts)


# Lists that name other records. A refusal of one name marks its item, so the statement is kept.
_NAMING_LISTS = frozenset(
    {("questions", "maintenance"), ("questions", "campaigns"), ("campaigns", "healthy")}
)


def _write_values(
    column: ValueColumn,
    groups: Sequence[tuple[Ints, RecordValue]],
    marks: Ints,
    states: object,
    statement: Entry,
    field_name: tuple[str, str],
) -> ValueColumn:
    pool = list(column.pool)
    indices = {model_value_key(value): i for i, value in enumerate(pool)}
    codes = column.codes.copy()
    entries = bind_placed_entries(column).entries
    if entries is None and field_name in _NAMING_LISTS and not (column.codes >= 0).any():
        # A rule is the first to state the field.
        entries = column.codes, ()
    entry_codes = None if entries is None else entries[0].copy()
    for rows, raw in groups:
        code = indices.setdefault(model_value_key(raw), len(pool))
        if code == len(pool):
            pool.append(owned_value(raw))
        codes[rows] = code
        if entry_codes is not None and entries is not None:
            entry_codes[rows] = len(entries[1])
    if entries is not None:
        assert entry_codes is not None
        entries = immutable(entry_codes, np.int32), (*entries[1], statement)
    return ValueColumn(immutable(states, np.uint8), marks, immutable(codes, np.int32), tuple(pool), entries)


def _check_map_path(table: Table, path: str, rows: Ints, statement: Entry, places: PlaceIndex) -> None:
    parts = field_steps(path)
    for length in range(2, len(parts)):
        ancestor = ".".join(parts[:length])
        column = table.column(ancestor)
        conflicts: list[Refusal] = []
        seen: set[int] = set()
        for row in rows[column.state[rows] == State.STATED]:
            index = int(row)
            if column.place.item(index) in seen:
                continue
            if not isinstance(column.value_at(index), Mapping):
                seen.add(column.place.item(index))
                identity = table.identity(index) if isinstance(table, LinkTable) else table.addresses[index]
                conflicts.append(
                    Refusal(
                        "stated-twice",
                        f"{identity}: {ancestor} is stated both as a value and as a map",
                        (places.place(int(column.place[index])), statement.place),
                        (identity,),
                    )
                )
        if conflicts:
            raise Refused(conflicts)


class _MapEntries:
    def __init__(self, column: ValueColumn) -> None:
        entries = bind_placed_entries(column).entries
        assert entries is not None
        self.codes = entries[0].copy()
        self.pool = list(entries[1])

    def write(self, rows: Ints, path: tuple[str, ...], statement: Entry) -> None:
        def updated(parent: Entry, keys: tuple[str, ...]) -> Entry:
            key, *rest = keys
            children = {} if not isinstance(parent.value, dict) else dict(parent.value)
            children[key] = (
                updated(children.get(key, Entry({}, statement.place)), tuple(rest)) if rest else statement
            )
            return replace(parent, value=children)

        for old, affected in _by_code(rows, self.codes):
            parent = self.pool[old] if old >= 0 else Entry({}, statement.place)
            self.codes[affected] = len(self.pool)
            self.pool.append(updated(parent, path))

    def freeze(self) -> tuple[NDArray[np.int32], tuple[Entry, ...]]:
        return immutable(self.codes, np.int32), tuple(self.pool)


def _map_leaf(
    column: ValueColumn,
    path: tuple[str, ...],
    rows: Ints,
    raw: RecordValue,
    site: int,
    places: PlaceIndex,
) -> ValueColumn:
    codes, states, marks = column.codes.copy(), column.state.copy(), column.place.copy()
    pool = list(column.pool)
    keys = {model_value_key(value): i for i, value in enumerate(pool)}
    for previous, affected in _by_code(rows, codes):
        value = _insert_leaf(pool[previous] if previous >= 0 else {}, path, raw)
        code = keys.setdefault(model_value_key(value), len(pool))
        if code == len(pool):
            pool.append(owned_value(value))
        codes[affected] = code
    for old, affected in _by_code(rows, marks):
        marks[affected] = site if old < 0 else places.ordered((old, site))[0]
    states[rows] = State.STATED
    return ValueColumn(
        immutable(states, np.uint8), immutable(marks, np.int64), immutable(codes, np.int32), tuple(pool)
    )


def _insert_leaf(value: RecordValue, path: tuple[str, ...], raw: RecordValue) -> RecordValue:
    key, *rest = path
    body = dict(value) if isinstance(value, Mapping) else {}
    body[key] = _insert_leaf(body.get(key, {}), tuple(rest), raw) if rest else raw
    return body


def _by_code(rows: Ints, codes: Ints | NDArray[np.int32]) -> Iterator[tuple[int, Ints]]:
    if not len(rows):
        return
    chosen = codes[rows]
    if (chosen == chosen[0]).all():
        yield int(chosen[0]), rows
        return
    order = chosen.argsort(kind="stable")
    sorted_codes = chosen[order]
    breaks = (sorted_codes[1:] != sorted_codes[:-1]).nonzero()[0] + 1
    for part in np.split(order, breaks):  # pyright: ignore[reportUnknownMemberType]
        yield chosen.item(part[0]), rows[part]


BoundAxes = Mapping[str, Axis]
Assignment = tuple[Ints, Entry, BoundAxes | None]


def assignment_receiver(kind: str, path: str) -> Receiver | None:
    """Find the single-reference receiver whose assignment resolves a target."""
    position = field(kind, path)
    receive = receiver(kind, path)
    if (
        receive is None
        or receive.cardinality != "one"
        or position.get("con") != "Ref"
        or equipment_reference(position)
    ):
        return None
    return receive


def _reference_column(column: Column, target: Table) -> ReferenceColumn:
    if isinstance(column, ReferenceColumn):
        return column
    return references(
        constant(-1, len(column.place), np.int64),
        column.place,
        target.kind,
        target.addresses,
    )


def _assignment_target(
    tables: Mapping[str, Table],
    target: Table,
    path: str,
    statement: Entry,
    rows: Ints,
    axes: BoundAxes | None,
) -> Ints:
    if axes is None:
        chosen = select_entry(tables, target.kind, statement)
    else:
        assert isinstance(target.addresses, Addresses)
        chosen = target.addresses.bound_match(statement, axes, len(rows))
    if path == "location":
        check_location(target, chosen, statement)
    if chosen.shape[-1] != 1 or (chosen < 0).any():
        word = "names-two" if chosen.shape[-1] > 1 else "selection-finds-nothing"
        raise refuse(
            word,
            f"rule's {path} must name one element",
            statement.place,
            elements=tuple(target.address(chosen[chosen >= 0])),
        )
    return chosen


def assign_many(
    tables: dict[str, Table],
    kind: str,
    path: str,
    assignments: Sequence[Assignment],
    places: PlaceIndex,
    *,
    read_tables: Mapping[str, Table] | None = None,
) -> Table:
    """Copy a value or reference column once for all of a level's assignments to it."""
    table = tables[kind]
    receive = receiver(kind, path)
    column = table.get_column(path)
    if column is None:
        column = _stated_column(table, path)
    if (
        len(assignments) < 2
        or not isinstance(column, (ValueColumn, ReferenceColumn))
        or field(kind, path).get("con") in {"Map", "OneOf"}
        or field(kind, path).get("combine") == "deferred_union"
        or bool(field(kind, path).get("distinct"))
        or (kind, path) in _RULE_ROSTERS
        or (receive is not None and receive.agreement == "union")
        or any(axes is not None for _, _, axes in assignments)
    ):
        return _assign_in_order(tables, kind, path, assignments, places, read_tables)

    reads = tables if read_tables is None else read_tables
    destination = assignment_receiver(kind, path)
    target_table = None
    if destination is not None:
        target_table = reads[destination.target]
        column = _reference_column(column, target_table)
    elif isinstance(column, ReferenceColumn):
        target_table = reads[column.target_kind]
    assert isinstance(column, (ValueColumn, ReferenceColumn))
    marks, states = column.place.copy(), column.state.copy()
    indices = column.codes.copy() if isinstance(column, ValueColumn) else column.targets.copy()
    values = list(column.pool) if isinstance(column, ValueColumn) else []
    value_indices = {model_value_key(value): i for i, value in enumerate(values)}
    effective = table.get_effective(path)
    prior = table._statement_places(path, column.place) if effective is None else effective.places  # pyright: ignore[reportPrivateUsage]
    place_codes = prior.places.copy()
    place_codes[column.place < 0] = -1
    bundles = list(prior.pool)
    bundle_index = {bundle: i for i, bundle in enumerate(bundles)}

    head, *tail = field_steps(path)
    root = _record_column(table, head) if tail else None
    root_columns: dict[str, Column] = {}
    root_change = None
    root_entries = None
    if isinstance(root, ValueColumn):
        if root.entries is not None:
            root_entries = _MapEntries(root)
        root_values = list(root.pool)
        root_change = (
            root.codes.copy(),
            root.state.copy(),
            root.place.copy(),
            root_values,
            {model_value_key(value): i for i, value in enumerate(root_values)},
        )
    leaf = tuple(tail)
    equipment = head in equipment_fields(kind)
    kept = bind_placed_entries(column).entries if isinstance(column, ValueColumn) else None
    entry_codes = None if kept is None else kept[0].copy()
    entries = [] if kept is None else list(kept[1])

    for rows, statement, _ in assignments:
        if equipment:
            statement = equipment_assignment(reads, kind, path, statement)
        raw = projected_value(statement, field(kind, path))
        site = places.add(statement.place)
        value = raw
        code = None
        if target_table is not None:
            chosen = _assignment_target(reads, target_table, path, statement, rows, None)
            code = int(chosen[0])
            value = target_table.addresses[code]
        key = model_value_key(value)
        if not isinstance(column, ReferenceColumn):
            code = value_indices.setdefault(key, len(values))
            if code == len(values):
                values.append(owned_value(value))
        assert code is not None
        if isinstance(root, ValueColumn):
            _check_map_path(table, path, rows, statement, places)
        conflicts = rows[(states[rows] == State.STATED) & (indices[rows] >= 0) & (indices[rows] != code)]
        for previous, selected in _by_code(conflicts, indices):
            old = (
                reads[column.target_kind].addresses[previous]
                if isinstance(column, ReferenceColumn)
                else values[previous]
            )
            if model_value_key(old) != key:
                row = int(selected[0])
                identity = table.identity(row) if isinstance(table, LinkTable) else table.addresses[row]
                sites = tuple(dict.fromkeys((places.place(int(marks[row])), statement.place)))
                raise refuse(
                    "stated-twice",
                    _conflict_message(kind, identity, path, old, raw, sites),
                    *sites,
                    elements=(identity,),
                )
        for old_code, selected in _by_code(rows, place_codes):
            bundle = places.ordered((*bundles[old_code], site)) if old_code >= 0 else (site,)
            bundle_code = bundle_index.setdefault(bundle, len(bundles))
            if bundle_code == len(bundles):
                bundles.append(bundle)
            place_codes[selected] = bundle_code
            marks[selected] = bundle[0]
        states[rows] = State.STATED
        indices[rows] = code
        if entry_codes is not None:
            entry_codes[rows] = len(entries)
            entries.append(statement)
        if root_change is not None:
            root_codes, root_states, root_marks, root_values, root_index = root_change
            for previous, selected in _by_code(rows, root_codes):
                value = _insert_leaf(root_values[previous] if previous >= 0 else {}, leaf, raw)
                root_code = root_index.setdefault(model_value_key(value), len(root_values))
                if root_code == len(root_values):
                    root_values.append(owned_value(value))
                root_codes[selected] = root_code
            for old_place, selected in _by_code(rows, root_marks):
                root_marks[selected] = places.ordered((old_place, site))[0] if old_place >= 0 else site
            root_states[rows] = State.STATED
            if root_entries is not None:
                root_entries.write(rows, leaf, statement)

    marks = immutable(marks, np.int64)
    states = immutable(states, np.uint8)
    if root_change is not None:
        root_codes, root_states, root_marks, root_values, _ = root_change
        root_columns[head] = ValueColumn(
            immutable(root_states, np.uint8),
            immutable(root_marks, np.int64),
            immutable(root_codes, np.int32),
            tuple(root_values),
            None if root_entries is None else root_entries.freeze(),
            entry_places((entry for _, entry, _ in assignments), places, root.entry_places)
            if equipment and isinstance(root, ValueColumn)
            else None,
        )
    if isinstance(column, ReferenceColumn):
        written: Column = replace(column, targets=immutable(indices, np.int64), state=states, place=marks)
    else:
        written = ValueColumn(
            states,
            marks,
            immutable(indices, np.int32),
            tuple(values),
            None if entry_codes is None else (immutable(entry_codes, np.int32), tuple(entries)),
        )
    effect = _effective(table, written, path, place_codes.astype(np.int64), bundles)
    updated = table._with_fields(columns={**root_columns, path: written}, effective={path: effect})  # pyright: ignore[reportPrivateUsage]
    return with_equipment_places(updated) if equipment else updated


def _composes(position: Cells, equipment: bool, statement: Entry) -> bool:
    """Say whether a statement composes with the placed value that its rows already hold."""
    return (
        position.get("combine") == "deferred_union"
        or isinstance(statement.value, dict)
        and (
            position.get("con") == "Map"
            or equipment
            and position.get("con") == "Record"
            or position.get("con") == "OneOf"
            and value_position(position, statement).get("con") in {"Map", "Record"}
        )
    )


class _ComposedValues:
    """A value column while statements are composed with what its rows already hold."""

    def __init__(self, table: Table, path: str, column: ValueColumn) -> None:
        self._table, self._path = table, path
        column = bind_placed_entries(column)
        self._values = list(column.pool)
        self._indexes = {model_value_key(value): index for index, value in enumerate(self._values)}
        self._codes = column.codes.copy()
        # A column that holds values without entries composes from its values and stays without entries.
        entries = column.entries
        if entries is None and not (column.codes >= 0).any():
            entries = column.codes, ()
        self._entry_ids = None if entries is None else entries[0].copy()
        self._entries = None if entries is None else list(entries[1])
        self._entry_places = dict(column.entry_places or {}) if path in equipment_fields(table.kind) else None

    def write(self, rows: Ints, statement: Entry, marks: Ints, places: PlaceIndex) -> None:
        """Merge one statement into its rows. `marks` are the rows' marks before the statement."""
        table, path = self._table, self._path
        position = field(table.kind, path)
        for previous, selected in _by_code(rows, self._codes if self._entry_ids is None else self._entry_ids):
            written = statement
            if previous >= 0:
                if self._entries is None:
                    holder = places.place(int(marks[int(selected[0])]))
                    refusals: list[Refusal] = []
                    original = producer_entry(self._values[previous], holder, refusals)
                    if refusals:
                        raise Refused(refusals)
                    original = supplied_value(table.kind, path, original, position)
                else:
                    original = self._entries[previous]
                conflicts: list[CompositionConflict] = []
                try:
                    written = compose(original, statement, (path,), conflicts=conflicts)
                except Refused as error:
                    row = int(selected[0])
                    identity = table.identity(row) if isinstance(table, LinkTable) else table.addresses[row]
                    references = {(path, *steps) for steps, _, _ in equipment_leaves(position, statement)}
                    advice: dict[tuple[Place, ...], CompositionConflict] = {
                        (conflict.left.place, conflict.right.place): conflict
                        for conflict in conflicts
                        if conflict.path in references
                    }
                    raise Refused(
                        tuple(
                            replace(
                                issue,
                                message=f"{identity}: {issue.message}"
                                + (
                                    component_agreement_advice(
                                        ".".join(conflict.path),
                                        identity,
                                        (conflict.left.place, conflict.right.place),
                                    )
                                    if (conflict := advice.get(issue.places)) is not None
                                    else ""
                                ),
                                elements=(identity,),
                            )
                            if issue.rule == "stated-twice"
                            else issue
                            for issue in error.refusals
                        )
                    ) from None
            raw = plain_value(written)
            code = self._indexes.setdefault(model_value_key(raw), len(self._values))
            if code == len(self._values):
                self._values.append(owned_value(raw))
            self._codes[selected] = code
            if self._entries is not None and self._entry_ids is not None:
                self._entry_ids[selected] = len(self._entries)
                self._entries.append(written)
        if self._entry_places is not None:
            add_entry_places(self._entry_places, (statement,), places)

    def column(self, marks: Ints, states: object) -> ValueColumn:
        return ValueColumn(
            immutable(states, np.uint8),
            marks,
            immutable(self._codes, np.int32),
            tuple(self._values),
            None
            if self._entries is None or self._entry_ids is None
            else (immutable(self._entry_ids, np.int32), tuple(self._entries)),
            None if self._entry_places is None else MappingProxyType(self._entry_places),
        )


class _CompositionRun:
    """Statements composed one after another into one working copy of a field."""

    def __init__(self, table: Table, path: str, column: ValueColumn) -> None:
        self._table, self._path = table, path
        self._sets = _PlaceSets(table, path, column)
        self._values = _ComposedValues(table, path, column)
        self._states = column.state.copy()

    def write(self, rows: Ints, statement: Entry, site: int, places: PlaceIndex) -> None:
        self._values.write(rows, statement, self._sets.marks, places)
        self._sets.add(rows, site, places)
        self._states[rows] = State.STATED

    def table(self) -> Table:
        table, path = self._table, self._path
        written = self._values.column(immutable(self._sets.marks, np.int64), self._states)
        effect = _effective(table, written, path, self._sets.codes, self._sets.bundles)
        updated = table._with_fields(columns={path: written}, effective={path: effect})  # pyright: ignore[reportPrivateUsage]
        return with_equipment_places(updated) if path in equipment_fields(table.kind) else updated


def _assign_in_order(
    tables: dict[str, Table],
    kind: str,
    path: str,
    assignments: Sequence[Assignment],
    places: PlaceIndex,
    read_tables: Mapping[str, Table] | None,
) -> Table:
    """Apply statements in order, sharing a working copy for consecutive compositions."""
    position = field(kind, path)
    equipment = field_steps(path)[0] in equipment_fields(kind)
    receive = receiver(kind, path)
    # Where `assign` does more for a field than write its column, every statement goes through it.
    plain = (
        len(field_steps(path)) == 1
        and (kind, path) not in _RULE_ROSTERS
        and not (receive is not None and receive.agreement == "union")
        and assignment_receiver(kind, path) is None
        and not (kind == "links" and path in DIRECTIONAL_FIELDS)
    )
    reads = tables if read_tables is None else read_tables
    run: _CompositionRun | None = None
    for rows, entry, axes in assignments:
        if (
            plain
            and axes is None
            and (isinstance(entry.value, dict) or position.get("combine") == "deferred_union")
        ):
            # The same steps, in the same order, as `assign` takes before it writes.
            statement = equipment_assignment(reads, kind, path, entry) if equipment else entry
            site = places.add(statement.place)
            projected_value(statement, position)
            column = None if run is not None else _stated_column(tables[kind], path)
            if (run is not None or isinstance(column, ValueColumn)) and _composes(
                position, equipment, statement
            ):
                if run is None:
                    assert isinstance(column, ValueColumn)
                    run = _CompositionRun(tables[kind], path, column)
                run.write(rows, statement, site, places)
                continue
        if run is not None:
            tables[kind] = run.table()
            run = None
        tables[kind] = assign(tables, kind, path, rows, entry, places, read_tables=read_tables, axes=axes)
    if run is not None:
        tables[kind] = run.table()
    return tables[kind]


def _stated_column(table: Table, path: str) -> Column:
    try:
        return table.column(path)
    except Refused:
        return _empty(table, path)


def assign(
    tables: Mapping[str, Table],
    kind: str,
    path: str,
    rows: Ints,
    statement: Entry,
    places: PlaceIndex,
    *,
    read_tables: Mapping[str, Table] | None = None,
    axes: BoundAxes | None = None,
) -> Table:
    table = tables[kind]
    reads = tables if read_tables is None else read_tables
    position = field(kind, path)
    equipment = field_steps(path)[0] in equipment_fields(kind)
    if equipment:
        statement = equipment_assignment(reads, kind, path, statement)
    site = places.add(statement.place)
    receive = receiver(kind, path)
    raw = projected_value(statement, field(kind, path))
    if receive is not None and receive.agreement == "union":
        chosen = select_contribution(reads, receive.target, statement)
        return add_contribution(table, path, rows, chosen, statement, places)
    demand_targets = None
    if (kind, path) == ("questions", "demands"):
        if not len(rows):
            return table
        demand_targets = _question_demand_targets(reads, statement)
        check_question_demand_selection(
            demand_targets, statement, lambda slot: table.addresses[int(rows[slot])]
        )
    column = _stated_column(table, path)
    if isinstance(raw, Mapping) and (
        kind == "links" and path in DIRECTIONAL_FIELDS or (kind, path) == ("demands", "scale")
    ):
        assert isinstance(column, (NumericColumn, ValueColumn))
        column = as_values(column)
    target: int | Ints | None = None
    target_table = None
    if (destination := assignment_receiver(kind, path)) is not None:
        target_table = reads[destination.target]
        chosen = _assignment_target(reads, target_table, path, statement, rows, axes)
        if axes is None:
            target = int(chosen[0])
            raw = target_table.addresses[target]
        else:
            target = chosen.ravel()
        column = _reference_column(column, target_table)
    changed = rows
    if (
        isinstance(table, LinkTable)
        and path in DIRECTIONAL_FIELDS
        and isinstance(raw, Mapping)
        and (ends := table._end_names) is not None  # pyright: ignore[reportPrivateUsage]
    ):
        # The same map in another spelling of the ends only adds its place.
        changed = rows[~ends.agreeing(cast(ValueColumn, column), path, statement, raw, rows)]
    merge_map = (
        isinstance(column, ValueColumn)
        and _composes(position, equipment, statement)
        and not (kind == "links" and path in DIRECTIONAL_FIELDS)
    )
    if isinstance(target, np.ndarray) and isinstance(column, ReferenceColumn):
        conflicts = (column.state[rows] == State.STATED) & (column.targets[rows] != target)
        if conflicts.any():
            for current, selected in zip(rows[conflicts], target[conflicts], strict=True):
                _compare(
                    table,
                    column,
                    path,
                    immutable([current], np.int64),
                    reads[column.target_kind].addresses[int(selected)],
                    statement,
                    places,
                )
    elif not merge_map and (kind, path) != ("physical", "segments"):
        _compare(table, column, path, changed, raw, statement, places)
    merged = None
    if merge_map:
        assert isinstance(column, ValueColumn)
        merged = _ComposedValues(table, path, column)
        merged.write(rows, statement, column.place, places)
    sets = _PlaceSets(table, path, column)
    sets.add(rows, site, places)
    marks = immutable(sets.marks, np.int64)
    states = _stated(column, rows)
    if isinstance(column, NumericColumn):
        written: Column = _numeric(column, rows, cast(int | float, raw), marks, states)
    elif isinstance(column, FlagColumn):
        values = column.values.copy()
        values[rows] = cast(bool, raw)
        written = flags(immutable(values, np.bool_), marks)
    elif isinstance(column, ReferenceColumn):
        assert target is not None
        targets = column.targets.copy()
        targets[rows] = target
        written = replace(column, targets=immutable(targets, np.int64), state=states, place=marks)
    else:
        assert isinstance(column, ValueColumn)
        written = (
            merged.column(marks, states)
            if merged is not None
            else _write_values(column, ((changed, raw),), marks, states, statement, (kind, path))
        )
    effect = _effective(table, written, path, sets.codes, sets.bundles)
    if isinstance(table, LinkTable) and path == "metric" and isinstance(written, ValueColumn):
        pending = cast(LinkTable, table._with_fields(columns={path: written}, effective={path: effect}))  # pyright: ignore[reportPrivateUsage]
        effect = effective_metric(pending, reads["nodes"], reads["link_members"], places, [])

    columns = {path: written}
    head, *tail = field_steps(path)
    root = _record_column(table, head) if tail else None
    if isinstance(root, ValueColumn):
        _check_map_path(table, path, rows, statement, places)
        leaf = tuple(tail)
        entries = _MapEntries(root) if root.entries is not None else None
        marks_by_entry = root.entry_places
        if merge_map and isinstance(written, ValueColumn):
            for code, affected in _by_code(rows, written.codes):
                root = _map_leaf(root, leaf, affected, written.pool[code], site, places)
        else:
            root = _map_leaf(root, leaf, rows, raw, site, places)
        if entries is not None:
            if merge_map and isinstance(written, ValueColumn) and written.entries is not None:
                leaf_codes, leaf_entries = written.entries
                for code, affected in _by_code(rows, leaf_codes):
                    entries.write(affected, leaf, leaf_entries[code])
            else:
                entries.write(rows, leaf, statement)
            root = replace(
                root,
                entries=entries.freeze(),
                entry_places=entry_places((statement,), places, marks_by_entry) if equipment else None,
            )
        columns[head] = root
    updated = table._with_fields(columns=columns, effective={path: effect})  # pyright: ignore[reportPrivateUsage]
    if (kind, path) in _RULE_ROSTERS:
        updated = _assign_roster(updated, path, rows, statement, reads, places, demand_targets)
    return with_equipment_places(updated) if equipment else updated


def _question_demand_targets(reads: Mapping[str, Table], statement: Entry) -> Ints:
    selected = select_entry(reads, "demands", statement)
    demands = reads["demands"]
    groups = cast(FlagColumn, demands.column("is_set")).values
    if groups[selected].any():
        members = demands.rows(f"/{address}/**" for address in demands.address(selected[groups[selected]]))
        selected = union_blocks((selected[~groups[selected]], members[~groups[members]]), 1)
    return selected


def _assign_roster(
    table: Table,
    path: str,
    rows: Ints,
    statement: Entry,
    reads: Mapping[str, Table],
    places: PlaceIndex,
    selected: Ints | None,
) -> Table:
    prior = table.relation(path)
    target = prior.target_kind
    if selected is None:
        assert path == "segments" and isinstance(statement.value, tuple)
        physical = reads[target]
        selected = concat(
            [
                one_reference(physical, select_entry(reads, target, item), item, "a segment", "carrier")
                for item in statement.value
            ]
        )
    changed = set(map(int, rows))
    new_rows: list[Ints] = []
    marks: list[tuple[int, ...] | None] = []
    site = places.add(statement.place)
    for index, code in enumerate(prior.places):
        old = prior.pool[int(code)] if code >= 0 else ()
        targets = prior.targets_at(index)
        if index in changed:
            if old and not equal_rows(targets, selected):
                raise refuse(
                    "stated-twice",
                    f"{table.addresses[index]}: conflicting statements for {path}",
                    *(places.place(code) for code in old),
                    statement.place,
                    elements=(table.addresses[index],),
                )
            targets = selected
            old = places.ordered((*old, site))
        new_rows.append(targets)
        marks.append(old or None)
    admit(sum(map(len, new_rows)), f"{table.kind} {path}", statement.place)
    resolved = relation(new_rows, marks, target)
    if (table.kind, path) == ("physical", "segments"):
        canonical = segments_column(resolved, reads[target])
        effect = replace(table.effective(path), value=canonical)
        return table._with_fields(  # pyright: ignore[reportPrivateUsage]
            columns={path: canonical}, relations={path: resolved}, effective={path: effect}
        )
    return table._with_fields(relations={path: resolved})  # pyright: ignore[reportPrivateUsage]


def select_contribution(tables: Mapping[str, Table], target: str, statement: Entry) -> Ints:
    chosen = select_entry(tables, target, statement)
    if not len(chosen) and statement.value != ():
        raise refuse("selection-finds-nothing", "rule's contribution finds nothing", statement.place)
    return chosen


def add_contribution(
    table: Table, path: str, rows: Ints, targets: Ints, statement: Entry, places: PlaceIndex
) -> Table:
    prior = table.relation(path)
    site = places.add(statement.place)
    changed = {int(row) for row in rows}
    admit(len(prior.targets) + len(changed) * len(targets), f"{table.kind} {path}", statement.place)
    marks: list[tuple[int, ...] | None] = []
    for row, code in enumerate(prior.places):
        old = prior.pool[int(code)] if code >= 0 else ()
        marks.append(places.ordered((*old, site)) if row in changed else old or None)
    rosters = (
        union_blocks((prior.targets_at(row), targets), 1) if row in changed else prior.targets_at(row)
        for row in range(len(table))
    )
    return table._with_fields(relations={path: relation(rosters, marks, prior.target_kind)})  # pyright: ignore[reportPrivateUsage]
