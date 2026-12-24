"""Field positions and kind metadata loaded from the shipped language schema."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from functools import cache
from importlib.resources import files
from typing import TypeVar, cast

Cells = Mapping[str, object]
_Holder = TypeVar("_Holder")


def mapping(value: object) -> Cells:
    return cast(Cells, value)


def names(value: object) -> tuple[str, ...]:
    return tuple(cast(list[str], value))


_SCHEMA = mapping(json.loads(files("netlab_model").joinpath("FIELDS.json").read_bytes()))
_TYPES = mapping(_SCHEMA["types"])
_GENERIC = mapping(_SCHEMA["generic"])
_KINDS = mapping(_SCHEMA["kinds"])
FIELD_EXCLUSIONS = {
    kind.split(".")[-1]: pairs
    for spec in _KINDS.values()
    if isinstance(kind := mapping(spec).get("section"), str)
    if (
        pairs := tuple(
            (name, other)
            for name, raw in mapping(mapping(spec).get("fields", {})).items()
            for other in names(mapping(raw).get("excludes", []))
            if name < other
        )
    )
}
READING = mapping(_SCHEMA["reading"])
NESTING = mapping(READING["nesting"])
STATEMENT_SHA256 = cast(str, mapping(_SCHEMA["statement"])["sha256"])
SETTABLE_REFUSAL = cast(str, mapping(READING["settable"])["refusal"])
LIBRARY = mapping(READING["library"])
LIBRARY_SECTIONS = frozenset(names(LIBRARY["holds"]))
_REGISTRY = mapping(_SCHEMA["registry"])
COMPUTATIONS = mapping(_REGISTRY["entries"])
COMPUTED_ROW = mapping(_REGISTRY["row"])
_SECTION_NAMES = {str(mapping(kind)["section"]).split(".")[-1]: name for name, kind in _KINDS.items()}
ASK = mapping(_SCHEMA["ask"])
SECTION_PATHS = tuple(str(mapping(kind)["section"]) for kind in _KINDS.values())
MODEL_SECTIONS = tuple(dict.fromkeys(path.split(".")[0] for path in SECTION_PATHS))
"""The sections that a model document can have."""
TOP_LEVEL = frozenset(MODEL_SECTIONS)
CONTAINERS = frozenset(path.split(".")[0] for path in SECTION_PATHS if "." in path)
UNDECLARED_KEY_REFUSAL = cast(str, mapping(READING["undeclared_key"])["refusal"])
BLUEPRINT_INSTANCE_FIELDS = frozenset(
    field
    for kind in names(_GENERIC["applies"])
    for group in ("fields", "refers")
    for field in mapping(mapping(_KINDS[kind]).get(group, {}))
)


_EXPANDED: dict[int, tuple[Cells, Cells]] = {}


def expand(cells: Cells) -> Cells:
    if not (use := cells.get("use")):
        return cells
    identity = id(cells)
    cached = _EXPANDED.get(identity)
    if cached is None:
        result = {**expand(mapping(_TYPES[cast(str, use)])), **cells}
        _EXPANDED[identity] = (cells, result)
        return result
    return cached[1]


def generic_fields() -> Cells:
    return mapping(_GENERIC["fields"])


def kind_name(kind: str) -> str:
    return _SECTION_NAMES.get(kind, kind)


def kind_cells(kind: str) -> Cells:
    return mapping(_KINDS.get(kind_name(kind), {}))


@cache
def section_path(kind: str) -> tuple[str, ...]:
    section = kind_cells(kind).get("section")
    return tuple(section.split(".")) if isinstance(section, str) else ()


def address_start(
    scope: object,
    target: str,
    holders: Iterable[tuple[str, _Holder]] = (),
    *,
    deferred: _Holder | None = None,
    absolute: bool = False,
) -> _Holder | None:
    """Pick the nearest holder in the receiving tree, or the root."""
    if absolute:
        return None
    if deferred is not None:
        return deferred
    if scope != "root":
        for tree, holder in holders:
            if target in HOLDS.get(tree, ()):
                return holder
    return None


def _holdings() -> Mapping[str, frozenset[str]]:
    result = {kind: frozenset(mapping(kind_cells(kind).get("holds", {}))) for kind in _SECTION_NAMES}
    for container in CONTAINERS:
        result[container] = frozenset(
            path.split(".")[1] for path in SECTION_PATHS if path.startswith(container + ".")
        )
    for kind in _SECTION_NAMES:
        if kind_cells(kind).get("holds_like") == "instance":
            result[kind] = frozenset(relation for owner in _SECTION_NAMES for relation in result[owner])
    return result


HOLDS = _holdings()


@cache
def field_steps(key: str) -> tuple[str, *tuple[str, ...]]:
    if "[" not in key:
        return cast(tuple[str, *tuple[str, ...]], tuple(key.split(".")))
    parts: list[str] = []
    start = depth = 0
    for index, char in enumerate(key):
        if char == "[":
            depth += 1
        elif char == "]" and depth:
            depth -= 1
        elif char == "." and depth == 0:
            parts.append(key[start:index])
            start = index + 1
    parts.append(key[start:])
    return cast(tuple[str, *tuple[str, ...]], tuple(parts))


@cache
def field(kind: str, path: str) -> Cells:
    if kind == "link_members":
        return field("links", path)
    spec = kind_cells(kind)
    first, *rest = field_steps(path)
    position = mapping(spec.get("fields", {})).get(first)
    if position is None:
        position = mapping(spec.get("refers", {})).get(first)
    if position is None and (
        spec.get("holds_like") == "instance" or _SECTION_NAMES.get(kind, kind) in names(_GENERIC["applies"])
    ):
        position = mapping(_GENERIC["fields"]).get(first)
    if position is None and spec.get("holds_like") == "instance":
        possible = [
            expand(mapping(raw))
            for owner in _KINDS.values()
            if (raw := mapping(mapping(owner).get("fields", {})).get(first)) is not None
        ]
        if possible and all(candidate.get("read_as") == "own" for candidate in possible):
            position = possible[0]
    current: Cells = expand(mapping(position)) if position is not None else {}
    for child in rest:
        current = child_field(current, child)
    return current


def child_field(position: Cells, child: str) -> Cells:
    if "form_children" in position:
        return mapping(mapping(position["form_children"]).get(child, {}))
    constructor = position.get("con")
    if constructor == "Map":
        return expand(mapping(position["value"]))
    if constructor == "Seq":
        return child_field(expand(mapping(position["item"])), child)
    if constructor == "OneOf":
        possible = [
            value
            for alternative in cast(list[Cells], position["alternatives"])
            if (value := child_field(expand(mapping(alternative["type"])), child))
        ]
        return common_cells(possible)
    if record := position.get("kind"):
        if isinstance(record, str) and record in _KINDS:
            return field(record, child)
    return expand(mapping(mapping(position.get("fields", {})).get(child, {})))


@cache
def read_field(kind: str, path: str) -> Cells:
    declared = field(kind, path)
    if declared:
        return declared
    head, *rest = field_steps(path)
    position = expand(mapping(mapping(kind_cells(kind).get("derived", {})).get(head, {})))
    if not position.get("con"):
        return {}
    for child in rest:
        position = child_field(position, child)
    return position


def path_positions(kind: str, steps: tuple[str, ...], *, reading: bool = False) -> tuple[Cells, ...]:
    if not steps:
        return ()
    positions = ((read_field if reading else field)(kind, steps[0]),)

    def children(position: Cells, key: str) -> Iterable[Cells]:
        if position.get("con") == "OneOf":
            for alternative in cast(list[Cells], position["alternatives"]):
                yield from children(expand(mapping(alternative["type"])), key)
        elif position.get("con") == "Free":
            yield position
        elif child := child_field(position, key):
            yield child

    for key in steps[1:]:
        positions = tuple(item for position in positions for item in children(position, key))
    return tuple(position for position in positions if position)


def common_cells(positions: Sequence[Cells]) -> Cells:
    if not positions:
        return {}
    first, *rest = positions
    return first if all(position == first for position in rest) else {}


def receiver_paths() -> tuple[tuple[str, str], ...]:
    paths: list[tuple[str, str]] = []
    for section in _SECTION_NAMES:
        spec = kind_cells(section)
        for name, raw in mapping(spec.get("fields", {})).items():
            row = expand(mapping(raw))
            if row.get("target") or row.get("length") == 2 or row.get("con") in {"Seq", "OneOf"}:
                if row.get("read_as") != "own":
                    paths.append((section, name))
        paths.extend((section, key) for key in mapping(spec.get("refers", {})))
    return tuple(paths)


def named_type(name: str) -> Cells:
    return expand(mapping(_TYPES[name]))


def binding_source(name: str) -> Cells:
    return mapping(mapping(mapping(_SCHEMA["reading"])["binding_sources"])[name])


def selection_options() -> Cells:
    return mapping(mapping(_TYPES["Selection"])["options"])


def numeric_key(position: Cells) -> bool:
    if position.get("con") == "OneOf":
        return any(
            numeric_key(expand(mapping(alternative["type"])))
            for alternative in cast(list[Cells], position["alternatives"])
        )
    return position.get("type") in {"any", "number", "integer"}


@cache
def derived(kind: str) -> frozenset[str]:
    columns = mapping(_SCHEMA["columns"])
    return frozenset(
        mapping(columns["common"]).keys()
        | mapping(columns.get(kind, {})).keys()
        | mapping(kind_cells(kind).get("derived", {})).keys()
    )


@cache
def relation_fields(kind: str) -> tuple[str, ...]:
    spec = kind_cells(kind)
    return tuple(
        name
        for name, raw in {**mapping(spec.get("fields", {})), **mapping(spec.get("refers", {}))}.items()
        if mapping(expand(mapping(raw)).get("column", {})).get("form") == "relation"
    )


def record_role(
    kind: str, body: Mapping[str, object], has_children: bool, *, name: str | None = None
) -> Cells:
    for role in cast(list[Cells], kind_cells(kind).get("roles", [])):
        if name is not None:
            if role["role"] == name:
                return role
            continue
        when = role["when"]
        if when == "otherwise" or when == "holds_records" and has_children:
            return role
        if when == "has_modes" and any(name in body for name in names(role["requires"])):
            return role
    raise KeyError(kind)


@cache
def column_fields(kind: str) -> Mapping[str, Cells]:
    def walk(fields: Cells, first: str = "") -> dict[str, Cells]:
        result: dict[str, Cells] = {}
        for key, raw in fields.items():
            name = f"{first}.{key}" if first else key
            position = expand(mapping(raw))
            column = mapping(position.get("column", {}))
            if column.get("form") not in {"relation", "ordered_relation", "document"}:
                result[name] = position
            nested = mapping(position.get("fields", {}))
            if position.get("con") == "Record" and any(
                "column" in expand(mapping(value)) for value in nested.values()
            ):
                result.update(walk(nested, name))
        return result

    return walk(mapping(kind_cells(kind).get("fields", {})))


def role_fields(kind: str, role: str) -> Cells:
    for item in cast(list[Cells], kind_cells(kind).get("roles", [])):
        if item["role"] == role:
            return item
    raise KeyError((kind, role))


@cache
def role_states(kind: str, role: str) -> frozenset[str]:
    return frozenset((*names(role_fields(kind, role)["states"]), *generic_fields()))


@cache
def view_sections() -> tuple[str, ...]:
    return tuple(path.split(".")[-1] for path in names(mapping(READING["view"])["sections"]))
