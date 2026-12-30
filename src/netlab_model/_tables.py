"""The read-only tables of a model and the rows that a selection finds in them."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Iterator, Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import cast

import numpy as np
from numpy.typing import NDArray

from ._addressing import Addresses, LinkAddresses
from ._arrays import array_views
from ._columns import (
    AttrBundle,
    Column,
    Coordinates,
    Effective,
    Family,
    Ints,
    PackedAttributes,
    ReferenceColumn,
    Relation,
    RowsLike,
    State,
    ValueColumn,
    immutable,
    place_relation,
    pooled_places,
    row_positions,
    source_kinds,
    value_column,
)
from ._end_keys import EndNames, rooted_path
from ._grammar import DIRECTIONAL_FIELDS, address_order, address_parts, projected_path
from ._projections import JoinedPool, project_path
from ._records import Entry, Place, RecordValue, Refusal, Refused, refuse
from ._schema import field_steps, path_positions


@dataclass(frozen=True, slots=True, eq=False)
class Row:
    _table: Table
    row: int

    @property
    def address(self) -> str:
        return self._table.address([self.row])[0]

    def __getitem__(self, field: str) -> object:
        return self._table.column(field).decode([self.row])[0]


@dataclass(frozen=True, slots=True, eq=False)
class Table:
    """The elements of one kind, with a row for each and a column for each field."""

    kind: str
    _addresses: Sequence[str]
    families: Sequence[Family]
    coordinates: Coordinates
    _columns: Mapping[str, Column]
    _effective: Mapping[str, Effective]
    _relations: Mapping[str, Relation]
    _attr_bundles: tuple[AttrBundle, ...] | PackedAttributes
    _attr_place_codes: NDArray[np.int32]
    _written_collisions: Mapping[str, Column]
    _agreed_places: Mapping[str, Relation]
    _bound_hardware_keys: Mapping[int, Mapping[str, str]] = field(
        default_factory=lambda: MappingProxyType({})
    )
    _bound_carrier_keys: Mapping[int, Mapping[str, str]] = field(default_factory=lambda: MappingProxyType({}))

    def __len__(self) -> int:
        return len(self._addresses)

    def __iter__(self) -> Iterator[Row]:
        return (Row(self, row) for row in range(len(self)))

    def __getitem__(self, row: int) -> Row:
        if row < 0:
            row += len(self)
        if not 0 <= row < len(self):
            raise IndexError(row)
        return Row(self, row)

    @property
    def addresses(self) -> Sequence[str]:
        """Return every address in table row order."""
        return self._addresses

    def address(self, rows: RowsLike) -> list[str]:
        """Return the addresses of the requested rows in order."""
        return [self._addresses[row] for row in row_positions(rows, len(self._addresses), "address")]

    def _matching_rows(self, text: str) -> Iterable[int] | Ints:
        query = Entry(text, Place("<argument>"))
        _, parts = address_parts(query, f"{self.kind} address")
        return self._pattern_rows(replace(query, address=(True, parts)))

    def _pattern_rows(self, query: Entry) -> Iterable[int] | Ints:
        assert query.address is not None and isinstance(query.value, str)
        text, parts = query.value, query.address[1]
        if parts == (("**", None),):
            return np.arange(len(self), dtype=np.int64)
        if any(name.startswith("$") for name, _ in parts):
            raise refuse("unbound-variable", f"unbound variable in {text!r}", elements=(text,))
        if isinstance(self._addresses, Addresses) and all(index is None for _, index in parts):
            return self._addresses.match(parts, query)
        if all(name not in {"*", "**"} and not isinstance(index, tuple) for name, index in parts):
            spelling = text.removeprefix("/")
            addresses = self._addresses
            if isinstance(addresses, LinkAddresses) and isinstance(addresses.members, Addresses):
                literal = addresses.members.literal_rows(parts)
                if literal is not None and len(literal) == 1:
                    member = int(literal[0])
                    written = addresses.members[member]
                    if written == spelling or address_order(written) == address_order(spelling):
                        # Wires are sorted by member rank, then by their ends.
                        start = int(addresses.codes.searchsorted(member, side="left"))  # pyright: ignore[reportUnknownMemberType]
                        end = int(addresses.codes.searchsorted(member, side="right"))  # pyright: ignore[reportUnknownMemberType]
                        if start != end:
                            return range(start, end)
            key = address_order(spelling)
            start = bisect_left(self._addresses, key, key=address_order)
            end = bisect_right(self._addresses, key, lo=start, key=address_order)
            if start != end:
                return range(start, end)
        if isinstance(self._addresses, Addresses):
            return self._addresses.match(parts, query)
        if isinstance(self._addresses, LinkAddresses) and isinstance(self._addresses.members, Addresses):
            members = self._addresses.members.match(parts, query)
            select = np.zeros(len(self._addresses.members), dtype=np.bool_)
            select[members] = True
            return select[self._addresses.codes].nonzero()[0]
        raise refuse(
            "name-does-not-resolve", f"{self.kind} address {text!r} does not resolve", elements=(text,)
        )

    def rows(self, addresses: str | Iterable[str]) -> NDArray[np.int64]:
        """Return the row numbers matching the requested addresses; one text is one address."""
        if isinstance(addresses, (bytes, Set, Mapping)) or not isinstance(cast(object, addresses), Iterable):
            raise refuse(
                "type", f"{self.kind} addresses: give one address or an ordered sequence, not {addresses!r}"
            )
        result: list[Ints] = []
        refusals: list[Refusal] = []
        for text in (addresses,) if isinstance(addresses, str) else addresses:
            try:
                rows = self._matching_rows(text)
                if isinstance(rows, np.ndarray):
                    result.append(cast(Ints, rows))
                else:
                    result.append(np.fromiter(rows, dtype=np.int64))
            except Refused as error:
                refusals.extend(error.refusals)
        if refusals:
            raise Refused(refusals)
        joined = np.concatenate(result) if result else np.empty(0, dtype=np.int64)  # pyright: ignore[reportUnknownMemberType]
        return immutable(joined, np.int64)

    def row(self, address: str) -> int:
        """Return the row that the address names, or refuse one that names several."""
        rows = self.rows((address,))
        if len(rows) != 1:
            raise refuse(
                "names-two" if len(rows) else "selection-finds-nothing",
                f"{address!r} names {len(rows)} rows of {self.kind}, not one",
                elements=(address,),
            )
        return int(rows[0])

    def value(self, name: str, row: int) -> object | None:
        """Return the value that the model uses for a field of one row, or None if the row has none.

        A field that records of this kind cannot have is refused.
        """
        (row,) = row_positions((row,), len(self), "value")
        if (read := self.effective_at(name, row)) is not None:
            return read[0]
        if name not in self._columns and name not in self._effective:
            if not path_positions(self.kind, tuple(field_steps(name)), reading=True):
                raise refuse("invalid-condition", f"{self.kind} has no field {name!r}", elements=(name,))
        return None

    def column(self, name: str) -> Column:
        """Return the named column or raise a refusal."""
        if name in self._columns:
            return self._columns[name]
        name = rooted_path(self.kind, name)
        head, *rest = field_steps(name)
        column = self._columns.get(head)
        if (
            rest
            and isinstance(column, ValueColumn)
            and (head == "attrs" or path_positions(self.kind, (head, *rest)))
        ):
            return self._project_column(head, column, tuple(rest))
        raise refuse("invalid-condition", f"{self.kind} has no field {name!r}", elements=(name,))

    def _project_column(self, name: str, column: ValueColumn, path: tuple[str, ...]) -> ValueColumn:
        def read(value: RecordValue) -> RecordValue | None:
            return projected_path(self.kind, name, value, path)

        codes = np.full(len(self), -1, dtype=np.int32)
        present = column.codes >= 0
        if isinstance(column.pool, JoinedPool):
            projected = project_path(column.pool, path)
            codes[present] = projected.codes[column.codes[present]]
            pool = projected.values
        else:
            decoded = value_column((read(value) for value in column.pool), [-1] * len(column.pool))
            codes[present] = decoded.codes[column.codes[present]]
            pool = decoded.pool
        if name == "attrs":
            bundle_places = (
                self._attr_bundles.marks(path)
                if isinstance(self._attr_bundles, PackedAttributes)
                else np.asarray([bundle.get(path, -1) for bundle in self._attr_bundles], dtype=np.int64)
            )
            places = np.full(len(self), -1, dtype=np.int64)
            with_bundle = self._attr_place_codes >= 0
            places[with_bundle] = bundle_places[self._attr_place_codes[with_bundle]]
        else:
            places = column.place.copy()
            places[codes < 0] = -1
        return ValueColumn(
            immutable(codes >= 0, np.uint8),
            immutable(places, np.int64),
            immutable(codes, np.int32),
            pool,
        )

    def get_column(self, name: str) -> Column | None:
        """Return the column stored under exactly this name, or None. A path into a field needs `column`."""
        return self._columns.get(name)

    def get_effective(self, name: str) -> Effective | None:
        """Return the effective value stored under exactly this name, or None."""
        return self._effective.get(name)

    def effective_at(self, name: str, row: int) -> tuple[object, tuple[int, ...]] | None:
        """Return the value that the model uses for a field of one row with the ids of its places.

        None means that the row has no value or the table no such field.
        """
        effective = self.get_effective(name)
        if effective is not None:
            if effective.value.state[row] != State.STATED:
                return None
            marks = effective.places
            code = int(marks.places[row])
            return effective.value.value_at(row), marks.pool[code] if code >= 0 else ()
        column = self.get_column(name)
        head = name
        path: tuple[str, ...] = ()
        if column is None:
            head, *steps = field_steps(rooted_path(self.kind, name))
            path = tuple(steps)
            column = self.get_column(head)
            if not path or not isinstance(column, ValueColumn):
                return None
            if head != "attrs" and not path_positions(self.kind, (head, *path)):
                return None
        if column.state[row] != State.STATED:
            return None
        place = int(column.place[row])
        if path:
            assert isinstance(column, ValueColumn)
            value = projected_path(self.kind, head, column.value_at(row), path)
            if value is None:
                return None
            if head == "attrs":
                code = int(self._attr_place_codes[row])
                place = self._attr_bundles[code].get(path, -1) if code >= 0 else -1
        else:
            value = column.value_at(row)
        places = (place,) if place >= 0 else ()
        if (agreement := self._agreed_places.get(name)) is not None and (
            code := int(agreement.places[row])
        ) >= 0:
            places = tuple(dict.fromkeys((*places, *agreement.pool[code])))
        return value, places

    def _statement_places(self, name: str, places: Ints) -> Relation:
        return self._include_agreement(name, place_relation(places))

    def _include_agreement(self, name: str, places: Relation, sources: Ints | None = None) -> Relation:
        extra = self._agreed_places.get(name)
        if extra is None:
            return places
        codes = extra.places
        if sources is not None:
            codes = extra.places[sources]
            codes[sources < 0] = -1
        affected = (codes >= 0).nonzero()[0]
        if not len(affected):
            return places
        result = places.places.astype(np.int64)
        bundles = list(places.pool)
        known = {bundle: index for index, bundle in enumerate(places.pool)}
        for row in affected:
            primary = int(result[row])
            original = places.pool[primary] if primary >= 0 else ()
            agreed = tuple(dict.fromkeys((*original, *extra.pool[int(codes[row])])))
            if agreed not in known:
                known[agreed] = len(bundles)
                bundles.append(agreed)
            result[row] = known[agreed]
        return pooled_places(bundles, result)

    def get_relation(self, name: str) -> Relation | None:
        """Return the named relation, or None if it is absent."""
        return self._relations.get(name)

    def _declaration(self, name: str, *, column: bool, effective: bool) -> Table:
        """Return the table without what earlier edits published for the field `name`.

        A rule can have published a map, projections of it and effective values, and none of them holds for a
        new declaration. `column` and `effective` keep the field's own column and effective value.
        """
        return replace(
            self,
            _columns=MappingProxyType(
                {
                    key: value
                    for key, value in self._columns.items()
                    if field_steps(key)[0] != name or (column and key == name)
                }
            ),
            _effective=MappingProxyType(
                {
                    key: value
                    for key, value in self._effective.items()
                    if field_steps(key)[0] != name or (effective and key == name)
                }
            ),
        )

    def _republished(self, updated: Table) -> Table:
        """Return this table with the fields of `updated`, in the order the fields had here."""
        return self._with_fields(
            columns=updated._columns, effective=updated._effective, relations=updated._relations
        )

    def _fields_last(self, names: Sequence[str], effects: Sequence[str] | None = None) -> Table:
        """Return the table with the named fields moved to the end, in the order given."""
        columns, effective = dict(self._columns), dict(self._effective)
        for name in names:
            if name in columns:
                columns[name] = columns.pop(name)
        for name in names if effects is None else effects:
            if name in effective:
                effective[name] = effective.pop(name)
        return replace(self, _columns=MappingProxyType(columns), _effective=MappingProxyType(effective))

    def _with_fields(
        self,
        *,
        columns: Mapping[str, Column] | None = None,
        effective: Mapping[str, Effective] | None = None,
        relations: Mapping[str, Relation] | None = None,
    ) -> Table:
        return replace(
            self,
            _columns=MappingProxyType({**self._columns, **(columns or {})}),
            _effective=MappingProxyType({**self._effective, **(effective or {})}),
            _relations=MappingProxyType({**self._relations, **(relations or {})}),
        )

    def relation(self, name: str) -> Relation:
        """Return the named relation or raise a refusal."""
        if name not in self._relations:
            raise refuse("invalid-condition", f"{self.kind} has no relation {name!r}", elements=(name,))
        return self._relations[name]

    def effective(self, name: str) -> Effective:
        """Return the effective value, sources and places for the named field."""
        if name in self._effective:
            return self._effective[name]
        column = self.column(name)
        known = column.state == State.STATED
        return Effective(
            column,
            immutable(np.arange(len(self)) * known - ~known, np.int64),
            self._statement_places(name, column.place),
            source_kinds(self.kind, known),
        )


@dataclass(frozen=True, slots=True)
class CircuitCarrier:
    named: int
    candidates: tuple[int, ...]
    count: int


WireBindings = tuple[Mapping[str, tuple[int | str, str]], ...]


@dataclass(frozen=True, slots=True, eq=False)
class LinkTable(Table):
    """The table of links, with a row for each wire."""

    _circuit_carriers: Mapping[int, tuple[CircuitCarrier, ...]] = field(
        default_factory=lambda: MappingProxyType({}), repr=False
    )

    _direction_bindings: Mapping[int, WireBindings] = field(
        default_factory=lambda: MappingProxyType({}), repr=False
    )

    # The node row that holds each wire, or -1 at the root. A key that names an end is read from there.
    _holding_nodes: Ints | None = field(default=None, repr=False)

    @property
    def _end_names(self) -> EndNames | None:
        if self._holding_nodes is None:
            return None
        a, b = (cast(ReferenceColumn, self._columns[end]) for end in ("end_a", "end_b"))
        return EndNames(self._holding_nodes, cast(Addresses, a._target_addresses), a.targets, b.targets)  # pyright: ignore[reportPrivateUsage]

    def _spelled(self, name: str, rows: Ints | None = None) -> dict[str, Ints]:
        """Return the name of a field as the table holds it, with the rows for each spelling."""
        if rows is None:
            rows = np.arange(len(self), dtype=np.int64)
        return (
            {name: rows} if self._end_names is None or "." not in name else self._end_names.paths(name, rows)
        )

    def _spelled_maps(self, name: str, column: ValueColumn) -> ValueColumn:
        """Return the declared maps of a field with each end in the spelling that the table has for it."""
        return column if (ends := self._end_names) is None else ends.declared(name, column)

    def column(self, name: str) -> Column:
        """Return the named column or raise a refusal."""
        spelled = self._spelled(name)
        if len(spelled) == 1:
            return Table.column(self, *spelled)
        state = np.zeros(len(self), dtype=np.uint8)
        place, codes = np.full(len(self), -1, dtype=np.int64), np.full(len(self), -1, dtype=np.int32)
        pools: list[Sequence[RecordValue]] = []
        ends = [0]
        for path, rows in spelled.items():
            column = Table.column(self, path)
            assert isinstance(column, ValueColumn)
            stated = rows[column.codes[rows] >= 0]
            codes[stated] = column.codes[stated] + ends[-1]
            state[rows], place[rows] = column.state[rows], column.place[rows]
            pools.append(column.pool)
            ends.append(ends[-1] + len(column.pool))
        return ValueColumn(
            immutable(state, np.uint8),
            immutable(place, np.int64),
            immutable(codes, np.int32),
            JoinedPool(tuple(pools), tuple(ends[1:])),
        )

    def effective(self, name: str) -> Effective:
        """Return the effective value, sources and places for the named field."""
        spelled = self._spelled(name)
        if len(spelled) == 1:
            return Table.effective(self, *spelled)
        places = np.full(len(self), -1, dtype=np.int64)
        bundles: list[tuple[int, ...]] = []
        for path, rows in spelled.items():
            relation = Table.effective(self, path).places
            stated = rows[relation.places[rows] >= 0]
            places[stated] = relation.places[stated] + len(bundles)
            bundles.extend(relation.pool)
        return replace(Table.effective(self, name), places=pooled_places(bundles, places))

    def _project_column(self, name: str, column: ValueColumn, path: tuple[str, ...]) -> ValueColumn:
        if name in DIRECTIONAL_FIELDS and (ends := self._end_names) is not None:
            column = ends.values(column, (column.codes >= 0).nonzero()[0])
        return Table._project_column(self, name, column, path)

    def effective_at(self, name: str, row: int) -> tuple[object, tuple[int, ...]] | None:
        """Return the value that the model uses for a field of one row with the ids of its places."""
        rows = np.asarray([row], dtype=np.int64)
        (path,) = self._spelled(name, rows)
        head, *steps = field_steps(path)
        if steps and head in DIRECTIONAL_FIELDS and (ends := self._end_names) is not None:
            column = self._columns[head]
            if not isinstance(column, ValueColumn) or not isinstance(held := column.value_at(row), Mapping):
                return None
            (value, _), *_ = ends.by_name(held, rows)
            read = cast(Mapping[str, RecordValue], value).get(steps[0])
            return None if read is None or len(steps) > 1 else (read, (int(column.place[row]),))
        return Table.effective_at(self, path, row)

    def circuit_carriers(self, row: int) -> tuple[CircuitCarrier, ...]:
        """Return the carrier entries for the link row's circuits."""
        return self._circuit_carriers.get(row, ())

    def identity(self, row: int) -> str:
        """Return the link member's address and its two resolved ends."""
        a = cast(ReferenceColumn, self.column("end_a")).value_at(row)
        b = cast(ReferenceColumn, self.column("end_b")).value_at(row)
        return f"{self._addresses[row]} ({a}, {b})"

    def reference(self, row: int, sender: int | None = None) -> dict[str, str | tuple[str, str]]:
        """Return the reference that names a link, or its direction from the `sender` node row, in answers.

        A link is `{"link": address}` and a direction `{"link": address, "from": node}`. Where one record
        makes several links with this address, a link also has its `ends` and a direction its `to`.
        """
        (row,) = row_positions((row,), len(self), "reference")
        a, b = (cast(ReferenceColumn, self.column(field)) for field in ("end_a", "end_b"))
        assert isinstance(self._addresses, LinkAddresses)
        codes = self._addresses.codes
        # The links of one record stand together.
        several = (row > 0 and codes[row - 1] == codes[row]) or (
            row + 1 < len(codes) and codes[row + 1] == codes[row]
        )
        reference: dict[str, str | tuple[str, str]] = {"link": self._addresses[row]}
        if sender is None:
            if several:
                reference["ends"] = a.value_at(row), b.value_at(row)
            return reference
        if sender not in (a.targets[row], b.targets[row]):
            raise ValueError(f"node row {sender} is not an end of link {self.identity(row)}")
        source, target = (a, b) if sender == a.targets[row] else (b, a)
        reference["from"] = source.value_at(row)
        if several:
            reference["to"] = target.value_at(row)
        return reference

    def end_rows(self, row: int, key: str) -> NDArray[np.int64]:
        """Return the node rows of the ends of one link that an address in its record names.

        The address is read as the model reads the record: from the node that holds the link, or from the root
        if it starts with `/`. No row means that it is not an end of this link.
        """
        (row,) = row_positions((row,), len(self), "end_rows")
        ends = self._end_names
        assert ends is not None
        place = Place("<argument>")
        address = address_parts(Entry(key, place), "end of a link")
        if "$" in key:
            # The build filled in the variables of the keys of hardware, which it holds in one spelling.
            filled = self._bound_hardware_keys.get(row, {}).get(ends.recorded(address, row))
            if filled is None:
                raise refuse("unbound-variable", f"Fill in the variables of {key!r} first", place)
            address = address_parts(Entry(filled, place), "end of a link")
        return immutable(ends.named(address, row), np.int64)

    def link_rows(self, triples: Iterable[tuple[str, str, str]]) -> NDArray[np.int64]:
        """Return the rows of links given as (address, end, end), with the ends in either order."""
        a = cast(ReferenceColumn, self.column("end_a"))
        b = cast(ReferenceColumn, self.column("end_b"))
        rows: list[int] = []
        refusals: list[Refusal] = []
        for member, left, right in triples:
            try:
                for text in (member, left, right):
                    address_parts(Entry(text, Place("<argument>")), "link address")
            except Refused as error:
                refusals.extend(error.refusals)
                continue
            key = address_order(member.removeprefix("/"))
            assert isinstance(self._addresses, LinkAddresses)
            member_names = self._addresses.members
            member_row = bisect_left(member_names, key, key=address_order)
            start = stop = 0
            if member_row < len(member_names) and address_order(member_names[member_row]) == key:
                start = int(self._addresses.codes.searchsorted(member_row, side="left"))  # pyright: ignore[reportUnknownMemberType]
                stop = int(self._addresses.codes.searchsorted(member_row, side="right"))  # pyright: ignore[reportUnknownMemberType]
            ends = sorted(address_order(end.removeprefix("/")) for end in (left, right))
            nodes = a._target_addresses  # pyright: ignore[reportPrivateUsage]
            u, v = (bisect_left(nodes, end, key=address_order) for end in ends)
            if (
                start < stop
                and u < len(nodes)
                and v < len(nodes)
                and (address_order(nodes[u]), address_order(nodes[v])) == tuple(ends)
            ):
                begin = start + int(a.targets[start:stop].searchsorted(u, side="left"))  # pyright: ignore[reportUnknownMemberType]
                end = start + int(a.targets[start:stop].searchsorted(u, side="right"))  # pyright: ignore[reportUnknownMemberType]
                wire = begin + int(b.targets[begin:end].searchsorted(v))  # pyright: ignore[reportUnknownMemberType]
                if wire < end and b.targets[wire] == v:
                    rows.append(wire)
                    continue
            identity = f"{member} ({left}, {right})"
            refusals.append(
                Refusal("name-does-not-resolve", f"no link named {identity}", elements=(identity,))
            )
        if refusals:
            raise Refused(refusals)
        return immutable(rows, np.int64)


@array_views("rows")
@dataclass(frozen=True, slots=True, eq=False)
class Rows:
    """Selected rows of the table `kind`."""

    kind: str
    rows: NDArray[np.int64]


def holding_nodes(links: LinkTable, members: Table) -> Ints:
    """Return the row of the node whose record has each wire, also through links that hold it, or -1."""
    nodes, holders = (
        cast(ReferenceColumn, members.column(f"{kind}_holder")).targets for kind in ("node", "link")
    )
    above = holders
    while (inside := above >= 0).any():
        nodes = np.where(inside, nodes[above], nodes)  # pyright: ignore[reportUnknownMemberType]
        # A holder stands before what it holds.
        further = np.where(inside, holders[above], -1)  # pyright: ignore[reportUnknownMemberType]
        above = np.where(further < above, further, -1)  # pyright: ignore[reportUnknownMemberType]
    return immutable(nodes[cast(ReferenceColumn, links.column("member")).targets], np.int64)
