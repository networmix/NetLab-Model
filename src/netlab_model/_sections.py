"""Build the generic section tables and their declared references."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from typing import cast

import numpy as np

from ._address_resolution import merge_context_rows
from ._addressing import Addresses
from ._agreement import agree_resolved, equal_rows, packed_rows, resolve_contributions
from ._blueprints import instance_body
from ._columns import (
    Column,
    Effective,
    FlagColumn,
    Ints,
    PlaceIndex,
    ReferenceColumn,
    Relation,
    State,
    ValueColumn,
    constant,
    entry_places,
    immutable,
    place_relation,
    references,
    source_kinds,
    value_column,
)
from ._domains import DomainMembership
from ._equipment_tables import with_equipment_places
from ._field_rules import (
    ConditionPath,
    Receiver,
    condition_path,
    equipment_fields,
    position_receiver,
    require_receiver,
)
from ._flat import FlatRows
from ._grammar import (
    HOLDS,
    address_parts,
    bare_selection,
    conditional_selection,
    equipment_leaves,
    failure_shape,
    is_reference,
    selection_with_options,
)
from ._layout import (
    EMPTY,
    Layout,
    Population,
    RelationOrder,
    RowsFill,
    block_relation,
    concat,
    empty_selection_members,
    gather,
    inherit_sources,
    pattern_of,
    rank_rows,
    union_blocks,
)
from ._members import batches
from ._network import Network
from ._order import Access
from ._patterns import Pattern, member_indices
from ._physical import Geometry
from ._projections import JoinedPool, Projection, project
from ._records import (
    AddressParts,
    Entry,
    Index,
    Place,
    RecordValue,
    Refusal,
    Refused,
    SegmentNames,
    binding_uses,
    component_agreement_advice,
    fields,
    match_leaves,
    model_value_key,
    plain_value,
    refuse,
    relation_refusals,
    value_key,
)
from ._resolution import (
    IncompleteFamily,
    address_bindings,
    batch_width,
    held,
    population_address,
    referenced_variables,
    resolve,
)
from ._schema import (
    FIELD_EXCLUSIONS,
    address_start,
    column_fields,
    derived,
    generic_fields,
    kind_cells,
    mapping,
    named_type,
    record_role,
    relation_fields,
)
from ._schema import field as field_spec
from ._schema import names as schema_names
from ._selection import recursive_address, select_entry
from ._size import admit
from ._statements import bound_condition_rows, check_bound_operands
from ._tables import Table

_GENERIC = (
    "physical",
    "domains",
    "failures",
    "maintenance",
    "campaigns",
    "health",
    "components",
    "results",
)


def excluded_field_refusals(tables: Mapping[str, Table], places: PlaceIndex) -> Iterator[Refusal]:
    for kind, pairs in FIELD_EXCLUSIONS.items():
        table = tables[kind]
        for first, second in pairs:
            left, right = table.get_column(first), table.get_column(second)
            if left is None or right is None:
                continue
            rows = ((left.state == State.STATED) & (right.state == State.STATED)).nonzero()[0]
            if not len(rows):
                continue
            left_places = table.get_effective(first)
            right_places = table.get_effective(second)
            a = table._statement_places(first, left.place) if left_places is None else left_places.places  # pyright: ignore[reportPrivateUsage]
            b = table._statement_places(second, right.place) if right_places is None else right_places.places  # pyright: ignore[reportPrivateUsage]
            for row in rows:
                name = table.addresses[int(row)]
                marks = (*a.pool[int(a.places[row])], *b.pool[int(b.places[row])])
                yield Refusal(
                    "rule-refused",
                    f"{name}: write either {first} or {second}",
                    tuple(places.place(code) for code in places.ordered(marks)),
                    (name,),
                )


def _members_of(
    fills: RowsFill,
    records: Mapping[str, Entry],
    blueprints: Mapping[str, Entry],
    refusals: list[Refusal],
    parent: Population | None = None,
    instance: tuple[str, Place] | None = None,
) -> None:
    for batch in batches(records, refusals, fills.kind):
        name, entry = batch.name, batch.body
        if isinstance(entry, FlatRows):
            fills.add_rows(entry, parent)
            continue
        group = None
        try:
            body = fields(entry, name)
            width, counted = batch_width(batch, instance)
            group = fills.add(
                name, parent, width, counted, entry, body, space=batch.space, origin=batch.family
            )
            if not group.size:
                continue
            address = population_address(group)
            body, takes_blueprint = instance_body(entry, fills.kind, address, blueprints)
            group.body = body
            child_instance = (address, entry.place) if takes_blueprint else instance
            held = body.get(fills.kind)
            if held is not None and not is_reference(held, fills.kind):
                _members_of(fills, fields(held, fills.kind), blueprints, refusals, group, child_instance)
        except Refused as error:
            if group is not None:
                group.incomplete = True
            refusals.extend(error.refusals)


def projected_fields(kind: str, names: Iterable[str]) -> list[str]:
    projected = set(names)
    projected.difference_update(generic_fields(), HOLDS.get(kind, ()), derived(kind), relation_fields(kind))
    if kind == "physical":
        projected.discard("ends")
    return sorted(projected)


def _segment_value_key(value: RecordValue) -> object:
    # Packed names and the equivalent ordinary sequence share a pool slot.
    if isinstance(value, (list, tuple)) and all(type(part) is str for part in value):
        return tuple(value)
    return model_value_key(value)


def generic_tables(
    sections: Mapping[str, Entry],
    blueprints: Mapping[str, Entry],
    places: PlaceIndex,
    refusals: list[Refusal],
) -> tuple[dict[str, RowsFill], dict[str, Layout], dict[str, Table]]:
    fills: dict[str, RowsFill] = {}
    layouts: dict[str, Layout] = {}
    tables: dict[str, Table] = {}
    for kind in _GENERIC:
        fill = RowsFill(places, kind)
        fills[kind] = fill
        records = held(sections, kind)
        _members_of(fill, records, blueprints, refusals)
        layout = layouts[kind] = fill.layout()
        sizes = fill.sizes()
        names = set(column_fields(kind))
        facets = (
            tuple(
                name
                for name in mapping(kind_cells(kind).get("fields", {}))
                if field_spec(kind, name).get("con") == "Record"
            )
            if kind == "domains"
            else ()
        )
        for rows in fill.flat.values():
            names.update(rows.keys)
        for _, group in fill.declarations():
            if facets:
                leaves = {
                    f"{name}.{key}": value
                    for name in facets
                    if (facet := group.body.get(name)) is not None
                    for key, value in fields(facet, name).items()
                }
                if leaves:
                    group.body = {**group.body, **leaves}
            names.update(group.body)
        cols: dict[str, Column] = {}
        for name in projected_fields(kind, names):
            position = field_spec(kind, name)
            if position.get("type") in {"integer", "number"}:
                cols[name] = fill.numeric(name, sizes, layout.order)
            else:
                identity = value_key if kind == "results" else model_value_key
                if kind == "physical" and name == "segments":
                    identity = _segment_value_key
                cols[name] = fill.value(
                    name,
                    sizes,
                    layout.order,
                    identity=identity,
                    keep_entries=position.get("con") == "Map"
                    or position.get("distinct") is True
                    or position.get("use") == "Studies"
                    or (kind == "domains" and name in {"forwarding", "meshes", "drain", "max_unavailable"})
                    or kind in ("health", "maintenance", "campaigns")
                    or name in equipment_fields(kind)
                    or (kind == "results" and name in {"model", "case", "forwarding", "offers"}),
                )
        if kind == "failures":
            roles = [
                record_role(kind, group.body, any(child.size for child in group.children.values()))
                for group in fill.groups
            ]
            column = value_column(
                (cast(str, role["role"]) for role in roles),
                [places.add(group.entry.place) for group in fill.groups],
            )
            member = fill.blocks(list(range(len(fill.groups))), sizes, layout.order, np.int64)
            cols["failure_kind"] = column.take(member)
            for role, group in zip(roles, fill.groups, strict=True):
                if not group.size or group.incomplete:
                    continue
                address = population_address(group)
                issues = failure_shape(group.body, role, group.entry.place, f"failure record {address!r}")
                refusals.extend(replace(issue, elements=(address,)) for issue in issues)
        tables[kind] = fill.freeze(layout, cols)
    return fills, layouts, tables


def _reference_block(
    writer: Population | None,
    receiver: Receiver,
    value: Entry,
    tables: Mapping[str, Table],
    fills: Mapping[str, RowsFill],
    layouts: Mapping[str, Layout],
    *,
    local_rows: Ints | None = None,
    rooted: bool = False,
) -> Ints:
    target = receiver.target
    if (
        writer is not None
        and writer.owner_kind == target == "physical"
        and receiver.population in {"with_ends", "place"}
        and local_rows is None
        and not rooted
    ):
        row = _root_row(writer, value, fills[target], layouts[target])
        if row is not None:
            return row
    bindings = check_bound_operands(
        value, target, None if rooted else writer, local_rows=local_rows, tables=tables
    )
    fill = fills.get(target)
    if fill is None and writer is not None:
        return select_entry(tables, target, value)

    def holders() -> Iterator[tuple[str, Population]]:
        holder = None if writer is None else writer.parent
        while holder is not None:
            yield holder.owner_kind, holder
            holder = holder.parent

    parent = address_start("root" if rooted else receiver.scope, target, holders())
    contexts = (1 if writer is None else writer.size) if local_rows is None else len(local_rows)

    def selected_row(statement: Entry, local: int) -> Ints:
        return _reference_block(
            writer,
            receiver,
            statement,
            tables,
            fills,
            layouts,
            local_rows=np.asarray([local], dtype=np.int64),
            rooted=rooted,
        )

    if (
        writer is not None
        and (selected := bound_condition_rows(value, writer, selected_row, bindings, local_rows=local_rows))
        is not None
    ):
        return selected

    def holder_scopes(holder: Population) -> tuple[list[str], Ints]:
        assert writer is not None
        rows = np.arange(writer.size, dtype=np.int64) if local_rows is None else local_rows
        child = writer
        while child is not holder:
            rows = rows // child.width
            assert child.parent is not None
            child = child.parent
        holders, inverse = np.unique(rows, return_inverse=True)  # pyright: ignore[reportUnknownMemberType]
        return [population_address(holder, int(row)) for row in holders], inverse

    def scoped_links(clause: Entry) -> Ints:
        assert clause.address is not None
        if parent is None or clause.address[0]:
            return select_entry(tables, target, clause)
        if parent.size == 1:
            return select_entry(tables, target, clause, population_address(parent))
        scopes, inverse = holder_scopes(parent)
        choices = [select_entry(tables, target, clause, holder) for holder in scopes]
        packed = np.full((len(choices), max(map(len, choices), default=0)), -1, dtype=np.int64)
        for row, selected in enumerate(choices):
            packed[row, : len(selected)] = selected
        return packed[inverse]

    def address_rows(clause: Entry) -> Ints:
        assert clause.address is not None
        bound = referenced_variables(clause)
        if target == "links":
            if bound:
                assert writer is not None
                prefixes = None
                if parent is not None and not clause.address[0]:
                    scopes, inverse = holder_scopes(parent)
                    steps = [address_parts(Entry(holder, clause.place), "holder")[1] for holder in scopes]
                    prefixes = [steps[int(index)] for index in inverse]
                members = layouts[target].addresses.bound_match(
                    clause,
                    address_bindings(writer, clause, local_rows=local_rows),
                    contexts,
                    prefixes=prefixes,
                )
                owners = cast(ReferenceColumn, tables[target].column("member")).targets
                start = owners.searchsorted(members, side="left")  # pyright: ignore[reportUnknownMemberType]
                stop = owners.searchsorted(members, side="right")  # pyright: ignore[reportUnknownMemberType]
                admit(start.size * int((stop - start).max(initial=0)), "reference", clause.place)
                wires = start[:, :, None] + np.arange(int((stop - start).max(initial=0)))
                wires[wires >= stop[:, :, None]] = -1
                rows = wires.reshape(contexts, -1)
                return rows
            return scoped_links(clause)
        # A root ** over the full physical tree includes every row, even holders.
        # The receiver forms a set in address order, independent of declaration order.
        if (
            target == "physical"
            and receiver.population == "every_level"
            and (parent is None or clause.address[0])
            and clause.address[1] == (("**", None),)
        ):
            return np.arange(len(tables[target]), dtype=np.int64)
        if writer is None:
            # A standalone root selection has no member bindings. The frozen
            # address shapes still use the same address-step walk.
            addresses = tables[target].addresses
            assert isinstance(addresses, Addresses)
            if clause.address[1] == (("**", None),):
                return np.arange(len(addresses), dtype=np.int64)
            return addresses.match(clause.address[1], clause, label="reference")
        assert fill is not None
        matches = resolve(
            fill.roots,
            clause,
            "reference",
            parent,
            writer=writer,
            local_rows=local_rows,
            allow_empty=True,
        )
        if receiver.population == "leaves" and recursive_address(clause.address):
            matches = [(group, block) for group, block in matches if group.is_leaf]
        selected = [
            replace(block, rows=rank_rows(layouts[target].rank, block.rows + (block.rows >= 0) * group.start))
            for group, block in matches
        ]
        if not selected:
            return EMPTY
        picked = merge_context_rows(selected, contexts, clause, "reference")
        if picked.shape[1] > 1:
            picked = union_blocks((picked,), len(picked))
        elif len(picked) == 1:
            return picked[0]
        if picked.ndim == 1 or bound or local_rows is not None:
            return picked
        admit(writer.size * picked.shape[1], "reference", clause.place)
        return picked.repeat(writer.width, axis=0)

    def lookup(clause: Entry) -> Ints:
        if clause.address is None:
            clause = replace(clause, address=address_parts(clause, "reference"))
        assert clause.address is not None
        rows = address_rows(clause)
        if rows.size and recursive_address(clause.address):
            table = tables[target]
            if receiver.population == "leaves" and writer is None:
                eligible = cast(FlagColumn, table.column("is_leaf")).values
            elif receiver.population == "forwarding_links":
                eligible = cast(FlagColumn, table.column("forwards")).values
            elif receiver.population == "failure_domains":
                eligible = table.column("failure").state == State.STATED
            else:
                return packed_rows(rows)
            present = rows >= 0
            present[present] = eligible[rows[present]]
            if rows.ndim == 1:
                return rows[present]
            rows[~present] = -1
        return packed_rows(rows)

    def operand_lookup(kind: str, clause: Entry) -> Ints:
        scope = cast(str, named_type("Condition")["operand_scope"])
        return _reference_block(
            writer,
            Receiver(kind, "reference", scope),
            clause,
            tables,
            fills,
            layouts,
            local_rows=local_rows,
        )

    return packed_rows(
        select_entry(
            tables,
            target,
            value,
            lookup=lookup,
            contexts=contexts,
            operand_lookup=operand_lookup
            if writer is not None and writer.parent is not None and not rooted
            else None,
        )
    )


@dataclass(frozen=True, slots=True)
class SegmentPublication:
    pending: list[tuple[int, Entry]]
    rosters: list[Ints]
    places: list[int]
    relation: Relation
    columns: dict[str, Column]


def _root_row(group: Population, item: Entry, fill: RowsFill, layout: Layout) -> Ints | None:
    address = item.address
    if address is None or (group.parent is not None and not address[0]) or len(address[1]) != 1:
        return None
    name, index = address[1][0]
    target = fill.roots.get(name)
    if (
        index is not None
        or target is None
        or target.variants
        or target.incomplete
        or target.space is not None
        or target.size != 1
    ):
        return None
    return layout.rank[target.start : target.start + 1]


def segments(
    fills: Mapping[str, RowsFill],
    layouts: Mapping[str, Layout],
    tables: dict[str, Table],
    refusals: list[Refusal],
    order: RelationOrder | None = None,
    previous: SegmentPublication | None = None,
) -> SegmentPublication:
    kind = "physical"
    fill, layout, physical = fills[kind], layouts[kind], tables[kind]

    def resolve_segments(group: Population, statement: Entry) -> Ints:
        if isinstance(statement, SegmentNames):
            positions = np.fromiter(
                (fill.roots[key].start for key in statement.names), np.int64, len(statement.names)
            )
            return layout.rank[positions]
        assert isinstance(statement.value, tuple)
        if not statement.value:
            raise refuse("selection-finds-nothing", "segments names no physical element", statement.place)
        receiver = require_receiver(kind, "segments")
        members = [
            one_reference(
                physical,
                _reference_block(group, receiver, item, tables, fills, layouts),
                item,
                "a segment",
                "carrier",
            )
            for item in statement.value
        ]
        if any(item.ndim == 2 for item in members):
            return np.concatenate(  # pyright: ignore[reportUnknownMemberType]
                [np.broadcast_to(item, (group.size, 1)) for item in members],  # pyright: ignore[reportUnknownMemberType]
                axis=1,
            )
        return concat(members)

    candidates = (
        previous.pending
        if previous is not None
        else [
            (index, entry)
            for index, group in enumerate(fill.groups)
            if group.size and (entry := group.body.get("segments")) is not None
        ]
    )
    pending: list[tuple[int, Entry]] = []
    resolved: list[tuple[int, Ints, int]] = []
    for index, entry in candidates:
        group = fill.groups[index]
        if order is not None and order(group, "segments", entry) is None:
            pending.append((index, entry))
            continue
        try:
            rows = agree_resolved(
                entry, lambda statement: resolve_segments(group, statement), equal_rows, "segments"
            )
        except Refused as error:
            refusals.extend(relation_refusals(error, group.owner_kind, group, entry))
        except IncompleteFamily:
            pending.append((index, entry))
        else:
            resolved.append((index, rows, fill.places.add(entry.place)))
    if previous is not None and not resolved:
        return previous
    else:
        rosters = previous.rosters.copy() if previous is not None else [EMPTY] * len(fill.groups)
        places = previous.places.copy() if previous is not None else [-1] * len(fill.groups)
        for index, rows, place in resolved:
            rosters[index], places[index] = rows, place
        relation = block_relation(fill.groups, rosters, places, layout.order, kind, "segments")
        columns: dict[str, Column] = {}
        if (relation.places >= 0).any():
            columns["segments"] = segments_column(relation, physical)
        publication = SegmentPublication(pending, rosters, places, relation, columns)
    tables[kind] = physical._with_fields(  # pyright: ignore[reportPrivateUsage]
        columns=publication.columns, relations={"segments": publication.relation}
    )
    return publication


def segments_column(relation: Relation, physical: Table) -> ValueColumn:
    marks = cast(list[int], relation.places.tolist())
    addresses = physical.addresses
    assert isinstance(addresses, Addresses)
    render_rows = addresses._render_rows  # pyright: ignore[reportPrivateUsage]
    return value_column(
        (
            render_rows(relation.targets_at(row).tolist()) if code >= 0 else None
            for row, code in enumerate(marks)
        ),
        [relation.pool[code][0] if code >= 0 else -1 for code in marks],
        identity=lambda names: names,
    )


def one_reference(
    table: Table, rows: Ints, entry: Entry, label: str, noun: str = "place", advice: str = ""
) -> Ints:
    if rows.ndim == 1 and len(rows) == 1 and rows[0] >= 0:
        return rows
    view = rows.reshape(1, -1) if rows.ndim == 1 else rows
    sizes = (view >= 0).sum(axis=1)
    if len(plural := (sizes > 1).nonzero()[0]):
        selected = view[int(plural[0])]
        addresses = tuple(table.address(selected[selected >= 0][:2]))
        raise refuse(
            "names-two", f"{label} names more than one {noun}{advice}", entry.place, elements=addresses
        )
    if rows.shape[-1] != 1 or (rows < 0).any():
        raise refuse("selection-finds-nothing", f"{label} must name one {noun}{advice}", entry.place)
    return rows


def component_targets(
    table: Table, entry: Entry, select: Callable[[Entry], Ints], path: str, writer: Population | None = None
) -> Ints:
    def chosen(statement: Entry) -> Ints:
        try:
            rows = select(statement)
        except Refused as error:
            raise Refused(
                tuple(
                    replace(
                        issue,
                        places=(statement.place,),
                        message=issue.message + ". Write the address of a defined component.",
                    )
                    if issue.rule == "name-does-not-resolve"
                    else issue
                    for issue in error.refusals
                )
            ) from error
        selected = rows[rows >= 0]
        holders = cast(ReferenceColumn, table.column("holder"))
        parents = holders.targets[selected]
        held = parents >= 0
        operand = bare_selection(statement, (table.kind,)) or statement
        if isinstance(operand.value, tuple) and len(operand.value) == 1:
            operand = operand.value[0]
        parts = operand.address
        held_family = (
            parts is not None
            and parts[1][-1][1] is None
            and all(name not in {"*", "**"} for name, _ in parts[1])
            and len(parents) > 0
            and held.all()
            and (parents == parents[0]).all()
        )
        if not held_family:
            one_reference(
                table,
                rows,
                statement,
                path,
                "component",
                ". Write a name or selection that finds one component.",
            )
        if held.any():
            name = table.addresses[int(selected[held][0])]
            raise refuse(
                "wrong-kind",
                f"{path}: {name!r} is held by another component. "
                "Define a top-level component and name it here.",
                statement.place,
                elements=(name,),
            )
        return rows

    try:
        return agree_resolved(entry, chosen, equal_rows, path)
    except Refused as error:
        statements = {part.place for part in (entry, *entry.others)}
        member = None if writer is None else population_address(writer)
        raise Refused(
            tuple(
                replace(
                    issue,
                    message=issue.message
                    + component_agreement_advice(
                        path,
                        member,
                        tuple(place for place in issue.places if place in statements),
                    ),
                )
                if issue.rule == "stated-twice"
                else issue
                for issue in error.refusals
            )
        ) from error


def _replace_equipment(
    entry: Entry, leaves: Mapping[tuple[str, ...], str], projected: RecordValue | None = None
) -> Entry:
    if address := leaves.get(()):
        return replace(entry, value=address, address=None, agreement=None, others=())
    if isinstance(projected, (int, float)) and isinstance(entry.value, str) and entry.value.startswith("$"):
        return replace(entry, value=projected, others=())
    if not isinstance(entry.value, dict) or not leaves and not isinstance(projected, Mapping):
        return entry
    children: dict[str, dict[tuple[str, ...], str]] = {}
    for (key, *tail), address in leaves.items():
        children.setdefault(key, {})[tuple(tail)] = address
    values: Mapping[str, RecordValue] = projected if isinstance(projected, Mapping) else {}
    return replace(
        entry,
        value={
            key: _replace_equipment(child, children.get(key, {}), values.get(key))
            for key, child in entry.value.items()
        },
    )


def equipment_assignment(tables: Mapping[str, Table], kind: str, path: str, entry: Entry) -> Entry:
    leaves: dict[tuple[str, ...], str] = {}
    for steps, statement, position in equipment_leaves(field_spec(kind, path), entry):
        target = str(position["target"])
        table = tables[target]
        chosen = component_targets(
            table, statement, lambda item: select_entry(tables, target, item), ".".join((path, *steps))
        )
        leaves[steps] = table.addresses[int(chosen[0])]
    return _replace_equipment(entry, leaves)


def _equipment_population(group: Population) -> Pattern:
    return tuple(
        (name, member_indices(space) if space is not None else ((1, width),) if counted else None)
        for name, width, counted, space in pattern_of(group)
    )


_EquipmentPlan = tuple[Entry, dict[tuple[str, ...], str], list[tuple[tuple[str, ...], Table, Ints]]]


@dataclass(slots=True)
class EquipmentPublication:
    """Resolution belongs to the declarations, independently of edits to their table."""

    original: ValueColumn
    plans: dict[int, _EquipmentPlan]
    pending: dict[Population, dict[tuple[str, ...], Table | None]]

    def changed(self, tables: Mapping[str, Table]) -> bool:
        return any(
            table is not None and table is not tables[table.kind]
            for group in self.pending.values()
            for table in group.values()
        )


def read_equipment(
    kind: str,
    name: str,
    fill: RowsFill,
    layout: Layout,
    tables: dict[str, Table],
    fills: Mapping[str, RowsFill],
    layouts: Mapping[str, Layout],
    refusals: list[Refusal],
    order: RelationOrder | None,
    *,
    source_only: bool,
    previous: EquipmentPublication | None = None,
) -> EquipmentPublication | None:
    table = tables[kind]
    original = previous.original if previous is not None else table.get_column(name)
    if not isinstance(original, ValueColumn) or not len(original.pool):
        return None
    named: dict[tuple[str, AddressParts], str] = {}
    position = field_spec(kind, name)
    # Rule composition needs the materialized entries for bound counts.
    projected_entries = not source_only and isinstance(original.pool, JoinedPool)
    plans: dict[int, _EquipmentPlan] = {} if previous is None else previous.plans
    pending: dict[Population, dict[tuple[str, ...], Table | None]] = {}
    changed = previous is None
    for group in fill.groups if previous is None else previous.pending:
        entry = group.body.get(name)
        if entry is None or not group.size:
            continue
        _, fixed, varying = plans.get(group.start, (entry, {}, []))
        for steps, statement, position_at_leaf in equipment_leaves(position, entry):
            if previous is not None and steps not in previous.pending[group]:
                continue
            path = ".".join((name, *steps))
            if order is not None and order(group, path, statement) is None:
                pending.setdefault(group, {})[steps] = None
                continue
            target = tables[cast(str, position_at_leaf["target"])]
            # A written operand is selected in the current view. Its result
            # (including a diagnostic) belongs to that version of its target.
            if (
                not source_only
                and statement.agreement == "written-reference"
                and conditional_selection(statement)
            ):
                pending.setdefault(group, {})[steps] = target
                if previous is not None and (seen := previous.pending[group][steps]) is not None:
                    if seen is target:
                        continue
                    fixed.pop(steps, None)
                    varying[:] = [item for item in varying if item[0] != steps]
                    owner = id(group), id(statement)
                    refusals[:] = [r for r in refusals if r.owner is None or r.owner.relation != owner]
            changed = True
            address_key = (
                (target.kind, (True, statement.address[1]))
                if position_at_leaf["scope"] == "root"
                and statement.address is not None
                and not statement.others
                and next(binding_uses(statement), None) is None
                else None
            )
            address = None if address_key is None else named.get(address_key)
            if address is None:
                destination = position_receiver(position_at_leaf)
                assert destination is not None
                try:
                    chosen = component_targets(
                        target,
                        statement,
                        lambda item, receive=destination: _reference_block(
                            group, receive, item, tables, fills, layouts
                        ),
                        path,
                        group,
                    )
                except Refused as error:
                    reference = Access(kind, path, _equipment_population(group))
                    refusals.extend(relation_refusals(error, kind, group, statement, reference=reference))
                    continue
                except IncompleteFamily:
                    continue
                if chosen.ndim != 1:
                    varying.append((steps, target, chosen.ravel()))
                    continue
                address = target.addresses[int(chosen[0])]
                if address_key is not None:
                    named[address_key] = address
            if statement.value != address or (not source_only and statement.others):
                fixed[steps] = address
        if fixed or varying or (projected_entries and next(binding_uses(entry), None)):
            plans[group.start] = (entry, fixed, varying)
    if not changed:
        return previous
    publication = EquipmentPublication(original, plans, pending) if pending else None
    if not plans and original.entries is not None:
        column = replace(original, entry_places=entry_places(original.entries[1], fill.places, nested=True))
        tables[kind] = with_equipment_places(table._with_fields(columns={name: column}))  # pyright: ignore[reportPrivateUsage]
        return publication
    values: list[RecordValue] = []
    entries: list[Entry] = []
    blocks: list[object] = []
    for group in fill.groups:
        if not group.size or (entry := group.body.get(name)) is None:
            blocks.append(-1)
            continue
        if (plan := plans.get(group.start)) is None:
            fixed, varying = {}, []
        else:
            entry, fixed, varying = plan
        entry = _replace_equipment(entry, fixed)
        projected = project(entry, group, name) if next(binding_uses(entry), None) else plain_value(entry)
        if not varying and not isinstance(projected, Projection):
            blocks.append(len(values))
            values.append(projected)
            entries.append(entry)
            continue
        start = len(values)
        for row in range(group.size):
            replacements = {steps: target.addresses[int(rows[row])] for steps, target, rows in varying}
            value = projected.values[int(projected.codes[row])] if isinstance(projected, Projection) else None
            resolved = _replace_equipment(entry, replacements, value)
            values.append(plain_value(resolved))
            entries.append(resolved)
        blocks.append(np.arange(start, len(values), dtype=np.int32))
    size = fill.sizes()
    entry_codes = fill.blocks(blocks, size, layout.order, np.int32)
    pool = value_column(values, [-1] * len(values))
    if kind == "links":
        members = cast(ReferenceColumn, table.column("member")).targets
        entry_codes = entry_codes[members]
    present = entry_codes >= 0
    canonical = np.full(len(entry_codes), -1, dtype=np.int32)
    canonical[present] = pool.codes[entry_codes[present]]
    column = replace(
        original,
        codes=immutable(canonical, np.int32),
        pool=pool.pool,
        entries=(immutable(entry_codes, np.int32), tuple(entries)),
        entry_places=entry_places(entries, fill.places, nested=True),
    )
    tables[kind] = with_equipment_places(table._with_fields(columns={name: column}))  # pyright: ignore[reportPrivateUsage]

    return publication


def check_location(table: Table, rows: Ints, entry: Entry) -> None:
    one_reference(table, rows, entry, "location")


def locations(
    network: Network,
    node_layout: Layout,
    tables: dict[str, Table],
    fills: Mapping[str, RowsFill],
    layouts: Mapping[str, Layout],
    refusals: list[Refusal],
    relation_order: RelationOrder | None = None,
) -> None:
    fill = network.nodes
    physical = tables["physical"]
    place = np.full(fill.size, -1, dtype=np.int64)
    targets = place.copy()

    def resolve_location(group: Population, statement: Entry) -> Ints:
        receiver = require_receiver("nodes", "location")
        selected = _reference_block(group, receiver, statement, tables, fills, layouts)
        if receiver.cardinality == "one":
            check_location(physical, selected, statement)
        return selected

    for group in fill.groups:
        entry = group.body.get("location")
        if (
            entry is None
            or not group.size
            or (relation_order is not None and relation_order(group, "location", entry) is None)
        ):
            continue
        try:
            selected = agree_resolved(
                entry,
                lambda item: resolve_location(group, item),
                equal_rows,
                "location",
                elements=(population_address(group),),
            )
            targets[group.rows] = selected.ravel()
            place[group.rows] = fill.places.add(entry.place)
        except Refused as error:
            refusals.extend(relation_refusals(error, group.owner_kind, group, entry))
        except IncompleteFamily:
            continue
    order = node_layout.order
    declared = references(
        immutable(targets[order], np.int64),
        immutable(place[order], np.int64),
        "physical",
        physical.addresses,
        missing=State.ABSENT,
    )
    sources = inherit_sources(fill, node_layout, "location")
    known_places = gather(declared.place, sources)
    effective = references(
        gather(declared.targets, sources),
        known_places,
        "physical",
        physical.addresses,
        missing=State.ABSENT,
    )
    tables["nodes"] = tables["nodes"]._with_fields(  # pyright: ignore[reportPrivateUsage]
        columns={"location": declared},
        effective={
            "location": Effective(
                effective,
                sources,
                tables["nodes"]._include_agreement("location", place_relation(known_places), sources),  # pyright: ignore[reportPrivateUsage]
                source_kinds("nodes", effective.targets >= 0),
            )
        },
    )


def check_held_locations(tables: Mapping[str, Table], places: PlaceIndex, refusals: list[Refusal]) -> None:
    nodes = tables["nodes"]
    written = cast(ReferenceColumn, nodes.column("location"))
    parents = cast(ReferenceColumn, nodes.column("holder")).targets
    rows = ((written.targets >= 0) & (parents >= 0)).nonzero()[0]
    if not len(rows):
        return
    inherited = cast(ReferenceColumn, nodes.effective("location").value).targets[parents[rows]]
    physical = tables["physical"]
    enclosing = cast(ReferenceColumn, physical.column("holder")).targets
    for row, parent in zip(rows.tolist(), inherited.tolist(), strict=True):
        if parent < 0:
            continue
        location = int(written.targets[row])
        site = location
        while site >= 0 and site != parent:
            site = int(enclosing[site])
        if site < 0:
            name = nodes.addresses[int(row)]
            position, outer = physical.addresses[location], physical.addresses[int(parent)]
            refusals.append(
                Refusal(
                    "end-outside-holder",
                    f"node {name!r}: location {position!r} lies outside {outer!r}",
                    (places.place(int(written.place[row])),),
                    (name, position, outer),
                )
            )


RelationReplay = Callable[[str, int | None], None]
RelationPrepare = Callable[[Population, str, Entry], None]


def member_relations(
    kind: str,
    fills: Mapping[str, RowsFill],
    layouts: Mapping[str, Layout],
    tables: dict[str, Table],
    refusals: list[Refusal],
    order: RelationOrder | None = None,
    replay: RelationReplay | None = None,
    prepare: RelationPrepare | None = None,
    membership: DomainMembership | None = None,
    available_targets: frozenset[str] | None = None,
) -> None:
    fill, layout = fills[kind], layouts[kind]
    relation_names = tuple(
        name
        for name in relation_fields(kind)
        if available_targets is None or require_receiver(kind, name).target in available_targets
    )
    values: dict[str, list[Ints]] = {name: [EMPTY] * len(fill.groups) for name in relation_names}
    bundles: dict[str, list[tuple[int, ...]]] = {name: [()] * len(fill.groups) for name in relation_names}

    declared: dict[str, Relation] = {}

    def publish(names: set[str], before: int | None) -> None:
        declared.update(
            {
                name: block_relation(fill.groups, values[name], bundles[name], layout.order, name, name)
                for name in relation_names
                if name in names
            }
        )
        tables[kind] = tables[kind]._with_fields(relations=declared)  # pyright: ignore[reportPrivateUsage]
        if replay is not None:
            replay(kind, before)

    ready: list[tuple[int, str, int, Entry]] = []
    for name in relation_names:
        for index, group in enumerate(fill.groups):
            entry = group.body.get(name)
            if entry is None or not is_reference(entry, name) or not group.size:
                continue
            level = 0 if order is None else order(group, name, entry)
            if level is not None:
                ready.append((level, name, index, entry))
            elif membership is not None:
                membership.unavailable(name, layout.rank[group.rows].tolist())
    ready.sort(key=lambda item: item[0])
    changed = set(relation_names)
    level = -1
    for rank, name, index, entry in ready:
        if rank != level:
            publish(changed, rank)
            changed.clear()
            level = rank
        group = fill.groups[index]
        receiver = require_receiver(kind, name)

        def resolve_selection(contribution: Entry) -> Ints:
            if receiver.empty == "stated_empty" and contribution.value == ():
                return EMPTY
            return member_selection(kind, name, group, group.body, contribution, tables, fills, layouts)

        try:
            if prepare is not None:
                prepare(group, name, entry)
            if entry.agreement == "union":
                statements = resolve_contributions(entry, resolve_selection)
                rows = union_blocks([value for _, value in statements], group.size, entry)
                places = [fill.places.add(statement.place) for statement, _ in statements]
                if membership is not None:
                    sources = layout.rank[group.rows]
                    for statement, targets in statements:
                        membership.record(name, sources, targets, statement.place)
            else:
                rows = agree_resolved(entry, resolve_selection, equal_rows, name)
                if receiver.empty == "failure_pick" and not reads_changing(
                    group.body, receiver.target, changing_fields(tables)
                ):
                    role = record_role(kind, group.body, any(child.size for child in group.children.values()))
                    if "one_pick_or_singleton" in schema_names(role["requires"]):
                        counts = (rows >= 0).reshape((1, -1) if rows.ndim == 1 else rows.shape).sum(axis=1)
                        any_pick = group.body.get("any")
                        if any_pick is not None and isinstance(any_pick.value, int):
                            invalid = counts < any_pick.value
                        elif not group.body.keys() & {"any", "probability"}:
                            invalid = counts > 1
                        else:
                            invalid = None
                        if invalid is not None and (bad := invalid.nonzero()[0]).size:
                            local = int(bad[0])
                            check_failure_pick(
                                group.body, entry, int(counts[local]), population_address(group, local)
                            )
                places = [fill.places.add(entry.place)]
        except Refused as error:
            refusals.extend(relation_refusals(error, group.owner_kind, group, entry))
            if membership is not None:
                membership.unavailable(name, layout.rank[group.rows].tolist())
        except IncompleteFamily:
            if membership is not None:
                membership.unavailable(name, layout.rank[group.rows].tolist())
        else:
            values[name][index] = rows
            bundles[name][index] = fill.places.ordered(places)
            changed.add(name)
    if changed or replay is not None:
        publish(changed, None)


def member_selection(
    kind: str,
    name: str,
    group: Population | None,
    body: Mapping[str, Entry],
    entry: Entry,
    tables: Mapping[str, Table],
    fills: Mapping[str, RowsFill],
    layouts: Mapping[str, Layout],
    *,
    local_rows: Ints | None = None,
) -> Ints:
    receiver = require_receiver(kind, name)
    value = selection_with_options(entry, body, receiver.target, field_spec(kind, name))
    selected = _reference_block(group, receiver, value, tables, fills, layouts, local_rows=local_rows)
    if not (selected >= 0).any(axis=-1).all() and not (
        kind == "failures" and reads_changing(body, receiver.target, changing_fields(tables))
    ):
        elements = ()
        if group is not None:
            elements = (
                empty_selection_members(group, selected)
                if local_rows is None
                else tuple(population_address(group, int(row)) for row in local_rows)
            )
        raise refuse(
            "selection-finds-nothing",
            f"{name} selection finds nothing",
            entry.place,
            elements=elements,
        )
    contexts = (1 if group is None else group.size) if local_rows is None else len(local_rows)
    return union_blocks((selected,), contexts)


ChangingFields = frozenset[tuple[str, str]]


def changing_fields(tables: Mapping[str, Table]) -> ChangingFields:
    """The fields that campaigns of the model change, each with the kind of its elements."""
    campaigns = tables["campaigns"]
    if not len(campaigns):
        return frozenset()
    select, values = campaigns.get_column("select"), campaigns.get_column("set")
    if select is None or values is None:
        return frozenset()
    stated = ((select.state == State.STATED) & (values.state == State.STATED)).nonzero()[0]
    return frozenset(
        (kind, path)
        for row in map(int, stated)
        for kind in cast(Mapping[str, object], select.value_at(row))
        for path in cast(Mapping[str, object], values.value_at(row))
    )


def reads_changing(body: Mapping[str, Entry], kind: str, changing: ChangingFields) -> bool:
    """Whether a selection reads such a field, so that it can select other elements later in a run."""
    return bool(changing) and any(
        changed_by(read, changing)
        for condition in selection_conditions(body, kind)
        for read in condition_reads(condition, kind)
    )


def selection_conditions(body: Mapping[str, Entry], kind: str) -> Iterator[Entry]:
    """Every `match` of a selection of `kind`, also those of the selections inside it."""
    if (condition := body.get("match")) is not None:
        yield condition
    pending = [body[kind]] if kind in body else []
    while pending:
        entry = pending.pop()
        if isinstance(entry.value, tuple):
            pending.extend(reversed(entry.value))
        elif isinstance(entry.value, dict):
            yield from selection_conditions(entry.value, kind)


def without_conditions(entry: Entry, kind: str) -> Entry:
    """A selection of `kind` without any `match`."""
    if isinstance(entry.value, tuple):
        return replace(entry, value=tuple(without_conditions(item, kind) for item in entry.value))
    if not isinstance(entry.value, dict) or not entry.value.keys() & {kind, "match"}:
        return entry
    inside = entry.value.get(kind)
    return Entry("**", entry.place) if inside is None else without_conditions(inside, kind)


def changing_parts(body: Mapping[str, Entry], kind: str, changing: ChangingFields) -> Iterator[Entry]:
    """The parts of a selection that a condition on a changing field narrows, without their conditions."""
    entry = body.get(kind)
    condition = body.get("match")
    if condition is not None and any(changed_by(read, changing) for read in condition_reads(condition, kind)):
        yield Entry("**", condition.place) if entry is None else without_conditions(entry, kind)
    elif entry is not None:
        for item in entry.value if isinstance(entry.value, tuple) else (entry,):
            if isinstance(item.value, dict):
                yield from changing_parts(item.value, kind, changing)
            elif isinstance(item.value, tuple):
                yield from changing_parts({kind: item}, kind, changing)


def condition_reads(condition: Entry, kind: str) -> tuple[ConditionPath, ...]:
    """What each leaf of a condition on elements of `kind` reads."""
    return tuple(condition_path(kind, path) for path, _ in match_leaves(condition, kind=kind))


def changed_by(read: ConditionPath, changing: ChangingFields) -> frozenset[str]:
    """The fields that change what is read: the same field, a part of it, or one that holds it."""
    return frozenset(
        path
        for kind, path in changing
        if kind == read.kind
        and (path + ".").startswith(read.field + ".")
        or kind == read.kind
        and (read.field + ".").startswith(path + ".")
    )


def check_failure_pick(body: Mapping[str, Entry], entry: Entry, size: int, address: str) -> None:
    any_pick = body.get("any")
    if any_pick is not None and isinstance(any_pick.value, int) and any_pick.value > size:
        if not size:
            raise refuse(
                "selection-finds-nothing",
                f"failure set {address!r} selects nothing. Name a nonempty pool for a numeric any",
                entry.place,
                elements=(address,),
            )
        raise refuse(
            "rule-refused",
            f"failure set {address!r} selects {size}. Write any: {size} or any: all",
            any_pick.place,
            elements=(address,),
        )
    if size > 1 and not body.keys() & {"any", "probability"}:
        raise refuse(
            "presence",
            f"failure set {address!r} selects {size}. Write any or probability",
            entry.place,
            elements=(address,),
        )


def _end_reads_length(operand: Entry) -> bool:
    if isinstance(operand.value, tuple):
        return any(map(_end_reads_length, operand.value))
    if not isinstance(operand.value, dict):
        return False
    if condition := operand.value.get("match"):
        for path, _ in match_leaves(condition, kind="physical"):
            if path.rsplit(".", 1)[-1] == "length":
                resolved = condition_path("physical", path)
                kind = resolved.relations[-1][1].target if resolved.relations else "physical"
                if kind == "physical" and resolved.field == "length":
                    return True
    return (target := operand.value.get("physical")) is not None and _end_reads_length(target)


@dataclass(frozen=True, slots=True)
class EndPublication:
    pending: list[tuple[Population, Entry]]
    columns: dict[str, ReferenceColumn]


def physical_ends(fill: RowsFill, table: Table) -> EndPublication:
    """Reserve each operand once in declaration order, before its level is visible."""
    pending: list[tuple[Population, Entry]] = []
    for i, group in fill.declarations():
        if isinstance(group.entry, FlatRows):
            if (rows := fill.flat.get(i)) is not None and rows.first:
                fill.places.block(rows, "operands")
                pending.append((group, rows))
        elif group.size and (entry := group.body.get("ends")) is not None:
            pending.append((group, entry))
            if isinstance(entry.value, tuple):
                for operand in entry.value:
                    fill.places.add(operand.place)
    missing = constant(-1, fill.size, np.int64)
    columns = {name: references(missing, missing, "physical", table.addresses) for name in ("end_a", "end_b")}
    return EndPublication(pending, columns)


def publish_ends(
    fills: Mapping[str, RowsFill],
    layouts: Mapping[str, Layout],
    tables: dict[str, Table],
    refusals: list[Refusal],
    order: RelationOrder | None,
    previous: EndPublication,
) -> EndPublication | None:
    fill, layout, table = fills["physical"], layouts["physical"], tables["physical"]
    selector_lengths: Effective | None = None
    end_fields = ("end_a", "end_b")
    candidates = previous.pending
    ready: list[tuple[int, Population, Entry]] = []
    pending: list[tuple[Population, Entry]] = []
    for group, entry in candidates:
        written = fields(entry, "physical")["ends"] if isinstance(entry, FlatRows) else entry
        level = 0 if order is None else order(group, "ends", written)
        if level is None:
            pending.append((group, entry))
        else:
            ready.append((level, group, entry))
    tables["physical"] = table._with_fields(columns=previous.columns)  # pyright: ignore[reportPrivateUsage]
    if not ready:
        return previous
    # Gather into population order, copying from the frozen predecessor.
    targets = [previous.columns[name].targets[layout.rank] for name in end_fields]
    places = [previous.columns[name].place[layout.rank] for name in end_fields]

    def publish() -> dict[str, ReferenceColumn]:
        columns = {
            field: references(
                immutable(targets[i][layout.order], np.int64),
                immutable(places[i][layout.order], np.int64),
                "physical",
                table.addresses,
            )
            for i, field in enumerate(end_fields)
        }
        effects = None if selector_lengths is None else {"length": selector_lengths}
        tables["physical"] = table._with_fields(columns=columns, effective=effects)  # pyright: ignore[reportPrivateUsage]
        return columns

    def resolve_ends(group: Population, statement: Entry) -> tuple[Ints, ...]:
        nonlocal selector_lengths
        assert isinstance(statement.value, tuple)
        result: list[Ints] = []
        for part in statement.value:
            if selector_lengths is None and _end_reads_length(part):
                geometry = Geometry(tables["physical"], fill, layout)
                geometry.evaluate(lengths_only=True)
                if cycles := tuple(issue for issue in geometry.refusals if issue.rule == "cycle"):
                    raise Refused(cycles)
                selector_lengths = geometry.length_effect()
                tables["physical"] = tables["physical"]._with_fields(effective={"length": selector_lengths})  # pyright: ignore[reportPrivateUsage]
            receiver = require_receiver("physical", "ends")
            rows = _reference_block(group, receiver, part, tables, fills, layouts)
            if receiver.cardinality == "one":
                one_reference(table, rows, part, "a physical end")
            result.append(rows)
        return tuple(result)

    if order is not None:
        ready.sort(key=lambda item: item[0])
    level = -1
    complete = True
    for rank, group, entry in ready:
        if rank != level:
            if level != -1:
                publish()
            level = rank
        if isinstance(entry, FlatRows):
            n = len(entry.names)
            block = slice(group.start, group.start + n)
            start = fill.places.block(entry, "operands")
            if entry.absolute is not None:
                receiver = require_receiver("physical", "ends")
                resolved: dict[str, int] = {}
                for offset, pair in enumerate(zip(entry.first, entry.second, strict=True)):
                    for side, name in enumerate(pair):
                        if name not in resolved:
                            position = entry.columns["ab"[side]][offset] if entry.columns else 0
                            path = (*entry.place.key_path[:-1], entry.names[offset], "ends", Index(side))
                            operand = Entry(
                                name,
                                Place(entry.place.source, entry.place.line, position, path),
                                entry.absolute[name],
                            )
                            try:
                                found = _reference_block(group, receiver, operand, tables, fills, layouts)
                                one_reference(table, found, operand, "a physical end")
                            except Refused as error:
                                refusals.extend(
                                    relation_refusals(
                                        error, group.owner_kind, group, fields(entry, "physical")["ends"]
                                    )
                                )
                                complete = False
                                break
                            resolved[name] = int(found.ravel()[0])
                    else:
                        targets[0][group.start + offset] = resolved[pair[0]]
                        targets[1][group.start + offset] = resolved[pair[1]]
            else:
                for side, names in enumerate((entry.first, entry.second)):
                    positions = np.fromiter((fill.roots[key].start for key in names), np.int64, n)
                    targets[side][block] = layout.rank[positions]
            for side in range(2):
                places[side][block] = np.arange(start + side, start + 2 * n, 2)
            continue
        try:
            statement_rows = agree_resolved(
                entry,
                lambda statement: resolve_ends(group, statement),
                lambda a, b: all(equal_rows(x, y) for x, y in zip(a, b, strict=True)),
                "physical ends",
            )
            assert isinstance(entry.value, tuple)
            for i, (rows, part) in enumerate(zip(statement_rows, entry.value, strict=True)):
                targets[i][group.rows] = rows.ravel()
                places[i][group.rows] = fill.places.add(part.place)
        except Refused as error:
            refusals.extend(relation_refusals(error, group.owner_kind, group, entry))
            complete = False
        except IncompleteFamily:
            complete = False
    selector_lengths = None  # Publish the final ends before surveying the complete geometry.
    columns = publish()
    return EndPublication(pending, columns) if complete else None
