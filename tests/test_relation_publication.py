"""A publication keeps the row set, earlier assignments and their origins."""

from itertools import product
from typing import Any
from unittest.mock import patch

import pytest
import yaml

from netlab_model import Index, Place, Refused, _assembly, _sections, build_model, read_document, view_digest
from netlab_model._dependencies import FixedRelations
from netlab_model._patterns import Pattern, overlaps
from netlab_model._records import Entry


def _input(doc: dict[str, Any], text: bool) -> Any:
    return read_document(yaml.safe_dump(doc, sort_keys=False), name="network.yaml") if text else doc


def test_grouped_roots_cover_the_same_queries_as_their_individual_writers() -> None:
    group = FixedRelations()
    group.roots.update(("first", "second", "third"))
    group.representative = (("first", None),)
    steps = (
        ("first", None),
        ("second", None),
        ("third", (1,)),
        ("other", None),
        ("*", None),
        ("**", None),
        ("$name", None),
    )
    for length in range(5):
        for query in product(steps, repeat=length):
            pattern: Pattern = query
            represented = (
                overlaps(pattern, group.representative) or group.alias("physical", pattern) is not None
            )
            assert represented == any(overlaps(pattern, ((name, None),)) for name in group.roots), query
            assert group.alias("nodes", pattern) is None


@pytest.mark.parametrize("text", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("via", ["second", "**/second", "second/**", "/second/**/**", "**/second/**"])
def test_match_waits_for_every_carrier_covered_by_a_group(via: str, reverse: bool, text: bool) -> None:
    physical = {
        "P": {},
        "Q": {},
        "R": {},
        "first": {"ends": ["P", "Q"], "length": 2},
        "second": {"ends": ["P", "R"], "length": 3},
    }
    doc: dict[str, Any] = {
        "physical": dict(reversed(physical.items())) if reverse else physical,
        "network": {
            "nodes": {"a": {"location": "P"}, "b": {"location": "R"}},
            "links": {"w": {"ends": ["a", "b"], "capacity": 5, "via": via}},
        },
        "rules": [{"links": "w", "match": {"via.ends": ["P", "R"]}, "set": {"attrs.checked": True}}],
    }
    with patch("netlab_model._evaluation.assemble_tables", wraps=_assembly.assemble_tables) as tables:
        model = build_model(_input(doc, text))
    assert tables.call_count == 1
    assert model.links.column("attrs.checked").decode([0]) == [True]


@pytest.mark.parametrize("text", [False, True])
def test_recursive_course_still_detects_its_own_ends(text: bool) -> None:
    doc: dict[str, Any] = {
        "physical": {
            "P": {},
            "Q": {},
            "R": {},
            "left": {"ends": ["P", "Q"], "length": 2},
            "right": {"ends": ["Q", "R"], "length": 3},
            "course": {"segments": ["**/left", "**/right"], "ends": ["P", "R"]},
        },
        "network": {"nodes": {"a": {}}},
        "rules": [{"nodes": "a", "set": {"attrs.checked": True}}],
    }
    with pytest.raises(Refused) as refused:
        build_model(_input(doc, text))
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message, issue.places[0].key_path) == (
        "cycle",
        "dependency cycle: physical/course ends reads physical.relation:ends from physical/course ends",
        ("physical", "course", "ends"),
    )


def _conditional_component(kind: str) -> dict[str, Any]:
    items: dict[str, Any] = {
        "a": {},
        "b": {"hardware": {"component": {"components": "*", "match": {"attrs.chosen": True}}}},
    }
    doc: dict[str, Any] = {
        "components": {"O": {}, "P": {}},
    }
    if kind == "physical":
        doc[kind] = items
    elif kind == "links":
        for item in items.values():
            item.update(ends=["x", "y"], capacity=4)
        doc["network"] = {"nodes": {"x": {}, "y": {}}, "links": items}
    else:
        doc["network"] = {"nodes": items}
    doc["rules"] = [
        {kind: "a", "set": {"hardware.component": "O"}},
        {"components": "P", "set": {"attrs.chosen": True}},
    ]
    return doc


@pytest.mark.parametrize("text", [False, True])
@pytest.mark.parametrize("kind", ["nodes", "physical", "links"])
def test_declared_and_assigned_equipment_share_one_view(kind: str, text: bool) -> None:
    doc = _conditional_component(kind)
    with patch("netlab_model._evaluation.assemble_tables", wraps=_assembly.assemble_tables) as tables:
        model = build_model(_input(doc, text))
    assert tables.call_count == 1
    table = model.tables()[kind]
    rows = table.rows(["a", "b"])
    assert table.column("hardware").decode(rows) == [{"component": "O"}, {"component": "P"}]
    assert table.column("hardware.component").decode(rows) == ["O", "P"]
    if kind == "nodes":
        assert view_digest(model) == "sha256:ae38435506ac59a30496cfb6d35c7048fc5c56e6716db26a26b4bad0dc01ead9"
        source = "network.yaml" if text else "<records#1>"
        rule = Place(
            source, 16 if text else 0, 25 if text else 0, ("rules", Index(0), "set", "hardware", "component")
        )
        root = Place(source, 9 if text else 0, 9 if text else 0, ("network", "nodes", "b", "hardware"))
        leaf = Place(source, 10 if text else 0, 11 if text else 0, (*root.key_path, "component"))
        for path, declared in (("hardware", root), ("hardware.component", leaf)):
            column = table.column(path)
            assert [model.place(int(code)) for code in column.place] == [rule, declared]
            for i, expected in enumerate(column.decode(rows)):
                assert table.effective_at(path, i) == (expected, (int(column.place[i]),))


@pytest.mark.parametrize("text", [False, True])
def test_unrelated_equipment_is_resolved_and_refused_once(text: bool) -> None:
    doc = _conditional_component("nodes")
    del doc["rules"][0]
    doc["network"]["nodes"]["a"] = {"hardware": {"component": "missing"}}
    with (
        patch("netlab_model._evaluation.assemble_tables", wraps=_assembly.assemble_tables) as tables,
        patch.object(_sections, "component_targets", wraps=_sections.component_targets) as targets,
        pytest.raises(Refused) as refused,
    ):
        build_model(_input(doc, text))
    assert tables.call_count == 1
    assert (
        sum(
            1 for c in targets.call_args_list if isinstance(c.args[1], Entry) and c.args[1].value == "missing"
        )
        == 1
    )
    (issue,) = refused.value.refusals
    source = "network.yaml" if text else "<records#1>"
    mark = Place(
        source, 8 if text else 0, 20 if text else 0, ("network", "nodes", "a", "hardware", "component")
    )
    assert (issue.rule, issue.message, issue.places, issue.elements, issue.missing_rule) == (
        "name-does-not-resolve",
        "reference: 'missing' names no record. Write the address of a defined component.",
        (mark,),
        ("missing",),
        None,
    )


def test_a_link_equipment_read_observes_its_own_level() -> None:
    doc = _conditional_component("links")
    doc["rules"][0]["links"] = "b"
    with pytest.raises(Refused) as refused:
        build_model(doc)
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message, issue.places[0].key_path) == (
        "selection-finds-nothing",
        "hardware.component must name one component. Write a name or selection that finds one component.",
        ("network", "links", "b", "hardware", "component"),
    )


def test_question_roster_preserves_other_questions_assignments() -> None:
    doc: dict[str, Any] = {
        "network": {"nodes": {"a": {}, "b": {}}},
        "demands": {name: {"source": "a", "destination": "b", "rate": 1} for name in ("d", "e")},
        "questions": {
            "t": {"type": "placement", "demands": {"demands": "e", "match": {"attrs.chosen": True}}},
            "u": {"type": "placement"},
        },
        "rules": [
            {"questions": "u", "set": {"demands": "d"}},
            {"demands": "e", "set": {"attrs.chosen": True}},
        ],
    }
    with patch("netlab_model._evaluation.assemble_tables", wraps=_assembly.assemble_tables) as tables:
        model = build_model(doc)
    assert tables.call_count == 1
    roster = model.questions.relation("demands")
    assert [model.demands.address(roster.targets_at(i)) for i in range(2)] == [["e"], ["d"]]
    assert [model.place(int(roster.pool[int(code)][0])).key_path for code in roster.places] == [
        ("questions", "t", "demands"),
        ("rules", Index(0), "set", "demands"),
    ]
