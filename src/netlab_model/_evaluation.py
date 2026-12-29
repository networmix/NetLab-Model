"""Evaluate declarations in their dependency order before publishing the model."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Self, cast

import numpy as np
from numpy.typing import NDArray

from ._addressing import Addresses, LinkAddresses
from ._assembly import Assembly, assemble_tables
from ._columns import Effective, FlagColumn, Ints, NumericColumn, PlaceIndex, ReferenceColumn, ValueColumn
from ._composition import Composition, put_many
from ._dependencies import Action, Declaration, Dependencies, Rule, declarations, grouped
from ._domains import DomainMembership
from ._end_keys import address_step, may_be_one_end
from ._facts import (
    Assignment,
    BoundAxes,
    add_contribution,
    assign,
    assign_many,
    assignment_receiver,
    select_contribution,
)
from ._field_rules import assignment_phase, require_receiver
from ._grammar import DIRECTIONAL_FIELDS, address_parts, address_text, supplied_value
from ._identity import RebuildMaps
from ._layout import Population, concat, row_bindings
from ._members import MemberPartition, PendingFamily, ScopedOverlay, count_axis
from ._order import Access, Computation
from ._patterns import Pattern, display_pattern, overlaps, terms, variable
from ._question_reading import takes_question_option
from ._records import (
    Entry,
    Place,
    Refusal,
    Refused,
    fields,
    ordered_refusals,
    plain_value,
    referenced_variables,
    refuse,
)
from ._resolution import population_address
from ._schema import SETTABLE_REFUSAL, field, field_steps, role_states
from ._sections import segments
from ._selection import filter_rows, link_pairs
from ._size import admit
from ._statements import (
    expanded,
    expansion_rows,
    grouped_values,
    grouped_variables,
    matches,
    substitute,
)
from ._tables import LinkTable, Table

ColumnKey = tuple[Place | tuple[str, ...], str]
ColumnResult = tuple[ColumnKey, dict[str, Entry]]
StepSource = tuple[str, str, Place, tuple[str, ...], str, str]
StepKey = int | tuple[StepSource, int]


def _get(document: Entry, path: tuple[str, ...]) -> Entry:
    for name in path:
        document = fields(document, "declarations")[name]
    return document


def _fields_overlap(left: str, right: Access) -> bool:
    a, b = field_steps(left), right.path
    shared = min(len(a), len(b))
    if a[:shared] == b[:shared]:
        return True
    found = address_step(right.kind, left)
    return (
        found is not None
        and (key := found[0]) < shared
        and (*a[:key], *a[key + 1 : shared]) == (*b[:key], *b[key + 1 : shared])
        and may_be_one_end(a[key], str(b[key]))
    )


def _check_reference_reads(refusals: Iterable[Refusal], reads: set[Access]) -> None:
    # Unrelated preview failures are left for final assembly.
    faults = [
        issue
        for issue in refusals
        if issue.owner is not None
        and (reference := issue.owner.reference) is not None
        and any(
            access.kind == reference.kind
            and (_fields_overlap(reference.field, access) or access.field == f"relation:{reference.field}")
            and overlaps(reference.population, access.population)
            for access in reads
        )
    ]
    if faults:
        raise Refused(faults)


def _partitions(group: Population) -> tuple[int, ...]:
    selected: list[int] = []
    holder: Population | None = group
    while holder is not None:
        if isinstance(holder.entry, MemberPartition):
            selected.append(holder.entry.partition)
        holder = holder.parent
    return tuple(reversed(selected))


@dataclass(frozen=True, slots=True)
class SelectedRows:
    addresses: Sequence[str]
    ends: tuple[ReferenceColumn, ReferenceColumn] | None
    rows: Ints
    place: Place

    def on(self, table: Table, maps: RebuildMaps) -> Ints:
        if self.addresses is table.addresses or not len(self.rows):
            return self.rows
        old, new = self.addresses, table.addresses
        if self.ends is None:
            assert isinstance(old, Addresses) and isinstance(new, Addresses)
            mapping = maps.addresses(old, new)
        else:
            ends = _end_columns(table)
            assert ends is not None and isinstance(old, LinkAddresses) and isinstance(new, LinkAddresses)
            mapping = maps.wires(old, self.ends, new, ends)
        if mapping is None:
            return self.rows
        rows = mapping[self.rows]
        if len(lost := (rows < 0).nonzero()[0]):
            row = int(self.rows[lost[0]])
            name = old[row]
            if self.ends is not None:
                a, b = self.ends
                name = f"{name} ({a.value_at(row)}, {b.value_at(row)})"
            raise refuse(
                "name-does-not-resolve",
                f"{table.kind} address {name!r} does not resolve",
                elements=(name,),
                file_context=(self.place,),
            )
        return rows

    def rebound(self, table: Table, maps: RebuildMaps) -> Self:
        if self.addresses is table.addresses:
            return self
        return replace(self, addresses=table.addresses, ends=_end_columns(table), rows=self.on(table, maps))


@dataclass(frozen=True, slots=True)
class Edit(SelectedRows):
    path: str
    statement: Entry
    populations: tuple[Pattern, ...]
    bindings: tuple[tuple[str, object], ...] = ()
    axes: BoundAxes | None = None


def _end_columns(table: Table) -> tuple[ReferenceColumn, ReferenceColumn] | None:
    if isinstance(table, LinkTable):
        return cast(ReferenceColumn, table.column("end_a")), cast(ReferenceColumn, table.column("end_b"))
    return None


@dataclass(frozen=True, slots=True)
class Contribution:
    rank: int
    edit: Edit
    target_kind: str
    targets: SelectedRows
    rule: Place

    def apply(
        self, tables: dict[str, Table], kind: str, places: PlaceIndex, maps: RebuildMaps
    ) -> Contribution:
        table = tables[kind]
        edit = self.edit.rebound(table, maps)
        targets = self.targets.rebound(tables[self.target_kind], maps)
        tables[kind] = add_contribution(
            table,
            edit.path,
            edit.rows,
            targets.rows,
            edit.statement,
            places,
        )
        return replace(self, edit=edit, targets=targets)


class Evaluation:
    def __init__(
        self, document: Entry, places: PlaceIndex, sources: Sequence[str], composition: Composition
    ) -> None:
        self.document = self.plan_document = document
        self.composition = composition
        self.replan = False
        self.places = places
        self.sources = sources
        self.refusals = composition.refusals
        self.shape_refusals: set[Refusal] = set()
        self.dependencies = Dependencies(document)
        self.stable_steps = any(
            isinstance(record.record, PendingFamily) for record in self.dependencies.declared
        )
        self.edits: dict[str, list[Edit]] = defaultdict(list)
        self.contributions: dict[str, list[Contribution]] = defaultdict(list)
        self.state: Assembly | None = None
        self.pending: Counter[tuple[str, ...]] = Counter()
        self.end_steps: dict[tuple[str, ...], set[int]] = defaultdict(set)
        self.planned_ends: set[tuple[tuple[str, ...], Place]] = set()
        self.preview: list[Refusal] = []
        self.columns: dict[ColumnKey, dict[str, Entry]] = {}
        self.group_fields: dict[tuple[Table, str], Effective] = {}
        self.materialized: dict[tuple[str, ...], Entry] = {}
        self.hidden: dict[tuple[str, ...], Entry] = {}
        self.shape_updates: dict[tuple[str, ...], Entry | None] = {}
        self.plan_updates: dict[tuple[str, ...], Entry | None] = {}
        self.overlay_entries: dict[tuple[str, ...], Entry] = {}
        self.relation_steps: dict[tuple[str, str, Place], list[tuple[Declaration, int]]] = defaultdict(list)
        self.relation_levels: dict[int, int] = {}
        self.fixed_level = -1
        self.relation_owners: dict[tuple[int, int], int] = {}
        self.relation_link_reads: dict[int, frozenset[str]] = {}
        self.visible_link_edits: set[int] = set()
        self.prepared_nodes: Table | None = None
        self.node_equipment_edits = False
        self.scoped_groups: dict[str, dict[tuple[int, ...], list[Population]]] = {}
        self.rebuild_maps = RebuildMaps()

    def _discard_views(self, *, membership_changed: bool = False) -> None:
        if membership_changed or self.node_equipment_edits:
            self.prepared_nodes = None
        elif self.state is not None and self.edits.get("nodes"):
            self.prepared_nodes = self.state.tables.get("nodes")
        if self.state is not None:
            self.state = None
            self.scoped_groups.clear()
            self.rebuild_maps = RebuildMaps()

    def _apply(
        self,
        tables: dict[str, Table],
        phases: frozenset[str],
        *,
        postpone_links: bool = False,
        prepared_nodes: bool = False,
    ) -> None:
        for kind, edits in self.edits.items():
            if kind not in tables or kind == "links" and postpone_links:
                continue
            by_path: dict[str, list[Assignment]] = defaultdict(list)
            for i, edit in enumerate(edits):
                phase = assignment_phase(kind, edit.path)
                if prepared_nodes and kind == "nodes" and phase == "scalar":
                    continue
                if phase in phases:
                    edit = edit.rebound(tables[kind], self.rebuild_maps)
                    edits[i] = edit
                    by_path[edit.path].append((edit.rows, edit.statement, edit.axes))
            for path in sorted(by_path, key=lambda path: len(field_steps(path))):
                tables[kind] = assign_many(tables, kind, path, by_path[path], self.places)

    def _assemble(
        self,
        refusals: list[Refusal],
        *,
        postpone_links: bool = False,
    ) -> Assembly:
        prepared = self.prepared_nodes
        self.prepared_nodes = None
        self.relation_owners.clear()

        def replay(state: Assembly, kind: str, before: int | None) -> None:
            self._replay_relations(state, kind, before)

        state = assemble_tables(
            fields(self.document, "document"),
            self.places,
            refusals,
            lambda tables, phases: self._apply(
                tables, phases, postpone_links=postpone_links, prepared_nodes=prepared is not None
            ),
            defer_geometry=self.dependencies.defer_geometry,
            prepared_nodes=prepared,
            relation_order=self._relation_order
            if self.relation_steps or self.dependencies.fixed.kinds
            else None,
            relation_replay=replay if self.contributions else None,
            relation_reads=self._relation_link_fields,
            declared_owners={id(item.record): item.path for item in declarations(self.document)}
            if self.end_steps
            else None,
            pending_link_holders=frozenset(path[:-2] for path in self.end_steps if self.pending[path]),
            has_segment_supplier=self.dependencies.has_segment_supplier,
        )
        return state

    def _replay_relations(self, state: Assembly, kind: str, before: int | None) -> None:
        contributions = self.contributions.get(kind, [])
        for i, contribution in enumerate(contributions):
            if before is None or contribution.rank < before:
                contributions[i] = contribution.apply(state.tables, kind, self.places, self.rebuild_maps)

    def _relation_order(self, group: Population, field: str, statement: Entry) -> int | None:
        fixed = self.dependencies.fixed.levels.get(id(statement))
        if fixed is not None:
            return fixed if fixed <= self.fixed_level else None
        owner = id(group), id(statement)
        # A link declaration supplies the equipment of its directed rows.
        kind = "links" if group.owner_kind == "link_members" else group.owner_kind
        matches = self.relation_steps.get((kind, field, statement.place))
        self.relation_owners.pop(owner, None)
        if matches is None:
            return 0
        instances = _partitions(group)
        if len(matches) == 1 and not instances:
            index = matches[0][1]
        else:
            population = address_parts(Entry(population_address(group), statement.place), field)[1]
            index = next(
                (
                    item
                    for record, item in matches
                    if record.partitions == instances and overlaps(population, record.population)
                ),
                None,
            )
        if index is not None:
            self.relation_owners[owner] = index
            return self.relation_levels.get(index)
        return None

    def _relation_link_fields(self, group: Population, statement: Entry) -> frozenset[str]:
        index = self.relation_owners.get((id(group), id(statement)))
        return self.relation_link_reads.get(index, frozenset()) if index is not None else frozenset()

    def _views(self) -> Assembly:
        if self.state is None:
            self.preview = []
            postpone_links = not (self.relation_steps or self.dependencies.fixed.kinds)
            self.visible_link_edits.clear()
            if not postpone_links:
                self.visible_link_edits.update(range(len(self.edits.get("links", ()))))
            self.state = self._assemble(self.preview, postpone_links=postpone_links)
            self.shape_refusals.update(
                issue
                for issue in self.preview
                if issue.rule == "presence" and issue.owner is not None and issue.owner.kind == "links"
            )
        return self.state

    def _reconcile(
        self, state: Assembly, kind: str, name: str, *, column: bool = True, effective: bool = False
    ) -> None:
        """Compose each published field with earlier rule writes to the same field only."""
        edits: dict[str, list[Assignment]] = defaultdict(list)
        for edit in self.edits.get(kind, ()):
            if field_steps(edit.path)[0] == name:
                edits[edit.path].append((edit.rows, edit.statement, edit.axes))
        if not edits:
            return
        current = state.tables[kind]
        tables = state.tables.copy()
        tables[kind] = current._declaration(name, column=column, effective=effective)  # pyright: ignore[reportPrivateUsage]
        for path in sorted(edits, key=lambda path: len(field_steps(path))):
            tables[kind] = assign_many(tables, kind, path, edits[path], self.places)
        state.tables[kind] = current._republished(tables[kind])  # pyright: ignore[reportPrivateUsage]

    def _publish_equipment(self, state: Assembly, kinds: set[str], *, refresh: bool) -> None:
        for (kind, name), publication in tuple(state.equipment.items()):
            if kind in kinds or refresh and publication.changed(state.tables):
                if state.publish_equipment(kind, name, self.preview, self._relation_order, source_only=False):
                    self._reconcile(state, kind, name)

    def _publish_relations(self, kinds: set[str]) -> None:
        """Publish ready columns on the current rows, retaining unrelated diagnostics."""
        state = self.state
        if state is None:
            self._views()
            return

        if not kinds <= {"demands", "questions"} and isinstance(state.summed_capacity, NumericColumn):
            state.publish_sum = not any(edit.path == "capacity" for edit in self.edits.get("links", ()))
        self._publish_equipment(
            state, kinds, refresh=bool(self.preview) or not kinds <= {"demands", "questions"}
        )
        if "physical" in kinds:
            prior = state.declared_segments
            if prior is None or prior.pending:
                state.declared_segments = segments(
                    state.fills, state.layouts, state.tables, self.preview, self._relation_order, prior
                )
                if state.declared_segments is not prior:
                    self._reconcile(
                        state, "physical", "segments", column="segments" in state.declared_segments.columns
                    )
            state.publish_physical(
                self.preview, self._relation_order, defer_geometry=self.dependencies.defer_geometry
            )
        elif self.edits.get("physical") and not self.dependencies.defer_geometry:
            state.read_physical()
        self._order_node_fields(state)
        if "nodes" in kinds:
            state.locate(self.preview, self._relation_order)
            self._reconcile(state, "nodes", "location", effective=True)
        if state.traffic is not None and kinds & {"questions", "demands"}:
            for kind, name in state.traffic.publish_rosters(state.tables, state.layouts):
                self._reconcile(state, kind, name, column=False)
            if not state.traffic.pending:
                state.traffic = None
        if kinds & {"domains", "failures", "health"}:
            state.domain_membership = DomainMembership()
            state.relations(
                self.preview,
                self._relation_order,
                self._replay_relations if self.contributions else None,
                self._relation_link_fields,
            )

    def _order_node_fields(self, state: Assembly) -> None:
        if self.node_equipment_edits:
            # Scalar facts precede equipment leaves, then location.
            leaves = dict.fromkeys(
                edit.path
                for edit in self.edits["nodes"]
                if "." in edit.path and assignment_phase("nodes", edit.path) == "equipment"
            )
            state.tables["nodes"] = state.tables["nodes"]._fields_last(  # pyright: ignore[reportPrivateUsage]
                (*sorted(leaves, key=lambda path: len(field_steps(path))), "location")
            )

    def _order_physical_fields(self, state: Assembly) -> None:
        # Keep new scalar and equipment columns before segment writes and
        # geometry, without moving the positions of existing declarations.
        phases = ("scalar", "equipment", "segments")
        paths = dict.fromkeys(edit.path for edit in self.edits["physical"])
        ordered = sorted(
            paths, key=lambda p: (phases.index(assignment_phase("physical", p)), len(field_steps(p)))
        )
        additions = [path for path in ordered if path not in state.physical_fields]
        effects = tuple(dict.fromkeys((*ordered, "ends", "length")))
        state.tables["physical"] = state.tables["physical"]._fields_last(  # pyright: ignore[reportPrivateUsage]
            (*additions, "end_a", "end_b"), effects
        )

    def _restore_link_facts(
        self, tables: dict[str, Table], needed: tuple[Access, ...] | None, *, remember: bool = True
    ) -> None:
        if needed == () or "links" not in tables:
            return
        edits = self.edits.get("links", [])
        for index, edit in enumerate(edits):
            if index in self.visible_link_edits:
                continue
            if needed is not None and not any(
                _fields_overlap(edit.path, access)
                and any(overlaps(pattern, access.population) for pattern in edit.populations)
                for access in needed
            ):
                continue
            edit = edit.rebound(tables["links"], self.rebuild_maps)
            tables["links"] = assign(
                tables, "links", edit.path, edit.rows, edit.statement, self.places, axes=edit.axes
            )
            if remember:
                edits[index] = edit
                self.visible_link_edits.add(index)

    def _failed_ends(self) -> None:
        for issue in self.preview:
            path = None if issue.owner is None else issue.owner.declaration
            if path is not None and self.pending[path] == 0:
                if path in self.end_steps:
                    self.refusals.append(issue)

    def _before(self, step: Computation, reads: set[Access]) -> Assembly:
        state = self._views()
        _check_reference_reads(self.preview, reads)
        if any(access.kind == "physical" and access.field in {"ends", "length"} for access in reads):
            state.read_physical()
        relevant = tuple(access for access in reads | step.writes if access.kind == "links")
        self._restore_link_facts(state.tables, relevant)
        state.read_link_fields(access.field for access in reads if access.kind == "links")
        _check_reference_reads(state.carrier_refusals, reads)
        return state

    def _rule(
        self, rule: Rule, state: Assembly, step: Computation, pair: Ints | Refused | None
    ) -> list[Edit]:
        if isinstance(pair, Refused):
            raise pair
        body = fields(rule.entry, "rule")
        kind, selection, expansion = rule.kind, rule.selection, rule.expansion
        if expansion is not None and (grouped_columns := grouped(expansion)):
            materialized: dict[str, Entry] = {}
            for name, column in grouped_columns.items():
                if (rule.entry.place, name) not in self.columns:
                    missing = "the dependency from a grouped column to its rule"
                    raise refuse("missing-rule", missing, column.place, missing_rule=missing)
                materialized[name] = self.columns[rule.entry.place, name][""]
            expansion = expanded(expansion, materialized)
        pending: list[Edit] = []
        assignments = rule.assignments
        current = state.tables[kind]
        holding = state.network.has_link_holders and isinstance(current, LinkTable)
        restricted: tuple[tuple[str, Entry], ...] = ()
        if kind in {"demands", "questions"}:
            allowed = role_states(kind, "set" if kind == "demands" else "group")
            restricted = tuple(
                (path, value) for path, value in assignments if field_steps(path)[0] not in allowed
            )
        ends = _end_columns(current)
        populations = {
            name: tuple(access.population for access in step.writes if access.field == name)
            for name, _ in assignments
        }
        if expansion is None and "match" not in body and len(assignments) == 1:
            path, value = assignments[0]
            if bound_reference := self._bound_reference(current, body[kind], path, value, populations[path]):
                if holding:
                    assert isinstance(current, LinkTable)
                    self._check_holder_selection(current, bound_reference.rows, body[kind])
                if restricted:
                    self._check_group_writes(current, bound_reference.rows, restricted)
                if kind == "questions":
                    self._check_question_writes(current, bound_reference.rows, assignments)
                return [bound_reference]
        diagnostic: Assembly | None = None
        for binding in expansion_rows(expansion):
            seen = False
            selected: list[Ints] = []
            try:
                if pair is None:
                    selections = matches(state.tables, kind, selection, binding)
                else:
                    selections = iter(((pair, binding),)) if len(pair) else iter(())
                for rows, bound in selections:
                    if holding and not len(rows):
                        continue
                    seen = True
                    if holding or restricted or kind == "questions":
                        selected.append(rows)
                    for name, value in assignments:
                        try:
                            resolved = substitute(value, bound, supplier=True) if bound else value
                            if resolved is not value:
                                resolved = supplied_value(kind, name, resolved, field(kind, name))
                            pending.append(
                                Edit(
                                    current.addresses,
                                    ends,
                                    rows,
                                    body[kind].place,
                                    name,
                                    resolved,
                                    populations[name],
                                    bindings=tuple((key, bound[key].value) for key in sorted(bound)),
                                )
                            )
                        except Refused as error:
                            self.refusals.extend(error.refusals)
                if selected:
                    together = selected[0] if len(selected) == 1 else np.unique(concat(selected))  # pyright: ignore[reportUnknownMemberType]
                    if holding:
                        assert isinstance(current, LinkTable)
                        self._check_holder_selection(current, together, body[kind])
                    if restricted:
                        self._check_group_writes(current, together, restricted)
                    if kind == "questions":
                        self._check_question_writes(current, together, assignments)
                if not seen:
                    children: tuple[str, ...] = ()
                    target = body[kind]
                    if holding and "match" in body and isinstance(target.value, str):
                        assert isinstance(current, LinkTable)
                        holder_rows = current.rows([target.value])
                        parents = cast(NumericColumn, current.column("held_by")).ints
                        candidates = np.isin(parents, holder_rows).nonzero()[0]  # pyright: ignore[reportUnknownMemberType]
                        if len(candidates):
                            if diagnostic is None:
                                diagnostic = replace(state, tables=state.tables.copy())
                                self._restore_link_facts(diagnostic.tables, None, remember=False)
                                diagnostic.read_link_fields(("via", "holder_sum"))
                            picked = filter_rows(
                                diagnostic.tables, diagnostic.tables["links"], candidates, body, ""
                            )
                            children = tuple(current.identity(int(row)) for row in picked.ravel() if row >= 0)
                    message = "rule's selection finds nothing"
                    if children:
                        message += f"; only held links match: {', '.join(children)}"
                    raise refuse("selection-finds-nothing", message, target.place, elements=children)
            except Refused as error:
                self.refusals.extend(error.refusals)
        return list(self._spelled(current, pending)) if isinstance(current, LinkTable) else pending

    def _spelled(self, links: LinkTable, edits: Iterable[Edit]) -> Iterator[Edit]:
        """Give each end that a rule names the spelling that the table of the wires has for it."""
        ends = links._end_names  # pyright: ignore[reportPrivateUsage]
        for edit in edits:
            # A map by direction stays as it is written, and `assign` compares it by its ends.
            if (
                ends is None
                or field_steps(edit.path)[0] in DIRECTIONAL_FIELDS
                or not ("." in edit.path or isinstance(edit.statement.value, dict))
            ):
                yield edit
                continue
            try:
                for path, statement, rows in ends.statements(edit.path, edit.statement, edit.rows):
                    yield replace(edit, path=path, statement=statement, rows=rows)
            except Refused as error:
                self.refusals.extend(error.refusals)

    @staticmethod
    def _check_question_writes(table: Table, rows: Ints, assignments: tuple[tuple[str, Entry], ...]) -> None:
        types = cast(ValueColumn, table.column("type"))
        codes = np.unique(types.codes[rows])  # pyright: ignore[reportUnknownMemberType]
        refused: list[Refusal] = []
        for path, value in assignments:
            rejected = tuple(
                kind
                for raw in codes
                if int(raw) >= 0
                if isinstance(kind := types.pool[int(raw)], str)
                if not takes_question_option(kind, path)
            )
            if rejected:
                refused.append(
                    Refusal(
                        SETTABLE_REFUSAL,
                        f"{', '.join(rejected)} cannot take {path}; set it only on questions that take it",
                        (value.place,),
                    )
                )
        if refused:
            raise Refused(refused)

    @staticmethod
    def _check_group_writes(
        table: Table,
        rows: Ints,
        restricted: tuple[tuple[str, Entry], ...],
    ) -> None:
        demands = table.kind == "demands"
        is_group = cast(FlagColumn, table.column("is_set" if demands else "is_group")).values
        if len(groups := rows[is_group[rows]]):
            addresses = tuple(table.address(groups))
            raise Refused(
                tuple(
                    Refusal(
                        SETTABLE_REFUSAL,
                        f"{path} may not be set by a rule on a demand set"
                        if demands
                        else f"write {path} on each {table.kind.removesuffix('s')} the group holds",
                        (value.place,),
                        addresses,
                    )
                    for path, value in restricted
                )
            )

    @staticmethod
    def _check_holder_selection(table: LinkTable, rows: Ints, statement: Entry) -> None:
        forwards = cast(FlagColumn, table.column("forwards")).values
        chosen = rows[~forwards[rows]]
        if not len(chosen):
            return
        members = cast(ReferenceColumn, table.column("member")).targets
        touched, selected = np.unique(members[chosen], return_counts=True)  # pyright: ignore[reportUnknownMemberType]
        first = members.searchsorted(touched, side="left")  # pyright: ignore[reportUnknownMemberType]
        last = members.searchsorted(touched, side="right")  # pyright: ignore[reportUnknownMemberType]
        if (selected != last - first).any():
            names = tuple(table.address(first[selected != last - first]))
            raise refuse(
                "rule-refused",
                f"rule selects only some of the links of {', '.join(names)}",
                statement.place,
                elements=names,
            )

    @staticmethod
    def _bound_reference(
        table: Table, selection: Entry, path: str, value: Entry, populations: tuple[Pattern, ...]
    ) -> Edit | None:
        # A single coordinate captured from a counted family can stay an axis.
        addresses = table.addresses
        if not isinstance(addresses, Addresses) or selection.address is None or value.address is None:
            return None
        if assignment_receiver(table.kind, path) is None:
            return None
        steps = selection.address[1]
        if len(steps) != 1:
            return None
        name, index = steps[0]
        if name in {"*", "**"} or variable(name) or len(items := terms(index)) != 1:
            return None
        token = items[0]
        if not isinstance(token, str) or not variable(token) or referenced_variables(value) != {token[1:]}:
            return None
        steps = ((name, None),)
        rows = addresses.match(steps, Entry(name, selection.place, (True, steps)))
        if not len(rows):
            return None
        codes: NDArray[np.int32] = addresses.codes[rows]
        code = codes.item(0)
        if not (codes == code).all():
            return None
        family = addresses.patterns[code]
        if len(family) != 1 or not family[0][2] or family[0][3] is not None:
            return None
        if any(variable(part) for part, _ in value.address[1]):
            return None
        axes = {token[1:]: count_axis(family[0][1]).take(addresses.local[rows])}
        return Edit(addresses, None, rows, selection.place, path, value, populations, axes=axes)

    def _column(self, action: Action, step: Computation, state: Assembly) -> ColumnResult:
        record = action.declaration
        holders: list[tuple[str, Entry]] = [("", step.statement)]
        variables = dict(grouped_variables(step.statement))
        start = record.start(step.kind) if record is not None else ()
        if record is not None and record.holder and (start or variables):
            kind = record.holder_kind
            table = state.tables[kind]
            layout = state.layouts[kind]
            if record.holder_partitions:
                if kind not in self.scoped_groups:
                    scoped: dict[tuple[int, ...], list[Population]] = defaultdict(list)
                    for group in state.fills[kind].groups:
                        if group.size:
                            scoped[_partitions(group)].append(group)
                    self.scoped_groups[kind] = scoped
                blocks = (
                    layout.rank[group.rows]
                    for group in self.scoped_groups[kind].get(record.holder_partitions, ())
                    if overlaps(
                        record.holder,
                        address_parts(Entry(population_address(group), step.statement.place), kind)[1],
                    )
                )
                rows = [int(row) for block in blocks for row in block]
            else:
                pattern = address_text((True, display_pattern(record.holder)))
                rows = [int(row) for row in table.rows([pattern])]
            addresses = table.address(rows)
            holders = list(zip(addresses, [step.statement] * len(rows), strict=True))
            if variables:
                groups = [group for group in state.fills[kind].groups if group.size]
                starts = [group.start for group in groups]
                for index, row in enumerate(rows):
                    physical = int(layout.order[row])
                    group = groups[bisect_right(starts, physical) - 1]
                    local = np.asarray([physical - group.start], dtype=np.int64)
                    axes = row_bindings(group, set(variables), local)
                    bindings = {
                        name: Entry(axes[name].axis.value(0), value.place)
                        for name, value in variables.items()
                        if name in axes
                    }
                    holders[index] = (addresses[index], substitute(step.statement, bindings))
        owner = action.rule.entry.place if action.rule is not None else cast(Declaration, record).path
        values: dict[str, Entry] = {}
        total = 0
        for holder, statement in holders:
            try:
                steps = address_parts(Entry(holder, statement.place), "holder")[1] if holder and start else ()
                scope = address_text((False, steps[: len(start)]))
                values[holder] = grouped_values(state.tables, statement, scope, self.group_fields)
                total += len(cast(tuple[Entry, ...], values[holder].value))
                admit(total, "expansion columns", statement.place)
            except Refused as error:
                if record is None:
                    raise
                family = "/".join(part for part in (holder, record.path[-1]) if part)
                raise Refused(
                    tuple(
                        replace(issue, elements=tuple(f"{family}[{key}]" for key in issue.elements))
                        if issue.rule == "duplicate-member"
                        else issue
                        for issue in error.refusals
                    )
                ) from error
        return (owner, action.column), values

    def _family(self, record: Declaration) -> None:
        source = self.hidden[record.path]
        body = fields(source, record.kind)
        expansion = body["expand"]
        values = {name: self.columns[record.path, name] for name in grouped(expansion)}
        contexts = sorted({holder for by_holder in values.values() for holder in by_holder if holder})
        self.pending[record.path] -= 1

        def member(holder: str) -> Entry:
            own = expanded(
                expansion,
                {
                    name: by_holder[holder] if holder in by_holder else by_holder[""]
                    for name, by_holder in values.items()
                },
            )
            return replace(source, value={**body, "expand": own})

        if not contexts:
            if any(not by_holder for by_holder in values.values()):
                return
            self.materialized[record.path] = member("")
            if self.pending[record.path] == 0:
                self._install_family(record, self.materialized[record.path])
        else:
            expanded_members = {address: member(address) for address in contexts}
            first = expanded_members[contexts[0]]
            first_shape = plain_value(fields(first, record.kind)["expand"])
            if all(
                plain_value(fields(item, record.kind)["expand"]) == first_shape
                for item in expanded_members.values()
            ):
                self._install_family(record, first)
                return
            if isinstance(source, PendingFamily):
                self._install_scoped_family(record, expanded_members)
                return
            for address, item in expanded_members.items():
                path = self._holder_path(record, address)
                self._publish_overlay(path, {record.path[-1]: item}, item.place, {})

    @staticmethod
    def _holder_path(record: Declaration, address: str) -> tuple[str, ...]:
        parts = address.split("/")
        path = list(record.path[:-1])
        for depth, part in enumerate(parts):
            path[len(path) - 2 - 2 * (len(parts) - depth - 1)] = part
        return tuple(path)

    def _compose_family(self, record: Declaration, member: PendingFamily, parent: str) -> dict[str, Entry]:
        return self.composition.family(
            member.name,
            member.record,
            member.keyed,
            record.kind,
            parent,
            fields(member, record.kind),
            member.instance,
        )

    def _install_family(self, record: Declaration, member: Entry) -> None:
        if not isinstance(member, PendingFamily):
            self.shape_updates[record.path] = member
            return
        parent = address_text((True, display_pattern(record.holder))) if record.holder else ""
        replacements = self._compose_family(record, member, parent)
        path = record.path[:-1]
        self.plan_updates[record.path] = None
        for name, replacement in replacements.items():
            target = (*path, name)
            self.shape_updates[target] = self.plan_updates[target] = replacement
        self.replan = True

    def _install_scoped_family(self, record: Declaration, members: Mapping[str, Entry]) -> None:
        self.plan_updates[record.path] = None
        path = record.path[:-1]
        scopes: dict[int, tuple[int, ...]] = {}
        partitions: tuple[int, ...] = ()
        for offset in range(len(path) - 2 * len(record.holder), len(path), 2):
            holder = _get(self.plan_document, record.path[: offset + 1])
            if isinstance(holder, MemberPartition):
                partitions = (*partitions, holder.partition)
            elif isinstance(holder, ScopedOverlay):
                partitions = holder.partitions
            scopes[offset] = partitions
        for address, member in members.items():
            assert isinstance(member, PendingFamily)
            path = self._holder_path(record, address)
            composed = self._compose_family(record, member, address)
            self._publish_overlay(path, composed, member.place, scopes)
            for name, entry in composed.items():
                self.plan_updates[(*path, name)] = entry
        self.replan = True

    def _publish_overlay(
        self,
        path: tuple[str, ...],
        members: Mapping[str, Entry],
        place: Place,
        scopes: Mapping[int, tuple[int, ...]],
    ) -> None:
        for offset in range(len(path)):
            prefix = path[: offset + 1]
            if prefix not in self.overlay_entries:
                self.overlay_entries[prefix] = (
                    ScopedOverlay({}, place, partitions=scopes[offset])
                    if offset in scopes
                    else Entry({}, place)
                )
        for name, member in members.items():
            self.shape_updates[(*path, name)] = member

    def _execute_selection(
        self,
        step: Computation,
        reads: set[Access],
        action: Action,
        pending: list[tuple[int, str, Edit]],
        columns: list[ColumnResult],
        index: int,
        pair: Ints | Refused | None,
    ) -> None:
        state = self._before(step, reads)
        if step.kind not in state.tables:
            self.refusals.extend(self.preview)
        elif step.operation == "column":
            columns.append(self._column(action, step, state))
        elif action.rule is not None:
            pending.extend((index, step.kind, edit) for edit in self._rule(action.rule, state, step, pair))

    def _publish_shape(self, step: Computation, declaration: Declaration) -> bool:
        if step.operation == "family":
            self._family(declaration)
            return True
        self.pending[declaration.path] -= 1
        if self.pending[declaration.path] != 0:
            return False
        record = self.materialized.get(declaration.path, self.hidden[declaration.path])
        self.shape_updates[declaration.path] = record
        return True

    def _commit(
        self,
        pending: list[tuple[int, str, Edit]],
        state: Assembly,
        read_tables: dict[str, Table],
        failed: set[int],
        rank: int,
    ) -> None:
        tables = state.tables
        paths: dict[tuple[str, str], list[tuple[int, Edit]]] = defaultdict(list)
        for index, kind, edit in pending:
            paths[kind, edit.path].append((index, edit))
        for kind, path in sorted(paths, key=lambda key: len(field_steps(key[1]))):
            group = [(index, edit) for index, edit in paths[kind, path] if index not in failed]
            phase = assignment_phase(kind, path)
            if phase == "union":
                target = require_receiver(kind, path).target
                target_table = read_tables[target]
                for index, edit in group:
                    if index in failed:
                        continue
                    try:
                        rows = select_contribution(read_tables, target, edit.statement)
                        selected = SelectedRows(
                            target_table.addresses, _end_columns(target_table), rows, edit.statement.place
                        )
                        rule = self.dependencies.actions[index].rule
                        assert rule is not None
                        contribution = Contribution(rank, edit, target, selected, rule.entry.place)
                        contribution = contribution.apply(tables, kind, self.places, self.rebuild_maps)
                    except Refused as error:
                        self.refusals.extend(error.refusals)
                        failed.add(index)
                    else:
                        self.contributions[kind].append(contribution)
                continue
            writes: list[tuple[int, Edit]] = []
            for index, edit in group:
                edit = edit.rebound(tables[kind], self.rebuild_maps)
                writes.append((index, edit))
            group = writes
            assignments = [(edit.rows, edit.statement, edit.axes) for _, edit in group]
            try:
                tables[kind] = assign_many(
                    tables.copy(), kind, path, assignments, self.places, read_tables=read_tables
                )
            except Refused:
                # Pin diagnostics to their contributing rule when a batch disagrees.
                accepted: list[tuple[int, Edit]] = []
                for index, edit in group:
                    if index in failed:
                        continue
                    try:
                        tables[kind] = assign(
                            tables,
                            kind,
                            path,
                            edit.rows,
                            edit.statement,
                            self.places,
                            read_tables=read_tables,
                            axes=edit.axes,
                        )
                    except Refused as error:
                        failed.add(index)
                        self.refusals.extend(self._explain_binding_conflict(error, edit, accepted))
                    else:
                        accepted.append((index, edit))
                group = accepted
            edits = self.edits[kind]
            if kind == "links":
                self.visible_link_edits.update(range(len(edits), len(edits) + len(group)))
            elif kind == "nodes" and phase == "equipment" and group:
                self.node_equipment_edits = True
            edits.extend(edit for _, edit in group)

    @staticmethod
    def _explain_binding_conflict(
        error: Refused, edit: Edit, previous: list[tuple[int, Edit]]
    ) -> tuple[Refusal, ...]:
        for _, other in previous:
            if (
                other.statement.place == edit.statement.place
                and other.bindings != edit.bindings
                and np.intersect1d(other.rows, edit.rows).size  # pyright: ignore[reportUnknownMemberType]
            ):
                detail = " and ".join(
                    ", ".join(f"${name} = {value!r}" for name, value in bindings)
                    for bindings in (other.bindings, edit.bindings)
                )
                return tuple(
                    replace(issue, message=f"{issue.message} (bindings {detail})")
                    if issue.rule == "stated-twice" and issue.places == (edit.statement.place,)
                    else issue
                    for issue in error.refusals
                )
        return error.refusals

    def execute(self) -> Assembly:
        completed: set[StepKey] = set()
        settled: dict[StepKey, int] = {}
        rank = 0
        while True:
            self.replan = False
            rank = self._execute_plan(completed, settled, rank)
            if self.refusals or self.shape_refusals or not self.replan:
                break
            self.dependencies = Dependencies(self.plan_document)
        if self.refusals or self.shape_refusals:
            self.refusals.extend(self.shape_refusals)
            raise Refused(ordered_refusals(tuple(dict.fromkeys(self.refusals)), self.sources))
        if self.state is None:
            return self._with_domain_contributions(self._assemble(self.refusals))
        if self.preview or self.edits.keys() & {"physical", "demands"}:
            self._publish_equipment(self.state, set(), refresh=True)
        self._restore_link_facts(self.state.tables, None)
        if self.edits.get("physical"):
            self.state.read_physical()
            self._order_physical_fields(self.state)
        if self.edits.keys() & {"physical", "demands"}:
            self._order_node_fields(self.state)
        self.refusals.extend(self.preview)
        return self._with_domain_contributions(self.state)

    def segment_assignments(self) -> Iterable[Entry]:
        return (edit.statement for edit in self.edits.get("physical", ()) if edit.path == "segments")

    def _with_domain_contributions(self, state: Assembly) -> Assembly:
        state.domain_membership = self._domain_membership(state)
        return state

    def _domain_membership(self, state: Assembly) -> DomainMembership:
        membership = replace(state.domain_membership, selections=state.domain_membership.selections.copy())
        for contribution in self.contributions.get("domains", ()):
            if contribution.target_kind not in state.tables:
                continue
            edit = contribution.edit
            membership.record(
                edit.path,
                edit.on(state.tables["domains"], self.rebuild_maps),
                contribution.targets.on(state.tables[contribution.target_kind], self.rebuild_maps),
                edit.statement.place,
                contribution.rule,
            )
        return membership

    def _execute_plan(self, completed: set[StepKey], settled: dict[StepKey, int], rank: int) -> int:
        # A family may have supplied rows before the new plan can order their relations.
        order = self.dependencies.order(self.planned_ends)
        if self.state is not None and any(
            action.relation in {"segments", "ends"} for action in self.dependencies.actions
        ):
            self.state.declared_segments = None
            self.state.stated_ends = None
        try:
            levels = order.levels()
        except Refused as error:
            raise Refused(ordered_refusals((*self.refusals, *error.refusals), self.sources)) from error
        hidden: set[tuple[str, ...]] = set()
        self.pending.clear()
        self.end_steps.clear()
        self.relation_steps.clear()
        self.relation_link_reads.clear()
        self.relation_levels.clear()
        self.relation_owners.clear()
        keys: list[StepKey] = []
        occurrences: Counter[StepSource] = Counter()
        for index, step in enumerate(order.steps):
            action = self.dependencies.actions[index]
            record = action.declaration
            key: StepKey = index
            if self.stable_steps:
                source = (
                    step.operation,
                    step.kind,
                    step.statement.place,
                    record.path if record is not None else (),
                    action.column,
                    action.relation,
                )
                key = (source, occurrences[source])
                occurrences[source] += 1
            keys.append(key)
            if record is not None and action.relation:
                self.relation_steps[step.kind, action.relation, step.statement.place].append((record, index))
                self.relation_link_reads[index] = order.link_fields(index)
                if key in settled:
                    self.relation_levels[index] = settled[key]
            if record is not None and step.operation in {"end", "family"} and key not in completed:
                if record.path not in self.hidden:
                    hidden.add(record.path)
                self.pending[record.path] += 1
                if step.operation == "end":
                    self.end_steps[record.path].add(index)
                    self.planned_ends.add((record.path, step.statement.place))
        self.document = put_many(self.document, dict.fromkeys(hidden), self.hidden)
        fixed = self.dependencies.fixed
        for depth in range(max(len(levels), max(fixed.kinds, default=-1) + 1)):
            written_level = levels[depth] if depth < len(levels) else ()
            level = tuple(index for index in written_level if keys[index] not in completed)
            static: set[str] = fixed.kinds.get(depth, set()) if depth > self.fixed_level else set()
            if not level and not static:
                continue
            failed: set[int] = set()
            invalidated = False
            pending: list[tuple[int, str, Edit]] = []
            columns: list[ColumnResult] = []
            relations: list[int] = []
            shapes: list[int] = []
            # Select against one set of rows before publishing any new rows.
            selectors = {
                i: rule.pair
                for i in level
                if (rule := self.dependencies.actions[i].rule) is not None and rule.pair is not None
            }
            pairs: dict[int, Ints | Refused] = {}
            if selectors and "links" in (tables := self._views().tables):
                pairs = link_pairs(tables, selectors)
            for index in level:
                step = order.steps[index]
                action = self.dependencies.actions[index]
                prior = len(self.refusals)
                try:
                    if (action.relation or step.operation == "end") and order.reads_reference(index):
                        self._views()
                        if self.preview or "via" in order.link_fields(index):
                            self._before(step, order.reads(index))
                    if action.relation:
                        relations.append(index)
                    elif step.operation in {"family", "end"}:
                        shapes.append(index)
                    else:
                        self._execute_selection(
                            step, order.reads(index), action, pending, columns, index, pairs.get(index)
                        )
                except Refused as error:
                    self.refusals.extend(error.refusals)
                if len(self.refusals) != prior:
                    failed.add(index)
            read_tables = self.state.tables.copy() if pending and self.state is not None else None
            if relations or static:
                if static:
                    self.fixed_level = depth
                self.relation_levels.update((index, rank) for index in relations)
                self._publish_relations(static | {order.steps[index].kind for index in relations})
                # Ties in ordered_refusals follow declaration order, even when
                # columns (for instance ends and locations) are filled in another order.
                if self.preview:
                    faults: list[tuple[int, Refusal]] = []
                    for issue in self.preview:
                        if issue.owner is None or issue.owner.relation is None:
                            continue
                        owner = issue.owner.relation
                        index = self.relation_owners.get(owner)
                        if index is not None and index in relations:
                            failed.add(index)
                        elif not static or fixed.levels.get(owner[1]) != depth:
                            continue
                        faults.append((owner[1], issue))
                    if len(faults) > 1:
                        positions = {
                            id(item): i
                            for i, record in enumerate(declarations(self.plan_document))
                            for item in fields(record.record, record.kind).values()
                        }
                        faults.sort(key=lambda pair: positions.get(pair[0], -1))
                    self.refusals.extend(issue for _, issue in faults)
            if pending:
                assert read_tables is not None
                self._commit(pending, self._views(), read_tables, failed, rank)
            self.columns.update(columns)
            self.group_fields.clear()
            membership_changed = False
            ends_published = False
            for index in shapes:
                declaration = self.dependencies.actions[index].declaration
                assert declaration is not None
                step = order.steps[index]
                try:
                    if self._publish_shape(step, declaration):
                        invalidated = True
                        membership_changed |= step.operation == "family"
                        ends_published |= step.operation == "end"
                except Refused as error:
                    self.refusals.extend(error.refusals)
                    failed.add(index)
            self.document = put_many(self.document, self.shape_updates, create=self.overlay_entries)
            self.plan_document = put_many(self.plan_document, self.plan_updates, create=self.overlay_entries)
            self.shape_updates.clear()
            self.plan_updates.clear()
            self.overlay_entries.clear()
            if invalidated:
                self._discard_views(membership_changed=membership_changed)
            completed.update(keys[index] for index in level)
            rank += 1
            if ends_published:
                self._views()
                self._failed_ends()
            if self.refusals or self.shape_refusals or self.replan:
                break
        settled.update((keys[index], level) for index, level in self.relation_levels.items())
        return rank
