"""Columns for independent physical declarations and ordered lists of their names."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping, Set
from dataclasses import dataclass, replace
from itertools import islice
from math import isfinite
from typing import Any, cast

from ._grammar import address_parts, address_text, valid_name
from ._records import (
    JSON_YAML_UNSAFE,
    TYPED_MODEL_PREFIX,
    AddressParts,
    Entry,
    FrozenMap,
    Index,
    Place,
    RecordValue,
    Refusal,
    Refused,
    SegmentNames,
    producer_entry,
)
from ._schema import field, mapping

# Amortize the per-column metadata over a run of records.
_MIN_ROWS = 32
_PRIMARY = frozenset({"ends", "length", "attrs"})
_ROW = ""
Shape = tuple[str, ...]
Attribute = str | int | float | tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FlatRows(Entry):
    """A run of consecutive physical records with the same plain fields, held as columns.

    Each name is still an element of its own.
    """

    names: tuple[str, ...] = ()
    keys: Shape = ()
    first: tuple[str, ...] = ()
    second: tuple[str, ...] = ()
    lengths: tuple[int | float, ...] = ()
    attributes: tuple[dict[str, Attribute], ...] = ()
    columns: Mapping[str, tuple[int, ...]] | None = None
    absolute: Mapping[str, AddressParts] | None = None

    def __post_init__(self) -> None:
        Entry.__post_init__(self)
        plain = {id(attrs): attrs for attrs in self.attributes if type(attrs) is dict}
        if plain:
            frozen = {key: FrozenMap(attrs) for key, attrs in plain.items()}
            object.__setattr__(self, "attributes", tuple(frozen.get(id(a), a) for a in self.attributes))
        columns: Mapping[str, tuple[int, ...]] | None = self.columns
        absolute: Mapping[str, AddressParts] | None = self.absolute
        if columns is not None and not isinstance(columns, FrozenMap):
            object.__setattr__(self, "columns", FrozenMap(columns))
        if absolute is not None and not isinstance(absolute, FrozenMap):
            object.__setattr__(self, "absolute", FrozenMap(absolute))

    def records(self) -> Iterator[tuple[str, dict[str, Any]]]:
        for i, name in enumerate(self.names):
            body: dict[str, Any] = {}
            for key in self.keys:
                if key == "ends":
                    body[key] = [self.first[i], self.second[i]]
                elif key == "length":
                    body[key] = self.lengths[i]
                else:
                    body[key] = {
                        k: list(v) if isinstance(v, tuple) else v for k, v in self.attributes[i].items()
                    }
            yield name, body

    def mark(self, index: int, field: str) -> Place:
        path = (*self.place.key_path[:-1], self.names[index])
        if field:
            path = (*path, field)
        column = self.columns[field][index] if self.columns else 0
        return Place(self.place.source, self.place.line, column, path)


def _supported_fields() -> bool:
    """Whether the schema still gives these fields the types that the columns are written for."""
    length = field("physical", "length")
    ends = field("physical", "ends")
    segments = field("physical", "segments")
    attrs = field("physical", "attrs")
    return (
        length.get("type") == "number"
        and length.get("range") == {"min": 0}
        and attrs.get("con") == "Free"
        and attrs.get("use") == "Attrs"
        and ends.get("length") == 2
        and all(
            spec.get("con") == "Seq"
            and spec.get("order") == "kept"
            and mapping(spec["item"]).get("target") == "physical"
            and mapping(spec["item"]).get("takes") == "one"
            and mapping(spec["item"]).get("scope") == "holder"
            and mapping(spec["item"]).get("read_as") == "resolved"
            for spec in (ends, segments)
        )
    )


def _text(item: object) -> bool:
    return type(item) is str and item.isascii() and "$" not in item


def _number(item: object) -> bool:
    return type(item) is int or (type(item) is float and isfinite(item))


def _plain(record: dict[str, Any], singletons: Set[str]) -> bool:
    if not record:
        return True
    if not record.keys() <= _PRIMARY or any(type(key) is not str for key in record):
        return False
    if "length" in record:
        number = record["length"]
        if not _number(number) or number < 0:
            return False
    if "ends" in record:
        ends = record["ends"]
        if type(ends) is not list:
            return False
        pair = cast(list[object], ends)
        if len(pair) != 2 or not all(type(name) is str and name in singletons for name in pair):
            return False
    if "attrs" in record:
        attrs = record["attrs"]
        if type(attrs) is not dict:
            return False
        for key, value in cast(dict[str, Any], attrs).items():
            if not _text(key) or not key or "." in key:
                return False
            if type(value) is list:
                if not all(map(_text, cast(list[object], value))):
                    return False
            elif not (_text(value) or _number(value)):
                return False
    return True


def _attribute(value: Any) -> tuple[Attribute, str]:
    """Return the stored value and what tells it from an equal value of another spelling."""
    if type(value) is list:
        return tuple(cast(list[str], value)), ""
    return value, repr(value) if type(value) is float else type(value).__name__


def _rows(
    names: list[str], records: dict[str, Any], keys: Shape, site: Place, positions: Iterator[int] | None
) -> FlatRows:
    items = [records[name] for name in names]
    attrs: list[dict[str, Attribute]] = []
    # 1 equals 1.0 and 0.0 equals -0.0, so the key of a number holds more than its value.
    pool: dict[tuple[tuple[str, Attribute, str], ...], dict[str, Attribute]] = {}
    if "attrs" in keys:
        for record in items:
            values = tuple((k, *_attribute(v)) for k, v in record["attrs"].items())
            shared = pool.get(values)
            if shared is None:
                shared = pool[values] = {k: v for k, v, _ in values}
            attrs.append(shared)
    columns = None
    if positions is not None:
        marks: dict[str, list[int]] = {_ROW: []}
        for record in items:
            marks[_ROW].append(next(positions))
            for key in keys:
                marks.setdefault(key, []).append(next(positions))
                if key == "ends":
                    marks.setdefault("a", []).append(next(positions))
                    marks.setdefault("b", []).append(next(positions))
                elif key == "attrs":
                    for v in record[key].values():
                        marks.setdefault("children", []).append(next(positions))
                        if isinstance(v, list):
                            for _ in cast(list[object], v):
                                next(positions)
        columns = {key: tuple(value) for key, value in marks.items()}
        site = replace(site, line=1, column=columns[_ROW][0])
    # The walk over the schema reads the ends of the first record for the whole run. The ends of all
    # records are in the two columns.
    body: dict[str, Entry] = {}
    if "ends" in keys:
        pair_place = Place(
            site.source, site.line, columns["ends"][0] if columns else 0, (*site.key_path, "ends")
        )
        children = tuple(
            Entry(
                text,
                Place(
                    site.source,
                    site.line,
                    columns["ab"[i]][0] if columns else 0,
                    (*pair_place.key_path, Index(i)),
                ),
            )
            for i, text in enumerate(items[0]["ends"])
        )
        body["ends"] = Entry(children, pair_place)
    return FlatRows(
        body,
        site,
        names=tuple(names),
        keys=keys,
        first=tuple(row["ends"][0] for row in items) if "ends" in keys else (),
        second=tuple(row["ends"][1] for row in items) if "ends" in keys else (),
        lengths=tuple(row["length"] for row in items) if "length" in keys else (),
        attributes=tuple(attrs),
        columns=columns,
    )


def _port_addresses(rows: object, parent: Place) -> dict[str, AddressParts] | None:
    """Parse the absolute ends of held lines once. They are looked up from the root, whatever the holder."""
    if type(rows) is not dict:
        return None
    records = cast(dict[str, Any], rows)
    if len(records) < _MIN_ROWS:
        return None
    parsed: dict[str, AddressParts] = {}
    shape = tuple(next(iter(records.values()))) if type(next(iter(records.values()))) is dict else ()
    if "ends" not in shape:
        return None
    pair: tuple[str, ...] | None = None
    for name, row in records.items():
        if (
            type(name) is not str
            or not name.isascii()
            or not valid_name(name)
            or type(row) is not dict
            or tuple(cast(dict[str, Any], row)) != shape
        ):
            return None
        record = cast(dict[str, Any], row)
        ends = record["ends"]
        if type(ends) not in (tuple, list) or len(ends) != 2:
            return None
        for address in ends:
            if (
                type(address) is not str
                or not address.isascii()
                or not address.startswith("/")
                or "$" in address
            ):
                return None
            if address not in parsed:
                try:
                    parts = address_parts(Entry(address, parent), "end")
                except Refused:
                    return None
                if (
                    address_text(parts) != address
                    or any(step in {"*", "**"} for step, _ in parts[1])
                    or parts[1][0][0] == parent.key_path[-1]
                ):
                    return None
                parsed[address] = parts
        if pair is None:
            pair = tuple(ends)
        elif pair != tuple(ends):
            return None
        if not _plain(record, parsed.keys()):
            return None
    return parsed


def _physical(
    records: dict[str, Any],
    site: Place,
    issues: list[Refusal],
    positions: Iterator[int] | None,
    parents: set[int],
) -> Entry:
    singletons = {
        name
        for name, row in records.items()
        if type(row) is dict and "count" not in row and "params" not in row
    }
    eligible = {name for name, row in records.items() if name in singletons and _plain(row, singletons)}
    # A place with no ends of its own supplies the same address with or without attributes.
    places = {name for name in eligible if records[name].keys() <= {"attrs"}}
    result: dict[str, Entry] = {}
    run: list[str] = []
    shape: Shape = ()

    def flush() -> None:
        if len(run) >= _MIN_ROWS:
            start = Place(site.source, key_path=(*site.key_path, run[0]))
            result[run[0]] = _rows(run, records, shape, start, positions)
        else:
            for name in run:
                location = Place(site.source, key_path=(*site.key_path, name))
                result[name] = producer_entry(records[name], location, issues, parents, positions=positions)
        run.clear()

    for name, row in records.items():
        if name in eligible and all(target in places for target in row.get("ends", ())):
            keys = tuple(row)
            if keys != shape:
                flush()
                shape = keys
            run.append(name)
            continue
        flush()
        place = Place(site.source, key_path=(*site.key_path, name))
        fields = cast(dict[str, Any], row) if type(row) is dict else {}
        segments = fields.get("segments", ())
        simple = not fields.keys() & {"expand", "blueprint", "count", "params"} and all(
            type(key) is str and key.isascii() and "." not in key for key in fields
        )
        chain = (
            simple
            and type(segments) in (list, tuple)
            and len(segments) >= _MIN_ROWS
            and all(type(part) is str and part in eligible and "ends" in records[part] for part in segments)
        )
        ends = fields.get("ends", ())
        ports = (
            _port_addresses(fields.get("physical"), place)
            if simple
            and (chain or "segments" not in fields)
            and type(ends) in (list, tuple)
            and all(type(end) is str for end in ends)
            else None
        )
        if chain or ports is not None:
            if positions is not None:
                place = replace(place, line=1, column=next(positions))
            children: dict[str, Entry] = {}
            for key, item in fields.items():
                child = Place(site.source, key_path=(*place.key_path, key))
                if key == "physical" and ports is not None:
                    if positions is not None:
                        child = replace(child, line=1, column=next(positions))
                    names = list(item)
                    start = Place(site.source, key_path=(*child.key_path, names[0]))
                    batch = _rows(names, item, tuple(item[names[0]]), start, positions)
                    children[key] = Entry({names[0]: replace(batch, absolute=ports)}, child)
                elif key == "segments":
                    if positions is not None:
                        child = replace(child, line=1, column=next(positions))
                    columns = tuple(islice(positions, len(segments))) if positions is not None else ()
                    children[key] = SegmentNames((), child, names=tuple(segments), columns=columns)
                else:
                    try:
                        children[key] = producer_entry(
                            item, child, issues, parents | {id(fields)}, positions=positions
                        )
                    except Refused as error:
                        issues.extend(error.refusals)
            result[name] = Entry(children, place)
        else:
            try:
                result[name] = producer_entry(cast(object, row), place, issues, parents, positions=positions)
            except Refused as error:
                issues.extend(error.refusals)
    flush()
    return Entry(result, site)


def _variable_shape(records: dict[str, Any]) -> bool:
    # Rows may move when a computed family or a blueprint supplies members.
    # Inspect only physical child collections, not arbitrary attributes.
    pending = [records]
    seen: set[int] = set()
    while pending:
        members = pending.pop()
        if id(members) in seen:
            return True
        seen.add(id(members))
        for row in members.values():
            if type(row) is not dict:
                continue
            if "expand" in row or "blueprint" in row:
                return True
            nested = cast(dict[str, Any], row).get("physical")
            if type(nested) is dict:
                pending.append(cast(dict[str, Any], nested))
    return False


def model_entry(
    data: object, place: Place, issues: list[Refusal], positions: Iterator[int] | None = None
) -> Entry:
    """Read a producer's model and hold long runs of plain physical records as columns.

    Only a document without named values, whose physical addresses do not depend on rules or computed
    families, is read this way. Any other is read record by record.
    """
    if type(data) is dict:
        document = cast(dict[str, Any], data)
        section = document.get("physical")
        if (
            type(section) is dict
            and len(cast(dict[str, Any], section)) >= _MIN_ROWS
            and "vars" not in document
            and _supported_fields()
            and not _variable_shape(cast(dict[str, Any], section))
            and all(type(k) is str and k.isascii() for k in document)
            and all(type(k) is str and k.isascii() and valid_name(k) for k in cast(dict[str, Any], section))
            and type(document.get("rules", ())) in (list, tuple)
            and all(type(r) is dict and "physical" not in r for r in document.get("rules", ()))
        ):
            if positions is not None:
                place = replace(place, line=1, column=next(positions))
            body: dict[str, Entry] = {}
            for name, item in document.items():
                child = Place(place.source, key_path=(name,))
                try:
                    if name == "physical":
                        if positions is not None:
                            child = replace(child, line=1, column=next(positions))
                        body[name] = _physical(item, child, issues, positions, {id(document), id(item)})
                    else:
                        body[name] = producer_entry(item, child, issues, {id(document)}, positions=positions)
                except Refused as error:
                    issues.extend(error.refusals)
            return Entry(body, place)
    return producer_entry(cast(object, data), place, issues, positions=positions)


def records(entry: Entry, producer: object) -> RecordValue:
    """Return the plain values of a model entry, taking the records of a run from the producer's own maps.

    A run admits only built-in maps, lists and scalars. The caller serializes the result before it returns and
    keeps no reference to the producer.
    """
    from ._records import plain_value

    if (
        type(producer) is not dict
        or not isinstance(entry.value, dict)
        or not (physical := entry.value.get("physical"))
        or not isinstance(physical.value, dict)
    ):
        return plain_value(entry)
    source = cast(dict[str, Any], producer)["physical"]
    result: dict[str, RecordValue] = {}
    for key, value in entry.value.items():
        if value is not physical:
            result[key] = plain_value(value)
            continue
        members: dict[str, RecordValue] = {}
        for name, record in physical.value.items():
            if isinstance(record, FlatRows):
                for member in record.names:
                    members[member] = source[member]
            else:
                body = plain_value(record)
                if (
                    isinstance(record.value, dict)
                    and (inside := record.value.get("physical")) is not None
                    and isinstance(inside.value, dict)
                ):
                    for child in inside.value.values():
                        if isinstance(child, FlatRows):
                            cast(dict[str, RecordValue], body)["physical"] = source[name]["physical"]
                members[name] = body
        result[key] = members
    return result


# Track value starts in single-line JSON. A string immediately
# followed by a colon is a key and does not receive its own place.
_TOKENS = re.compile(r'"[^"]*"(:)?|[\[{]|[-.0-9+eE]+|true|false|null')
_ESCAPED_TOKENS = re.compile(r'"(?:[^"\\]++|\\.)*"(:)?|[\[{]|[-.0-9+eE]+|true|false|null')
_SURROGATE = re.compile(r"\\u[dD][89a-fA-F][0-9a-fA-F]{2}")


def _object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    # Libyaml admits at most 1024 characters including both quotes in a
    # simple key. It also owns diagnostics for duplicate keys.
    if len(result) != len(pairs) or any(len(k) > 1022 for k in result):
        raise ValueError
    return result


def _decimal(token: str) -> float:
    # Plain floats common to JSON and YAML have a point and a signed exponent.
    if "." not in token or ("e" in token.lower() and not re.search("[eE][+-]", token)):
        raise ValueError
    return float(token)


def json_entry(data: bytes, source: str, issues: list[Refusal]) -> Entry | None:
    if len(data) < 65536 or not data.startswith(b'{"') or data.startswith(TYPED_MODEL_PREFIX):
        return None
    try:
        text = data.removesuffix(b"\n").decode("utf-8")
        if any(token in text for token in ("\n", "\r", "\t", "NaN", "Infinity")) or re.search(r'" +:', text):
            return None
        escaped = "\\" in text
        if (not text.isascii() or "\x7f" in text) and JSON_YAML_UNSAFE.search(text):
            return None
        if escaped and _SURROGATE.search(text):
            return None
        values = json.loads(text, object_pairs_hook=_object, parse_float=_decimal)
    except (ValueError, RecursionError):
        return None
    if escaped:
        tokens = list(_ESCAPED_TOKENS.finditer(text))
        if any(token[1] and token.end() - token.start() > 1025 for token in tokens):
            return None
    else:
        tokens = _TOKENS.finditer(text)
    positions = (m.start() + 1 for m in tokens if m[1] is None)
    return model_entry(values, Place(source), issues, positions)
