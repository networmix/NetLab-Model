"""Read physical models as files and as producer records."""

from __future__ import annotations

from pathlib import Path
from typing import Required, TypedDict, cast

import pytest
import yaml

from netlab_model import Absent, Index, Model, Place, Refused, build_model, read_model, select

PathKey = str | int | float


UNKNOWN_FIELD_CASES: dict[str, tuple[dict[str, object], tuple[str, ...]]] = {
    "length_km": ({"physical": {"duct": {"length_km": 3}}}, ("physical", "duct", "length_km")),
    "holds": ({"physical": {"hall": {"holds": {}}}}, ("physical", "hall", "holds")),
    "among": ({"network": {"links": {"mesh": {"among": "X"}}}}, ("network", "links", "mesh", "among")),
    "alpha_from_step": (
        {"questions": {"p": {"alpha_from_step": "run"}}},
        ("questions", "p", "alpha_from_step"),
    ),
}


@pytest.mark.parametrize("field", UNKNOWN_FIELD_CASES)
def test_unknown_field_is_an_ordinary_refusal(field: str) -> None:
    document, path = UNKNOWN_FIELD_CASES[field]
    with pytest.raises(Refused) as error:
        build_model(document)
    (issue,) = error.value.refusals
    assert issue.rule == "unknown-key"
    assert issue.places == (Place("<records#1>", key_path=path),)
    label = {"physical": "physical", "links": "link", "questions": "question"}[path[-3]]
    assert issue.message == f"{label} {path[-2]!r}: undeclared field {field!r}"


class PhysicalExpectation(TypedDict, total=False):
    status: Required[str]
    word: str
    say: str
    issues: list[tuple[str, list[PathKey]]]
    reports: list[tuple[str, list[PathKey], list[str]]]
    links: dict[str, dict[str, list[str] | str | int]]
    roster: dict[str, str | list[str]]
    known_end: dict[str, str]


class PhysicalCase(TypedDict):
    id: str
    model: dict[str, object]
    expected: PhysicalExpectation


_FIXTURES = Path(__file__).parent / "data" / "physical-models.yaml"
_CASES = cast(list[PhysicalCase], yaml.safe_load(_FIXTURES.read_text()))


def _path(place: Place) -> list[PathKey]:
    return [step.position if isinstance(step, Index) else step for step in place.key_path]


@pytest.mark.parametrize("case", _CASES, ids=[case["id"] for case in _CASES])
@pytest.mark.parametrize("from_file", [False, True])
def test_physical_model(case: PhysicalCase, from_file: bool, tmp_path: Path) -> None:
    def read() -> Model:
        if from_file:
            path = tmp_path / "model.yaml"
            path.write_text(yaml.safe_dump(case["model"]), encoding="utf-8")
            return read_model(path)
        return build_model(case["model"])

    expected = case["expected"]
    if expected["status"] == "refused":
        with pytest.raises(Refused) as error:
            read()
        if "say" in expected:
            assert all(expected["say"] in refusal.message for refusal in error.value.refusals)
        if "word" in expected:
            assert {issue.rule for issue in error.value.refusals} == {expected["word"]}
        else:
            assert "issues" in expected
            assert [[issue.rule, _path(issue.places[0])] for issue in error.value.refusals] == expected[
                "issues"
            ]
        return

    model = read()
    for name, fields in expected.get("links", {}).items():
        (row,) = model.links.rows([name]).tolist()
        for field, value in fields.items():
            if field == "runs_over":
                assert model.physical.address(model.links.relation(field).targets_at(row)) == value
            elif field == "via.length":
                (carrier,) = model.links.relation("via").targets_at(row)
                assert model.physical.effective("length").value.decode([carrier]) == [value]
            else:
                assert model.links.effective(field).value.decode([row]) == [value]
    if "roster" in expected:
        roster = expected["roster"]
        table = model.tables()[cast(str, roster["table"])]
        (row,) = table.rows([cast(str, roster["row"])]).tolist()
        assert model.nodes.address(table.relation("nodes").targets_at(row)) == roster["nodes"]
    if "known_end" in expected:
        end = expected["known_end"]
        (row,) = model.physical.rows([end["row"]]).tolist()
        effect = model.physical.effective("ends")
        assert not (effect.value.state[row] == 1)
        assert effect.value.decode([row]) == [(Absent(), end["place"])]


def test_dotted_circuit_count_written_as_a_whole_float() -> None:
    model = build_model(
        {
            "physical": {"p": {}, "q": {}, "f": {"ends": ["p", "q"]}},
            "network": {
                "nodes": {"a": {"location": "p"}, "b": {"location": "q"}},
                "links": {"line": {"ends": ["a", "b"], "capacity": 14, "via.f": 2.0}},
            },
        }
    )
    assert model.links.effective("capacity").value.decode([0]) == [14]


def test_via_refuses_a_place_and_reads_an_element_with_ends() -> None:
    link: dict[str, object] = {"ends": ["a", "b"], "capacity": 10, "via": "P"}
    document: dict[str, object] = {
        "network": {"nodes": {"a": {"location": "P"}, "b": {"location": "Q"}}, "links": {"l": link}},
        "physical": {"P": {}, "Q": {}, "carrier": {"ends": ["P", "Q"]}},
    }
    with pytest.raises(Refused) as error:
        build_model(document)
    (issue,) = error.value.refusals
    assert issue.rule == "wrong-kind"
    assert "Write its ends or name an element with ends" in issue.message
    assert [spot.key_path for spot in issue.places] == [("network", "links", "l", "via")]
    assert issue.elements == ("P",)

    link["via"] = "carrier"
    model = build_model(document)
    assert model.physical.address(model.links.relation("runs_over").targets_at(0)) == ["carrier"]


@pytest.mark.parametrize("circuits", [False, True], ids=["via", "circuits-via"])
@pytest.mark.parametrize("segment", [False, True], ids=["place", "segment"])
def test_link_carrier_requires_its_own_or_inherited_ends(circuits: bool, segment: bool) -> None:
    link: dict[str, object] = {"ends": ["a", "b"], "capacity": 10, "via": {"r": 1} if circuits else "r"}
    path = ("network", "links", "l", "via", "r") if circuits else ("network", "links", "l", "via")
    physical: dict[str, object] = {"r": {"length": 42}}
    if segment:
        physical["course"] = {"segments": ["r"]}
    document: dict[str, object] = {
        "network": {"nodes": {"a": {}, "b": {}}, "links": {"l": link}},
        "physical": physical,
    }

    with pytest.raises(Refused, match="Write its ends") as error:
        build_model(document)
    (issue,) = error.value.refusals
    assert issue.rule == "wrong-kind"
    assert [spot.key_path for spot in issue.places] == [path]
    assert issue.elements == ("r",)


@pytest.mark.parametrize("circuits", [False, True], ids=["via", "circuits-via"])
def test_link_can_run_over_a_rail_with_ends_from_its_holder(circuits: bool) -> None:
    rail = "duct/rail"
    carrier = {"capacity": 10, "via": {rail: 1}} if circuits else {"capacity": 10, "via": rail}
    model = build_model(
        {
            "network": {
                "nodes": {"a": {"location": "P"}, "b": {"location": "Q"}},
                "links": {"l": {"ends": ["a", "b"], **carrier}},
            },
            "physical": {"P": {}, "Q": {}, "duct": {"ends": ["P", "Q"], "physical": {"rail": {}}}},
        }
    )
    assert model.physical.address(model.links.relation("runs_over").targets_at(0)) == [rail]
    assert model.physical.effective("ends").value.decode(model.physical.rows([rail])) == [("P", "Q")]
    assert model.links.effective("capacity").value.decode([0]) == [10]


@pytest.mark.parametrize("by_circuits", [False, True])
def test_reference_kind_reaches_all_held_descendants(by_circuits: bool) -> None:
    rail = "sheath/core/inner"
    carrier = {"capacity": 14, "via": {rail: 2}} if by_circuits else {"via": rail, "capacity": 10}
    physical: dict[str, object] = {
        "P": {},
        "Q": {},
        "sheath": {"ends": ["P", "Q"], "length": 9, "physical": {"core": {"physical": {"inner": {}}}}},
    }
    model = build_model(
        {
            "physical": physical,
            "network": {
                "nodes": {"a": {"location": "P"}, "b": {"location": "Q"}},
                "links": {"line": {"ends": ["a", "b"], **carrier}},
            },
        }
    )
    assert model.physical.address(model.links.relation("runs_over").targets_at(0)) == [rail]
    carrier_rows = model.physical.rows(["sheath", "sheath/core", rail])
    assert model.physical.effective("ends").value.decode(carrier_rows) == [("P", "Q")] * 3


def test_segment_kind_inheritance_is_checked_without_via() -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "physical": {
                    "P": {},
                    "Q": {},
                    "sheath": {"ends": ["P", "Q"], "physical": {"core": {}}},
                    "path": {"segments": ["sheath"]},
                },
                "network": {"nodes": {"reader": {"location": "sheath/core"}}},
            }
        )
    assert [[issue.rule, _path(issue.places[0])] for issue in error.value.refusals] == [
        ["wrong-kind", ["network", "nodes", "reader", "location"]]
    ]


def test_match_uses_the_effective_end_slots() -> None:
    model = build_model(
        {
            "physical": {
                "a": {},
                "j": {},
                "b": {},
                "k": {},
                "s": {"ends": ["a", "j"]},
                "t": {"ends": ["j", "b"]},
                "u": {"ends": ["k", "a"]},
                "half": {"segments": ["u", "s", "t"]},
                "whole": {"segments": ["s", "t"]},
            }
        }
    )

    def names(ends: list[object]) -> list[str]:
        return model.physical.address(
            select(model, {"physical": ["half", "whole"], "match": {"ends": ends}}).rows
        )

    assert names(["a", "b"]) == ["whole"]
    assert names(["k", "b"]) == ["half"]
    assert names([{"exists": False}, "b"]) == []
    assert names([{"not": "k"}, "b"]) == ["whole"]


@pytest.mark.parametrize(("kind", "extra"), [("domains", {}), ("failures", {"any": "all"})])
def test_roster_list_covers_the_branch_missing_a_step(kind: str, extra: dict[str, str]) -> None:
    model = build_model(
        {
            "network": {
                "nodes": {
                    "north": {"nodes": {"rack": {"nodes": {"port": {}}}}},
                    "south": {"nodes": {"rack": {"nodes": {"other": {}}}}},
                }
            },
            kind: {"set": {"nodes": ["*/rack/port", "south/rack/other"], **extra}},
        }
    )
    assert model.nodes.address(model.tables()[kind].relation("nodes").targets_at(0)) == [
        "north/rack/port",
        "south/rack/other",
    ]
