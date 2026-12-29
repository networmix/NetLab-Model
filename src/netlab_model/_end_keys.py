"""The one spelling of an address that is a key of a map.

A map can be keyed by addresses, as the hardware of a wire is by its ends. An address has several spellings:
the end `r` of a wire written in the node `S` is `/S/r` from the root. Statements, conditions and reads bring
their keys here, so that a table holds each key in one spelling: the shortest one that the record of the
element could use. That is the address from the node that holds the wire, and from the root for all others.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from functools import cache
from typing import cast

import numpy as np
from numpy.typing import NDArray

from ._addressing import Addresses
from ._columns import Ints, State, ValueColumn, value_column
from ._grammar import AddressParts, address_parts, address_text, value_position
from ._patterns import overlaps
from ._records import Entry, Place, RecordValue, Refusal, Refused, StepIndex, compose
from ._schema import Cells, child_field, expand, field, field_steps, mapping

_ARGUMENT = Place("<argument>")
_Steps = tuple[tuple[str, StepIndex], ...]


def _alternatives(position: Cells) -> Iterator[Cells]:
    if position.get("con") == "OneOf":
        for alternative in cast(list[Cells], position["alternatives"]):
            yield from _alternatives(expand(mapping(alternative["type"])))
    else:
        yield position


def _key_scope(position: Cells) -> str | None:
    """Where the addresses that are the keys of this map start: at the root or at the holder."""
    if position.get("con") != "Map":
        return None
    key = expand(mapping(position["key"]))
    return cast(str, key["scope"]) if key.get("con") in {"Ref", "Sel"} else None


@cache
def address_step(kind: str, path: str) -> tuple[int, str] | None:
    """The first step of a path that is an address, and where such an address starts."""
    head, *rest = field_steps(path)
    position = field(kind, head)
    for index, step in enumerate(rest, 1):
        shapes = tuple(_alternatives(position))
        if not any(step in mapping(shape.get("fields", {})) for shape in shapes):
            for shape in shapes:
                if (scope := _key_scope(shape)) is not None:
                    return index, scope
        position = child_field(position, step)
    return None


def _parts(key: str) -> AddressParts | None:
    try:
        return address_parts(Entry(key, _ARGUMENT), "map key")
    except Refused:
        return None


def _with_step(path: str, index: int, step: str) -> str:
    steps = list(field_steps(path))
    steps[index] = step
    return ".".join(steps)


@cache
def rooted_path(kind: str, path: str) -> str:
    """Return a path with its address in the one spelling, if the address starts at the root."""
    if "." not in path or (found := address_step(kind, path)) is None or found[1] != "root":
        return path
    address = _parts(field_steps(path)[found[0]])
    return path if address is None else _with_step(path, found[0], address_text((False, address[1])))


def without_step(path: str, index: int) -> str:
    return _with_step(path, index, "")


def last_name(key: str) -> str:
    """The name in the last step of an address, which every spelling of the address has."""
    return key.rpartition("/")[2].partition("[")[0]


def _literal(steps: _Steps) -> bool:
    return not any(name in {"*", "**"} for name, _ in steps) and "$" not in address_text((False, steps))


def written_key(key: str, child: Entry) -> str:
    """The key of a map as its author spelled it, with the variables filled in."""
    if child.key_address is not None:
        return address_text(child.key_address)
    written = child.place.key_path[-1] if child.place.key_path else None
    same = isinstance(written, str) and "$" not in written and last_name(written) == last_name(key)
    return cast(str, written) if same and _parts(cast(str, written)) is not None else key


def may_be_one_end(left: str, right: str) -> bool:
    """Whether two spellings can name one end of some wire, whatever node holds the wire."""
    if left == right:
        return True
    a, b = _parts(left), _parts(right)
    if a is None or b is None or (a[0] and b[0] and len(a[1]) != len(b[1])):
        return False
    size = min(len(a[1]), len(b[1]))
    return overlaps(a[1][-size:], b[1][-size:])


@dataclass(frozen=True, slots=True, eq=False)
class EndNames:
    """The nodes that hold the wires and the nodes that the wires end at, by wire row."""

    holders: Ints
    nodes: Addresses
    a: Ints
    b: Ints

    def _reached(self, steps: _Steps, rows: Ints) -> NDArray[np.bool_]:
        """Which of the rows have an end that this address from the root names."""
        text = address_text((True, steps))
        try:
            found = np.asarray(self.nodes.match(steps, Entry(text, _ARGUMENT, (True, steps))), dtype=np.int64)
        except Refused:
            return np.zeros(len(rows), dtype=np.bool_)
        return np.isin(self.a[rows], found) | np.isin(self.b[rows], found)  # pyright: ignore[reportUnknownMemberType]

    def spelled(
        self, address: AddressParts, rows: Ints, *, rooted: bool
    ) -> Iterator[tuple[AddressParts, Ints]]:
        """Yield the one spelling of an address at each row, with the rows that it holds for.

        An address outside the record, which is `rooted`, may leave out the slash.
        """
        absolute, steps = address
        holders = self.holders[rows]
        held = holders >= 0
        if len(outside := rows[~held]):
            yield (False, steps), outside
        if not held.any():
            return
        rows, holders = rows[held], holders[held]
        if not absolute:
            # The wire's record comes first: the address is one from the root only where no end agrees.
            free = self._reached(steps, rows) if rooted and _literal(steps) else np.zeros(len(rows), np.bool_)
            if len(plain := rows[~free]):
                yield (False, steps), plain
            rows, holders = rows[free], holders[free]
        for holder in np.unique(holders):  # pyright: ignore[reportUnknownMemberType]
            selected = rows[holders == holder]
            above = address_parts(Entry(self.nodes[int(holder)], _ARGUMENT), "holder")[1]
            if not absolute:
                own = self._reached((*above, *steps), selected)
                if own.any():
                    yield (False, steps), selected[own]
                if not len(selected := selected[~own]):
                    continue
            size = len(above)
            inside = len(steps) > size and _literal(steps[:size]) and overlaps(steps[:size], above)
            yield (False, steps[size:]) if inside else (True, steps), selected

    def _texts(self, address: AddressParts, rows: Ints, *, rooted: bool) -> dict[str, Ints]:
        found: dict[str, list[Ints]] = {}
        for spelling, selected in self.spelled(address, rows, rooted=rooted):
            found.setdefault(address_text(spelling), []).append(selected)
        return {
            text: parts[0] if len(parts) == 1 else np.sort(np.concatenate(parts))  # pyright: ignore[reportUnknownMemberType]
            for text, parts in found.items()
        }

    def paths(self, path: str, rows: Ints) -> dict[str, Ints]:
        """Return a path from outside the record as the tables hold it, with the rows for each spelling."""
        found = address_step("links", path)
        if found is None or found[1] != "holder" or not len(rows):
            return {path: rows}
        address = _parts(field_steps(path)[found[0]])
        if address is None:
            return {path: rows}
        spellings = self._texts(address, rows, rooted=True)
        return {_with_step(path, found[0], text): selected for text, selected in spellings.items()}

    def statements(self, path: str, statement: Entry, rows: Ints) -> Iterator[tuple[Entry, Ints]]:
        """Yield a map that a rule states as the tables hold it, with the rows for each spelling.

        Two keys that are one address agree like two statements of one value.
        """
        if _key_scope(value_position(field("links", path), statement)) != "holder":
            yield statement, rows
            return
        for names, selected in self._names(_addresses(statement), rows, rooted=True):
            yield renamed_entry(statement, names), selected

    def _names(
        self, keys: Mapping[str, AddressParts], rows: Ints, *, rooted: bool
    ) -> Iterator[tuple[dict[str, str], Ints]]:
        """Yield the one spelling of each key, with the rows that have it."""
        groups: dict[tuple[str, ...], list[Ints]] = {(): [rows]}
        for address in keys.values():
            split: dict[tuple[str, ...], list[Ints]] = {}
            for names, parts in groups.items():
                for part in parts:
                    for text, selected in self._texts(address, part, rooted=rooted).items():
                        split.setdefault((*names, text), []).append(selected)
            groups = split
        for names, parts in groups.items():
            joined = parts[0] if len(parts) == 1 else np.sort(np.concatenate(parts))  # pyright: ignore[reportUnknownMemberType]
            yield dict(zip(keys, names, strict=True)), joined

    def declared(self, name: str, column: ValueColumn) -> ValueColumn:
        """Return the maps that the records of the wires state, with their keys in the one spelling.

        The grammar has already done this for a record at the root, so only an absolute key is left.
        """
        if column.entries is None:
            return column
        codes, entries = column.entries
        position = field("links", name)
        affected = [
            code
            for code, entry in enumerate(entries)
            if isinstance(entry.value, dict)
            and any(key.startswith("/") for key in entry.value)
            and _key_scope(value_position(position, entry)) == "holder"
        ]
        if not affected:
            return column
        pool, new_codes = list(entries), codes.copy()
        values: list[RecordValue | None] = [
            column.value_at(row) if state == State.STATED else None for row, state in enumerate(column.state)
        ]
        for code in affected:
            for names, rows in self._names(
                _addresses(entries[code]), (codes == code).nonzero()[0], rooted=False
            ):
                new_codes[rows] = len(pool)
                pool.append(renamed_entry(entries[code], names))
                for row in rows.tolist():
                    values[row] = _renamed_value(cast(Mapping[str, RecordValue], values[row]), names)
        spelled = value_column(values, column.place)
        new_codes.setflags(write=False)
        return replace(column, codes=spelled.codes, pool=spelled.pool, entries=(new_codes, tuple(pool)))

    def by_name(self, value: Mapping[str, RecordValue], rows: Ints) -> Iterator[tuple[RecordValue, Ints]]:
        """Yield a map that holds its keys as they were written, with each key in the one spelling."""
        keys = {key: address for key in value if (address := _parts(key)) is not None}
        for names, selected in self._names(keys, rows, rooted=True):
            yield _renamed_value(value, names), selected

    def are_one(self, left: str, right: str, row: int, *, rooted: bool) -> bool:
        """Whether two keys of a map of this wire are spellings of one address."""
        keys = {key: address for key in (left, right) if (address := _parts(key)) is not None}
        ((names, _),) = self._names(keys, np.asarray([row], dtype=np.int64), rooted=rooted)
        return names.get(left, left) == names.get(right, right)

    def named(self, key: Entry, row: int) -> list[int]:
        """The node rows of the ends of one wire that an address names."""
        rows = np.asarray([row], dtype=np.int64)
        address = address_parts(key, "end of a link")
        if "$" in address_text(address):
            message = f"Fill in the variables of {key.value!r} first"
            raise Refused((Refusal("unbound-variable", message, (key.place,)),))
        ((spelling, _),) = self.spelled(address, rows, rooted=True)
        absolute, steps = spelling
        if not absolute and (holder := int(self.holders[row])) >= 0:
            steps = (*address_parts(Entry(self.nodes[holder], _ARGUMENT), "holder")[1], *steps)
        try:
            found = self.nodes.match(steps, replace(key, key_address=None, address=(True, steps)))
        except Refused as error:
            if any(issue.rule != "name-does-not-resolve" for issue in error.refusals):
                raise
            return []
        ends = dict.fromkeys((int(self.a[row]), int(self.b[row])))
        return [end for end in ends if (found == end).any()]

    def values(self, column: ValueColumn, rows: Ints) -> ValueColumn:
        """Return the maps of a column that holds its keys as they were written, with one spelling of each."""
        values: list[RecordValue | None] = [None] * len(column.codes)
        for code in np.unique(column.codes[rows]).tolist():  # pyright: ignore[reportUnknownMemberType]
            if code >= 0 and isinstance(value := column.pool[code], Mapping):
                for spelled, selected in self.by_name(value, rows[column.codes[rows] == code]):
                    for row in selected.tolist():
                        values[row] = spelled
        return value_column(values, column.place)

    def agreeing(
        self, column: ValueColumn, name: str, statement: Entry, value: Mapping[str, RecordValue], rows: Ints
    ) -> NDArray[np.bool_]:
        """Which of the rows already hold this map, in whatever spelling of its keys.

        A map that gives one end two values agrees with nothing and is refused.
        """
        keys = {key: address for key in value if (address := _parts(key)) is not None}
        clashes: dict[Refusal, None] = {}
        same = np.zeros(len(rows), dtype=np.bool_)
        for code in np.unique(column.codes[rows]).tolist():  # pyright: ignore[reportUnknownMemberType]
            if code < 0 or not isinstance(held := column.pool[code], Mapping):
                continue
            held_keys = {key: address for key in held if (address := _parts(key)) is not None}
            for names, selected in self._names(keys, rows[column.codes[rows] == code], rooted=True):
                clashes.update(dict.fromkeys(self._clashes(name, statement, value, names, selected)))
                wanted = _renamed_value(value, names)
                for held_names, part in self._names(held_keys, selected, rooted=True):
                    # A held map that gives one end two values is not equal to any other.
                    if _renamed_value(held, held_names) == wanted and _consistent(held, held_names):
                        same |= np.isin(rows, part)  # pyright: ignore[reportUnknownMemberType]
        if clashes:
            raise Refused(tuple(clashes))
        return same

    def _clashes(
        self,
        name: str,
        statement: Entry,
        value: Mapping[str, RecordValue],
        names: Mapping[str, str],
        rows: Ints,
    ) -> Iterator[Refusal]:
        """Refuse the keys of one map that are one end and have different values."""
        written: dict[str, str] = {}
        children = cast(dict[str, Entry], statement.value)
        for key, end in names.items():
            prior = written.setdefault(end, key)
            if value[prior] == value[key]:
                continue
            for holder in np.unique(self.holders[rows]).tolist():  # pyright: ignore[reportUnknownMemberType]
                inside = holder >= 0 and not end.startswith("/")
                label = f"{self.nodes[holder]}/{end}" if inside else end.removeprefix("/")
                yield Refusal(
                    "stated-twice",
                    f"Write just one {name} for sending end {label!r}",
                    (children[prior].place, children[key].place),
                    (label,),
                )


def _consistent(value: Mapping[str, RecordValue], names: Mapping[str, str]) -> bool:
    joined = cast(Mapping[str, RecordValue], _renamed_value(value, names))
    return all(joined[names.get(key, key)] == child for key, child in value.items())


def _addresses(statement: Entry) -> dict[str, AddressParts]:
    found: dict[str, AddressParts] = {}
    for key, child in cast(dict[str, Entry], statement.value).items():
        if (address := child.key_address or _parts(key)) is not None:
            found[key] = address
    return found


def renamed_entry(statement: Entry, names: Mapping[str, str]) -> Entry:
    if all(key == name for key, name in names.items()):
        return statement
    renamed: dict[str, Entry] = {}
    for key, child in cast(dict[str, Entry], statement.value).items():
        # The child keeps the address that was written, so that a message can show it.
        name = names.get(key, key)
        prior = renamed.get(name)
        renamed[name] = child if prior is None else compose(prior, child, (name,))
    return replace(statement, value=renamed)


def _renamed_value(value: Mapping[str, RecordValue], names: Mapping[str, str]) -> RecordValue:
    renamed: dict[str, RecordValue] = {}
    for key, child in value.items():
        name = names.get(key, key)
        prior = renamed.get(name)
        if isinstance(prior, Mapping) and isinstance(child, Mapping):
            child = {**cast(Mapping[str, RecordValue], prior), **cast(Mapping[str, RecordValue], child)}
        renamed[name] = child
    return renamed
