"""Exercise comparable field forms in the ordinary test suite."""

from pathlib import Path
from typing import Any

import pytest
from field_twins import Position, check_foreign, check_supplier, check_writer, positions, sample

_POSITIONS = tuple(positions())
_MEMBERS = {
    "node",
    "link",
    "physical",
    "domain",
    "demand",
    "failure",
    "question",
    "requirement",
    "component",
    "result",
    "candidate",
}


def _counted_positions() -> list[Position]:
    return [
        p
        for p in _POSITIONS
        if p.kind in _MEMBERS
        and p.source != "holding"
        and p.row.get("con") in {"Ref", "Sel"}
        and p.row.get("read_as") in {"kept", "resolved"}
        and p.row.get("target") != "blueprints"
        and all(slot.form in {"field", "item", "value"} for slot in p.path)
        and all(slot.parent.get("role") != "set" for slot in p.path)
    ]


def _supplied_scalars() -> list[Any]:
    cases: list[Any] = []
    for p in _POSITIONS:
        name = p.path[0].name
        if (
            p.kind not in _MEMBERS
            or p.kind == "candidate"
            or p.row.get("con") != "Scalar"
            or p.row.get("type") in {"digest_value", "any"}
            or p.source == "holding"
            or p.row.get("read_as") in {"generic", "own", "refused"}
            or p.row.get("binding") == []
            or name in {"count", "expand", "params", "attrs"}
            or any(slot.form == "key" or slot.parent.get("role") == "set" for slot in p.path)
            # Only a physical element has the length that a rate counts along.
            or (p.kind != "physical" and any(slot.name == "rate" for slot in p.path[1:-1]))
            or any(
                slot.parent.get("read_as") in {"generic", "own", "refused"}
                or slot.parent.get("con") in {"Ref", "Sel"}
                for slot in p.path
            )
        ):
            continue
        material = sample(p.row)
        operand = p.row["type"]
        invalid: int | str = (
            3 if operand in {"flag", "name", "address", "path", "text", "sha256"} else "wrong"
        )
        if p.kind == "question" and name == "scale" and operand == "number":
            invalid = -1
        if type(material) is int or isinstance(material, str):
            cases.append(pytest.param(p, material, id=p.label + "/valid"))
        cases.append(pytest.param(p, invalid, id=p.label + "/invalid"))
    return cases


def _foreign_scalars() -> list[Any]:
    cases: list[Any] = []
    for p in _POSITIONS:
        if p.kind in {"type", "vars", "rule"}:
            continue
        if any(slot.form == "key" for slot in p.path[:-1]):
            continue  # A selector mapping itself cannot be a key in an input map.
        member_envelope = p.kind in _MEMBERS and len(p.path) == 1 and p.path[0].name == "expand"
        if p.row.get("con") != "Scalar" and not member_envelope:
            continue
        for label, value in (
            ("whole-float", 2.0),
            ("negative", -1),
            ("text", "wrong"),
            ("map", {"other": 1}),
            ("null", None),
        ):
            if label == "map" and p.path[-1].form == "key":
                continue  # A producer mapping cannot represent an unhashable key.
            cases.append(pytest.param(p, value, id=p.label + "/" + label))
    return cases


@pytest.mark.parametrize("position", _counted_positions(), ids=lambda p: p.label)
def test_counted_and_keyed_members_have_agreeing_values_at_distinct_keys(position: Position) -> None:
    check_supplier(position, "", "keyed")


@pytest.mark.parametrize(("position", "value"), _supplied_scalars())
def test_written_and_column_values_obey_the_same_type(position: Position, value: Any) -> None:
    check_supplier(position, value, "column")


@pytest.mark.parametrize(("position", "value"), _foreign_scalars())
def test_field_input_refuses_without_foreign_exception(
    position: Position, value: object, tmp_path: Path
) -> None:
    check_foreign(position, value, tmp_path)


@pytest.mark.parametrize("rows", [16, 256])
def test_writer_uses_retained_declarations(rows: int, tmp_path: Path) -> None:
    check_writer(tmp_path, rows)
