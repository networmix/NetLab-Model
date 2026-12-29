"""Bind a recorded forwarding table to the model view that it describes."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from fractions import Fraction
from json import dumps
from types import MappingProxyType
from typing import Literal, cast

from ._columns import FlagColumn, Ints, NumericColumn, ReferenceColumn, ValueColumn
from ._consequences import CaseRows, CauseRow, Consequences
from ._grammar import address_order, address_parts
from ._integer_text import read_fraction
from ._link_directions import DirectedFailure, DirectedLink, SelectedDirections
from ._maintenance import ActionTargets
from ._model import Model, Results, build_results
from ._projections import placed_entry
from ._records import (
    Entry,
    Index,
    Number,
    Place,
    RecordValue,
    Refusal,
    Refused,
    ordered_refusals,
    owned_value,
    plain_value,
    refuse,
)
from ._routing import routing_mask
from ._selection import leaf_rows, recursive_address, select_entry
from ._tables import Table
from ._view import view_digest

_Action = Literal["next_hops", "hand_to", "drop", "receive"]
_ACTION_FIELDS = ("next_hops", "hand_to", "action")


@dataclass(frozen=True, slots=True)
class TableKey:
    """What one row of a recorded table is about: a device, a routing domain and a destination."""

    node: int
    domain: int
    destination: int
    action: _Action
    hops: tuple[int, ...]
    hand_to: int | None
    weights: tuple[int, ...] = ()
    onward: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True, slots=True)
class BoundTable:
    """A recorded forwarding table, checked and resolved to the rows of the request's model."""

    name: str
    digest: str
    producer: str | None
    captured_at: Fraction | None
    capture: Capture
    keys: tuple[TableKey, ...]
    offers: RecordValue | None
    _rows: Entry = dataclass_field(repr=False, compare=False)
    _case_entry: Entry | None = dataclass_field(repr=False, compare=False)
    _offers_entry: Entry | None = dataclass_field(repr=False, compare=False)
    _places: Mapping[tuple[int, int, int], Place] = dataclass_field(repr=False, compare=False)
    _mark: Place = dataclass_field(repr=False, compare=False)

    def row_place(self, key: tuple[int, int, int]) -> Place:
        """Return the location of a bound row."""
        return self._places[key]

    def selected(self) -> AbstractContextManager[None]:
        """Name this table in a refusal of its rows: a counted declaration states several under one key."""
        return _selected(self._mark, self.name)

    def offer_entry(self) -> Entry | None:
        """Return the written offers with their field locations."""
        return self._offers_entry

    def capture_place(self) -> Place:
        """Return where the capture is written: its offers, or else its rows."""
        return (self._offers_entry or self._rows).place

    def circuit_place(self) -> Place:
        """Locate the capture field that supplies a circuit reduction."""
        case = self._case_entry
        if case is None:
            return self.capture_place()
        fields = _body(case)
        cause = fields.get("circuits", fields.get("down", case))
        return cause.place

    def record(self, producer: str | None) -> dict[str, RecordValue]:
        """Record the original capture, not the target of its replay."""
        model: dict[str, RecordValue] = {"digest": self.digest}
        if producer is not None:
            model["producer"] = producer
        return {
            "model": model,
            **({"case": plain_value(self._case_entry)} if self._case_entry is not None else {}),
            "forwarding": plain_value(self._rows),
            **({"offers": plain_value(self._offers_entry)} if self._offers_entry is not None else {}),
        }


@dataclass(frozen=True, slots=True)
class Capture:
    """The resolved condition that changes routing, without delivery-only drops."""

    down: CaseRows = CaseRows()
    soft: ActionTargets = ActionTargets()
    hard: ActionTargets = ActionTargets()


def _entry(table: Table, row: int, name: str) -> Entry | None:
    return placed_entry(cast(ValueColumn, table.column(name)), row)


def table_operand(model: Model, row: int) -> Entry:
    """The table reference with the place of the operand itself."""
    forwarding = _entry(model.questions, row, "forwarding")
    assert forwarding is not None
    return _body(forwarding)["table"]


def _body(entry: Entry) -> dict[str, Entry]:
    return cast(dict[str, Entry], entry.value)


def _check(issues: list[Refusal]) -> None:
    if issues:
        sources = tuple(dict.fromkeys(place.source for issue in issues for place in issue.places))
        raise Refused(ordered_refusals(issues, sources))


def _other_source(entry: Entry, source: str) -> Entry:
    value = entry.value
    if isinstance(value, dict):
        value = {key: _other_source(part, source) for key, part in value.items()}
    elif isinstance(value, tuple):
        value = tuple(_other_source(part, source) for part in value)
    entry = replace(
        entry,
        value=value,
        place=replace(entry.place, source=source),
        others=tuple(_other_source(part, source) for part in entry.others),
        suppliers=tuple(replace(place, source=source) for place in entry.suppliers),
    )
    return entry


@dataclass(frozen=True, slots=True)
class _NamedResult:
    owner: Model
    row: int
    source: str | None = None

    def place(self, code: int) -> Place:
        place = self.owner.place(code)
        return place if self.source is None else replace(place, source=self.source)

    def entry(self, name: str) -> Entry | None:
        entry = _entry(self.owner.results, self.row, name)
        return entry if entry is None or self.source is None else _other_source(entry, self.source)

    @property
    def mark(self) -> Place:
        column = cast(NumericColumn, self.owner.results.column("place"))
        return self.place(int(column.ints[self.row]))


def _result(model: Model, name: str, place: Place, results: Sequence[Results] = ()) -> _NamedResult:
    homes = (
        (model, None),
        *(
            (
                document._model,  # pyright: ignore[reportPrivateUsage]
                f"<results#{i}>" if document._model._sources[0].producer else None,  # pyright: ignore[reportPrivateUsage]
            )
            for i, document in enumerate(results, start=1)
        ),
    )
    found: list[_NamedResult] = []
    for owner, source in homes:
        table = owner.results
        for row in _selection({"results": table}, "results", Entry(name, place)):
            found.append(_NamedResult(owner, row, source))
    if len(found) != 1:
        duplicate = found and len({item.owner.results.addresses[item.row] for item in found}) == 1
        lead = f"Write the address of one forwarding result. {name!r} names "

        def listed(where: Callable[[_NamedResult], str]) -> str:
            return ", ".join(f"{item.owner.results.addresses[item.row]} {where(item)}" for item in found)

        rule = ("stated-twice" if duplicate else "names-two") if found else "name-does-not-resolve"
        if not found:
            raise refuse(rule, lead + "no result", place)
        sources = listed(lambda item: f"in {item.mark.source}")
        error = refuse(rule, lead + sources, place)
        # Gate evidence names each table by its key path, since its source can be a file path.
        error.context.portable[sources] = listed(
            lambda item: f"at {str(Place('', key_path=item.mark.key_path))[1:]}"
        )
        raise error
    return found[0]


@contextmanager
def _selected(mark: Place, address: str) -> Generator[None]:
    """Name the table a refusal comes from: a counted declaration states several under one key path."""
    try:
        yield
    except Refused as error:
        error.context.tables[(mark.source, mark.key_path)] = address
        raise


def _read(record: _NamedResult) -> AbstractContextManager[None]:
    return _selected(record.mark, record.owner.results.addresses[record.row])


def _selection(tables: Mapping[str, Table], kind: str, entry: Entry) -> tuple[int, ...]:
    try:
        return tuple(map(int, select_entry(tables, kind, entry)))
    except Refused as error:
        if all(issue.rule == "name-does-not-resolve" for issue in error.refusals):
            return ()
        raise


def _targets(
    tables: Mapping[str, Table],
    kind: str,
    entry: Entry,
    *,
    lookup: Callable[[Entry], Ints] | None = None,
) -> tuple[int, ...]:
    rows = (
        _selection(tables, kind, entry)
        if isinstance(entry.value, str)
        else tuple(map(int, select_entry(tables, kind, entry, lookup=lookup)))
    )
    if rows:
        return rows
    if isinstance(entry.value, str):
        raise refuse(
            "name-does-not-resolve",
            f"{entry.value!r} names no {kind}. Write an address from {kind}",
            entry.place,
        )
    raise refuse(
        "selection-finds-nothing",
        f"Write a selection that finds at least one member of {kind}",
        entry.place,
    )


def _rows_parts(forwarding: Entry, issues: list[Refusal]) -> None:
    for row in _items(forwarding):
        body = _body(row)
        for name in ("node", "domain", "destination"):
            if name not in body:
                issues.append(Refusal("presence", f"Write {name} for this forwarding row", (row.place,)))
        actions = tuple(name for name in _ACTION_FIELDS if name in body)
        if not actions:
            issues.append(
                Refusal(
                    "presence",
                    "Write one of next_hops, hand_to, action: drop or action: receive",
                    (row.place,),
                )
            )
        elif len(actions) > 1:
            for name in actions:
                others = ", ".join(other for other in actions if other != name)
                issues.append(
                    Refusal("rule-refused", f"Keep only {name} or one of {others}", (body[name].place,))
                )
        if (hops := body.get("next_hops")) is not None and isinstance(hops.value, tuple):
            if not hops.value:
                issues.append(Refusal("range", "Write a hop, or action: drop", (hops.place,)))


def _items(entry: Entry) -> tuple[Entry, ...]:
    return cast(tuple[Entry, ...], entry.value)


def _parts(record: _NamedResult, shared: Mapping[str, Entry]) -> dict[str, Entry]:
    parts = dict(shared)
    issues: list[Refusal] = []
    for name in ("model", "forwarding", "case", "offers"):
        if name in shared:
            continue
        if (part := record.entry(name)) is not None:
            parts[name] = part
        elif name == "model":
            issues.append(Refusal("presence", "Write model: {digest: ...}", (record.mark,)))
        elif name == "forwarding":
            issues.append(Refusal("presence", "Write forwarding as a list of rows", (record.mark,)))
    if "forwarding" in parts and "forwarding" not in shared:
        _rows_parts(parts["forwarding"], issues)
    _check(issues)
    return parts


@dataclass(frozen=True, slots=True)
class _Row:
    name: str
    place: Place
    nodes: tuple[int, ...]
    domain: int
    destinations: tuple[int, ...]
    action: _Action
    domain_place: Place
    block: bool
    hops: tuple[tuple[Entry, int, int, int | None], ...] = ()
    hand_to: int | None = None
    hand_to_place: Place | None = None


class _Names:
    def __init__(self, model: Model) -> None:
        self.model = model
        self.tables = model.tables()
        self.routing = routing_mask(model.domains)
        self.forwards = cast(FlagColumn, model.links.column("forwards")).values
        self._consequences: Consequences | None = None
        self._routers: dict[int, set[int]] = {}

    def consequences(self) -> Consequences:
        if self._consequences is None:
            self._consequences = Consequences(self.model)
        return self._consequences

    def routers(self, domain: int) -> set[int]:
        if domain not in self._routers:
            rows = self.model.domains.relation("routers").targets_at(domain)
            self._routers[domain] = set(map(int, rows))
        return self._routers[domain]

    def leaves(self, entry: Entry) -> tuple[int, ...]:
        return leaf_rows(self.model.nodes, _targets(self.tables, "nodes", entry))

    def domain(self, entry: Entry) -> int:
        rows = _targets(self.tables, "domains", entry)
        if len(rows) != 1 or not self.routing[rows[0]]:
            raise refuse("wrong-kind", "Write the address of one routing domain", entry.place)
        return rows[0]

    def wire(self, entry: Entry) -> tuple[int, int | None]:
        if isinstance(entry.value, dict):
            body = _body(entry)
            link, start, end = body["link"], body.get("from"), body.get("to")
        else:
            link, start, end = entry, None, None
        if end is not None and start is None:
            raise refuse(
                "presence",
                f"Write from with to: {{link: {plain_value(link)}, from: <node>, to: {plain_value(end)}}}",
                end.place,
            )
        rows = _targets(self.tables, "links", link)
        if start is not None and end is not None:
            rows = _targets(
                self.tables, "links", replace(entry, value={"link": link, "from": start, "to": end})
            )
        if len(rows) != 1:
            wires = tuple(self.model.links.identity(row) for row in rows)
            raise refuse(
                "names-two",
                f"Name one wire with {{link, from, to}}. {plain_value(link)!r} names {', '.join(wires)}",
                entry.place,
                elements=wires,
            )
        wire = rows[0]
        if not self.forwards[wire]:
            raise refuse("wrong-kind", "Write a concrete forwarding wire", link.place)
        sender = None
        if start is not None:
            senders = _targets(self.tables, "nodes", start)
            a, b = _ends(self.model)
            if len(senders) != 1 or senders[0] not in (a[wire], b[wire]):
                raise refuse(
                    "not-its-end",
                    f"{start.value!r} is not a sending end of "
                    f"{self.model.links.identity(wire)}. Name one end of the wire",
                    start.place,
                )
            sender = senders[0]
        return wire, sender

    def failed(self, entry: Entry) -> tuple[str, tuple[int, ...]]:
        if isinstance(entry.value, dict):
            kinds = entry.value.keys() & {"nodes", "links"}
            if len(kinds) != 1:
                raise refuse("selection-kind", "Write a case selection of nodes or of links", entry.place)
            (kind,) = kinds
            eligible = (
                self.forwards
                if kind == "links"
                else cast(FlagColumn, self.model.nodes.column("is_leaf")).values
            )

            def lookup(clause: Entry) -> Ints:
                address = clause.address or address_parts(clause, kind)
                rows = select_entry(self.tables, kind, replace(clause, address=address))
                return rows[eligible[rows]] if recursive_address(address) else rows

            return kind, _targets(self.tables, kind, entry, lookup=lookup)
        nodes = _selection(self.tables, "nodes", entry)
        links = _selection(self.tables, "links", entry)
        if nodes and links:
            raise refuse(
                "names-two",
                f"{entry.value!r} names both a node and a link. Write a selection with nodes or links",
                entry.place,
            )
        if nodes or links:
            return ("nodes", nodes) if nodes else ("links", links)
        if _selection(self.tables, "physical", entry):
            raise refuse(
                "wrong-kind",
                "Write the nodes and links down after the consequences of the failure",
                entry.place,
            )
        raise refuse(
            "name-does-not-resolve",
            f"{plain_value(entry)!r} names no node or link. Write a node or link address",
            entry.place,
        )

    def resolve(self, forwarding: Entry) -> list[_Row]:
        issues: list[Refusal] = []
        rows: list[_Row] = []
        for i, row in enumerate(_items(forwarding)):
            source = row.place.key_path[-1]
            name = f"#{(source.position if isinstance(source, Index) else i) + 1}"
            body = _body(row)
            before = len(issues)
            node_rows: tuple[int, ...] = ()
            block = False
            target_rows: tuple[int, ...] = ()
            domain = -1
            hand_to = None
            hops: list[tuple[Entry, int, int, int | None]] = []
            for field in ("node", "domain", "destination", "hand_to"):
                if (entry := body.get(field)) is None:
                    continue
                try:
                    if field == "node":
                        nodes = self.model.nodes
                        selected = _targets(self.tables, "nodes", entry)
                        node_rows = leaf_rows(nodes, selected)
                        block = (
                            not isinstance(entry.value, str)
                            or len(selected) != 1
                            or selected != node_rows
                            or address_parts(entry, "node")[1]
                            != address_parts(Entry(nodes.addresses[selected[0]], entry.place), "node")[1]
                        )
                    elif field == "destination":
                        target_rows = self.leaves(entry)
                    elif field == "domain":
                        domain = self.domain(entry)
                    else:
                        hand_to = self.domain(entry)
                except Refused as error:
                    issues.extend(error.refusals)
            if (entry := body.get("next_hops")) is not None:
                action: _Action = "next_hops"
                for item in _items(entry):
                    try:
                        wire, sender = self.wire(item)
                        weight = _body(item).get("weight")
                        hops.append((item, wire, 1 if weight is None else cast(int, weight.value), sender))
                    except Refused as error:
                        issues.extend(error.refusals)
            elif hand_to is not None or "hand_to" in body:
                action = "hand_to"
            else:
                action = cast(_Action, body["action"].value)
            if len(issues) == before:
                rows.append(
                    _Row(
                        name,
                        row.place,
                        node_rows,
                        domain,
                        target_rows,
                        action,
                        body["domain"].place,
                        block,
                        tuple(hops),
                        hand_to,
                        body["hand_to"].place if hand_to is not None else None,
                    )
                )
        _check(issues)
        return rows


@dataclass(frozen=True, slots=True)
class _KeyRow:
    row: _Row
    members: tuple[int, ...]
    omitted: tuple[int, ...]
    hops: dict[int, tuple[tuple[int, int], ...]]
    wire_places: dict[tuple[int, int], Place]


@dataclass(frozen=True, slots=True)
class _Keys:
    rows: list[_KeyRow]
    owners: dict[tuple[int, int, int], list[_KeyRow]]


def _ends(model: Model) -> tuple[Ints, Ints]:
    links = model.links
    return (
        cast(ReferenceColumn, links.column("end_a")).targets,
        cast(ReferenceColumn, links.column("end_b")).targets,
    )


def _key_row(names: _Names, row: _Row, left: Ints, right: Ints, issues: list[Refusal]) -> _KeyRow:
    model = names.model
    routers = names.routers(row.domain)
    members = tuple(node for node in row.nodes if node in routers)
    omitted = tuple(node for node in row.nodes if node not in routers)
    devices = set(row.nodes)
    wire_places: defaultdict[tuple[int, int], list[Place]] = defaultdict(list)
    local: defaultdict[int, list[tuple[int, int, int]]] = defaultdict(list)
    for entry, wire, weight, sender in row.hops:
        a, b = int(left[wire]), int(right[wire])
        if sender is not None and sender not in devices or sender is None and not ({a, b} & devices):
            identity = model.links.identity(wire)
            devices_text = ", ".join(model.nodes.address(row.nodes))
            issues.append(
                Refusal(
                    "no-local-hop",
                    f"Hop {identity} has no sending end at {devices_text}. Write a local next hop",
                    (entry.place,),
                    (*model.nodes.address(row.nodes), identity),
                )
            )
            continue
        for local_node, remote in ((a, b), (b, a)):
            if local_node in devices and sender in (None, local_node):
                local[local_node].append((remote, wire, weight))
                wire_places[local_node, wire].append(entry.place)
    for (node, wire), places in wire_places.items():
        if len(places) > 1:
            issues.append(
                Refusal(
                    "stated-twice",
                    f"Wire {model.links.identity(wire)!r} is selected by several hops. "
                    f"Write each next hop from {model.nodes.addresses[node]} once",
                    tuple(places),
                )
            )
    return _KeyRow(
        row,
        members,
        omitted,
        {node: tuple((wire, weight) for _, wire, weight in sorted(hops)) for node, hops in local.items()},
        {direction: places[0] for direction, places in wire_places.items()},
    )


def _keys(names: _Names, rows: list[_Row]) -> _Keys:
    model = names.model
    left, right = _ends(model)
    owners: defaultdict[tuple[int, int, int], list[_KeyRow]] = defaultdict(list)
    plans: list[_KeyRow] = []
    issues: list[Refusal] = []
    for row in rows:
        plan = _key_row(names, row, left, right, issues)
        plans.append(plan)
        for node in plan.members:
            for destination in row.destinations:
                owners[node, row.domain, destination].append(plan)
    for (node, domain, destination), entries in owners.items():
        if len(entries) > 1:
            key = (
                model.nodes.addresses[node],
                model.domains.addresses[domain],
                model.nodes.addresses[destination],
            )
            issues.extend(
                Refusal("duplicate-key", f"Write one forwarding row for key {key!r}", (plan.row.place,))
                for plan in entries
            )
    _check(issues)
    return _Keys(plans, owners)


def _missing_pair(
    model: Model, row: _Row, wire: int, place: Place, node: int, a: int, b: int
) -> list[Refusal]:
    links, domains, nodes = model.links, model.domains, model.nodes
    identity = links.identity(wire)
    reason = links.column("pair_reason").value_at(wire)
    if reason == "several-member-links":
        candidates = tuple(domains.address(links.relation("pair_owners").targets_at(wire)))
        return [
            Refusal(
                "no-pair",
                f"Row {row.name!r}: {identity} is a member link of several routing domains "
                f"({', '.join(candidates)}). Write the link as a member of one routing domain",
                (place,),
                (row.name, identity, nodes.addresses[node], *candidates),
            )
        ]
    issues: list[Refusal] = []
    for end, field in ((a, "pair_names_a"), (b, "pair_names_b")):
        candidates = tuple(domains.address(links.relation(field).targets_at(wire)))
        if len(candidates) == 1:
            continue
        device = nodes.addresses[end]
        detail = f"{', '.join(candidates)} name it" if candidates else "no routing domain names it"
        issues.append(
            Refusal(
                "no-pair",
                f"Row {row.name!r}: {identity} has no pair at {device} ({detail}). "
                "Name that end in one routing domain or make the wire a member of one domain",
                (place,),
                (row.name, identity, device, *candidates),
            )
        )
    return issues


def _routing_keys(names: _Names, plan: _Keys) -> tuple[TableKey, ...]:
    model = names.model
    links, nodes, domains = model.links, model.nodes, model.domains
    left, right = _ends(model)
    pair_a = cast(ReferenceColumn, links.column("pair_a")).targets
    pair_b = cast(ReferenceColumn, links.column("pair_b")).targets
    issues: list[Refusal] = []
    onward: dict[tuple[str, int], tuple[tuple[int, int], ...]] = {}
    for keys in plan.rows:
        row = keys.row
        domain = domains.addresses[row.domain]
        if not keys.members:
            leaves = ", ".join(nodes.address(row.nodes))
            issues.append(
                Refusal(
                    "no-router",
                    f"Row {row.name!r}: {domain} has no router among the block's leaves ({leaves}). "
                    "Write a domain with a router in the block",
                    (row.domain_place,),
                )
            )
        elif not row.block and row.nodes[0] not in names.routers(row.domain):
            node = nodes.addresses[row.nodes[0]]
            issues.append(
                Refusal(
                    "no-router",
                    f"Row {row.name!r}: {domain} has no router at {node}. "
                    "Write a routing domain with a router at that device",
                    (row.domain_place,),
                )
            )
        elif keys.omitted:
            missing = tuple(nodes.address(keys.omitted))
            issues.append(
                Refusal(
                    "no-router",
                    f"Row {row.name!r} omits {len(missing)} of its {len(row.nodes)} leaves. "
                    f"{domain} has no router at {', '.join(missing)}. "
                    "Write a domain with a router at every leaf",
                    (row.domain_place,),
                    (row.name, *missing),
                )
            )
        if row.hand_to is not None:
            target = domains.addresses[row.hand_to]
            routers = names.routers(row.hand_to)
            missing = tuple(nodes.address([node for node in keys.members if node not in routers]))
            if missing:
                assert row.hand_to_place is not None
                issues.append(
                    Refusal(
                        "no-router",
                        f"Row {row.name!r}: hand_to: {target} has no router at {', '.join(missing)}. "
                        "Write a hand_to domain with a router at each of these devices",
                        (row.hand_to_place,),
                        (row.name, *missing),
                    )
                )
        if row.action == "next_hops" and len(keys.hops) < len(keys.members):
            identities = tuple(
                links.identity(wire) for wire in sorted({wire for _, wire in keys.wire_places})
            )
            named_wires = ", ".join(identities)
            for node in keys.members:
                if node in keys.hops:
                    continue
                device = nodes.addresses[node]
                for destination in row.destinations:
                    key = (device, domain, nodes.addresses[destination])
                    issues.append(
                        Refusal(
                            "no-local-hop",
                            f"Row {row.name!r}, key {key!r} has no local wire among {named_wires}. "
                            "Name a local wire or narrow the row's selection",
                            (row.place,),
                            (row.name, device, *identities),
                        )
                    )
        missing_pairs: set[int] = set()
        for node in keys.members:
            if (hops := keys.hops.get(node)) is None:
                continue
            next_ends: list[tuple[int, int]] = []
            for wire, _ in hops:
                a, b = int(left[wire]), int(right[wire])
                da, db = int(pair_a[wire]), int(pair_b[wire])
                place = keys.wire_places[node, wire]
                local, far, remote = (da, b, db) if node == a else (db, a, da)
                if local < 0 or remote < 0:
                    if wire not in missing_pairs:
                        issues.extend(_missing_pair(model, row, wire, place, node, a, b))
                        missing_pairs.add(wire)
                elif local != row.domain:
                    identity, device, actual = (
                        links.identity(wire),
                        nodes.addresses[node],
                        domains.addresses[local],
                    )
                    issues.append(
                        Refusal(
                            "not-its-end",
                            f"Row {row.name!r} sends on {identity} from {device} in {domain}, "
                            f"but its end there is {actual}'s. Write domain: {actual} or choose a wire "
                            f"with an end in {domain} at {device}",
                            (place,),
                        )
                    )
                else:
                    next_ends.append((far, remote))
            onward[row.name, node] = tuple(next_ends)
    _check(issues)
    return tuple(
        TableKey(
            node,
            domain,
            destination,
            entry.row.action,
            tuple(wire for wire, _ in entry.hops.get(node, ())),
            entry.row.hand_to,
            tuple(weight for _, weight in entry.hops.get(node, ())),
            onward.get((entry.row.name, node), ()),
        )
        for node, domain, destination in sorted(plan.owners)
        for entry in plan.owners[node, domain, destination]
    )


@dataclass(frozen=True, slots=True)
class TableSnapshot:
    record: _NamedResult
    parts: dict[str, Entry]
    capture: Capture


class CaptureTargets:
    """Resolve nodes, wires and sending directions written as capture target items."""

    def __init__(self, names: _Names) -> None:
        self._names = names
        self._directions: SelectedDirections | None = None

    @classmethod
    def for_model(cls, model: Model) -> CaptureTargets:
        return cls(_Names(model))

    def _targets(self, entry: Entry) -> tuple[tuple[str, int | DirectedFailure], ...]:
        body = entry.value
        if isinstance(body, dict) and "ends" in body:
            if "links" not in body or "from" in body or "to" in body:
                raise refuse("wrong-kind", "Write links and ends for one whole wire", entry.place)
            first, second = _items(body["ends"])
            wire, _ = self._names.wire(
                replace(entry, value={"link": body["links"], "from": first, "to": second})
            )
            return (("links", wire),)
        if not isinstance(body, dict) or "from" not in body:
            kind, picked = self._names.failed(entry)
            return tuple((kind, row) for row in picked)
        if "links" not in body:
            raise refuse("wrong-kind", "Write from with links for one sending direction", body["from"].place)
        if "to" in body:
            wire, sender = self._names.wire(
                replace(entry, value={"link": body["links"], "from": body["from"], "to": body["to"]})
            )
            assert sender is not None
            direction = DirectedLink(wire, sender)
            return (("links", DirectedFailure(direction, (direction,))),)
        if self._directions is None:
            self._directions = SelectedDirections(self._names.model.links, self._names.model.nodes)
        pool = select_entry(self._names.tables, "links", body["links"])
        if not len(pool):
            raise refuse("selection-finds-nothing", "Write links that name a direction", body["links"].place)
        return tuple(
            ("links", direction)
            for direction in self._directions.resolve(pool, body["from"], body["from"].value).values()
        )

    def picks(self, entry: Entry | None) -> tuple[tuple[str, int | DirectedFailure], ...]:
        return (
            () if entry is None else tuple(target for item in _items(entry) for target in self._targets(item))
        )

    def action(self, entry: Entry | None) -> ActionTargets:
        nodes: set[int] = set()
        links: set[int] = set()
        edges: set[tuple[int, int]] = set()
        for kind, row in self.picks(entry):
            if isinstance(row, DirectedFailure):
                edges.update((edge.link, edge.from_) for edge in row.wires)
            elif kind == "nodes":
                nodes.update(leaf_rows(self._names.model.nodes, (row,)))
            else:
                links.update(self._names.consequences().forwarding_links((row,)))
        return ActionTargets(tuple(sorted(nodes)), tuple(sorted(links)), tuple(sorted(edges)))

    def combine(self, contributions: Iterable[ActionTargets]) -> ActionTargets:
        nodes: set[int] = set()
        links: set[int] = set()
        edges: set[tuple[int, int]] = set()
        for targets in contributions:
            nodes.update(targets.nodes)
            links.update(targets.links)
            edges.update(targets.edges)
        if edges:
            a, b = _ends(self._names.model)
            links.update(
                wire for wire, _ in edges if (wire, int(a[wire])) in edges and (wire, int(b[wire])) in edges
            )
        return ActionTargets(
            tuple(sorted(nodes)), tuple(sorted(links)), tuple(sorted(e for e in edges if e[0] not in links))
        )


class TableBindings:
    """Bind snapshots to one model, sharing its digest and case indices."""

    def __init__(
        self, model: Model, results: Sequence[Results] = (), *, share_forwarding: bool = False
    ) -> None:
        self.model = model
        self.results = results
        self._digest: str | None = None
        self._names = _Names(model)
        self._targets = CaptureTargets(self._names)
        self._forwarding: (
            dict[int, tuple[tuple[TableKey, ...], Mapping[tuple[int, int, int], Place]]] | None
        ) = {} if share_forwarding else None

    def _capture(self, entry: Entry | None) -> Capture:
        if entry is None:
            return Capture()
        fields = _body(entry)
        picks: tuple[CauseRow, ...] = tuple(
            ("", kind, row) for kind, row in self._targets.picks(fields.get("down"))
        )
        down = (
            self._names.consequences().resolve((("down", pick) for pick in picks), expand_groups=False)
            if picks
            else CaseRows()
        )
        losses: dict[tuple[int, int], int] = {}
        if (circuits := fields.get("circuits")) is not None:
            for item in _items(circuits):
                parts = _body(item)
                wire, _ = self._names.wire(parts["link"])
                installed = {
                    carrier.named: carrier.count for carrier in self.model.links.circuit_carriers(wire)
                }
                for address, loss in _body(parts["carriers"]).items():
                    rows = _targets(self._names.tables, "physical", Entry(address, loss.place))
                    count = cast(int, loss.value)
                    if len(rows) != 1 or rows[0] not in installed:
                        raise refuse(
                            "wrong-kind",
                            f"{address!r} does not carry circuits of {self.model.links.identity(wire)}. "
                            "Name one of that wire's carriers",
                            loss.place,
                        )
                    carrier = rows[0]
                    if (wire, carrier) in losses:
                        raise refuse(
                            "stated-twice",
                            f"Write the circuits down on {address!r} once for "
                            f"{self.model.links.identity(wire)}",
                            loss.place,
                        )
                    if not 0 < count <= installed[carrier]:
                        raise refuse(
                            "range",
                            f"Write from 1 to {installed[carrier]} failed circuits on {address!r}",
                            loss.place,
                        )
                    losses[wire, carrier] = count
        full = set(down.links)
        totals: defaultdict[int, int] = defaultdict(int)
        for (wire, _), count in losses.items():
            totals[wire] += count
        full.update(
            wire
            for wire, count in totals.items()
            if count == sum(c.count for c in self.model.links.circuit_carriers(wire))
        )
        down = replace(
            down,
            links=tuple(sorted(full)),
            edges=tuple(e for e in down.edges if e[0] not in full),
            circuits=tuple(
                (wire, carrier, count)
                for (wire, carrier), count in sorted(losses.items())
                if wire not in full
            ),
        )
        drain = _body(fields["drain"]) if "drain" in fields else {}
        hard = self._targets.combine((self._targets.action(drain.get("hard")),))
        soft = self._targets.combine((self._targets.action(drain.get("soft")),))
        if soft != ActionTargets() and hard != ActionTargets():
            a, b = _ends(self.model)
            hard_links, hard_edges = set(hard.links), set(hard.edges)
            whole: list[int] = []
            remaining_edges = [
                (w, n) for w, n in soft.edges if w not in hard_links and (w, n) not in hard_edges
            ]
            for wire in soft.links:
                live = [
                    (wire, n)
                    for n in (int(a[wire]), int(b[wire]))
                    if wire not in hard_links and (wire, n) not in hard_edges
                ]
                if len(live) == 2:
                    whole.append(wire)
                else:
                    remaining_edges.extend(live)
            soft = ActionTargets(
                tuple(sorted(set(soft.nodes) - set(hard.nodes))), tuple(whole), tuple(sorted(remaining_edges))
            )
        return Capture(down, soft, hard)

    def has(self, operand: Entry) -> bool:
        """Whether the model or its results have the table that a question names."""
        owners = (self.model, *(document._model for document in self.results))  # pyright: ignore[reportPrivateUsage]
        name = Entry(operand.value, operand.place)
        return any(_selection({"results": owner.results}, "results", name) for owner in owners)

    def read(self, operand: Entry, *, shared: Mapping[str, Entry] | None = None) -> TableSnapshot:
        record = _result(self.model, cast(str, operand.value), operand.place, self.results)
        with _read(record):
            parts = _parts(record, shared or {})
            provenance = _body(parts["model"])
            if self._digest is None:
                self._digest = view_digest(self.model)
            digest = provenance["digest"]
            if digest.value != self._digest:
                raise refuse(
                    "does-not-verify",
                    f"This table was computed on another model. Recorded {digest.value}, "
                    f"computed {self._digest}. Write a table computed on this model",
                    digest.place,
                )
            return TableSnapshot(record, parts, self._capture(parts.get("case")))

    def bind(self, snapshot: TableSnapshot, *, offer_value: RecordValue | None = None) -> BoundTable:
        record, parts = snapshot.record, snapshot.parts
        forwarding = parts["forwarding"]
        previous = None if self._forwarding is None else self._forwarding.get(id(forwarding))
        if previous is None:
            with _read(record):
                plan = _keys(self._names, self._names.resolve(forwarding))
                keys = _routing_keys(self._names, plan)
            places = MappingProxyType({key: owners[0].row.place for key, owners in plan.owners.items()})
            if self._forwarding is not None:
                self._forwarding[id(forwarding)] = keys, places
        else:
            keys, places = previous
        provenance = _body(parts["model"])
        producer = provenance.get("producer")
        instant = provenance.get("captured_at")
        offers = parts.get("offers")
        if offer_value is None and offers is not None:
            offer_value = owned_value(plain_value(offers))
        assert self._digest is not None
        return BoundTable(
            record.owner.results.addresses[record.row],
            self._digest,
            None if producer is None else cast(str, producer.value),
            None if instant is None else read_fraction(cast(Number, instant.value)),
            snapshot.capture,
            keys,
            offer_value,
            forwarding,
            parts.get("case"),
            offers,
            places,
            record.mark,
        )


def bind_time_captures(
    model: Model, records: Mapping[str, RecordValue], names: Iterable[str], place: Place
) -> Iterator[tuple[BoundTable, Mapping[str, RecordValue]]]:
    """Normalize and bind equal forwarding lists and offers once per study."""
    # The per-snapshot model and case are still read at their own addresses.
    unique: dict[tuple[str, str], str] = {}
    components: dict[str, dict[str, str]] = {}
    reduced: dict[str, dict[str, RecordValue]] = {}
    for name, value in records.items():
        if not isinstance(value, Mapping):
            raise refuse("invalid-result", f"Write forwarding table {name!r} as a record", place)
        body = reduced[name] = dict(value)
        parts = components[name] = {}
        for field in ("forwarding", "offers"):
            if field not in body:
                continue
            try:
                content = dumps(body[field], sort_keys=True, separators=(",", ":"), allow_nan=False)
            except (TypeError, ValueError, RecursionError):
                # The results reader accepts additional record value types and reports their places.
                representative = name
            else:
                representative = unique.setdefault((field, content), name)
            parts[field] = representative
            if representative != name:
                del body[field]

    checked = build_results({"results": reduced})
    bindings = TableBindings(model, (checked,), share_forwarding=True)
    parsed: dict[tuple[str, str], Entry] = {}
    owned: dict[int, RecordValue] = {}
    for name in sorted(names, key=address_order):
        if name not in components:
            raise refuse("invalid-result", f"No recorded forwarding table {name!r}", place)
        shared: dict[str, Entry] = {}
        for field, representative in components[name].items():
            key = field, representative
            if (part := parsed.get(key)) is None:
                record = _result(model, representative, place, (checked,))
                part = record.entry(field)
                if part is None:
                    raise refuse(
                        "invalid-result", f"Recorded forwarding table {representative!r} lacks {field}", place
                    )
                if field == "forwarding":
                    issues: list[Refusal] = []
                    _rows_parts(part, issues)
                    _check(issues)
                parsed[key] = part
            shared[field] = part
        snapshot = bindings.read(Entry(name, place), shared=shared)
        saved: dict[str, RecordValue] = {}
        for field, entry in snapshot.parts.items():
            if field in shared:
                identity = id(entry)
                if identity not in owned:
                    owned[identity] = owned_value(plain_value(entry))
                saved[field] = owned[identity]
            else:
                saved[field] = owned_value(plain_value(entry))
        yield bindings.bind(snapshot, offer_value=saved.get("offers")), MappingProxyType(saved)
