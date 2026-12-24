"""Resolve failure sets, policies and study references at model read."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from fractions import Fraction
from types import MappingProxyType
from typing import Literal, cast

import numpy as np

from ._arrays import array_views
from ._columns import Ints, NumberPath, NumericColumn, Relation, State, ValueColumn, immutable, relation
from ._field_rules import address_position, condition_path, require_receiver
from ._grammar import projected_entry
from ._layout import Layout, Population, RowsFill
from ._link_directions import DirectedFailure, SelectedDirections, pair
from ._projections import placed_value
from ._records import (
    Entry,
    Number,
    Place,
    RecordValue,
    Refusal,
    Refused,
    model_value_key,
    plain_value,
    refuse,
)
from ._resolution import IncompleteFamily
from ._schema import field as field_spec
from ._schema import relation_fields
from ._sections import (
    _reference_block,  # pyright: ignore[reportPrivateUsage]
    changing_fields,
    check_failure_pick,
    member_selection,
    reads_changing,
    without_conditions,
)
from ._size import admit
from ._tables import LinkTable, Table
from ._time_facts import Places, check_drawn_together, element_name, steady_state

_PICKS = ("any", "probability")
_SELECTORS = relation_fields("failures")


FailureEffect = Literal["down", "drop"]


@array_views("pool")
@dataclass(frozen=True, slots=True, eq=False)
class FailureSet:
    kind: str
    pool: Ints
    pick: str | None
    amount: Number | str | None
    weights: tuple[Number, ...] | None
    directed: Mapping[int, DirectedFailure] | None = None
    effect: FailureEffect | None = None
    # Each element's own chance, when the pick reads it from the element.
    chances: tuple[int | Fraction, ...] | None = None
    # The written selection, if it reads a field that a campaign changes. The pool is then that of the start.
    written: Entry | None = None


@dataclass(frozen=True, slots=True, eq=False)
class FailureMode:
    weight: Number
    effect: FailureEffect
    failures: tuple[int | FailureSet, ...]


@dataclass(frozen=True, slots=True, eq=False)
class FailurePolicy:
    expand_groups: bool
    modes: tuple[FailureMode, ...]


@dataclass(frozen=True, slots=True, eq=False)
class NamedFailureSets:
    table: Table
    weights: Mapping[int, tuple[Number, ...]]
    directions: Mapping[int, Mapping[int, DirectedFailure]]
    chances: Mapping[int, tuple[int | Fraction, ...]]
    written: Mapping[int, Entry]

    def __getitem__(self, row: int) -> FailureSet:
        if not 0 <= row < len(self.table) or self.table.column("failure_kind").value_at(row) != "set":
            raise KeyError(row)
        pools = (self.table.relation(key) for key in _SELECTORS)
        pool = next(pool for pool in pools if pool.state[row] == State.STATED)
        column = self.table.column("effect")
        effect = cast(FailureEffect, column.value_at(row)) if column.state[row] == State.STATED else None
        for name in _PICKS:
            column = self.table.column(name)
            if column.state[row] == State.STATED:
                amount = cast(Number | str, column.value_at(row))
                return FailureSet(
                    pool.target_kind,
                    pool.targets_at(row),
                    name,
                    amount,
                    self.weights.get(row),
                    self.directions.get(row),
                    effect,
                    self.chances.get(row),
                    self.written.get(row),
                )
        return FailureSet(
            pool.target_kind,
            pool.targets_at(row),
            None,
            None,
            None,
            self.directions.get(row),
            effect,
            written=self.written.get(row),
        )


@dataclass(frozen=True, slots=True, eq=False)
class FailureRecords:
    sets: NamedFailureSets
    policies: Mapping[int, FailurePolicy]
    studies: Mapping[str, Relation]


def pool_weights(
    places: Places,
    table: Table,
    pool: Ints,
    field: str,
    entry: Entry,
    address: str,
    directed: Mapping[int, DirectedFailure] | None,
    directions: SelectedDirections | None,
) -> tuple[Number, ...]:
    """The number under `field` on each element of the pool, which a weighted pick reads."""
    position = condition_path(table.kind, field)
    if position.relations:
        raise refuse(
            "unknown-key",
            f"weight_by {field!r} crosses a reference. Name a numeric field on the selected elements",
            entry.place,
        )
    if table.get_relation(field) is not None or any(address_position(cell) for cell in position.alternatives):
        raise refuse(
            "type",
            f"weight_by {field!r} refers to other records. Name a numeric field on the selected elements",
            entry.place,
        )
    if not position.alternatives:
        raise refuse(
            "unknown-key",
            f"{table.kind} has no field {field!r}. For a tag, write attrs.{field}",
            entry.place,
        )
    # A fully stated, nonnegative numeric block needs no per-row
    # provenance lookup. Mixed and exact values keep their original types.
    effect = table.get_effective(field)
    column = effect.value if effect is not None else table.get_column(field)
    if isinstance(column, NumericColumn) and directed is None and (column.state[pool] == State.STATED).all():
        paths = column.path[pool]
        if (paths == NumberPath.INT64).all():
            integers = column.ints[pool]
            if (integers >= 0).all():
                return tuple(integers.tolist())
        elif (paths == NumberPath.BINARY64).all():
            binary = column.floats[pool]
            if (binary >= 0).all():
                return tuple(binary.tolist())
    weights: list[Number] = []
    missing: list[str] = []
    for row in map(int, pool):
        read = table.effective_at(field, row)
        if read is None:
            missing.append(element_name(table, row))
            continue
        value, marks = read
        if directed is not None and field in {"capacity", "metric"}:
            assert directions is not None
            sender = directed[row].selected.from_
            value = pair(value, directions.topology.names(row))[directions.topology.rows(row).index(sender)]
        if isinstance(value, bool) or not isinstance(value, (int, float, Fraction)):
            element = element_name(table, row)
            raise refuse(
                "type",
                f"{field!r} on {element!r} is not a number. Name a numeric field in weight_by",
                entry.place,
                elements=(element,),
            )
        if value < 0:
            element = element_name(table, row)
            raise refuse(
                "range",
                f"write a nonnegative value for {field!r} on {element!r}",
                *(tuple(places.place(mark) for mark in marks) or (entry.place,)),
                elements=(element,),
            )
        weights.append(value)
    if missing:
        raise refuse(
            "missing-fact",
            f"failure set {address!r} needs {field!r} on {', '.join(missing)}. "
            "Write a weight (0 to exclude an element), or select only elements with a weight",
            entry.place,
            elements=tuple(missing),
        )
    return tuple(weights)


def reads_field(pick: FailureSet, kind: str, field: str) -> bool:
    """Whether the set matches a field that campaigns change on elements of `kind`."""
    if pick.written is None:
        return False
    return reads_changing(cast(dict[str, Entry], pick.written.value), pick.kind, frozenset({(kind, field)}))


def pool_on(pick: FailureSet, tables: Mapping[str, Table], *, match: bool = True) -> Ints:
    """The elements that the set draws from with the values of these tables, or all that it names."""
    assert pick.written is not None
    written = cast(dict[str, Entry], pick.written.value)
    body = {key: written[key] for key in (pick.kind, "match") if key in written}
    if not match:
        body = {pick.kind: without_conditions(body[pick.kind], pick.kind)}
    return drawn_rows(pick.kind, body, tables)


def drawn_rows(kind: str, body: Mapping[str, Entry], tables: Mapping[str, Table]) -> Ints:
    """The elements that a failure set with this selection draws from."""
    return immutable(member_selection("failures", kind, None, body, body[kind], tables, {}, {}), np.int64)


def with_pool(
    places: Places, tables: Mapping[str, Table], pick: FailureSet, pool: Ints, address: str
) -> FailureSet:
    """The set with another pool. The weights and rates of its elements come from `tables`."""
    assert pick.written is not None
    body, table = cast(dict[str, Entry], pick.written.value), tables[pick.kind]
    if pick.pick is None:
        check_failure_pick(body, body[pick.kind], len(pool), address)
    directions = directed = weights = chances = None
    if (sender := body.get("from")) is not None:
        directions = SelectedDirections(cast(LinkTable, tables["links"]), tables["nodes"])
        directed = directions.resolve(pool, sender, plain_value(sender))
    if (by := body.get("weight_by")) is not None:
        weights = pool_weights(places, table, pool, cast(str, by.value), by, address, directed, directions)
    if pick.amount == "steady_state":
        chances = steady_state(places, table, map(int, pool))
    return replace(pick, pool=pool, directed=directed, weights=weights, chances=chances)


class FailureReader:
    def __init__(
        self,
        tables: dict[str, Table],
        fills: Mapping[str, RowsFill],
        layouts: Mapping[str, Layout],
        refusals: list[Refusal],
    ) -> None:
        self.tables = tables
        self.fills = fills
        self.layouts = layouts
        self.refusals = refusals
        self.addresses = tables["failures"].addresses
        self.places = fills["failures"].places
        self.failures = tables["failures"]
        self.roles = self.failures.column("failure_kind")
        self.children: dict[int, list[int]] = {}
        self.group_sets: dict[int, tuple[int, ...]] = {}
        self.policy_members = 0
        self.link_directions: SelectedDirections | None = None
        self.changing = changing_fields(tables)
        self.selected: dict[str, ValueColumn] = {}

    def read(self) -> FailureRecords:
        weights: dict[int, tuple[Number, ...]] = {}
        chances: dict[int, tuple[int | Fraction, ...]] = {}
        policies: dict[int, FailurePolicy] = {}
        directions: dict[int, Mapping[int, DirectedFailure]] = {}
        written: dict[int, Entry] = {}
        expand_groups = self.failures.column("expand_groups")
        for row in (expand_groups.state == State.STATED).nonzero()[0].tolist():
            if self.roles.value_at(row) != "policy":
                self.refusals.append(
                    Refusal(
                        "rule-refused",
                        "write expand_groups on a failure policy",
                        (self.places.place(int(expand_groups.place[row])),),
                    )
                )
        for group in self.fills["failures"].groups:
            if not group.size or group.incomplete:
                continue
            rows = self.layouts["failures"].rank[group.rows]
            role = self.roles.value_at(int(rows[0]))
            if role == "group" or (
                role == "set"
                and not self.changing
                and not any(name in group.body for name in (*_PICKS, "from"))
            ):
                continue
            for local, rank in enumerate(rows):
                row = int(rank)
                try:
                    if role == "set":
                        resolved = self.named_set(group, row)
                        if resolved.weights is not None:
                            weights[row] = resolved.weights
                        if resolved.directed is not None:
                            directions[row] = resolved.directed
                        if resolved.chances is not None:
                            chances[row] = resolved.chances
                        if resolved.written is not None:
                            written[row] = resolved.written
                    else:
                        policies[row] = self.policy(group, local, row)
                except Refused as error:
                    self.refusals.extend(error.refusals)
                except IncompleteFamily:
                    continue
        named = self.studies("questions")
        studies = {} if named is None else {"questions": named}
        sets = NamedFailureSets(
            self.failures,
            MappingProxyType(weights),
            MappingProxyType(directions),
            MappingProxyType(chances),
            MappingProxyType(written),
        )
        return FailureRecords(sets, MappingProxyType(policies), MappingProxyType(studies))

    def named_set(self, group: Population, row: int) -> FailureSet:
        key = next(key for key in _SELECTORS if key in group.body)
        resolved = self.failures.relation(key)
        values = {
            name: self.failures.column(name).value_at(row)
            for name in (*_PICKS, "weight_by", "from", "match")
            if name in group.body
        }
        if reads_changing(group.body, resolved.target_kind, self.changing):
            values[key] = self._selected(key).value_at(row)
        return self.failure_set(group.body, key, resolved.targets_at(row), values, self.addresses[row])

    def _selected(self, key: str) -> ValueColumn:
        """What named sets wrote under `key`, with the variables of each member."""
        if key not in self.selected:
            fill = self.fills["failures"]
            self.selected[key] = fill.value(
                key, fill.sizes(), self.layouts["failures"].order, identity=model_value_key
            )
        return self.selected[key]

    def failure_set(
        self,
        body: Mapping[str, Entry],
        key: str,
        pool: Ints,
        values: Mapping[str, object],
        address: str,
    ) -> FailureSet:
        pick = next((name for name in _PICKS if name in values), None)
        amount = cast(Number | str | None, None if pick is None else values[pick])
        entry = body[key]
        kind = require_receiver("failures", key).target
        written = None
        if reads_changing(body, kind, self.changing):
            written = Entry(
                {
                    name: placed_value(
                        # The values keep a selection that is only an address as that address.
                        projected_entry(body[name], field_spec("failures", name)),
                        cast(RecordValue, values[name]),
                    )
                    for name in (key, "match", "from", "weight_by")
                    if name in body
                },
                entry.place,
            )
        if pick == "any" and body["any"].value != amount:
            body = {**body, "any": replace(body["any"], value=cast(int | str, amount))}
        if written is None or pick is None:
            check_failure_pick(body, entry, len(pool), address)
        directed = None
        if "from" in body:
            if self.link_directions is None:
                self.link_directions = SelectedDirections(
                    cast(LinkTable, self.tables["links"]), self.tables["nodes"]
                )
            directed = self.link_directions.resolve(pool, body["from"], values["from"])
        weights = None
        if weight := body.get("weight_by"):
            weights = pool_weights(
                self.places,
                self.tables[kind],
                pool,
                cast(str, values["weight_by"]),
                weight,
                address,
                directed,
                self.link_directions,
            )
            positive = sum(value > 0 for value in weights)
            if written is None and cast(int, amount) > positive:
                raise refuse(
                    "rule-refused",
                    f"failure set {address!r} can pick only {positive} positive-weight elements",
                    body["any"].place,
                    weight.place,
                    elements=(address,),
                )
        chances = None
        if amount == "steady_state":
            if kind == "domains" or directed is not None:
                raise refuse(
                    "rule-refused",
                    f"failure set {address!r}: steady_state reads the time_to_failure and time_to_repair "
                    "of a whole node, link or physical element. Select those, or write a number",
                    body["probability"].place,
                    elements=(address,),
                )
            chances = steady_state(self.places, self.tables[kind], map(int, pool))
        return FailureSet(
            kind,
            pool,
            pick,
            amount,
            weights,
            directed,
            cast(FailureEffect | None, values.get("effect")),
            chances,
            written,
        )

    def reference(self, kind: str, field: str, group: Population, item: Entry, rows: Ints) -> Ints:
        receiver = require_receiver(kind, field)
        try:
            selected = _reference_block(
                group, receiver, item, self.tables, self.fills, self.layouts, local_rows=rows
            ).ravel()
        except Refused as error:
            raise Refused(
                tuple(
                    replace(
                        issue, message=issue.message + ". Write the address of an existing failure record"
                    )
                    if issue.rule == "name-does-not-resolve"
                    else issue
                    for issue in error.refusals
                )
            ) from error
        if len(selected) == 1:
            return selected
        if len(selected) > 1 and receiver.cardinality == "many" and item.address is not None:
            steps = item.address[1]
            if steps[-1][1] is None and all(name not in {"*", "**"} for name, _ in steps):
                families = self.failures.coordinates.family[selected]
                if (families == families[0]).all() and all(
                    self.roles.value_at(int(row)) == "set" for row in selected
                ):
                    if (selected[1:] < selected[:-1]).any():
                        selected = selected.copy()
                        selected.sort()
                    return selected
        raise refuse(
            "names-two" if len(selected) else "selection-finds-nothing",
            "write an address naming one failure record",
            item.place,
            elements=tuple(self.failures.address(selected)),
        )

    def policy(self, group: Population, local: int, row: int) -> FailurePolicy:
        entry = group.body["modes"]
        assert isinstance(entry.value, tuple)
        values = cast(tuple[Mapping[str, RecordValue], ...], self.failures.column("modes").value_at(row))
        if not any(cast(Number, mode["weight"]) > 0 for mode in values):
            raise refuse("range", "write a weight above zero on at least one mode", entry.place)
        local_rows = np.asarray([local], dtype=np.int64)
        modes: list[FailureMode] = []
        for mode_index, (mode, value) in enumerate(zip(entry.value, values, strict=True)):
            assert isinstance(mode.value, dict)
            items = mode.value["failures"].value
            assert isinstance(items, tuple)
            failures: list[int | FailureSet] = []
            steady: dict[str, list[tuple[Iterable[int], Place]]] = {}
            for index, (item, evaluated) in enumerate(
                zip(items, cast(tuple[RecordValue, ...], value["failures"]), strict=True)
            ):
                try:
                    if isinstance(item.value, dict):
                        written = self.inline_set(
                            group,
                            local_rows,
                            item.value,
                            cast(Mapping[str, object], evaluated),
                            f"{self.addresses[row]}/modes/[{mode_index}]/failures/[{index}]",
                        )
                        failures.append(written)
                        if written.chances is not None:
                            steady.setdefault(written.kind, []).append((map(int, written.pool), item.place))
                    else:
                        (selected,) = self.reference("failures", "modes.failures", group, item, local_rows)
                        target = int(selected)
                        if self.roles.value_at(target) != "set":
                            raise refuse(
                                "wrong-kind",
                                "write a failure set's address or an inline set in a mode",
                                item.place,
                                elements=(self.addresses[target],),
                            )
                        failures.append(target)
                        chance = self.failures.get_column("probability")
                        if chance is not None and chance.state[target] == State.STATED:
                            if chance.value_at(target) == "steady_state":
                                kind, rows = self.members(target)
                                steady.setdefault(kind, []).append((rows, item.place))
                except Refused as error:
                    self.refusals.extend(error.refusals)
            for kind, sets in steady.items():
                try:
                    check_drawn_together(self.places, self.tables[kind], sets)
                except Refused as error:
                    self.refusals.extend(error.refusals)
            modes.append(
                FailureMode(
                    cast(Number, value["weight"]),
                    cast(FailureEffect, value.get("effect", "down")),
                    tuple(failures),
                )
            )
        flag = self.failures.column("expand_groups")
        return FailurePolicy(bool(flag.state[row] == State.STATED) and bool(flag.value_at(row)), tuple(modes))

    def inline_set(
        self,
        group: Population,
        rows: Ints,
        body: Mapping[str, Entry],
        values: Mapping[str, object],
        address: str,
    ) -> FailureSet:
        key = next(key for key in _SELECTORS if key in body)
        pool = member_selection(
            "failures",
            key,
            group,
            body,
            body[key],
            self.tables,
            self.fills,
            self.layouts,
            local_rows=rows,
        ).ravel()
        self.policy_members += len(pool)
        admit(self.policy_members, "failure policy members", body[key].place)
        return self.failure_set(body, key, immutable(pool, np.int64), values, address)

    def members(self, row: int) -> tuple[str, Iterable[int]]:
        """The kind and the rows that a named set selects."""
        for key in _SELECTORS:
            relation = self.failures.get_relation(key)
            if relation is not None and len(rows := relation.targets_at(row)):
                return require_receiver("failures", key).target, map(int, rows)
        return "nodes", ()

    def expand_group(self, root: int) -> tuple[int, ...]:
        if self.roles.value_at(root) != "group":
            return (root,)
        if not self.children:
            for row, parent in enumerate(self.layouts["failures"].holders):
                if parent >= 0:
                    self.children.setdefault(int(parent), []).append(row)
        if root not in self.group_sets:
            leaves: list[int] = []
            pending = list(reversed(self.children[root]))
            while pending:
                row = pending.pop()
                if self.roles.value_at(row) == "group":
                    pending.extend(reversed(self.children[row]))
                else:
                    leaves.append(row)
            self.group_sets[root] = tuple(leaves)
        return self.group_sets[root]

    def studies(self, kind: str) -> Relation | None:
        table = self.tables[kind]
        column = cast(ValueColumn, table.column("failures"))
        if column.entries is None or not (column.state == State.STATED).any():
            return None
        codes, entries = column.entries
        layout = self.layouts.get(kind)
        groups = self.fills[kind].groups
        assert layout is not None
        targets: list[tuple[int, ...]] = [()] * len(table)
        places: list[tuple[int, ...] | None] = [None] * len(table)
        total = 0
        for group in groups:
            if not group.size or group.incomplete:
                continue
            for local, rank in enumerate(layout.rank[group.rows]):
                row = int(rank)
                code = int(codes[row])
                if code < 0:
                    continue
                entry = entries[code]
                items = entry.value if isinstance(entry.value, tuple) else (entry,)
                if not items:
                    missing = "omit failures to ask for the healthy case"
                    self.refusals.extend(
                        refuse("missing-rule", missing, entry.place, missing_rule=missing).refusals
                    )
                    continue
                selected: dict[int, list[Entry]] = {}
                local_rows = np.asarray([local], dtype=np.int64)
                for item in items:
                    try:
                        references = self.reference(kind, "failures", group, item, local_rows)
                    except Refused as error:
                        self.refusals.extend(error.refusals)
                        continue
                    except IncompleteFamily:
                        continue
                    for target in map(int, references):
                        for leaf in self.expand_group(target):
                            selected.setdefault(leaf, []).append(item)
                repeated = [(leaf, entries) for leaf, entries in selected.items() if len(entries) > 1]
                for leaf, occurrences in repeated:
                    address = self.addresses[leaf]
                    self.refusals.append(
                        Refusal(
                            "stated-twice",
                            f"study {address!r} is taken twice. Name each study once",
                            tuple(item.place for item in occurrences),
                            (address,),
                        )
                    )
                total += len(selected)
                admit(total, f"{kind} failures", entry.place)
                targets[row] = tuple(selected)
                places[row] = (self.places.add(entry.place),)
        return relation(targets, places, "failures")
