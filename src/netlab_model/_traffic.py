"""Build declared demands and questions."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from fractions import Fraction
from functools import cached_property
from types import MappingProxyType
from typing import cast

import numpy as np

from ._address_resolution import ContextRows, merge_context_rows
from ._agreement import agree_resolved, equal_rows
from ._blueprints import instance_body
from ._columns import (
    Effective,
    FlagColumn,
    Ints,
    NumericColumn,
    PlaceIndex,
    ReferenceColumn,
    Relation,
    State,
    ValueColumn,
    demand_scale,
    flags,
    place_relation,
    source_kinds,
    value_column,
)
from ._field_rules import condition_path
from ._grammar import address_parts, conditional_selection, is_reference, projected_path
from ._integer_text import decimal_text, model_number, number_repr, number_text
from ._layout import (
    EMPTY,
    Layout,
    Population,
    RelationOrder,
    RowsFill,
    block_relation,
    empty_selection_members,
    extra_fields,
    inherit_sources,
    rank_rows,
    union_blocks,
)
from ._members import batches
from ._network import Network
from ._projections import Projection, project
from ._question_reading import DEMAND_BOUNDS, question_option_refusals
from ._records import (
    Entry,
    Place,
    RecordValue,
    Refusal,
    Refused,
    fields,
    model_value_key,
    plain_value,
    referenced_variables,
    refuse,
    relation_refusals,
)
from ._resolution import IncompleteFamily, batch_width, population_address, required, resolve
from ._schema import field as field_spec
from ._schema import field_steps, mapping, names, record_role, role_fields, role_states
from ._sections import ChangingFields, reads_changing
from ._selection import select_entry
from ._size import admit
from ._statements import bound_condition_rows, check_bound_operands, check_question_demand_selection
from ._tables import Table


class Traffic:
    def __init__(
        self,
        places: PlaceIndex,
        network: Network,
        node_layout: Layout,
        tables: Mapping[str, Table],
        blueprints: Mapping[str, Entry],
        refusals: list[Refusal],
        relation_order: RelationOrder | None = None,
    ) -> None:
        self.network = network
        self.node_layout = node_layout
        self.tables = tables
        self._blueprints = blueprints
        self.demands = RowsFill(places, "demands")
        self.questions = RowsFill(places, "questions")
        self._sources: list[Ints] = []
        self._targets: list[Ints] = []
        self._source_places: list[int] = []
        self._target_places: list[int] = []
        self._question_demands: list[Ints] = []
        self._question_places: list[int] = []
        self._question_sources: list[Ints] = []
        self._question_targets: list[Ints] = []
        self._question_source_places: list[int] = []
        self._question_target_places: list[int] = []
        self._refusals = refusals
        self._relation_order = relation_order
        self.pending: dict[Population, dict[str, Ints | None]] = {}

    def add_demands(
        self,
        records: Mapping[str, Entry],
        holder: Population | None = None,
        instance: tuple[str, Place] | None = None,
    ) -> None:
        for batch in batches(records, self._refusals, "demands"):
            name, entry = batch.name, batch.body
            body = fields(entry, name)
            group = None
            try:
                width, counted = batch_width(batch, instance)
                group = self.demands.add(
                    name, holder, width, counted, entry, body, space=batch.space, origin=batch.family
                )
                takes_blueprint = False
                if group.size:
                    body, takes_blueprint = instance_body(
                        entry, "demands", population_address(group), self._blueprints
                    )
                    group.body = body
            except Refused as error:
                if group is not None:
                    group.incomplete = True
                    self._sources.append(EMPTY)
                    self._targets.append(EMPTY)
                    self._source_places.append(-1)
                    self._target_places.append(-1)
                self._refusals.extend(error.refusals)
                continue
            child_entry = body.get("demands")
            children = (
                fields(child_entry, "demands")
                if child_entry is not None and not is_reference(child_entry, "demands")
                else {}
            )
            child_instance = (population_address(group), entry.place) if takes_blueprint else instance
            source = target = EMPTY
            source_place = target_place = -1
            if group.size and children:
                allowed = role_states("demands", "set")
                for field in body.keys() - allowed:
                    address = population_address(group)
                    self._refusals.append(
                        Refusal(
                            "rule-refused",
                            f"demand set {address!r} cannot state {field}",
                            (body[field].place,),
                            (address,),
                        )
                    )
            elif group.size:
                source_entry, target_entry = body.get("source"), body.get("destination")
                if (
                    not group.counted
                    and group.parent is None
                    and source_entry is not None
                    and target_entry is not None
                    and referenced_variables(source_entry) & referenced_variables(target_entry)
                ):
                    self._refusals.append(
                        Refusal(
                            "binding-not-allowed",
                            "an uncounted demand cannot bind a variable across its ends",
                            (source_entry.place, target_entry.place),
                        )
                    )
                else:
                    source, source_place = self._roster(group, "source")
                    target, target_place = self._roster(group, "destination")
                if "rate" not in body:
                    address = population_address(group)
                    self._refusals.append(
                        Refusal(
                            "presence",
                            f"demand {address!r} must state rate",
                            (entry.place,),
                            (address,),
                        )
                    )
            self._sources.append(source)
            self._targets.append(target)
            self._source_places.append(source_place)
            self._target_places.append(target_place)
            if group.size and children:
                self.add_demands(children, group, child_instance)

    def _end_rows(self, entry: Entry, writer: Population, name: str, label: str) -> Ints:
        bindings = check_bound_operands(entry, "nodes", writer, tables=self.tables)

        def lookup(clause: Entry, local_rows: Ints | None = None) -> Ints:
            if clause.address is None:
                clause = replace(clause, address=address_parts(clause, label))
            assert clause.address is not None
            wildcard = any(name == "**" for name, _ in clause.address[1])
            parts: list[ContextRows] = []
            for group, block in resolve(
                self.network.nodes.roots,
                clause,
                label,
                writer=writer,
                allow_empty=True,
                local_rows=local_rows,
            ):
                if not wildcard or not any(child.size for child in group.children.values()):
                    local = block.rows
                    parts.append(
                        replace(
                            block, rows=rank_rows(self.node_layout.rank, local + (local >= 0) * group.start)
                        )
                    )
            contexts = writer.size if local_rows is None else len(local_rows)
            return union_blocks((merge_context_rows(parts, contexts, clause, label),), contexts)

        options = mapping(field_spec(writer.owner_kind, name)["options"])

        def select(statement: Entry, local: int) -> Ints:
            local_rows = np.asarray([local], dtype=np.int64)
            return select_entry(
                self.tables,
                "nodes",
                statement,
                lookup=lambda clause: lookup(clause, local_rows),
                options=options,
            )

        selected = bound_condition_rows(entry, writer, select, bindings)
        if selected is not None:
            return selected
        return select_entry(
            self.tables,
            "nodes",
            entry,
            lookup=lookup,
            contexts=writer.size,
            options=options,
        )

    @staticmethod
    def _end_option(entry: Entry, option: str) -> Entry | None:
        if isinstance(entry.value, dict):
            if value := entry.value.get(option):
                return value
            if nested := entry.value.get("nodes"):
                return Traffic._end_option(nested, option)
        elif isinstance(entry.value, tuple):
            groups = tuple(
                group for item in entry.value if (group := Traffic._end_option(item, option)) is not None
            )
            if len(groups) == 1:
                return groups[0]
            if groups:
                return Entry(groups, entry.place)
        return None

    def _roster(
        self,
        group: Population,
        name: str,
        *,
        mask: Ints | None = None,
    ) -> tuple[Ints, int]:
        kind = "demand" if group.owner_kind == "demands" else "question"
        # A question's demand selector names the declaration. Its diagnostic
        # elements identify the individual members that failed to select.
        address = group.name if name == "demands" else population_address(group)
        label = f"{kind} {address!r}"
        end = group.body.get(name)
        try:
            if end is None:
                end = required(group.body, name, label, group.entry.place)
            if self._relation_order is not None and self._relation_order(group, name, end) is None:
                self.pending.setdefault(group, {})[name] = mask
                return EMPTY, -1
            if name == "demands":
                chosen = agree_resolved(
                    end,
                    lambda item: self._selected_demands(item, group, f"{label} demands"),
                    equal_rows,
                    f"{label} demands",
                )
                ranked = rank_rows(self._demand_layout.rank, chosen)
                ranked.sort()
                return ranked, self.questions.places.add(end.place)
            rows = agree_resolved(
                end,
                lambda statement: self._end_rows(statement, group, name, f"{label} {name}"),
                equal_rows,
                f"{label} {name}",
            )
            present = rows[rows >= 0]
            if not len(present) or rows.ndim == 2 and not (rows >= 0).any(axis=1).all():
                elements = empty_selection_members(group, rows)
                message = f"{label} {name} finds nothing"
                if rows.ndim == 2 and elements:
                    message = f"{kind} {name} finds nothing for {', '.join(elements)}"
                raise refuse(
                    "selection-finds-nothing",
                    message,
                    end.place,
                    elements=elements,
                )
            nodes = self.tables["nodes"]
            leaves = cast(FlagColumn, nodes.column("is_leaf")).values
            nonleaves = present[~leaves[present]]
            if len(nonleaves):
                holder = int(nonleaves[0])
                holder_name = nodes.address([holder])[0]
                parents = cast(ReferenceColumn, nodes.column("holder")).targets
                inside = np.zeros(len(nodes), dtype=np.bool_)
                inside[holder] = True
                while True:
                    children = (parents >= 0) & ~inside
                    admitted = children & inside[np.maximum(parents, 0)]
                    if not admitted.any():
                        break
                    inside |= admitted
                names = tuple(nodes.address((inside & leaves).nonzero()[0]))
                raise refuse(
                    "names-holder",
                    f"{label} {name}: {holder_name!r} is a holder. Write `{holder_name}/**` for every leaf, "
                    "a family under it, or a selection with `match` by role",
                    end.place,
                    elements=names,
                )
            if mask is not None:
                shape = group.size, rows.shape[-1]
                admit(shape[0] * shape[1], f"{label} {name}", end.place)
                rows = np.broadcast_to(rows, shape).copy()  # pyright: ignore[reportUnknownMemberType]
                rows[mask < 0] = -1
            return rows, self.demands.places.add(end.place)
        except Refused as error:
            self._refusals.extend(relation_refusals(error, group.owner_kind, group, end))
        except IncompleteFamily:
            pass
        return EMPTY, -1

    def _population_demands(self, group: Population, local: Ints, entry: Entry, label: str) -> Iterator[Ints]:
        if group.children:
            for family in group.children.values():
                for child in (family, *family.variants):
                    admit(local.size * child.width, label, entry.place)
                    children = local[:, :, None] * child.width + np.arange(child.width)
                    if (local < 0).any():
                        children[local < 0] = -1
                    yield from self._population_demands(child, children.reshape(len(local), -1), entry, label)
        else:
            yield local + (local >= 0) * group.start

    @cached_property
    def _demand_layout(self) -> Layout:
        return self.demands.layout()

    def _selected_demands(self, entry: Entry, writer: Population, label: str) -> Ints:
        bindings = check_bound_operands(entry, "demands", writer, tables=self.tables)
        layout = self._demand_layout
        tables = self.tables
        if "demands" not in tables and conditional_selection(entry):
            tables = {**tables, "demands": self.demand_table}

        def lookup(clause: Entry, local_rows: Ints | None = None) -> Ints:
            if clause.address is None:
                clause = replace(clause, address=address_parts(clause, label))
            parts: list[ContextRows] = []
            for group, block in resolve(
                self.demands.roots, clause, label, writer=writer, local_rows=local_rows, allow_empty=True
            ):
                rows = block.rows
                parts.append(replace(block, rows=rank_rows(layout.rank, rows + (rows >= 0) * group.start)))
            contexts = writer.size if local_rows is None else len(local_rows)
            return union_blocks((merge_context_rows(parts, contexts, clause, label),), contexts)

        def select(statement: Entry, local: int) -> Ints:
            local_rows = np.asarray([local], dtype=np.int64)
            return select_entry(
                tables, "demands", statement, lookup=lambda clause: lookup(clause, local_rows)
            )

        selected = bound_condition_rows(entry, writer, select, bindings)
        if selected is None:
            selected = select_entry(tables, "demands", entry, lookup=lookup, contexts=writer.size)
        original = (
            rank_rows(layout.order, selected).reshape(1, -1)
            if selected.ndim == 1
            else rank_rows(layout.order, selected)
        )
        arrays: list[Ints] = []
        total = 0
        selected_groups = layout.addresses.codes[selected[selected >= 0]]
        for code in np.unique(selected_groups):  # pyright: ignore[reportUnknownMemberType]
            group = self.demands.groups[int(code)]
            inside = (original >= group.start) & (original < group.start + group.size)
            local = np.where(inside, original - group.start, -1)  # pyright: ignore[reportUnknownMemberType]
            for rows in self._population_demands(group, local, entry, label):
                total += rows.size
                admit(total, label, entry.place)
                arrays.append(rows)
        result = union_blocks(arrays, writer.size)
        check_question_demand_selection(
            result, entry, lambda slot: population_address(writer, slot), label=label
        )
        return result

    def _question_ends(self, writer: Population, label: str) -> tuple[tuple[str, ...], Ints | None]:
        role = role_fields("questions", "answering")
        for name in names(role["requires"]):
            required(writer.body, name, label, writer.entry.place)
        options = mapping(role.get("requires_by_type", {}))
        mask = None
        receiving: tuple[str, ...] = ()
        discriminator = "type"
        declaration = writer.body[discriminator]
        value = project(declaration, writer, discriminator)
        if isinstance(value, Projection):
            chosen, at = np.unique(value.codes, return_index=True)  # pyright: ignore[reportUnknownMemberType]
            projected: dict[int, tuple[str, ...]] = {}
            for code, row in zip(chosen, at, strict=True):
                checked = value.values[int(code)]
                if issues := question_option_refusals(writer.body, cast(str, checked)):
                    raise Refused(issues)
                needed = names(options.get(cast(str, checked), []))
                projected[int(code)] = needed
                self._require_question_fields(writer, needed, int(row))
                if needed:
                    receiving = needed
            mask = value.codes.copy()
            hits = np.isin(mask, [code for code, needed in projected.items() if needed])  # pyright: ignore[reportUnknownMemberType]
            mask[~hits] = -1
        else:
            if issues := question_option_refusals(writer.body, cast(str, value)):
                raise Refused(issues)
            receiving = names(options.get(cast(str, value), []))
            self._require_question_fields(writer, receiving, 0)
        return receiving, mask

    @staticmethod
    def _require_question_fields(writer: Population, needed: tuple[str, ...], row: int) -> None:
        for name in needed:
            if name not in writer.body:
                address = population_address(writer, row)
                raise refuse(
                    "presence",
                    f"question {address!r} must state {name}",
                    writer.entry.place,
                    elements=(address,),
                )

    def add_questions(
        self,
        records: Mapping[str, Entry],
        holder: Population | None = None,
        instance: tuple[str, Place] | None = None,
    ) -> None:
        for batch in batches(records, self._refusals, "questions"):
            name, entry = batch.name, batch.body
            label = f"question {name!r}"
            body = fields(entry, label)
            writer: Population | None = None
            nested = False
            group_entry = None
            child_instance = instance
            selected = source = target = EMPTY
            place = source_place = target_place = -1
            try:
                width, counted = batch_width(batch, instance)
                writer = self.questions.add(
                    name, holder, width, counted, entry, body, space=batch.space, origin=batch.family
                )
                takes_blueprint = False
                if writer.size:
                    body, takes_blueprint = instance_body(
                        entry, "questions", population_address(writer), self._blueprints
                    )
                    writer.body = body
                child_instance = (population_address(writer), entry.place) if takes_blueprint else instance
                group_entry = body.get("questions")
                nested = group_entry is not None and not is_reference(group_entry, "questions")
                has_children = nested and bool(fields(group_entry, "questions")) if group_entry else False
                role = record_role("questions", body, has_children)
                if role["role"] == "group" and writer.size:
                    allowed = role_states("questions", "group")
                    for field, value in body.items():
                        if field_steps(field)[0] not in allowed:
                            self._refusals.append(
                                Refusal(
                                    "rule-refused",
                                    f"write {field} on each question the group holds",
                                    (value.place,),
                                    (population_address(writer),),
                                )
                            )
                elif writer.size:
                    endpoint_fields, selected_members = self._question_ends(writer, label)
                    if "source" in endpoint_fields:
                        source, source_place = self._roster(writer, "source", mask=selected_members)
                    if "destination" in endpoint_fields:
                        target, target_place = self._roster(writer, "destination", mask=selected_members)
                    if "demands" in body:
                        selected, place = self._roster(writer, "demands")
            except Refused as error:
                self._refusals.extend(error.refusals)
            if writer is not None:
                self._question_demands.append(selected)
                self._question_places.append(place)
                self._question_sources.append(source)
                self._question_targets.append(target)
                self._question_source_places.append(source_place)
                self._question_target_places.append(target_place)
                if nested and group_entry is not None and writer.size:
                    self.add_questions(fields(group_entry, "questions"), writer, child_instance)

    @staticmethod
    def _end_option_columns(
        fill: RowsFill, sizes: Ints, order: Ints, *, present_only: bool = False
    ) -> dict[str, ValueColumn]:
        result: dict[str, ValueColumn] = {}
        members = fill.blocks(list(range(len(fill.groups))), sizes, order, np.int64)
        for end in ("source", "destination"):
            options = mapping(field_spec(fill.kind, end)["options"])
            for option in ("group_by",):
                if option not in options:
                    continue
                entries = [
                    None
                    if (selector := group.body.get(end)) is None
                    else Traffic._end_option(selector, option)
                    for group in fill.groups
                ]
                if present_only and not any(entry is not None for entry in entries):
                    continue
                places = [fill.places.add(entry.place) if entry is not None else -1 for entry in entries]
                column = value_column(
                    (None if entry is None else plain_value(entry) for entry in entries), places
                )
                result[f"{end}_{option}"] = column.take(members)
        return result

    def _relations(
        self, fill: RowsFill, layout: Layout, changed: set[str] | None = None
    ) -> dict[str, Relation]:
        return {
            name: block_relation(fill.groups, rows, places, layout.order, target, name)
            for name, (rows, places, target) in self._rosters(fill).items()
            if changed is None or name in changed
        }

    def _rosters(self, fill: RowsFill) -> dict[str, tuple[list[Ints], list[int], str]]:
        if fill is self.demands:
            return {
                "source": (self._sources, self._source_places, "nodes"),
                "destination": (self._targets, self._target_places, "nodes"),
            }
        return {
            "source": (self._question_sources, self._question_source_places, "nodes"),
            "destination": (self._question_targets, self._question_target_places, "nodes"),
            "demands": (self._question_demands, self._question_places, "demands"),
        }

    def publish_rosters(
        self, tables: dict[str, Table], layouts: Mapping[str, Layout]
    ) -> list[tuple[str, str]]:
        """Fill only the newly available rosters. A question sees the published demands."""
        published: list[tuple[str, str]] = []
        pending, self.pending = self.pending, {}
        for fill in (self.demands, self.questions):
            layout = layouts[fill.kind]
            rosters = self._rosters(fill)
            changed: set[str] = set()
            for index, group in enumerate(fill.groups):
                for name, mask in pending.get(group, {}).items():
                    rows, place = self._roster(group, name, mask=mask)
                    if place >= 0:
                        values, places, _ = rosters[name]
                        values[index], places[index] = rows, place
                        changed.add(name)
            if changed:
                relations = self._relations(fill, layout, changed)
                published.extend((fill.kind, name) for name in relations)
                tables[fill.kind] = tables[fill.kind]._with_fields(relations=relations)  # pyright: ignore[reportPrivateUsage]

        return published

    def _demand_scales(self, sizes: Ints, order: Ints) -> NumericColumn | ValueColumn:
        values, _ = self.demands.field_inputs("scale")
        drawn = any(
            isinstance(value, Mapping)
            or isinstance(value, Projection)
            and any(isinstance(item, Mapping) for item in value.values)
            for value in values
        )
        return (self.demands.value if drawn else self.demands.numeric)("scale", sizes, order)

    @cached_property
    def _frozen_demands(self) -> tuple[Table, Layout]:
        layout = self._demand_layout
        order = layout.order
        sizes = self.demands.sizes()
        places = self.demands.record_places(sizes, order)
        priority = self.demands.numeric("priority", sizes, order)
        effective = self.demands.numeric("priority", sizes, order, inherit=True)
        scale = self._demand_scales(sizes, order)
        demands = self.demands.freeze(
            layout,
            {
                "is_set": flags(
                    self.demands.blocks(
                        [bool(g.children) for g in self.demands.groups], sizes, order, np.bool_
                    ),
                    places,
                    derived=True,
                ),
                "rate": self.demands.numeric("rate", sizes, order),
                "priority": priority,
                "scale": scale,
                "exclude": self.demands.value("exclude", sizes, order, keep_entries=True),
                **{
                    name: self.demands.value(name, sizes, order)
                    for name in (
                        "mode",
                        "group_mode",
                    )
                },
                **extra_fields(
                    self.demands,
                    sizes,
                    order,
                    (
                        "source",
                        "destination",
                        "mode",
                        "group_mode",
                        "scale",
                        "exclude",
                        "rate",
                        "priority",
                        "is_set",
                    ),
                ),
                **self._end_option_columns(self.demands, sizes, order),
            },
            relations=self._relations(self.demands, layout),
            effective={
                "scale": demand_scale(scale, layout.holders),
                "priority": Effective(
                    effective,
                    inherit_sources(self.demands, layout, "priority"),
                    place_relation(effective.place),
                    source_kinds("demands", effective.place >= 0),
                ),
            },
        )
        return demands, layout

    @property
    def demand_table(self) -> Table:
        return self._frozen_demands[0]

    def freeze(self) -> tuple[Table, Table, Layout, Layout]:
        declared, layout = self._frozen_demands
        demands = self.tables.get("demands", declared)
        q_layout = self.questions.layout()
        q_sizes = self.questions.sizes()
        q_order = q_layout.order
        fixed = (
            "type",
            "forwarding",
            "failures",
            "mode",
            "iterations",
            "seed",
            "scale",
            "exclude",
            "max_loss",
            "max_loss_ratio",
            "max_utilization",
            "max_delay",
            "delay_percentile",
        )
        questions = self.questions.freeze(
            q_layout,
            {
                "is_group": flags(
                    self.questions.blocks(
                        [bool(g.children) for g in self.questions.groups], q_sizes, q_order, np.bool_
                    ),
                    self.questions.record_places(q_sizes, q_order),
                    derived=True,
                ),
                **{
                    name: self.questions.value(
                        name,
                        q_sizes,
                        q_order,
                        keep_entries=name
                        in {
                            "failures",
                            "forwarding",
                            "scale",
                            "exclude",
                            "delay_percentile",
                            *DEMAND_BOUNDS,
                        },
                    )
                    for name in fixed
                },
                **extra_fields(
                    self.questions,
                    q_sizes,
                    q_order,
                    (*fixed, "is_group", "demands"),
                    keep_entries=("maintenance", "campaigns", "max_excused"),
                ),
            },
            relations=self._relations(self.questions, q_layout),
        )
        if len(questions):
            if option_columns := self._end_option_columns(
                self.questions, q_sizes, q_order, present_only=True
            ):
                questions = questions._with_fields(columns=option_columns)  # pyright: ignore[reportPrivateUsage]
        return demands, questions, layout, q_layout


def followed_demands(
    fill: RowsFill, layout: Layout, changing: ChangingFields
) -> Mapping[int, tuple[Entry, ...]]:
    """The selections of demands in each question, also in its bounds, that read a field campaigns change."""
    result: dict[int, tuple[Entry, ...]] = {}
    for group in fill.groups if changing else ():
        selections = [group.body["demands"]] if "demands" in group.body else []
        for bound in DEMAND_BOUNDS:
            entry = group.body.get(bound)
            for item in entry.value if entry is not None and isinstance(entry.value, tuple) else ():
                if isinstance(item.value, dict) and "demands" in item.value:
                    selections.append(item.value["demands"])
        if found := tuple(
            entry for entry in selections if reads_changing({"demands": entry}, "demands", changing)
        ):
            result.update(dict.fromkeys(map(int, layout.rank[group.rows]), found))
    return MappingProxyType(result)


EndLabels = tuple[RecordValue | None, ...]
DemandLabels = tuple[Mapping[int, EndLabels], Mapping[int, EndLabels]]


def label_spelling(value: RecordValue, *, quoted: bool = False) -> str:
    if isinstance(value, str) and not quoted:
        return value
    if isinstance(value, Mapping):
        contents = ", ".join(
            f"{key!r}: {label_spelling(item, quoted=True)}" for key, item in sorted(value.items())
        )
        return "{" + contents + "}"
    if isinstance(value, Sequence) and not isinstance(value, str):
        return "[" + ", ".join(label_spelling(item, quoted=True) for item in value) + "]"
    if isinstance(value, (float, Fraction)):
        number = model_number(value)
        return (
            repr(value) if isinstance(value, float) and not isinstance(number, int) else number_text(number)
        )
    if type(value) is int:
        return decimal_text(value)
    return number_repr(value)


def _option_values(value: RecordValue) -> Iterator[RecordValue]:
    if isinstance(value, tuple):
        for item in value:
            yield from _option_values(item)
    else:
        yield value


def group_label_reader(
    tables: Mapping[str, Table],
    path: str,
    place: Place,
    kind: str = "nodes",
    *,
    option: str = "group_by",
    allow_absent: bool = False,
) -> Callable[[int], RecordValue | None]:
    """Read the field at `path` of an element of `kind`. `option` is where the model names the path."""
    field = condition_path(kind, path)
    if not field.alternatives:
        raise refuse("invalid-condition", f"{option} reads a field of {kind}, and {path!r} is none", place)
    table = tables[kind]
    references: list[ReferenceColumn] = []
    for name, destination in field.relations:
        effective = table.get_effective(name)
        column = table.get_column(name) if effective is None else effective.value
        if not isinstance(column, ReferenceColumn):
            raise refuse(
                "invalid-condition",
                f"{option} reads one value of each element, and {path!r} has several",
                place,
            )
        references.append(column)
        table = tables[destination.target]
    effective = table.get_effective(field.field)
    value = table.get_column(field.field) if effective is None else effective.value
    root, *path_tail = field_steps(field.field)
    tail: tuple[str, ...] = ()
    if value is None and path_tail:
        value = table.get_column(root)
        tail = tuple(path_tail)
    if value is None:
        if allow_absent:
            return lambda _: None
        raise refuse(
            "invalid-condition", f"{option} reads a field of {kind}, and none states {path!r}", place
        )

    def read(row: int) -> RecordValue | None:
        for link in references:
            row = int(link.targets[row])
            if row < 0:
                return None
        if value.state[row] != State.STATED:
            return None
        raw = cast(RecordValue, value.value_at(row))
        return projected_path(table.kind, root, raw, tail) if tail else raw

    return read


def node_labels(
    tables: Mapping[str, Table],
    option: RecordValue,
    place: Place,
    selected: Ints,
    readers: dict[str, Callable[[int], RecordValue | None]],
    labels: dict[str, tuple[object, int, Place]],
    *,
    end_kind: str = "demand",
) -> EndLabels:
    paths = tuple(dict.fromkeys(cast(str, path) for path in _option_values(option)))
    if len(paths) != 1:
        raise refuse(
            "missing-rule",
            f"write one group_by field for the whole {end_kind} end",
            place,
            missing_rule="group_by",
        )
    (path,) = paths
    if path not in readers:
        readers[path] = group_label_reader(tables, path, place)
    read = readers[path]
    result: list[RecordValue | None] = []
    for raw in selected:
        row = int(raw)
        if (value := read(row)) is None:
            address = tables["nodes"].addresses[row]
            raise refuse(
                "missing-fact",
                f"{end_kind} end leaf {address!r} has no {path!r}; write the label or filter the leaf",
                place,
                elements=(address,),
            )
        spelling = label_spelling(value)
        key = model_value_key(value)
        prior_key, prior_row, prior_place = labels.setdefault(spelling, (key, row, place))
        if prior_key != key:
            addresses = tuple(tables["nodes"].address((prior_row, row)))
            raise refuse(
                "type",
                f"write group labels of one type for {addresses[0]!r} and {addresses[1]!r}. "
                f"Both spell {spelling!r}",
                *((place,) if prior_place == place else (prior_place, place)),
                elements=addresses,
            )
        result.append(value)
    return tuple(result)


def _group_keys(rows: Ints, labels: EndLabels | None) -> Mapping[int, object]:
    if labels is None:
        return dict.fromkeys(map(int, rows))
    return {
        int(row): model_value_key(label) for row, label in zip(rows, labels, strict=True) if label is not None
    }


def _unsupported_overlap(
    source: Ints,
    target: Ints,
    source_labels: EndLabels | None,
    target_labels: EndLabels | None,
    mode: RecordValue,
    group_mode: RecordValue | None,
) -> bool:
    if mode == "pairwise":
        return False
    left, right = _group_keys(source, source_labels), _group_keys(target, target_labels)
    shared = left.keys() & right.keys()
    if not shared:
        return False
    left_sizes = (
        Counter(left.values()) if source_labels is not None else dict.fromkeys(left.values(), len(left))
    )
    right_sizes = (
        Counter(right.values()) if target_labels is not None else dict.fromkeys(right.values(), len(right))
    )
    return any(
        (group_mode is None or (left[row] == right[row]) == (group_mode == "per_group"))
        and (left_sizes[left[row]] > 1 or right_sizes[right[row]] > 1)
        for row in shared
    )


def _overlap_guidance(mode: RecordValue | None, group_mode: RecordValue | None) -> str:
    if mode == "pairwise" and group_mode == "per_group":
        return (
            "Write one pairwise demand per shared group. Keep that group's selected leaves at each end "
            "and give each demand its group's share of the rate"
        )
    if mode == "pairwise":
        return (
            "Write one pairwise demand per ordered pair of different groups. "
            "Use the corresponding leaves and give each demand its share of the rate"
        )
    if group_mode in {"per_group", "group_pairwise"}:
        return "Write each pooled branch as a separate demand with its share of the rate and disjoint ends"
    return "Write disjoint sources and targets for pooled traffic"


def demand_labels(tables: Mapping[str, Table], places: PlaceIndex, refusals: list[Refusal]) -> DemandLabels:
    demands = tables["demands"]
    source, target = (demands.relation(end) for end in ("source", "destination"))
    source_by, target_by = (
        cast(ValueColumn, demands.column(f"{end}_group_by")) for end in ("source", "destination")
    )
    mode, group_mode = (cast(ValueColumn, demands.column(name)) for name in ("mode", "group_mode"))
    records = cast(NumericColumn, demands.column("place")).ints
    plural = (np.diff(source.offsets) > 1) | (np.diff(target.offsets) > 1)  # pyright: ignore[reportUnknownMemberType]
    grouped = (source_by.state == State.STATED) | (target_by.state == State.STATED)
    both_grouped = (source_by.state == State.STATED) & (target_by.state == State.STATED)
    rows = (plural | grouped | (group_mode.state == State.STATED)).nonzero()[0]
    source_labels: dict[int, EndLabels] = {}
    target_labels: dict[int, EndLabels] = {}
    readers: dict[str, Callable[[int], RecordValue | None]] = {}
    # Every member of a family has the faults of its record. One refusal stands for all of them.
    seen: set[object] = set()
    for raw in rows:
        row = int(raw)
        faults: list[Refusal] = []
        left, right = source.targets_at(row), target.targets_at(row)
        stated_mode = mode.value_at(row) if mode.state[row] == State.STATED else None
        stated_group = group_mode.value_at(row) if group_mode.state[row] == State.STATED else None
        messages = (
            (plural[row] and stated_mode is None, "write mode: pairwise or mode: combine for several leaves"),
            (
                both_grouped[row] and stated_group is None,
                "write group_mode: per_group or group_pairwise when both ends are grouped",
            ),
            (
                not both_grouped[row] and stated_group is not None,
                "group_mode applies only with two grouped ends; remove it",
            ),
        )
        for invalid, message in messages:
            if not invalid:
                continue
            address = demands.address((row,))[0]
            faults.append(
                Refusal(
                    "presence",
                    f"demand {address!r}: {message}",
                    (places.place(int(records[row])),),
                    (address,),
                )
            )
        group = stated_group
        cross_labels = both_grouped[row]
        spellings: dict[str, tuple[object, int, Place]] = {}
        for option, selected, labels in ((source_by, left, source_labels), (target_by, right, target_labels)):
            if option.state[row] == State.STATED and len(selected):
                try:
                    labels[row] = node_labels(
                        tables,
                        option.value_at(row),
                        places.place(int(option.place[row])),
                        selected,
                        readers,
                        spellings,
                    )
                except Refused as error:
                    faults.extend(error.refusals)
                    spellings.clear()
                if not cross_labels:
                    spellings.clear()
        if not faults and both_grouped[row]:
            lkeys = set(_group_keys(left, source_labels.get(row)).values())
            rkeys = set(_group_keys(right, target_labels.get(row)).values())
            exists = bool(lkeys & rkeys) if group == "per_group" else len(lkeys | rkeys) > 1
            if not exists:
                address = demands.addresses[row]
                source_field = label_spelling(source_by.value_at(row))
                destination_field = label_spelling(target_by.value_at(row))
                reason = (
                    "finds no shared label" if group == "per_group" else "finds no pair of different labels"
                )
                message = (
                    f"demand {address!r}: group_mode {group!r} {reason} between "
                    f"source.group_by ({source_field}) and destination.group_by ({destination_field})"
                )
                faults.append(
                    Refusal(
                        "selection-finds-nothing",
                        message,
                        (places.place(int(group_mode.place[row])),),
                        (address,),
                    )
                )
        if not faults and _unsupported_overlap(
            left,
            right,
            source_labels.get(row),
            target_labels.get(row),
            stated_mode or "combine",
            group,
        ):
            address = demands.address((row,))[0]
            faults.append(
                Refusal(
                    "missing-rule",
                    f"demand {address!r} has a branch with overlapping ends. "
                    + _overlap_guidance(stated_mode, stated_group),
                    (places.place(int(records[row])),),
                    (address,),
                    missing_rule="overlapping demand ends",
                )
            )
        for fault in faults:
            member = repr(demands.address((row,))[0])
            key = fault.rule, fault.message.replace(member, "", 1), fault.places
            if key not in seen:
                seen.add(key)
                refusals.append(fault)
    return MappingProxyType(source_labels), MappingProxyType(target_labels)
