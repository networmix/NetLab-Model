"""Public descriptions of the model language from its field rules."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from typing import cast

from ._schema import (  # pyright: ignore[reportPrivateUsage]
    _KINDS,  # pyright: ignore[reportPrivateUsage]
    ASK,
    HOLDS,
    Cells,
    expand,
    generic_fields,
    mapping,
    names,
    role_fields,
)

_CONSTRUCTORS = {"Ref": "reference", "Sel": "selection", "Record": "record", "Map": "map", "Seq": "list"}


@dataclass(frozen=True, slots=True)
class Field:
    """Description of a field in a model record."""

    path: str
    label: str
    types: tuple[str, ...]
    allowed: tuple[object, ...]
    unit: str | None
    default: object
    derived: str | None
    unwritten: str | None
    question_types: tuple[str, ...]
    description: str | None


def _positions(
    path: tuple[str, ...], raw: Cells, seen: frozenset[str] = frozenset(), measurement: object = None
) -> Iterator[tuple[tuple[str, ...], Cells]]:
    spec = expand(raw)
    if spec.get("read_as") == "refused":
        return
    measurement = spec.get("measurement", measurement)
    visible = spec
    if measurement is not None and spec.get("type") in ("number", "integer"):
        visible = {**spec, "measurement": measurement}
    yield path, visible
    use = cast(str | None, raw.get("use"))
    if use in seen:
        return
    if use:
        seen = seen | {use}
    con = spec.get("con")
    if con == "Record":
        children = mapping(spec.get("fields", {}))
    elif con == "Map":
        children = {"*": spec["value"]}
    elif con == "Seq":
        children = {"[]": spec["item"]}
    elif con == "OneOf":
        for variant in cast(list[Cells], spec["alternatives"]):
            yield from _positions(path, mapping(variant["type"]), seen, measurement)
        return
    else:
        return
    for name, child in children.items():
        yield from _positions((*path, name), mapping(child), seen, measurement)


def _first(positions: list[Cells], name: str) -> object:
    return next((spec[name] for spec in positions if name in spec), None)


def _label(name: str) -> str:
    acronyms = {"as", "bgp", "fib", "igp", "spf", "te", "wcmp"}
    words = [word.upper() if word in acronyms else word for word in name.split("_")]
    text = " ".join(words)
    return text[:1].upper() + text[1:]


def _catalog() -> Iterator[Field]:
    question_roles = mapping(role_fields("question", "answering")["fields_by_type"])
    question_types = names(mapping(ASK["question"])["type"])
    sources = {"generic": generic_fields()}
    for kind, raw in _KINDS.items():
        spec = mapping(raw)
        sources[kind] = {
            **mapping(spec.get("fields", {})),
            **mapping(spec.get("refers", {})),
        }
    rule = dict(sources["rule"])
    selector = mapping(rule.pop("selector"))
    for kind in names(selector["keys"]):
        rule[kind] = {**selector, "target": kind}
    sources["rule"] = rule
    catalog: dict[tuple[str, ...], list[Cells]] = defaultdict(list)
    for kind, declared in sources.items():
        for name, raw in declared.items():
            for path, spec in _positions((kind, name), mapping(raw)):
                catalog[path].append(spec)
    holding: Cells = {"con": "Map", "value": {"con": "Record"}}
    for kind, raw in _KINDS.items():
        section = str(mapping(raw)["section"]).split(".")[-1]
        for held in sorted(HOLDS.get(section, ())):
            for path, spec in _positions((kind, held), holding):
                catalog[path].append(spec)
    for path, specs in catalog.items():
        section, name, *_ = path
        types = tuple(
            dict.fromkeys(
                str(spec["type"])
                if spec.get("con") == "Scalar"
                else _CONSTRUCTORS.get(str(spec.get("con")), str(spec.get("con")))
                for spec in specs
                if spec.get("con") not in {"OneOf", None}
            )
        )
        allowed = tuple(dict.fromkeys(item for spec in specs for item in names(spec.get("allowed", []))))
        unwritten = _first(specs, "unwritten")
        rule: Cells = cast(Cells, unwritten) if isinstance(unwritten, dict) else {}
        usable = ()
        if section == "question":
            usable = tuple(q for q in question_types if name == "type" or name in names(question_roles[q]))
        yield Field(
            ".".join(path),
            cast(str | None, _first(specs, "label")) or _label(path[-1]),
            types,
            allowed,
            cast(str | None, _first(specs, "measurement")),
            _first(specs, "default"),
            cast(str | None, rule.get("derived")),
            cast(str | None, rule.get("else") if rule else unwritten or _first(specs, "absent")),
            usable,
            cast(str | None, _first(specs, "description")),
        )


def fields(path: str | None = None) -> tuple[Field, ...]:
    """Describe written fields, optionally under a singular kind or dotted path.

    A map value uses `*` and a list item uses `[]` in a path. Alternative
    types of one field share one description. Units such as `time` refer to
    the model's unit declarations.
    """
    prefix = path or ""
    return tuple(
        field
        for field in _catalog()
        if path is None or field.path == prefix or field.path.startswith(prefix + ".")
    )
