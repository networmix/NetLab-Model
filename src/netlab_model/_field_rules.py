"""Compiled receiving rules for address execution."""

from dataclasses import dataclass
from functools import cache
from typing import Literal, cast

from ._schema import (
    Cells,
    expand,
    field,
    field_steps,
    generic_fields,
    kind_cells,
    kind_name,
    mapping,
    path_positions,
    read_field,
)

Agreement = Literal[
    "reference",
    "selection",
    "union",
    "blueprint-reference",
    "blueprint-field",
    "written-reference",
    "ends",
    "whole",
    "opaque",
    "expansion",
    "required",
    "holding",
    "candidate",
    "match",
    "parameter",
    "rules",
]


@dataclass(frozen=True, slots=True)
class Receiver:
    target: str
    agreement: Agreement
    scope: str
    population: str = "any"
    cardinality: str = "many"
    empty: str = "refused"

    @property
    def kept(self) -> bool:
        return self.agreement == "written-reference"


@dataclass(frozen=True, slots=True)
class ConditionPath:
    kind: str
    field: str
    position: Cells
    relations: tuple[tuple[str, Receiver], ...]
    steps: tuple[str, ...]
    alternatives: tuple[Cells, ...]


def free_condition_leaf(kind: str, path: str) -> bool:
    if kind:
        resolved = condition_path(kind, path)
        return resolved.position.get("con") == "Free" and len(field_steps(resolved.field)) > 1
    generic = generic_fields()
    return any(expand(mapping(generic.get(step, {}))).get("con") == "Free" for step in field_steps(path)[:-1])


@cache
def condition_path(kind: str, path: str) -> ConditionPath:
    steps: tuple[str, ...] = field_steps(path)
    relations: list[tuple[str, Receiver]] = []
    while len(steps) > 1:
        head, rest = steps[0], steps[1:]
        position = read_field(kind, head)
        if position.get("con") == "Free":
            return ConditionPath(
                kind, ".".join(steps), position, tuple(relations), field_steps(path), (position,)
            )
        if head in equipment_fields(kind):
            for end in range(2, len(steps)):
                prefix = ".".join(steps[:end])
                if equipment_reference(read_field(kind, prefix)):
                    head, rest = prefix, steps[end:]
                    break
        destination = receiver(kind, head)
        if destination is None or destination.agreement == "ends":
            break
        relations.append((head, destination))
        kind, steps = destination.target, rest
    remaining = ".".join(steps)
    alternatives = path_positions(kind, steps, reading=True)
    return ConditionPath(
        kind,
        remaining,
        read_field(kind, remaining),
        tuple(relations),
        field_steps(path),
        alternatives,
    )


@cache
def assignment_phase(kind: str, path: str) -> str:
    position = field(kind, path)
    owner = kind_name(kind)
    column = mapping(position.get("column", {})).get("form")
    input_reference = receiver(kind, path)
    if owner == "node" and column == "effective" and input_reference is not None:
        return "location"
    if owner == "physical" and column == "ordered_relation":
        return "segments"
    if input_reference is not None and input_reference.agreement == "union":
        return "union"
    if owner != "link" and field_steps(path)[0] in equipment_fields(kind):
        return "equipment"
    return {"demand": "demand", "question": "question", "link": "late"}.get(owner, "scalar")


def population_role(kind: str, path: tuple[str, ...]) -> str | None:
    if len(path) != 1:
        return None
    position = field(kind, path[0])
    if not position.get("defining"):
        return None
    if position.get("beside_expand"):
        return "count"
    if position.get("compare") == "expansion":
        return "expand"
    if position.get("target") == "blueprints":
        return "blueprint"
    if expand(mapping(position.get("key", {}))).get("use") == "Path":
        return "params"
    return None


def address_position(position: Cells) -> Cells:
    constructor = position.get("con")
    if constructor in {"Ref", "Sel"}:
        return position
    if constructor == "Seq":
        return address_position(expand(mapping(position["item"])))
    if constructor == "OneOf":
        addresses = [
            address
            for alternative in cast(list[Cells], position["alternatives"])
            if (address := address_position(expand(mapping(alternative["type"]))))
        ]
        if addresses:
            first, *rest = addresses
            relevant = ("target", "scope", "read_as", "population", "takes", "empty")
            if all(all(address.get(key) == first.get(key) for key in relevant) for address in rest):
                return first
    return {}


def equipment_reference(position: Cells) -> bool:
    return (
        position.get("con") == "Ref"
        and position.get("population") == "component"
        and position.get("read_as") == "resolved"
    )


@cache
def equipment_fields(kind: str) -> tuple[str, ...]:
    def contains(position: Cells) -> bool:
        constructor = position.get("con")
        if constructor == "Record":
            return any(
                contains(expand(mapping(child))) for child in mapping(position.get("fields", {})).values()
            )
        if constructor == "Map":
            return contains(expand(mapping(position["value"])))
        if constructor == "OneOf":
            return any(
                contains(expand(mapping(part["type"])))
                for part in cast(list[Cells], position["alternatives"])
            )
        return equipment_reference(position)

    return tuple(
        name
        for name, raw in mapping(kind_cells(kind).get("fields", {})).items()
        if contains(expand(mapping(raw)))
    )


def end_position(position: Cells) -> bool:
    return position.get("compare") == "ends" or (
        position.get("length") == 2 and position.get("binding") == ["address"]
    )


@cache
def receiver(kind: str, key: str) -> Receiver | None:
    position = field(kind, key)
    result = position_receiver(position)
    if result is not None:
        return result
    if key in mapping(kind_cells(kind).get("holds", {})):
        return Receiver(key, "selection", "holder")
    return None


def position_receiver(position: Cells) -> Receiver | None:
    address = address_position(position)
    if not address or isinstance(address.get("target"), list):
        return None
    constructor = position["con"]
    phase = address.get("read_as")
    agreement: Agreement
    if end_position(position):
        agreement = "ends"
    elif position.get("combine") == "union":
        agreement = "union"
    elif phase == "kept":
        agreement = "written-reference"
    elif constructor == "Sel" or position.get("identity") == "written":
        agreement = "selection"
    else:
        agreement = "reference"
    raw_population = cast(str, address.get("draws", address["population"]))
    population = (
        "leaves" if raw_population in {"leaves", "leaves_if_forwarding", "every_demand"} else raw_population
    )
    if address["takes"] == "token":
        population = "family"
    return Receiver(
        cast(str, address["target"]).split(".")[-1],
        agreement,
        cast(str, address["scope"]),
        population,
        cast(str, address["takes"]),
        cast(str, address["empty"]),
    )


def require_receiver(kind: str, key: str) -> Receiver:
    result = receiver(kind, key)
    if result is None:
        raise KeyError((kind, key))
    return result
