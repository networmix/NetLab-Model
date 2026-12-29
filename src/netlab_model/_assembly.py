"""Build the table views from declared populations and resolved assignments."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import cast

import numpy as np

from ._carriers import read_carriers
from ._columns import (
    Column,
    Effective,
    NumericColumn,
    PhysicalEndsColumn,
    PlaceIndex,
    ReferenceColumn,
    State,
    ValueColumn,
    constant,
    place_relation,
    references,
    value_column,
)
from ._domains import DomainMembership, containment
from ._field_rules import equipment_fields
from ._grammar import direction_key_variables
from ._holding import effective_capacity, effective_metric
from ._layout import Layout, Population, RelationOrder, RowsFill
from ._link_directions import LinkDirections, resolved_maps
from ._network import Network
from ._physical import Geometry, Pair, PhysicalKinds, check_measured_delays
from ._records import Entry, Refusal, fields
from ._resolution import held
from ._sections import (
    EndPublication,
    EquipmentPublication,
    SegmentPublication,
    check_held_locations,
    generic_tables,
    locations,
    member_relations,
    physical_ends,
    publish_ends,
    read_equipment,
    segments,
)
from ._tables import LinkTable, Table
from ._traffic import Traffic

Apply = Callable[[dict[str, Table], frozenset[str]], None]
Replay = Callable[["Assembly", str, int | None], None]
RelationReads = Callable[[Population, Entry], frozenset[str]]


@dataclass(slots=True)
class Assembly:
    network: Network
    fills: dict[str, RowsFill]
    layouts: dict[str, Layout]
    tables: dict[str, Table]
    physical_fields: frozenset[str] = frozenset()
    equipment: dict[tuple[str, str], EquipmentPublication] = field(
        default_factory=dict[tuple[str, str], EquipmentPublication]
    )
    traffic: Traffic | None = None
    declared_segments: SegmentPublication | None = None
    stated_ends: EndPublication | None = None
    summed_capacity: Column | None = None
    publish_sum: bool = False
    sum_refusals: tuple[Refusal, ...] = ()
    physical_inputs: tuple[object, ...] = ()
    geometry: Geometry | None = None
    physical_pairs: list[Pair | None] = field(default_factory=lambda: list[Pair | None]())
    invalid_chains: frozenset[int] = frozenset()
    carrier_inputs: tuple[object, ...] = ()
    carrier_refusals: tuple[Refusal, ...] = ()
    domain_membership: DomainMembership = field(default_factory=DomainMembership)
    has_segment_supplier: Callable[[str], bool] | None = None

    def publish_equipment(
        self, kind: str, name: str, refusals: list[Refusal], order: RelationOrder | None, *, source_only: bool
    ) -> bool:
        previous = self.equipment.pop((kind, name), None)
        pending = read_equipment(
            kind,
            name,
            self.fills[kind],
            self.layouts[kind],
            self.tables,
            self.fills,
            self.layouts,
            refusals,
            order,
            source_only=source_only,
            previous=previous,
        )
        if pending is not None:
            self.equipment[kind, name] = pending
        return pending is not previous

    def publish_physical(
        self, refusals: list[Refusal], order: RelationOrder | None, *, defer_geometry: bool
    ) -> None:
        ends = self.stated_ends or physical_ends(self.fills["physical"], self.tables["physical"])
        self.stated_ends = publish_ends(self.fills, self.layouts, self.tables, refusals, order, ends)
        if defer_geometry:
            self.reserve_end_places()
        else:
            self.read_physical()

    def reserve_end_places(self) -> None:
        """Number the places of written ends in the order in which geometry will read them.

        This holds for courses of independent root segments. Geometry walks depth first from a stack, so it
        reaches the parts of a course last to first, and a holder before what it holds. A written end depends
        on nothing else, and only written ends make new places here, so the order can be known before the
        walk.
        """
        table = self.tables["physical"]
        fill, layout = self.fills["physical"], self.layouts["physical"]
        a, b = (cast(ReferenceColumn, table.column(k)).targets for k in ("end_a", "end_b"))
        written = (a >= 0) & (b >= 0) & (a != b)
        if not written.any():
            return
        segments = table.relation("segments")
        codes = layout.addresses.codes
        stated = segments.places >= 0
        for row in (written | stated).nonzero()[0].tolist():
            if written[row]:
                fill.end_place(int(codes[row]))
                written[row] = False
            if stated[row]:
                for part in reversed(segments.targets_at(row).tolist()):
                    if written[part]:
                        fill.end_place(codes.item(part))
                        written[part] = False

    def read_physical(self) -> None:
        table = self.tables["physical"]
        if not len(table):
            return
        a = cast(ReferenceColumn, table.column("end_a"))
        b = cast(ReferenceColumn, table.column("end_b"))
        length = table.column("length")
        segments = table.relation("segments")
        inputs = a, b, length, segments
        if not self.physical_inputs or any(
            current is not former for current, former in zip(inputs, self.physical_inputs, strict=True)
        ):
            self.physical_inputs = inputs
            if len(segments.targets) or (a.targets >= 0).any() or (length.state == State.STATED).any():
                geometry = Geometry(table, self.fills["physical"], self.layouts["physical"])
                geometry.evaluate()
                self.tables["physical"] = geometry.publish()
                self.geometry = geometry
                self.physical_pairs = geometry.ends
                self.invalid_chains = frozenset(geometry.invalid_chains)
            else:
                # An entire counted family of places needs no per-member walk.
                size = len(table)
                absent = constant(-1, size, np.int64)
                ends = PhysicalEndsColumn(
                    constant(State.ABSENT, size, np.uint8), absent, absent, absent, table.addresses
                )
                effect = Effective(
                    ends,
                    absent,
                    place_relation(absent),
                    constant(-1, size, np.int32),
                )
                absent_length = replace(
                    cast(NumericColumn, length),
                    state=constant(State.ABSENT, size, np.uint8),
                )
                self.tables["physical"] = table._with_fields(  # pyright: ignore[reportPrivateUsage]
                    effective={"ends": effect, "length": replace(effect, value=absent_length)}
                )
                self.geometry = None
                self.physical_pairs = [None] * size
                self.invalid_chains = frozenset()

    def sum_holders(self, refusals: list[Refusal]) -> None:
        if "links" in self.tables:
            links = cast(LinkTable, self.tables["links"])
            written = links.column("capacity")
            if (
                self.network.has_link_holders or isinstance(written, ValueColumn)
            ) and written is not self.summed_capacity:
                failures: list[Refusal] = []
                capacity = effective_capacity(
                    links,
                    self.tables["nodes"],
                    self.tables["link_members"],
                    self.network.link_members.places,
                    failures,
                )
                self.tables["links"] = links._with_fields(effective={"capacity": capacity})  # pyright: ignore[reportPrivateUsage]
                self.summed_capacity = written
                self.sum_refusals = tuple(failures)
            elif self.publish_sum:
                # The capacity sum was computed for a selection on the earlier view. The new view takes the
                # value over and publishes it in its own order.
                self.tables["links"] = links._fields_last((), ("capacity",))  # pyright: ignore[reportPrivateUsage]
            self.publish_sum = False
            refusals.extend(self.sum_refusals)

    def read_metric(self, refusals: list[Refusal]) -> None:
        links = cast(LinkTable, self.tables["links"])
        if isinstance(links.column("metric"), ValueColumn):
            metric = effective_metric(
                links,
                self.tables["nodes"],
                self.tables["link_members"],
                self.network.link_members.places,
                refusals,
            )
            self.tables["links"] = links._with_fields(effective={"metric": metric})  # pyright: ignore[reportPrivateUsage]

    def _has_end_source(self, row: int) -> bool:
        physical = self.tables["physical"]
        fill = self.fills["physical"]
        addresses = self.layouts["physical"].addresses
        parents = cast(ReferenceColumn, physical.column("holder")).targets
        while row >= 0:
            if fill.statement(int(addresses.codes[row]), "ends") is not None:
                return True
            # The check for a supplier looks at the rule's selection without its condition. A row that the
            # condition leaves out keeps the refusal of its earlier reader.
            if self.has_segment_supplier is not None and self.has_segment_supplier(addresses[row]):
                return True
            row = int(parents[row])
        return False

    def read_carriers(self, refusals: list[Refusal] | None = None) -> None:
        if "links" not in self.tables:
            return
        self.read_physical()
        links = self.tables["links"]
        inputs = (
            links.column("via"),
            self.tables["nodes"].effective("location").value,
            self.physical_pairs,
        )
        if not self.carrier_inputs or any(
            a is not b for a, b in zip(inputs, self.carrier_inputs, strict=True)
        ):
            failures: list[Refusal] = []
            self.tables["links"] = read_carriers(
                self.tables,
                self.physical_pairs,
                self.network.nodes.places,
                failures,
                self.network.link_members,
                self.layouts["links"],
                physical_fill=self.fills["physical"],
                physical_layout=self.layouts["physical"],
                invalid=self.invalid_chains,
                has_end_source=self._has_end_source,
            )
            self.carrier_inputs = inputs
            self.carrier_refusals = tuple(failures)
        if refusals is not None:
            refusals.extend(self.carrier_refusals)

    def read_link_fields(self, fields: Iterable[str]) -> None:
        needed = frozenset(fields)
        if needed & {"via", "runs_over"}:
            self.read_carriers()
        if "holder_sum" in needed:
            self.sum_holders([])

    def locate(self, refusals: list[Refusal], order: RelationOrder | None = None) -> None:
        nodes = self.tables["nodes"]
        if any("location" in group.body for group in self.network.nodes.groups):
            locations(
                self.network, self.layouts["nodes"], self.tables, self.fills, self.layouts, refusals, order
            )
        else:
            default = constant(-1, len(nodes), np.int64)
            location = references(
                default,
                default,
                "physical",
                self.tables["physical"].addresses,
            )
            self.tables["nodes"] = nodes._with_fields(columns={"location": location})  # pyright: ignore[reportPrivateUsage]

    def relations(
        self,
        refusals: list[Refusal],
        order: RelationOrder | None = None,
        replay: Replay | None = None,
        link_reads: RelationReads | None = None,
    ) -> None:
        def restore(kind: str, before: int | None) -> None:
            if replay is not None:
                replay(self, kind, before)

        prepared = False

        def prepare(group: Population, entry: Entry) -> None:
            nonlocal prepared
            if link_reads is not None:
                self.read_link_fields(link_reads(group, entry))
            elif not prepared:
                self.read_link_fields(("via", "holder_sum"))
                prepared = True

        for kind in ("domains", "failures", "health"):
            member_relations(
                kind,
                self.fills,
                self.layouts,
                self.tables,
                refusals,
                order,
                restore,
                prepare,
                self.domain_membership if kind == "domains" else None,
            )

    def contain_domains(self, refusals: list[Refusal]) -> None:
        places = self.network.nodes.places
        tables = self.tables
        tables["domains"] = containment(tables, self.domain_membership, places, refusals)

    def finish(self, refusals: list[Refusal], segment_assignments: Iterable[Entry]) -> None:
        self.read_physical()
        physical, nodes = self.tables["physical"], self.tables["nodes"]
        kinds = PhysicalKinds(physical, nodes)
        issues: list[Refusal] = []
        kinds.check_places(self.fills["physical"], issues)
        if self.geometry is not None:
            self.geometry.check(kinds, issues, segment_assignments)
        if not issues:
            check_measured_delays(physical, kinds, self.fills["physical"].places, issues)
        refusals.extend(issues)
        check_held_locations(self.tables, self.network.nodes.places, refusals)

    def resolve_delay_keys(self, refusals: list[Refusal]) -> None:
        links = cast(LinkTable, self.tables["links"])
        delay = links.column("delay")
        if isinstance(delay, ValueColumn):
            maps = resolved_maps(
                delay,
                "delay",
                LinkDirections(links, self.tables["nodes"]),
                self.tables["link_members"],
                self.network.link_members.places.place,
                refusals,
            )
            if maps:
                # The declared column keeps authored keys. The effective column uses concrete ends.
                effect = links.effective("delay")
                values = value_column(
                    (
                        maps.get(row, delay.value_at(row)) if delay.state[row] == State.STATED else None
                        for row in range(len(links))
                    ),
                    delay.place,
                )
                self.tables["links"] = links._with_fields(  # pyright: ignore[reportPrivateUsage]
                    effective={"delay": replace(effect, value=values)}
                )

    def prepare_traffic(
        self,
        sections: Mapping[str, Entry],
        places: PlaceIndex,
        blueprints: Mapping[str, Entry],
        refusals: list[Refusal],
        order: RelationOrder | None,
        apply: Apply | None,
    ) -> Traffic:
        traffic = Traffic(
            places, self.network, self.layouts["nodes"], self.tables, blueprints, refusals, order
        )
        traffic.add_demands(held(sections, "demands"))
        if apply is not None:
            self.tables["demands"] = traffic.demand_table
            apply(self.tables, frozenset({"demand"}))
        traffic.add_questions(held(sections, "questions"))
        return traffic

    def publish_traffic(self, traffic: Traffic) -> None:
        demands, questions, demand_layout, question_layout = traffic.freeze()
        self.traffic = traffic if traffic.pending else None
        self.tables.update(demands=demands, questions=questions)
        self.fills.update(demands=traffic.demands, questions=traffic.questions)
        self.layouts.update(demands=demand_layout, questions=question_layout)


def assemble_tables(
    sections: Mapping[str, Entry],
    places: PlaceIndex,
    refusals: list[Refusal],
    apply: Apply | None = None,
    *,
    defer_geometry: bool = False,
    prepared_nodes: Table | None = None,
    relation_order: RelationOrder | None = None,
    relation_replay: Replay | None = None,
    relation_reads: RelationReads | None = None,
    declared_owners: Mapping[int, tuple[str, ...]] | None = None,
    pending_link_holders: frozenset[tuple[str, ...]] = frozenset(),
    has_segment_supplier: Callable[[str], bool] | None = None,
) -> Assembly:
    network_fields = held(sections, "network")
    blueprints = held(sections, "blueprints")
    rule_end_variables: set[str] = set()
    if (rules := sections.get("rules")) is not None and isinstance(rules.value, tuple):
        for entry in rules.value:
            rule = fields(entry, "rule")
            if "links" in rule:
                rule_end_variables.update(direction_key_variables(fields(rule["set"], "rule set")))
    network = Network(
        blueprints,
        places,
        refusals,
        declared_owners,
        rule_end_variables=rule_end_variables,
        pending_link_holders=pending_link_holders,
    )
    network.add_nodes(held(network_fields, "nodes"))
    node_layout = network.nodes.layout()
    if apply is None:
        network.add_links(held(network_fields, "links"), node_layout)
    fills, layouts, tables = generic_tables(sections, blueprints, places, refusals)
    state = Assembly(network, fills, layouts, tables, has_segment_supplier=has_segment_supplier)
    state.physical_fields = frozenset(tables["physical"]._columns)  # pyright: ignore[reportPrivateUsage]
    if prepared_nodes is None:
        nodes = network.freeze_nodes(node_layout)
    else:
        assert apply is not None
        nodes = prepared_nodes
    tables["nodes"] = nodes
    layouts["nodes"] = node_layout
    if apply is not None:
        apply(tables, frozenset({"scalar"}))
    fills["nodes"] = network.nodes
    for kind in ("nodes", "physical"):
        for name in equipment_fields(kind):
            state.publish_equipment(kind, name, refusals, relation_order, source_only=apply is None)
    if apply is not None:
        apply(tables, frozenset({"equipment"}))
    state.declared_segments = segments(fills, layouts, tables, refusals, relation_order)
    if apply is not None:
        apply(tables, frozenset({"segments"}))
    # End predicates can read length derived from the segment relation.
    state.publish_physical(refusals, relation_order, defer_geometry=defer_geometry)
    state.locate(refusals, relation_order)
    if apply is not None:
        apply(tables, frozenset({"location"}))
        network.add_links(held(network_fields, "links"), node_layout, tables=tables)
    incoming = len(refusals)
    traffic = state.prepare_traffic(sections, places, blueprints, refusals, relation_order, apply)
    if (apply is None and refusals) or (len(refusals) != incoming and relation_order is None):
        if apply is None and len(tables["domains"]):
            # Static domain naming depends only on the domain table, which is
            # ready even when the network or traffic refused an input.
            member_relations(
                "domains",
                fills,
                layouts,
                tables,
                refusals,
                membership=state.domain_membership,
                available_targets=frozenset({"domains"}),
            )
        return state
    state.publish_traffic(traffic)
    links, members, member_layout = network.freeze_links(node_layout)
    tables.update(links=links, link_members=members)
    state.read_metric([])
    if isinstance(links.column("capacity"), ValueColumn):
        state.sum_holders([])
    fills["links"] = network.link_members
    layouts["links"] = member_layout
    for name in equipment_fields("links"):
        state.publish_equipment("links", name, refusals, relation_order, source_only=apply is None)
    if apply is not None:
        apply(tables, frozenset({"late", "question"}))
    elif refusals:
        return state
    state.relations(refusals, relation_order, relation_replay, relation_reads)
    assert isinstance(tables["links"], LinkTable)
    return state
