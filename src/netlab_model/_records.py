"""Read ordinary declarations with their written places."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from enum import Enum
from fractions import Fraction
from functools import cache
from math import isfinite
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Never, Self, TypeAlias, TypeVar, cast

import numpy as np
import yaml
from yaml import dump
from yaml.error import Mark, MarkedYAMLError, YAMLError
from yaml.events import (
    AliasEvent,
    DocumentEndEvent,
    DocumentStartEvent,
    Event,
    MappingEndEvent,
    MappingStartEvent,
    ScalarEvent,
    SequenceEndEvent,
    SequenceStartEvent,
    StreamEndEvent,
    StreamStartEvent,
)
from yaml.nodes import ScalarNode
from yaml.reader import ReaderError
from yaml.representer import SafeRepresenter

from ._field_rules import Agreement, free_condition_leaf
from ._integer_text import decimal_integer, decimal_text, model_number, number_repr
from ._schema import NESTING, binding_source, names

if TYPE_CHECKING:
    from ._order import Access

CONDITION_OPERATORS = frozenset({"not", "exists", "contains", "<", "<=", ">", ">="})
_NESTING_LIMIT = cast(int, NESTING["limit"])
_NESTING_REFUSAL = cast(str, NESTING["refusal"])

Number = int | float | Fraction
Scalar: TypeAlias = str | int | float | bool
RecordValue: TypeAlias = Scalar | Fraction | Mapping[str, "RecordValue"] | Sequence["RecordValue"]
# A value read from YAML: a map key is text or a number, as it was written.
DocumentValue: TypeAlias = Scalar | Mapping[str | int | float, "DocumentValue"] | Sequence["DocumentValue"]

_TYPED_MODEL = "netlab-model/compact-1"
TYPED_MODEL_PREFIX = f'{{"{_TYPED_MODEL}":'.encode()
JSON_YAML_UNSAFE = re.compile(r"[\x7f-\x9f\u2028\u2029\ufffe\uffff]")
_JSON_EXPONENT = re.compile(r'"(?:[^"\\]|\\.)*"|(?<![.0-9])(-?\d+)(e[+-]\d+)')


def _escape_yaml_unsafe_json(text: str) -> str:
    if text.isascii() and "\x7f" not in text:
        return text
    return JSON_YAML_UNSAFE.sub(lambda match: f"\\u{ord(match[0]):04x}", text)


def _needs_typed_json(value: DocumentValue) -> bool:
    if isinstance(value, Mapping):
        return any(
            not isinstance(key, str)
            or (len(key) > 170 and len(_escape_yaml_unsafe_json(json.dumps(key, ensure_ascii=False))) > 1024)
            for key in value
        ) or any(_needs_typed_json(item) for item in value.values())
    if isinstance(value, list):
        return any(_needs_typed_json(item) for item in value)
    return type(value) is int and value.bit_length() >= 1900


def _typed_json(value: DocumentValue) -> object:
    if isinstance(value, Mapping):
        return {"map": [[_typed_json(key), _typed_json(item)] for key, item in value.items()]}
    if isinstance(value, list):
        return [_typed_json(item) for item in value]
    if type(value) is int and value.bit_length() >= 1900:
        return {"int": decimal_text(value)}
    return value


def write_compact_model(value: DocumentValue) -> str:
    typed = _needs_typed_json(value)
    encoded = {_TYPED_MODEL: _typed_json(value)} if typed else value
    return _json_text(encoded, typed)


def _json_text(encoded: object, typed: bool) -> str:
    text = json.dumps(encoded, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if not typed and ("e-" in text or "e+" in text):
        # A plain exponent needs a decimal point to denote a number in YAML too.
        text = _JSON_EXPONENT.sub(
            lambda match: match[0] if match[1] is None else f"{match[1]}.0{match[2]}", text
        )
    return _escape_yaml_unsafe_json(text)


@dataclass(frozen=True, slots=True)
class _Section:
    key: bytes
    needs_types: bool
    typed: bool = False
    text: str = ""


class CompactSections:
    """Retain one snapshot of each section for the duration of a recipe."""

    def __init__(self) -> None:
        self.previous: dict[str, _Section] = {}

    def write(self, document: dict[str, DocumentValue]) -> str:
        from ._canonical import pack_value

        # The model supplies plain, owned values. This key compares them by
        # type, float bits and iteration order, without retaining caller data.
        previous = self.previous
        current: dict[str, _Section] = {}
        for name, value in document.items():
            key = pack_value(value)
            old = previous.get(name)
            if old is not None and old.key == key:
                current[name] = old
            else:
                current[name] = _Section(key, _needs_typed_json({name: value}))

        # A non-text key anywhere changes the representation of every map.
        typed = any(part.needs_types for part in current.values())
        for name, part in current.items():
            if not part.text or typed != part.typed:
                value = document[name]
                if typed:
                    text = _json_text([name, _typed_json(value)], True)
                else:
                    text = _json_text({name: value}, False)[1:-1]
                current[name] = replace(part, typed=typed, text=text)
        self.previous = current
        body = ",".join(part.text for part in current.values())
        if typed:
            return TYPED_MODEL_PREFIX.decode() + '{"map":[' + body + "]}}"
        return "{" + body + "}"


def _json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key in compact model JSON")
    return result


def _typed_value(value: object, depth: int) -> DocumentValue:
    if depth > _NESTING_LIMIT:
        raise ValueError("compact model is nested too deeply")
    if isinstance(value, dict):
        node = cast(dict[str, object], value)
        if (
            node.keys() == {"int"}
            and isinstance(text := node["int"], str)
            and re.fullmatch(r"-?\d+", text, re.ASCII)
        ):
            return decimal_integer(text)
        if node.keys() != {"map"} or not isinstance(entries := node["map"], list):
            raise ValueError("invalid map in compact model JSON")
        result: dict[str | int | float, DocumentValue] = {}
        for pair in cast(list[object], entries):
            if not isinstance(pair, list) or len(cast(list[object], pair)) != 2:
                raise ValueError("invalid map entry in compact model JSON")
            key, child = cast(list[object], pair)
            key = _typed_value(key, depth + 1)
            if not isinstance(key, (str, int, float)) or isinstance(key, bool) or key in result:
                raise ValueError("invalid or duplicate map key in compact model JSON")
            result[key] = _typed_value(child, depth + 1)
        return result
    if isinstance(value, list):
        return [_typed_value(item, depth + 1) for item in cast(list[object], value)]
    if (
        type(value) is str
        or type(value) is bool
        or type(value) is int
        or (type(value) is float and isfinite(value))
    ):
        return value
    raise ValueError("invalid scalar in compact model JSON")


@dataclass(frozen=True, slots=True)
class CountingForm:
    ordinal: int | str | None
    size: int
    cyclic: bool
    count_limit: int | None = None

    def number_at(self, member: int) -> int:
        offset = member - 1
        return 1 + (offset % self.size if self.cyclic else offset // self.size)

    def coordinates(self, count: int) -> range:
        ordinal = self.ordinal
        if not isinstance(ordinal, int):
            return range(1, count + 1)
        if self.cyclic:
            return range(ordinal, count + 1, self.size)
        start = (ordinal - 1) * self.size + 1
        return range(start, start + self.size)


IndexTerm = str | int | tuple[int, int] | CountingForm
StepIndex = int | tuple[IndexTerm, ...] | None
AddressParts = tuple[bool, tuple[tuple[str, StepIndex], ...]]


@dataclass(frozen=True, slots=True)
class Index:
    """A step of a key path into a list, with a position from 0."""

    position: int


KeyPath = tuple[str | int | float | Index, ...]

_YAML_TEXT = re.compile(r"(?i:yes|no|on|off|true|false|null|~|[+-]?\.(?:inf|nan))$")
_YAML_NUMBER_OR_DATE = re.compile(r"[+-]?(?:[0-9]|\.[0-9])")


@dataclass(frozen=True, slots=True)
class Place:
    """Where something is written: a file with line and column, or the key path in a map."""

    source: str
    line: int = 0
    column: int = 0
    key_path: KeyPath = ()

    def __str__(self) -> str:
        if self.line:
            return f"{self.source}:{self.line}:{self.column}"
        parts = [self.source]
        for step in self.key_path:
            if isinstance(step, Index):
                parts.append(f"[{step.position}]")
            elif isinstance(step, str) and (
                _YAML_TEXT.fullmatch(step) or _YAML_NUMBER_OR_DATE.match(step) or "/" in step
            ):
                parts.append(repr(step))
            else:
                parts.append(decimal_text(step) if type(step) is int else str(step))
        return "/".join(parts)


@dataclass(frozen=True, slots=True)
class RefusalOwner:
    kind: str
    declaration: tuple[str, ...] | None = None
    relation: tuple[int, int] | None = None
    reference: Access | None = None


@dataclass(frozen=True, slots=True)
class Refusal:
    """One fault: its rule, a message, the places and the elements involved."""

    rule: str
    message: str
    places: tuple[Place, ...] = ()
    elements: tuple[str, ...] = ()
    missing_rule: str | None = None
    owner: RefusalOwner | None = field(default=None, kw_only=True, compare=False, repr=False)
    args: Mapping[str, str] = field(default_factory=dict[str, str], kw_only=True, hash=False)
    """Named details of a refusal, such as a field name and its suggested spelling."""
    with_vars: tuple[str, ...] = field(default=(), kw_only=True, compare=False, repr=False)

    def __str__(self) -> str:
        suffix = ", ".join(map(str, self.places))
        return f"{self.message} ({suffix})" if suffix else self.message


@dataclass
class RefusalContext:
    """What gate evidence reads from a refusal beside its records. It lives on the exception only.

    No slots: a refusal pickles with protocol 0 to cross a worker, and keeps this with it.
    """

    # Message text that names source files, and the same text naming their statements by key path.
    portable: dict[str, str] = field(default_factory=dict[str, str])
    # The source and key path of a results declaration, and the address of the table read from it.
    tables: dict[tuple[str, KeyPath], str] = field(default_factory=dict[tuple[str, KeyPath], str])
    # The question `ask` was asked and whether it was given a base; None outside `ask`.
    origin: tuple[str, bool] | None = None


class Refused(ValueError):
    """A model, reference or requested operation failed a check."""

    def __init__(self, refusals: Sequence[Refusal]) -> None:
        self.refusals = tuple(refusals)
        self.context = RefusalContext()
        super().__init__("\n".join(map(str, self.refusals)))

    def __reduce__(self) -> tuple[type[Self], tuple[object, ...], dict[str, object]]:
        return type(self), (self.refusals,), self.__dict__


def relation_refusals(
    error: Refused,
    kind: str,
    population: object,
    statement: Entry | None,
    *,
    reference: Access | None = None,
) -> Iterator[Refusal]:
    owner = (
        RefusalOwner(kind, relation=(id(population), id(statement)), reference=reference)
        if statement is not None
        else None
    )
    for issue in error.refusals:
        yield replace(issue, owner=owner) if owner is not None else issue


class MissingInput(ValueError):
    """The caller did not pass all the inputs that the call needs."""

    def __init__(self, names: Sequence[str]) -> None:
        self.names = tuple(names)
        super().__init__(", ".join(self.names))

    def __reduce__(self) -> tuple[type[Self], tuple[tuple[str, ...]], dict[str, object]]:
        return type(self), (self.names,), self.__dict__


class FilePlaces(tuple[Place, ...]):
    """Coordinates that locate a problem without attributing it to a variable read."""

    __slots__ = ()


class KeyPlaces(tuple[Place, ...]):
    """Places of the keys of a map that are at fault, each at the value of its key."""

    __slots__ = ()


def file_places(places: Iterable[Place]) -> FilePlaces:
    """Keep distinct source coordinates, not producer key paths."""
    return FilePlaces(dict.fromkeys(place for place in places if place.line > 0))


def refuse(
    rule: str,
    message: str,
    *places: Place,
    elements: tuple[str, ...] = (),
    missing_rule: str | None = None,
    file_context: Iterable[Place] | None = None,
) -> Refused:
    if file_context is not None:
        places = file_places(file_context)
    return Refused((Refusal(rule, message, places, elements, missing_rule),))


def _too_deep(place: Place) -> Refused:
    return refuse(
        _NESTING_REFUSAL,
        f"a value nests deeper than {_NESTING_LIMIT} levels below the document; write it with fewer levels",
        place,
    )


def place_order(
    place: Place,
    source_ids: Mapping[str, int],
) -> tuple[int, int, int, tuple[tuple[int, int | float | str], ...]]:
    path = tuple(
        (2, step.position) if isinstance(step, Index) else (1, step) if isinstance(step, str) else (0, step)
        for step in place.key_path
    )
    return source_ids[place.source], place.line, place.column, path


def _one_per_fault(refusals: Iterable[Refusal]) -> Iterator[Refusal]:
    """Join refusals with one message and one set of places, as many links give that read one statement."""
    faults: dict[object, list[Refusal]] = {}
    for issue in refusals:
        faults.setdefault((issue.rule, issue.message, issue.places, issue.missing_rule), []).append(issue)
    for alike in faults.values():
        first = alike[0]
        if all(issue.elements == first.elements for issue in alike):
            yield first
        else:
            elements = dict.fromkeys(name for issue in alike for name in issue.elements)
            yield replace(first, elements=tuple(elements))


def ordered_refusals(refusals: Sequence[Refusal], sources: Sequence[str]) -> tuple[Refusal, ...]:
    """Give each fault once, in the order of the places."""
    source_ids = {source: i for i, source in enumerate(sources)}
    parents: dict[tuple[str, KeyPath], int] = {}

    @cache
    def order(place: Place) -> tuple[int, int, int, tuple[tuple[int, int | float | str], ...]]:
        return place_order(place, source_ids)

    def sorted_report(report: Refusal) -> Refusal:
        places = tuple(sorted(report.places, key=order))
        return replace(report, places=FilePlaces(places) if isinstance(report.places, FilePlaces) else places)

    def sibling_order(place: Place) -> tuple[int, tuple[tuple[int, int | float | str], ...]]:
        # Break ties between sibling fields without changing the order of their parents.
        parent = parents.setdefault((place.source, place.key_path[:-1]), len(parents))
        return parent, order(place)[3][-1:]

    return tuple(
        sorted(
            map(sorted_report, _one_per_fault(refusals)),
            key=lambda r: (
                (source_ids[r.places[0].source], r.places[0].line, r.places[0].column) if r.places else (),
                r.rule,
                tuple(map(order, r.places[1:])),
                r.message,
                sibling_order(r.places[0]) if r.places else (),
            ),
        )
    )


_Key = TypeVar("_Key")
_Value = TypeVar("_Value")


def _read_only(*_: object, **__: object) -> Never:
    raise TypeError("a model record is read-only")


class FrozenMap(dict[_Key, _Value]):
    """Keep record maps compatible with the declaration reader and archive."""

    __slots__ = ()

    def __new__(cls, data: Mapping[_Key, _Value]) -> Self:
        result = super().__new__(cls)
        super(FrozenMap, result).update(data)
        return result

    def __init__(self, data: Mapping[_Key, _Value]) -> None:
        pass

    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = __ior__ = _read_only

    def __reduce__(self) -> tuple[type[Self], tuple[dict[_Key, _Value]]]:
        return type(self), (dict(self),)


@dataclass(frozen=True, slots=True)
class Entry:
    value: Scalar | dict[str, Entry] | tuple[Entry, ...]
    place: Place
    address: AddressParts | None = None
    ends: bool = False
    others: tuple[Entry, ...] = ()
    agreement: Agreement | None = None
    suppliers: tuple[Place, ...] = field(default=(), kw_only=True)
    alternative: str | None = field(default=None, kw_only=True)
    key_address: AddressParts | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        if type(self.value) is dict:
            object.__setattr__(self, "value", FrozenMap(self.value))


@dataclass(frozen=True, slots=True)
class SegmentNames(Entry):
    """A sequence of known, unqualified physical roots, in written order."""

    names: tuple[str, ...] = ()
    columns: tuple[int, ...] = ()

    def item_place(self, i: int) -> Place:
        p = self.place
        return Place(p.source, p.line, self.columns[i] if self.columns else 0, (*p.key_path, Index(i)))


_MEMBER_FIELDS: ContextVar[dict[tuple[Place, Place], tuple[str, str | None]] | None] = ContextVar(
    "_MEMBER_FIELDS", default=None
)


@contextmanager
def member_agreement_scope() -> Generator[None]:
    token = _MEMBER_FIELDS.set({})
    try:
        yield
    finally:
        _MEMBER_FIELDS.reset(token)


def mark_member_agreement(family: Entry, member: Entry, field: str, blueprint: str | None) -> None:
    if (comparisons := _MEMBER_FIELDS.get()) is not None:
        for parent in (family, *family.others):
            for keyed in (member, *member.others):
                comparisons[parent.place, keyed.place] = field, blueprint


def _member_agreement(left: Place, right: Place) -> tuple[str, str | None] | None:
    comparisons = _MEMBER_FIELDS.get()
    return None if comparisons is None else comparisons.get((left, right)) or comparisons.get((right, left))


def member_agreement_message(message: str, left: Place, right: Place) -> str:
    if agreement := _member_agreement(left, right):
        name, blueprint = agreement
        message += (
            f"; a member may not state its family's {name} differently: "
            "write it on the family, or split the family"
        )
        if blueprint is not None:
            message += (
                f"; or give the family's value as `{blueprint}`'s parameter default "
                "and the member its own `params`"
            )
    return message


def component_agreement_advice(field: str, member: str | None, places: Sequence[Place]) -> str:
    if len(places) == 2 and (agreement := _member_agreement(places[0], places[1])):
        if agreement[1] is not None:
            return "."
    for place in places:
        path = place.key_path
        if member is not None and len(path) >= 2 and path[0] == "blueprints":
            return (
                ". A member changes its blueprint's value through a parameter: "
                f"move `{field}` from `{path[1]}`'s body to its `params` "
                f"and give {member!r} its own `params`."
            )
    return ". Name the same component in both statements."


@dataclass(frozen=True, slots=True)
class ParameterCrossing:
    place: Place
    alternatives: tuple[StepIndex, ...]
    index: StepIndex


@dataclass(frozen=True, slots=True)
class CrossedParameterOverlay(Entry):
    """A write by member key that carries the indices of a blueprint parameter.

    They are checked when the members of the family are known.
    """

    crossings: tuple[ParameterCrossing, ...] = field(kw_only=True)
    optional: bool = field(default=True, kw_only=True)

    @classmethod
    def mandatory(cls, entry: Entry, crossings: tuple[ParameterCrossing, ...]) -> CrossedParameterOverlay:
        return cls(
            entry.value,
            entry.place,
            address=entry.address,
            ends=entry.ends,
            others=entry.others,
            agreement=entry.agreement,
            suppliers=entry.suppliers,
            alternative=entry.alternative,
            crossings=crossings,
            optional=False,
        )


# The entry as written, by the identity of its place. A producer that writes a dotted key can give
# equal places to different entries, so their values do not tell them apart.
authored_values: ContextVar[dict[int, Entry] | None] = ContextVar("authored_values", default=None)


def remember_authored(entry: Entry) -> None:
    if (authored := authored_values.get()) is not None:
        authored.setdefault(id(entry.place), entry)


def authored_entry(entry: Entry, originals: Mapping[int, Entry]) -> Entry:
    return originals.get(id(entry.place), entry)


def fields(entry: Entry, label: str) -> dict[str, Entry]:
    if not isinstance(entry.value, dict):
        raise refuse("type", f"{label} must be a map", entry.place)
    return entry.value


def text_key(key: object, place: Place) -> str:
    if isinstance(key, str):
        return key
    missing = "a key that is not text where a name is due"
    raise refuse("invalid-name", f"{missing}: {number_repr(key)}. Quote the key", place, missing_rule=missing)


def text_map(entry: Entry, label: str) -> dict[str, Entry]:
    body = fields(entry, label)
    for key, child in body.items():
        text_key(key, child.place)
    return body


def text_tree(entry: Entry) -> None:
    if isinstance(entry.value, dict):
        for child in text_map(entry, "map").values():
            text_tree(child)
    elif isinstance(entry.value, tuple):
        for child in entry.value:
            text_tree(child)


def match_paths(
    entry: Entry, prefix: tuple[str, ...] = (), *, kind: str = ""
) -> Iterator[tuple[tuple[str, ...], Entry]]:
    if isinstance(entry.value, tuple):
        for branch in entry.value:
            yield from match_paths(branch, prefix, kind=kind)
        return
    for name, operand in text_map(entry, "match").items():
        path = (*prefix, name)
        if (
            isinstance(operand.value, dict)
            and operand.value
            and not operand.value.keys() & CONDITION_OPERATORS
            and not free_condition_leaf(kind, ".".join(path))
        ):
            yield from match_paths(operand, path, kind=kind)
        else:
            yield path, operand


def match_leaves(entry: Entry, *, kind: str = "") -> Iterator[tuple[str, Entry]]:
    for path, operand in match_paths(entry, kind=kind):
        yield ".".join(path), operand


_SURROGATE = re.compile(r"[\ud800-\udfff]")
_SURROGATE_ESCAPE = re.compile(r"(?:u|U0000)[dD][89a-fA-F][0-9a-fA-F]{2}")
_LINE_BREAKS = ("\r", "\n", "\x85", "\u2028", "\u2029")
SURROGATE_TEXT = "text must contain Unicode scalar values, not surrogate code points"


def _producer_text(value: str, place: Place) -> str:
    text = str.__str__(value)
    if has_surrogate(text):
        raise refuse("type", SURROGATE_TEXT, place)
    return text


def has_surrogate(text: str) -> bool:
    return not text.isascii() and _SURROGATE.search(text) is not None


def _plain_scalar(
    value: object,
    place: Place,
    *,
    nullable: Callable[[Place], bool] | None = None,
) -> Scalar:
    if value is None:
        if nullable is not None and nullable(place):
            # Result diagnostics preserve nulls. Model declarations still refuse them.
            return cast(Scalar, None)
        raise refuse("null", "null states nothing: leave the key out", place)
    if isinstance(value, Enum):
        if isinstance(value, str):
            return _producer_text(value, place)
        if isinstance(value, int):
            return int.__int__(value)
    if type(value) is str or isinstance(value, np.str_):
        return _producer_text(value, place)
    if type(value) is bool or isinstance(value, np.bool_):
        return bool(cast(object, value))
    if type(value) is int:
        return value
    if isinstance(value, (np.signedinteger, np.unsignedinteger)) and not isinstance(value, np.timedelta64):
        return int(cast(np.integer[Any], value))
    if isinstance(value, np.floating):
        scalar = cast(np.floating[Any], value)
        number = float(scalar)
        if isfinite(number) and type(scalar)(number) != scalar:
            raise refuse("range", "the number cannot be represented exactly as binary64", place)
        value = number
    if type(value) is float and isfinite(value):
        return value
    raise refuse(
        "missing-rule",
        "expected text, a boolean or a finite number",
        place,
        missing_rule="a scalar other than text, a boolean or a finite number",
    )


def _text_place(source: str, prefix: str) -> Place:
    lines = re.split(r"\r\n|[\n\r\x85\u2028\u2029]", prefix)
    return Place(source, len(lines), len(lines[-1]) + 1)


def _marked_place(source: str, mark: Mark, data: str, path: KeyPath = ()) -> Place:
    if mark.column == 0 and mark.index == len(data) and data and not data.endswith(_LINE_BREAKS):
        return replace(_text_place(source, data), key_path=path)
    return Place(source, mark.line + 1, mark.column + 1, path)


_PLAIN_BOOLEAN = {"true", "false"}
# The numbers of the YAML 1.2 core schema; any other spelling is text in YAML 1.2.
_YAML12_NUMBER = re.compile(
    r"[+-]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][+-]?[0-9]+)?|0o[0-7]+|0x[0-9a-fA-F]+"
    r"|[+-]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN)"
)
_YAML12_DECIMAL = re.compile(r"[+-]?0[0-9]+")
_YAML12_OCTAL = re.compile(r"[+-]?0o[0-7]+")
_DECIMAL_INTEGER = re.compile(r"[+-]?(?:0|[1-9][0-9]*)")
# The published YAML 1.1 grammar reads a signed fraction such as `+.5` as a number, as YAML 1.2 does;
# PyYAML reads it as text.
_SIGNED_FRACTION = re.compile(r"[+-]\.[0-9]+(?:[eE][+-][0-9]+)?")
_EMPTY_SCALAR_SEPARATOR = re.compile(r"(?:[ \t\r\n\x85\u2028\u2029]|#[^\r\n\x85\u2028\u2029]*+)*+[:?]")


def _number_spelling(text: str) -> bool:
    """Whether text written plain would be a YAML 1.2 number, or a signed `0o` spelling."""
    return bool(_YAML12_NUMBER.fullmatch(text) or _YAML12_OCTAL.fullmatch(text))


def _ambiguous_scalar(text: str, place: Place, *, word: bool = False) -> Refused:
    if _SIGNED_FRACTION.fullmatch(text):
        missing = "a plain scalar YAML 1.2 reads as a number and PyYAML as text"
        remedy = f"Write `{text.removeprefix('+').replace('.', '0.', 1)}`, or quote it for text"
    else:
        missing = "a plain scalar read differently by YAML 1.1 and 1.2"
        remedy = (
            "Write `true` or `false`, or quote it for text"
            if word
            else "Write the number as YAML 1.2 reads it (`1000`, `1.0e+3`), or quote it for text"
        )
    return refuse("type", f"{missing}: {text!r}. {remedy}", place, missing_rule=missing)


def _yaml_scalar(
    event: ScalarEvent,
    loader: yaml.CSafeLoader,
    place: Place,
    *,
    nullable: Callable[[Place], bool] | None = None,
) -> Scalar:
    resolved = event.tag
    by_spelling = False
    if resolved is None or resolved == "!":
        by_spelling = True
        implicit = (True, False) if resolved == "!" else event.implicit
        resolved = cast(str, loader.resolve(ScalarNode, event.value, implicit))  # pyright: ignore[reportUnknownMemberType]
    tag = resolved.removeprefix("tag:yaml.org,2002:")
    if tag == "merge":
        raise refuse("merge-key", "YAML merge key '<<' is refused", place)
    node = event
    if tag == "str":
        # Only text typed by its spelling can be a number to another reader; `!!str` states the type.
        if by_spelling and not node.style and _number_spelling(node.value):
            raise _ambiguous_scalar(node.value, place)
        return node.value
    if not node.style and (
        (tag == "bool" and node.value.lower() not in _PLAIN_BOOLEAN)
        # A YAML 1.1 number that YAML 1.2 reads as text, or as a decimal where YAML 1.1 reads octal.
        or (
            tag in {"int", "float"}
            and (not _YAML12_NUMBER.fullmatch(node.value) or _YAML12_DECIMAL.fullmatch(node.value))
        )
    ):
        raise _ambiguous_scalar(node.value, place, word=tag == "bool")
    if tag == "timestamp":
        raise refuse("unquoted-date", "an unquoted YAML date is not a model value. Quote it for text", place)
    try:
        parsed = ScalarNode(
            resolved, node.value, cast(Mark, node.start_mark), cast(Mark, node.end_mark), node.style
        )
        if tag == "int":
            scalar: object = (
                int(node.value)
                if len(node.value) <= 600 and node.value.isdecimal()
                else decimal_integer(node.value)
                if _DECIMAL_INTEGER.fullmatch(node.value)
                else loader.construct_yaml_int(parsed)
            )
        elif tag == "float":
            scalar = loader.construct_yaml_float(parsed)
        elif tag == "bool":
            scalar = node.value.lower() == "true"
        elif tag == "null":
            scalar = None
        else:
            raise refuse("invalid-tag", f"unsupported YAML tag {resolved!r}", place)
    except (ValueError, TypeError, IndexError, KeyError) as error:
        raise refuse("invalid-yaml", f"invalid YAML scalar: {error}", place) from error
    return _plain_scalar(scalar, place, nullable=nullable)


class _LocatedReader:
    """Reduce libyaml's events directly to marked entries."""

    def __init__(
        self, loader: yaml.CSafeLoader, source: str, data: str, nullable: Callable[[Place], bool] | None
    ) -> None:
        self.loader = loader
        self.source = source
        self.data = data
        self.nullable = nullable
        self.previous: Event | None = None
        self.completed_root: dict[str, Entry] | None = None
        self.root: Event | None = None

    def event(self) -> Event:
        event = self.loader.get_event()
        assert event is not None
        previous, self.previous = self.previous, event
        if (
            isinstance(event, ScalarEvent)
            and not event.style
            and not event.value
            and event.tag is None
            and event.anchor is None
            and previous is not None
        ):
            self.mark_empty_scalar(event, previous)
        return event

    def mark_empty_scalar(self, event: ScalarEvent, previous: Event) -> None:
        # An omitted mapping key or value is located just after its indicator,
        # not at the following token after any intervening whitespace or comment.
        prior = cast(Mark, previous.end_mark)
        following = cast(Mark, event.start_mark)
        separator = _EMPTY_SCALAR_SEPARATOR.match(self.data, prior.index, following.index)
        if separator is None or separator.end() == following.index:
            return
        index = separator.end()
        offset = _text_place(self.source, self.data[prior.index : index])
        line = prior.line + offset.line - 1
        column = (prior.column if offset.line == 1 else 0) + offset.column - 1
        event.start_mark = event.end_mark = Mark(prior.name, index, line, column, None, 0)

    def place(self, event: Event, path: KeyPath = ()) -> Place:
        mark = cast(Mark, event.start_mark)
        return _marked_place(self.source, mark, self.data, path)

    def document(self, refusals: list[Refusal]) -> Entry:
        stream = self.event()
        assert isinstance(stream, StreamStartEvent)
        start = self.event()
        if isinstance(start, StreamEndEvent):
            raise refuse("type", "document must be a map", Place(self.source, 1, 1))
        assert isinstance(start, DocumentStartEvent)
        root = self.root = self.event()
        entry = self.entry(root, self.place(root), refusals)
        document_end = self.event()
        assert isinstance(document_end, DocumentEndEvent)
        end = self.event()
        if not isinstance(end, StreamEndEvent):
            raise refuse("invalid-yaml", "expected a single YAML document", self.place(end))
        return entry

    def entry(self, event: Event, place: Place, refusals: list[Refusal]) -> Entry:
        if len(place.key_path) > _NESTING_LIMIT:
            depth = int(isinstance(event, (MappingStartEvent, SequenceStartEvent)))
            while depth:
                following = self.event()
                if isinstance(following, (MappingStartEvent, SequenceStartEvent)):
                    depth += 1
                elif isinstance(following, (MappingEndEvent, SequenceEndEvent)):
                    depth -= 1
            raise _too_deep(place)
        if isinstance(event, AliasEvent):
            raise refuse("invalid-yaml", f"YAML alias *{event.anchor} is not part of the language", place)
        if not isinstance(event, (ScalarEvent, MappingStartEvent, SequenceStartEvent)):
            raise refuse("invalid-yaml", "expected an ordinary YAML value", place)
        if event.anchor is not None:
            refusals.append(
                Refusal("invalid-yaml", f"YAML anchor &{event.anchor} is not part of the language", (place,))
            )
        return self.value(event, place, refusals)

    def value(
        self,
        event: ScalarEvent | MappingStartEvent | SequenceStartEvent,
        place: Place,
        refusals: list[Refusal],
    ) -> Entry:
        if isinstance(event, ScalarEvent):
            return Entry(_yaml_scalar(event, self.loader, place, nullable=self.nullable), place)
        tag = event.tag
        if isinstance(event, SequenceStartEvent):
            items: list[Entry] = []
            invalid: list[Refusal] = []
            next_event = self.event()
            index = 0
            while not isinstance(next_event, SequenceEndEvent):
                try:
                    items.append(
                        self.entry(
                            next_event, self.place(next_event, (*place.key_path, Index(index))), refusals
                        )
                    )
                except Refused as error:
                    invalid.extend(error.refusals)
                index += 1
                next_event = self.event()
            if invalid:
                raise Refused(invalid)
            if tag not in (None, "!", "tag:yaml.org,2002:seq"):
                raise refuse("invalid-yaml", "expected an ordinary YAML sequence", place)
            return Entry(tuple(items), place)
        result: dict[str, Entry] = (
            self.completed_root if event is self.root and self.completed_root is not None else {}
        )
        next_event = self.event()
        while not isinstance(next_event, MappingEndEvent):
            saved: Refused | None = None
            name: object = None
            if isinstance(next_event, ScalarEvent) and next_event.anchor is None:
                key_event = next_event
                value_event = self.event()
                try:
                    name = _yaml_scalar(
                        key_event, self.loader, self.place(value_event, (*place.key_path, key_event.value))
                    )
                except Refused as error:
                    saved = error
            else:
                try:
                    name = self.entry(next_event, self.place(next_event, place.key_path), refusals).value
                except Refused as error:
                    saved = error
                value_event = self.event()
            named = isinstance(name, str) or type(name) in (int, float)
            key_path = (*place.key_path, name) if isinstance(name, (str, int, float)) else place.key_path
            located = self.place(value_event, key_path)
            if saved is not None:
                refusals.extend(saved.refusals)
            try:
                entry = self.entry(value_event, located, refusals)
                if saved is not None:
                    next_event = self.event()
                    continue
                if not named:
                    missing = "a key that is not text where a name is due"
                    raise refuse(
                        "invalid-name",
                        f"{missing}: {number_repr(name)}. Quote the key",
                        located,
                        missing_rule=missing,
                    )
                key = cast(str, name)
                if key in result:
                    raise refuse(
                        "duplicate-key", f"duplicate YAML key {number_repr(name)}", result[key].place, located
                    )
                result[key] = entry
            except Refused as error:
                refusals.extend(error.refusals)
            next_event = self.event()
        if tag not in (None, "!", "tag:yaml.org,2002:map"):
            raise refuse("invalid-yaml", "expected an ordinary YAML map", place)
        return Entry(result, place)


def read_entry(
    path: Path,
    refusals: list[Refusal],
    *,
    compact: Callable[[bytes, str, list[Refusal]], Entry | None] | None = None,
    nullable: Callable[[Place], bool] | None = None,
) -> tuple[Entry, bytes]:
    source = str(path)
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise refuse("read-error", f"cannot read document: {error}", Place(source, 1, 1)) from error
    if compact is not None and (entry := compact(raw, source, refusals)) is not None:
        return entry, raw
    return parse_document(raw, source, refusals, nullable=nullable), raw


def require_document_reader(source: str) -> None:
    if not yaml.__with_libyaml__:
        raise refuse("read-error", "reading YAML requires a PyYAML build with libyaml", Place(source, 1, 1))


def parse_document(
    raw: bytes,
    source: str,
    refusals: list[Refusal],
    *,
    nullable: Callable[[Place], bool] | None = None,
    completed_root: dict[str, Entry] | None = None,
) -> Entry:
    require_document_reader(source)
    if nullable is None and raw.startswith(TYPED_MODEL_PREFIX):
        place = Place(source, 1, 1)
        try:
            envelope: object = json.loads(raw, object_pairs_hook=_json_object, parse_int=decimal_integer)
            members = cast(dict[str, object], envelope)
            if members.keys() != {_TYPED_MODEL}:
                raise ValueError("invalid compact model JSON envelope")
            value = _typed_value(members[_TYPED_MODEL], 0)
            if not isinstance(value, Mapping):
                raise ValueError("compact model JSON must hold a map")
        except (ValueError, RecursionError) as error:
            raise refuse("invalid-json", str(error), place) from None
        return producer_entry(value, place, refusals)
    try:
        data = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        place = _text_place(source, error.object[: error.start].decode("utf-8-sig"))
        raise refuse("invalid-utf8", f"cannot decode document as UTF-8: {error.reason}", place) from error
    loader = _Reader(data)
    # libyaml does not count the stream signature in event mark indices.
    data = data.removeprefix("\ufeff")
    before = len(refusals)
    try:
        reader = _LocatedReader(loader, source, data, nullable)
        reader.completed_root = completed_root
        return reader.document(refusals)
    except ReaderError as error:
        del refusals[before:]
        place = _text_place(source, raw[: error.position].decode("utf-8-sig"))
        raise refuse("invalid-yaml", str(error), place) from error
    except MarkedYAMLError as error:
        mark = error.problem_mark
        place = _marked_place(source, mark, data) if mark else Place(source, 1, 1)
        message = error.problem or str(error)
        if (
            error.problem == "found invalid Unicode character escape code"
            and mark is not None
            and _SURROGATE_ESCAPE.match(data, mark.index - 1)
        ):
            message = (
                "YAML does not accept surrogate escapes. Write supplementary characters literally "
                "(JSON writers: `ensure_ascii=False`)"
            )
        raise refuse("invalid-yaml", message, place) from error
    except YAMLError as error:
        raise refuse("invalid-yaml", str(error), Place(source, 1, 1)) from error
    finally:
        loader.dispose()


def entry_at(entry: Entry, key_path: KeyPath) -> Entry:
    """Return the value a key path names: a map key as read, a sequence position as `Index`."""
    for step in key_path:
        value = entry.value
        if isinstance(value, dict) and not isinstance(step, Index) and step in value:
            entry = value[step]
        elif isinstance(value, tuple) and isinstance(step, Index) and 0 <= step.position < len(value):
            entry = value[step.position]
        else:
            raise KeyError(key_path)
    return entry


def part_entry(entry: Entry, part: KeyPath) -> Entry:
    """Root the value at a key path, keeping its file's lines and columns."""
    return repath(entry_at(entry, part), ()) if part else entry


@dataclass(frozen=True, slots=True, eq=False)
class Document:
    """A value read from a YAML file, or a part of one, with the place of every value in it.

    A key path names a map key as it was read and a sequence position as `Index`. A place keeps the file's
    line and column; its key path starts at this document's root.
    """

    _entry: Entry
    _path: KeyPath
    _data: bytes
    _packed: bool = False
    """The entry holds rows of a table together, which a model reads and a key path cannot enter."""

    def __repr__(self) -> str:
        return f"Document({self._entry.place.source!r}, {self._path!r})"

    def _read(self) -> Entry:
        if self._packed:
            entry = parse_document(self._data, self._entry.place.source, [])
            object.__setattr__(self, "_entry", entry)
            object.__setattr__(self, "_packed", False)
        return self._entry

    def data(self) -> DocumentValue:
        """Return the value as new plain maps, lists and scalars; a map key is text or a number."""
        return cast(DocumentValue, plain_value(self._read()))

    def place(self, *key_path: str | int | float | Index) -> Place:
        """Return where the value at a key path is written; `KeyError` if the path names nothing."""
        place = entry_at(self._read(), key_path).place
        return replace(place, key_path=place.key_path[len(self._path) :])

    def part(self, *key_path: str | int | float | Index) -> Document:
        """Return the value at a key path as a document of its own; `KeyError` if the path names nothing."""
        entry = entry_at(self._read(), key_path)
        return Document(entry, entry.place.key_path, self._data)


def document_source(document: Document, *, packed: bool = False) -> tuple[Entry, bytes, KeyPath]:
    """Return a document's declarations rooted at it, its file's bytes and its key path in that file.

    Rows held together serve a model built from this document alone, so the caller asks for them.
    """
    entry = document._entry if packed else document._read()  # pyright: ignore[reportPrivateUsage]
    path, data = document._path, document._data  # pyright: ignore[reportPrivateUsage]
    return repath(entry, ()) if path else entry, data, path


def read_document(source: bytes | str, *, name: str) -> Document:
    """Read captured YAML, whose root is a map, under the rules a model file is read by.

    `source` is the bytes as captured, or text, which is read as its UTF-8 encoding. Every place names `name`.
    The document keeps the bytes it parsed: a model built from it names them as its source.
    """
    if type(name) is not str or not name:
        raise refuse("type", "read_document: name the source with nonempty text")
    if type(source) is str:
        try:
            data = source.encode("utf-8")
        except UnicodeEncodeError as error:
            # One leading byte order mark is not a column, as when the bytes are read.
            place = _text_place(name, source[: error.start].removeprefix("\ufeff"))
            raise refuse("invalid-utf8", f"cannot encode document as UTF-8: {error.reason}", place) from None
    elif type(source) is bytes:
        data = source
    else:
        raise refuse("type", "read_document: give the source as bytes or text", Place(name))
    from ._flat import json_entry

    refusals: list[Refusal] = []
    require_document_reader(name)
    # The general reader owns every diagnostic.
    if (packed := json_entry(data, name, refusals)) is not None and not refusals:
        return Document(packed, (), data, True)
    refusals.clear()
    try:
        entry = parse_document(data, name, refusals)
        fields(entry, "document")
    except Refused as error:
        refusals.extend(error.refusals)
    else:
        if not refusals:
            return Document(entry, (), data)
    raise Refused(ordered_refusals(refusals, (name,)))


def producer_entry(
    value: object,
    place: Place,
    refusals: list[Refusal],
    parents: set[int] | None = None,
    *,
    nullable: Callable[[Place], bool] | None = None,
    positions: Iterator[int] | None = None,
) -> Entry:
    if positions is not None:
        place = Place(place.source, 1, next(positions), place.key_path)
    if len(place.key_path) > _NESTING_LIMIT:
        if positions is not None:
            # Leave the cursor at the next sibling even after a deep subtree.
            pending: list[object] = [value]
            while pending:
                node = pending.pop()
                if isinstance(node, dict):
                    children = cast(dict[str, object], node).values()
                elif isinstance(node, list):
                    children = cast(list[object], node)
                else:
                    continue
                for child_value in children:
                    next(positions)
                    pending.append(child_value)
        raise _too_deep(place)
    if type(value) is str and value.isascii():
        return Entry(value, place)
    if type(value) is int or type(value) is bool or (type(value) is float and isfinite(value)):
        return Entry(value, place)
    if type(value) not in (dict, list, tuple) and (
        isinstance(value, (str, Enum)) or not isinstance(value, (Mapping, Sequence))
    ):
        return Entry(_plain_scalar(value, place, nullable=nullable), place)
    if isinstance(value, (bytes, bytearray)):
        raise refuse("missing-rule", "expected text rather than bytes", place, missing_rule="a byte string")
    if parents is None:
        parents = set()
    identity = id(cast(object, value))
    if identity in parents:
        raise refuse(
            "recursive-record",
            "recursive record: a producer document contains itself here; copy the shared part",
            place,
        )
    parents.add(identity)
    try:
        if isinstance(value, Mapping):
            items: dict[str, Entry] = {}
            for key, item in cast(Mapping[object, object], value).items():
                try:
                    if type(key) is not str or not key.isascii():
                        key = _plain_scalar(key, place)
                    accepts_number = type(key) in (int, float)
                    if not isinstance(key, str) and not accepts_number:
                        located = Place(place.source, place.line, place.column, (*place.key_path, key))
                        missing = "a key that is not text where a name is due"
                        raise refuse(
                            "invalid-name",
                            f"{missing}: {number_repr(key)}. Quote the key",
                            located,
                            missing_rule=missing,
                        )
                    child_place = Place(place.source, place.line, place.column, (*place.key_path, key))
                    name = cast(str, key)
                    if name in items:
                        raise refuse("duplicate-key", f"duplicate record key {number_repr(key)}", child_place)
                    items[name] = producer_entry(
                        item, child_place, refusals, parents, nullable=nullable, positions=positions
                    )
                except Refused as error:
                    refusals.extend(error.refusals)
            return Entry(items, place)
        sequence = cast(Sequence[object], value)
        members: list[Entry] = []
        failures: list[Refusal] = []
        for i, item in enumerate(sequence):
            try:
                child = Place(place.source, place.line, place.column, (*place.key_path, Index(i)))
                members.append(
                    producer_entry(item, child, refusals, parents, nullable=nullable, positions=positions)
                )
            except Refused as error:
                failures.extend(error.refusals)
        if failures:
            raise Refused(failures)
        return Entry(tuple(members), place)
    finally:
        parents.remove(identity)


def repath(entry: Entry, path: KeyPath) -> Entry:
    if isinstance(entry.value, dict):
        value = {key: repath(item, (*path, key)) for key, item in entry.value.items()}
    elif isinstance(entry.value, tuple):
        value = tuple(repath(item, (*path, Index(i))) for i, item in enumerate(entry.value))
    else:
        value = entry.value
    place = replace(entry.place, key_path=path)
    if (originals := authored_values.get()) is not None and (original := originals.get(id(entry.place))):
        remember_authored(replace(original, place=place))
    return replace(entry, value=value, place=place)


def plain_value(entry: Entry) -> RecordValue:
    if isinstance(entry, SegmentNames):
        return list(entry.names)
    if entry.agreement == "union" and entry.others:
        selections: list[RecordValue] = []
        for item in (entry, *entry.others):
            if isinstance(item.value, tuple):
                selections.extend(plain_value(part) for part in item.value)
            else:
                selections.append(plain_value(replace(item, others=())))
        return selections
    if isinstance(entry.value, dict):
        return {key: plain_value(value) for key, value in entry.value.items()}
    if isinstance(entry.value, tuple):
        return [plain_value(item) for item in entry.value]
    return entry.value


def _scalar_resolvers() -> dict[str, list[tuple[str, re.Pattern[str]]]]:
    # Keep the spellings that the reader accepts or diagnoses, including
    # YAML 1.1 forms it reports as ambiguous. The writer uses the same
    # rules to tell when text needs quotes.
    patterns = (
        (
            "bool",
            r"^(?:yes|Yes|YES|no|No|NO|true|True|TRUE|false|False|FALSE|on|On|ON|off|Off|OFF)$",
            "yYnNtTfFoO",
        ),
        (
            "float",
            r"^(?:[-+]?[0-9][0-9_]*\.[0-9_]*(?:[eE][-+][0-9]+)?"
            r"|\.[0-9][0-9_]*(?:[eE][-+][0-9]+)?"
            r"|[-+]?[0-9][0-9_]*(?::[0-5]?[0-9])+\.[0-9_]*"
            r"|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$",
            "-+0123456789.",
        ),
        (
            "int",
            r"^(?:[-+]?0b[0-1_]+|[-+]?0[0-7_]+|[-+]?(?:0|[1-9][0-9_]*)"
            r"|[-+]?0x[0-9a-fA-F_]+|[-+]?[1-9][0-9_]*(?::[0-5]?[0-9])+)$",
            "-+0123456789",
        ),
        ("merge", r"^<<$", "<"),
        ("null", r"^(?:~|null|Null|NULL|)$", ("~", "n", "N", "")),
        (
            "timestamp",
            r"^(?:[0-9]{4}-[0-9]{2}-[0-9]{2}"
            r"|[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}(?:[Tt]|[ \t]+)[0-9]{1,2}"
            r":[0-9]{2}:[0-9]{2}(?:\.[0-9]*)?"
            r"(?:[ \t]*(?:Z|[-+][0-9]{1,2}(?::[0-9]{2})?))?)$",
            "0123456789",
        ),
        ("value", r"^=$", "="),
        ("yaml", r"^[!&*]$", "!&*"),
    )
    resolvers: dict[str, list[tuple[str, re.Pattern[str]]]] = {}
    for tag, pattern, initials in patterns:
        resolver = f"tag:yaml.org,2002:{tag}", re.compile(pattern)
        for char in initials:
            resolvers.setdefault(char, []).append(resolver)
    return resolvers


if yaml.__with_libyaml__:

    class _Reader(yaml.CSafeLoader):
        yaml_implicit_resolvers = _scalar_resolvers()
        yaml_path_resolvers = {}

    class _Writer(yaml.CSafeDumper):
        yaml_implicit_resolvers = _scalar_resolvers()
        yaml_path_resolvers = {}
        yaml_representers = {}
        yaml_multi_representers = {}

        def represent_str(self, data: str) -> ScalarNode:
            if data and data[0] in "+-.0123456789" and _number_spelling(data):
                return self.represent_scalar(  # pyright: ignore[reportUnknownMemberType]
                    "tag:yaml.org,2002:str", data, style="'"
                )
            return SafeRepresenter.represent_str(self, data)

        def represent_int(self, data: int) -> ScalarNode:
            return self.represent_scalar("tag:yaml.org,2002:int", decimal_text(data))  # pyright: ignore[reportUnknownMemberType]

    _Writer.add_representer(str, _Writer.represent_str)
    _Writer.add_representer(int, _Writer.represent_int)
    _Writer.add_representer(bool, SafeRepresenter.represent_bool)  # pyright: ignore[reportUnknownMemberType]
    _Writer.add_representer(float, SafeRepresenter.represent_float)  # pyright: ignore[reportUnknownMemberType]
    _Writer.add_representer(type(None), SafeRepresenter.represent_none)  # pyright: ignore[reportUnknownArgumentType, reportUnknownMemberType]
    _Writer.add_representer(list, SafeRepresenter.represent_list)
    _Writer.add_representer(tuple, SafeRepresenter.represent_list)
    _Writer.add_representer(dict, SafeRepresenter.represent_dict)
    _Writer.add_multi_representer(object, SafeRepresenter.represent_undefined)  # pyright: ignore[reportUnknownArgumentType, reportUnknownMemberType]


# Single words with a letter prefix, no flow punctuation and no implicit
# scalar type can only be emitted as plain, unwrapped block scalars.
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_/-]*")


def _word(text: object) -> bool:
    return type(text) is str and _WORD.fullmatch(text) is not None and not _YAML_TEXT.fullmatch(text)


def _block_field(key: str, value: RecordValue, indent: str) -> str | None:
    if not _word(key) or len(key) > 128:
        return None
    prefix = f"{indent}{key}:"
    if _word(value):
        return f"{prefix} {value}\n"
    if type(value) is int:
        return f"{prefix} {decimal_text(value)}\n"
    if type(value) is float and isfinite(value):
        token = repr(value)
        if "e" not in token:
            return f"{prefix} {token}\n"
    if isinstance(value, list) and value and all(map(_word, value)):
        dash = f"\n{indent}- "
        return prefix + dash + dash.join(cast(list[str], value)) + "\n"
    if isinstance(value, dict) and value and key == "attrs":
        lines = [prefix + "\n"]
        for child, item in value.items():
            text = _block_field(child, item, indent + "  ")
            if text is None:
                return None
            lines.append(text)
        return "".join(lines)
    return None


def _physical_text(records: Mapping[str, RecordValue]) -> Iterator[str]:
    """Write physical records as YAML, simple ones directly. libyaml writes those that need quotes."""
    ordinary: dict[str, RecordValue] = {}
    for name, body in records.items():
        if not (_word(name) and len(name) <= 128 and isinstance(body, dict)):
            ordinary[name] = body
            continue
        if ordinary:
            yield _dump({"physical": ordinary}).removeprefix("physical:\n")
            ordinary.clear()
        if not body:
            yield f"  {name}: {{}}\n"
            continue
        header = f"  {name}:\n"
        yield header
        for key, value in body.items():
            text = _block_field(key, value, "    ")
            if text is None:
                text = _dump({"physical": {name: {key: value}}}).removeprefix("physical:\n" + header)
            yield text
    if ordinary:
        yield _dump({"physical": ordinary}).removeprefix("physical:\n")


def _dump(value: RecordValue) -> str:
    return dump(value, Dumper=_Writer, sort_keys=False, allow_unicode=True)


def write_value(value: RecordValue) -> str:
    if not yaml.__with_libyaml__:
        raise refuse("write-error", "writing YAML requires a PyYAML build with libyaml")
    if isinstance(value, dict) and isinstance(rows := value.get("physical"), dict) and rows:
        keys = list(value)
        start = keys.index("physical")
        before = {name: value[name] for name in keys[:start]}
        after = {name: value[name] for name in keys[start + 1 :]}
        return "".join(
            (
                _dump(before) if before else "",
                "physical:\n",
                *_physical_text(rows),
                _dump(after) if after else "",
            )
        )
    return _dump(value)


def owned_value(value: RecordValue) -> RecordValue:
    if type(cast(object, value)) is tuple and all(
        type(part) is str for part in cast(tuple[object, ...], value)
    ):
        return value
    if isinstance(value, Mapping):
        return MappingProxyType({key: owned_value(item) for key, item in value.items()})
    if isinstance(value, Sequence) and not isinstance(value, str):
        return tuple(owned_value(item) for item in value)
    return value


def value_key(value: RecordValue) -> object:
    """A hashable value with map order ignored and boolean keys distinct from numbers."""
    if isinstance(value, Mapping):
        return frozenset((key, value_key(item)) for key, item in value.items())
    if isinstance(value, Sequence) and not isinstance(value, str):
        return tuple(value_key(item) for item in value)
    return (type(value) is bool, value)


def model_value_key(value: RecordValue) -> object:
    """Compare model facts by decimal value without changing the stored representation."""
    if type(value) is str or type(value) is int:
        return (False, value)
    if isinstance(value, Mapping):
        return frozenset((model_value_key(key), model_value_key(item)) for key, item in value.items())
    if isinstance(value, Sequence) and not isinstance(value, str):
        return tuple(model_value_key(item) for item in value)
    return value_key(model_number(value) if isinstance(value, float) else value)


def _selector_key(entry: Entry) -> object:
    value = entry.value
    if entry.agreement == "match":
        # Paths within one match are conjunctive. A list of matches is handled
        # separately so its branch order and boundaries are preserved.
        return frozenset(Counter((path, _selector_key(item)) for path, item in match_leaves(entry)).items())
    if isinstance(value, dict):
        return frozenset((name, _selector_key(item)) for name, item in value.items())
    if isinstance(value, tuple):
        if entry.ends:
            return frozenset(Counter(_selector_key(item) for item in value).items())
        return tuple(_selector_key(item) for item in value)
    return model_value_key(value)


def equivalent(a: Entry, b: Entry) -> bool:
    if a.agreement == b.agreement == "written-reference" and a.address is not None and b.address is not None:
        return a.address[1] == b.address[1]
    if a.agreement == b.agreement and a.agreement in {"selection", "written-reference"}:
        return _selector_key(a) == _selector_key(b)
    recorded = a.place.key_path[:1] == ("results",) or b.place.key_path[:1] == ("results",)
    identity = value_key if recorded else model_value_key
    return identity(plain_value(a)) == identity(plain_value(b))


def binding_uses(entry: Entry, *, condition: bool = False) -> Iterator[tuple[str, str, Place]]:
    raw = entry.value
    condition = condition or entry.agreement == "match"
    if isinstance(raw, str) and "$" not in raw and entry.key_address is None:
        return
    for address in (entry.key_address, entry.address):
        if address is None:
            continue
        for name, index in address[1]:
            if name.startswith("$"):
                yield name[1:], "address", entry.place
            for term in (index,) if isinstance(index, int) else index or ():
                ordinal = term.ordinal if isinstance(term, CountingForm) else term
                if isinstance(ordinal, str) and ordinal.startswith("$"):
                    yield ordinal[1:], "index", entry.place
    if entry.address is not None:
        return
    if isinstance(raw, str):
        if raw.startswith("$") and raw[1:] and not any(char in raw[1:] for char in "/.[]$*~, "):
            yield raw[1:], "condition" if condition else "whole_scalar", entry.place
        return
    for child in raw.values() if isinstance(raw, dict) else raw if isinstance(raw, tuple) else ():
        yield from binding_uses(child, condition=condition)


def variable_occurrences(entry: Entry) -> Iterator[tuple[str, Place]]:
    if isinstance(entry.value, str) and "$" not in entry.value and entry.key_address is None:
        return
    for name, role, place in binding_uses(entry):
        if role in {"address", "index"}:
            yield name, place


def referenced_variables(entry: Entry) -> set[str]:
    return {name for name, _ in variable_occurrences(entry)}


def condition_binding_uses(entry: Entry) -> Iterator[tuple[str, str, Place]]:
    if entry.agreement == "match":
        yield from binding_uses(entry)
        return
    raw = entry.value
    for child in raw.values() if isinstance(raw, dict) else raw if isinstance(raw, tuple) else ():
        yield from condition_binding_uses(child)


def condition_variables(entry: Entry) -> set[str]:
    return {name for name, _, _ in condition_binding_uses(entry)}


def require_binding_role(source: str, role: str, place: Place, name: str) -> None:
    position = binding_source(source)
    roles = names(position["stands_as"])
    if role in roles or role == "index" and "address" in roles:
        return
    raise refuse(str(position["refusal"]), f"${name} cannot stand as {role}", place)


def counting_variables(entry: Entry) -> set[str]:
    if entry.address is not None:
        return {
            term.ordinal[1:]
            for _, index in entry.address[1]
            if isinstance(index, tuple)
            for term in index
            if isinstance(term, CountingForm) and isinstance(term.ordinal, str)
        }
    value = entry.value
    children = value.values() if isinstance(value, dict) else value if isinstance(value, tuple) else ()
    return {name for child in children for name in counting_variables(child)}


def _bound_scalar(entry: Entry) -> bool:
    return entry.address is None and isinstance(entry.value, str) and entry.value.startswith("$")


@dataclass(frozen=True, slots=True)
class CompositionConflict:
    path: tuple[str, ...]
    left: Entry
    right: Entry


def has_map_restatements(entries: Iterable[Entry]) -> bool:
    keys = iter(entries)
    first = next(keys, None)
    if first is None:
        return False
    site = first.place
    origin = site.source, site.key_path[:-1]
    return bool(first.suppliers) or any(
        entry.suppliers or (entry.place.source, entry.place.key_path[:-1]) != origin for entry in keys
    )


def resolved_map_conflict(
    keys: Sequence[tuple[Entry, RecordValue, Iterable[tuple[int, int]]]],
    field: str,
    advice: str,
) -> Refusal | None:
    if not keys:
        return None
    statements: dict[tuple[str, KeyPath], tuple[Place, dict[object, RecordValue], dict[int, int]]] = {}
    for entry, value, resolved in keys:
        pairs = tuple(resolved)
        for site in (entry.place, *entry.suppliers):
            key = site.source, site.key_path[:-1]
            if key not in statements:
                statements[key] = site, {}, {}
            first, written, targets = statements[key]
            source = {site.source: 0}
            if place_order(site, source) < place_order(first, source):
                statements[key] = site, written, targets
            written[site.key_path[-1]] = value
            targets.update(pairs)
    entries = iter(statements.values())
    left_site, left_text, left_targets = next(entries)
    for right_site, right_text, right_targets in entries:
        if right_targets != left_targets:
            return Refusal(
                "stated-twice",
                f"two maps for {field}: {left_text} and {right_text}. Write one map: {advice}",
                (left_site, right_site),
            )
    return None


def compose(
    a: Entry,
    b: Entry,
    path: tuple[str, ...] = (),
    *,
    fill_required: Callable[[tuple[str, ...]], bool] | None = None,
    refusals: list[Refusal] | None = None,
    conflicts: list[CompositionConflict] | None = None,
) -> Entry:
    if isinstance(a, CrossedParameterOverlay):
        if isinstance(b, CrossedParameterOverlay):
            a = replace(
                a,
                place=b.place if a.optional and not b.optional else a.place,
                crossings=(*a.crossings, *b.crossings),
                optional=a.optional and b.optional,
            )
        elif a.optional:
            a = replace(a, place=b.place, optional=False)
    elif isinstance(b, CrossedParameterOverlay):
        a = CrossedParameterOverlay.mandatory(a, b.crossings)
    different_alternatives = (
        a.alternative is not None and b.alternative is not None and a.alternative != b.alternative
    )
    if different_alternatives:
        issue = Refusal(
            "stated-twice",
            member_agreement_message(f"conflicting forms for {'.'.join(map(str, path))}", a.place, b.place),
            (a.place, b.place),
        )
        if refusals is None:
            raise Refused((issue,))
        refusals.append(issue)
        return a
    if a.agreement == "holding" or b.agreement == "holding":
        holding, reference = (a, b) if a.agreement == "holding" else (b, a)
        if reference.agreement in {
            "reference",
            "selection",
            "union",
            "blueprint-reference",
            "written-reference",
        }:
            issue = Refusal(
                "stated-twice",
                f"{'.'.join(path)} is used both to hold records and to refer to records",
                (holding.place, reference.place),
            )
            if refusals is None:
                raise Refused((issue,))
            refusals.append(issue)
            return a
    if a.agreement == b.agreement == "rules":
        assert isinstance(a.value, tuple) and isinstance(b.value, tuple)
        return replace(a, value=(*a.value, *b.value))
    if (
        a.agreement
        in {"reference", "union", "blueprint-reference", "blueprint-field", "whole", "expansion", "parameter"}
        and a.agreement == b.agreement
        and (
            a.agreement != "parameter"
            or isinstance(a.value, (str, dict, tuple))
            or isinstance(b.value, (str, dict, tuple))
        )
    ):
        return replace(a, others=(*a.others, replace(b, others=()), *b.others))
    if (
        isinstance(a.value, dict)
        and isinstance(b.value, dict)
        and a.agreement not in {"opaque", "selection", "written-reference"}
        and b.agreement not in {"opaque", "selection", "written-reference"}
    ):
        result = dict(a.value)
        for key, value in b.value.items():
            prior = result.get(key)
            result[key] = (
                value
                if prior is None
                else compose(
                    prior,
                    value,
                    (*path, key),
                    fill_required=fill_required,
                    refusals=refusals,
                    conflicts=conflicts,
                )
            )
        return replace(a, value=result)
    if fill_required is not None and a.agreement == "required" and fill_required(path):
        return b
    if a.ends and b.ends or _bound_scalar(a) or _bound_scalar(b) or a.others:
        return replace(a, others=(*a.others, replace(b, others=()), *b.others))
    if equivalent(a, b):
        return replace(a, suppliers=(*a.suppliers, b.place, *b.suppliers))
    if (
        a.agreement == b.agreement
        and (
            a.agreement in {"selection", "written-reference"}
            or isinstance(a.value, tuple)
            and isinstance(b.value, tuple)
        )
        and (referenced_variables(a) or referenced_variables(b))
    ):
        return replace(a, others=(*a.others, replace(b, others=()), *b.others))
    if conflicts is not None:
        conflicts.append(CompositionConflict(path, a, b))
    name = (
        ".".join(step if isinstance(cast(object, step), str) else number_repr(step) for step in path)
        or "document"
    )
    failure = Refusal(
        "stated-twice",
        member_agreement_message(
            f"conflicting statements for {name}: "
            f"{number_repr(plain_value(a))} and {number_repr(plain_value(b))}",
            a.place,
            b.place,
        ),
        (a.place, b.place),
    )
    if refusals is None:
        raise Refused((failure,))
    refusals.append(failure)
    return a
