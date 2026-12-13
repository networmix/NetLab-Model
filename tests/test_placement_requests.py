"""The healthy placement subset and its supporting table fields."""

from fractions import Fraction
from pathlib import Path

import pytest
from _composition_inputs import compose_records
from _model_yaml import model_yaml

from netlab_model import (
    Index,
    Model,
    Place,
    Refused,
    ask,
    build_model,
    load_model,
    question_dependencies,
    read_model,
    save_model,
    write_model,
)


def test_ask_requires_one_of_the_questions_in_a_group() -> None:
    model = build_model({"questions": {"g": {"questions": {"q": {"type": "max_scale"}}}}})

    with pytest.raises(Refused) as error:
        ask(model, "/g")

    (issue,) = error.value.refusals
    assert issue.rule == "invalid-question"
    assert issue.message == "ask each question that 'g' holds"
    assert issue.elements == ("g",)
    assert [site.key_path for site in issue.places] == [("questions", "g")]
    assert model.questions.address(model.questions.rows(["g/q"])) == ["g/q"]


def scenario(
    question: dict[str, object], offer: dict[str, object], group: dict[str, object]
) -> dict[str, object]:
    return {
        "network": {
            "nodes": {"a": {}, "b": {}},
            "links": {"w": {"ends": ["a", "b"], "capacity": 10}},
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {
            "set": {
                **group,
                "demands": {
                    "d": {"source": "a", "destination": "b", "rate": 2, **offer},
                },
            }
        },
        "questions": {"fit": {"type": "placement", "demands": "set", **question}},
    }


@pytest.mark.parametrize(("held", "expected"), [({}, 15), ({"scale": 2}, 30), ({"scale": 0}, 0)])
def test_literal_question_scale_multiplies_the_held_scale(held: dict[str, object], expected: int) -> None:
    model = build_model(scenario({"scale": 1.25}, {"rate": 12}, held))
    request = ask(model, "fit")
    assert request.scale == Fraction(5, 4)
    assert request.scale_from == ()
    assert question_dependencies(model) == {"fit": ()}
    assert request.pairs.demand_units(1) == (expected,)


def test_literal_question_scale_keeps_its_decimal_value() -> None:
    model = build_model(scenario({"scale": 0.145}, {"rate": 100}, {}))
    request = ask(model, "fit")
    assert request.scale == Fraction(29, 200)
    assert request.pairs.demand_units(1) == (15,)


@pytest.mark.parametrize(
    ("scale", "rule", "message", "path"),
    [
        (0, "range", "question 'fit' scale must be a finite positive number", ("scale",)),
        (-1, "range", "question 'fit' scale must be a finite positive number", ("scale",)),
        (True, "type", "question 'fit' scale: invalid value shape flag", ("scale",)),
        ("1.25", "invalid-question", "question 'fit' scale: write a question address", ("scale",)),
        (float("inf"), "missing-rule", "expected text, a boolean or a finite number", ("scale",)),
        ({}, "type", "question 'fit' scale: invalid value shape map", ("scale",)),
        (
            {"questions": "prior", "factor": 1.25},
            "type",
            "question 'fit' scale: invalid value shape map",
            ("scale",),
        ),
    ],
)
def test_invalid_literal_scale_points_to_the_written_value(
    scale: object, rule: str, message: str, path: tuple[str, ...]
) -> None:
    with pytest.raises(Refused) as error:
        build_model(scenario({"scale": scale}, {}, {}))
    (issue,) = error.value.refusals
    assert (issue.rule, issue.message) == (rule, message)
    assert issue.places[0].key_path == ("questions", "fit", *path)


def _capacity_question(path: Path | None = None, **fields: object) -> Model:
    document: dict[str, object] = {
        "network": {
            "nodes": {
                "s1": {"attrs": {"group": 10}},
                "s2": {"attrs": {"group": 2}},
                "s3": {"attrs": {"group": 2}},
                "t1": {"attrs": {"group": 10, "text": "10"}},
                "t2": {"attrs": {"group": 2}},
                "unlabelled": {},
            },
        },
        "questions": {
            "capacity": {
                "type": "max_flow",
                "source": {"nodes": ["s3", "s1", "s2"], "group_by": "attrs.group"},
                "mode": "combine",
                "destination": {"nodes": ["t2", "t1"], "group_by": "attrs.group"},
                **fields,
            }
        },
    }
    if path is None:
        return build_model(document)
    path.write_text(model_yaml(document), encoding="utf-8")
    return read_model(path)


def _capacity_pairs(model: Model) -> list[tuple[list[str], list[str]]]:
    flow = ask(model, "capacity").flows
    assert flow is not None and flow.pairs is not None
    return [(model.nodes.address(source), model.nodes.address(target)) for source, target in flow.pairs]


@pytest.mark.parametrize(
    ("group_mode", "mode", "expected"),
    [
        ("per_group", "combine", [(["s2", "s3"], ["t2"]), (["s1"], ["t1"])]),
        ("per_group", "pairwise", [(["s2"], ["t2"]), (["s3"], ["t2"]), (["s1"], ["t1"])]),
        ("group_pairwise", "combine", [(["s2", "s3"], ["t1"]), (["s1"], ["t2"])]),
        ("group_pairwise", "pairwise", [(["s2"], ["t1"]), (["s3"], ["t1"]), (["s1"], ["t2"])]),
    ],
)
def test_max_flow_resolves_each_group_mode_to_ordered_pairs(
    group_mode: str, mode: str, expected: list[tuple[list[str], list[str]]]
) -> None:
    assert _capacity_pairs(_capacity_question(group_mode=group_mode, mode=mode)) == expected


def test_grouped_max_flow_round_trips(tmp_path: Path) -> None:
    model = _capacity_question(destination="t1")
    stored, written = tmp_path / "model.stored", tmp_path / "model.yaml"
    save_model(model, stored)
    written.write_text(write_model(model))
    for restored in (read_model(written), load_model(stored)):
        assert _capacity_pairs(restored) == [(["s2", "s3"], ["t1"]), (["s1"], ["t1"])]
    assert _capacity_pairs(_capacity_question(source="s1")) == [
        (["s1"], ["t2"]),
        (["s1"], ["t1"]),
    ]


def test_max_flow_group_mode_needs_grouping_and_a_pair() -> None:
    with pytest.raises(Refused) as error:
        _capacity_question(group_mode="per_group", source="s1", destination="t1")
    (issue,) = error.value.refusals
    assert issue.rule == "presence"
    assert issue.message == "group_mode applies only with two grouped ends; remove it"
    assert issue.places[0].key_path == ("questions", "capacity", "group_mode")
    with pytest.raises(Refused) as error:
        _capacity_question(
            group_mode="per_group",
            mode="pairwise",
            source={"nodes": "s2", "group_by": "attrs.group"},
            destination={"nodes": "t1", "group_by": "attrs.group"},
        )
    assert error.value.refusals[0].rule == "selection-finds-nothing"


def test_grouped_max_flow_refuses_unusable_ends_and_confusing_labels(tmp_path: Path) -> None:
    with pytest.raises(Refused) as error:
        _capacity_question(
            group_mode="per_group", source={"nodes": ["unlabelled"], "group_by": "attrs.group"}
        )
    assert error.value.refusals[0].rule == "missing-fact"
    assert error.value.refusals[0].elements == ("unlabelled",)
    with pytest.raises(Refused) as error:
        _capacity_question(
            tmp_path / "unknown.yaml", group_mode="per_group", source={"nodes": "s1", "group_by": "unknown"}
        )
    (issue,) = error.value.refusals
    assert issue.rule == "invalid-condition"
    assert issue.places[0].key_path == ("questions", "capacity", "source", "group_by")
    with pytest.raises(Refused) as error:
        _capacity_question(
            tmp_path / "labels.yaml",
            group_mode="group_pairwise",
            destination={"nodes": "t1", "group_by": "attrs.text"},
        )
    (issue,) = error.value.refusals
    assert issue.rule == "type"
    assert issue.message == "write group labels of one type for 's1' and 't1'. Both spell '10'"


def test_max_flow_checks_overlap_on_the_resulting_group_pairs(tmp_path: Path) -> None:
    end = {"nodes": ["s1", "s2"], "group_by": "attrs.group"}
    assert _capacity_pairs(_capacity_question(source=end, destination=end, group_mode="group_pairwise")) == [
        (["s2"], ["s1"]),
        (["s1"], ["s2"]),
    ]
    assert _capacity_pairs(
        _capacity_question(source=end, destination=end, group_mode="per_group", mode="pairwise")
    ) == [
        (["s2"], ["s2"]),
        (["s1"], ["s1"]),
    ]
    with pytest.raises(Refused) as error:
        _capacity_question(tmp_path / "overlap.yaml", source=end, destination=end, group_mode="per_group")
    (issue,) = error.value.refusals
    assert issue.rule == "missing-rule"
    assert issue.message == "write disjoint ends or use mode: pairwise"
    assert issue.places[0].key_path == ("questions", "capacity")


@pytest.mark.parametrize(
    ("field", "value"),
    [("max_loss", 0), ("failures", "cut"), ("demands", "set"), ("max_utilization", 1)],
)
@pytest.mark.parametrize("by_rule", [False, True])
def test_question_groups_refuse_fields_that_belong_to_their_members(
    field: str, value: object, by_rule: bool
) -> None:
    document = scenario({}, {}, {})
    question = {"type": "placement", "demands": "set"}
    group: dict[str, object] = {"attrs": {"suite": "traffic"}, "questions": {"fit": question}}
    document["questions"] = {"g": group}
    document["failures"] = {"cut": {"links": "w"}}
    guidance_field = field
    if by_rule:
        document["rules"] = [{"questions": "g", "set": {field: value}}]
        at = ("rules", Index(0), "set", field)
        if field == "outputs":
            guidance_field = "outputs.edge_flows"
            at = (*at, "edge_flows")
    else:
        group[field] = value
        at = ("questions", "g", field)
    with pytest.raises(Refused) as error:
        build_model(document)
    (issue,) = error.value.refusals
    assert issue.rule == ("not-settable" if by_rule else "rule-refused")
    assert issue.places == (Place("<records#1>", key_path=at),)
    assert issue.message == f"write {guidance_field} on each question the group holds"
    assert issue.elements == ("g",)


def test_question_group_keeps_tags_and_allows_rules_on_questions_it_holds() -> None:
    document = {
        **scenario({}, {}, {}),
        "questions": {"g": {"attrs": {"suite": "traffic"}, "questions": {"fit": {"type": "placement"}}}},
        "rules": [
            {"questions": "g", "set": {"attrs.status": "ready"}},
            {"questions": "g/fit", "set": {"demands": "set"}},
        ],
    }
    model = build_model(document)
    assert model.questions.column("attrs.suite").value_at(0) == "traffic"
    assert model.questions.column("attrs.status").value_at(0) == "ready"
    assert ask(model, "g/fit").demands.rate.decode([0]) == [2]


@pytest.mark.parametrize(
    ("question", "group", "field"),
    [
        ({"alpha_from_step": "setup"}, {}, "alpha_from_step"),
        ({}, {"scale": {"questions": "previous"}}, "scale"),
    ],
)
def test_ask_inputs_still_meet_their_reading_type(
    question: dict[str, object], group: dict[str, object], field: str
) -> None:
    with pytest.raises(Refused) as error:
        build_model(scenario(question, {}, group))
    assert error.value.refusals[0].places[0].key_path[-1] == field


def test_shape_fields_and_stated_scale_are_available_without_ask() -> None:
    model = compose_records(
        scenario({}, {"source": {"nodes": "a", "group_by": "attrs.zone"}}, {"scale": 2}),
        {"network": {"nodes": {"a": {"attrs.zone": "east"}}}},
        {"questions": {"qs": {"questions": {"fit": {"type": "placement", "demands": "set"}}}}},
    )
    assert model.demands.column("source_group_by").decode([1]) == ["attrs.zone"]
    scale = model.demands.column("scale")
    assert scale.decode([0]) == [2]
    assert model.place(int(scale.place[0])).key_path == ("demands", "set", "scale")
    assert model.questions.column("is_group").decode(range(3)) == [False, True, False]
    assert model.demands.address(model.questions.relation("demands").targets_at(2)) == ["set/d"]
    assert len(model.physical.column("end_a").place) == 0
    assert build_model({"components": {"c": {"attrs.ports": 8}}}).components.column("attrs.ports").decode(
        [0]
    ) == [8]


def test_grouped_shared_ends_get_branch_specific_guidance() -> None:
    grouped = {"nodes": ["a", "b"], "group_by": "attrs.metro"}
    document = {
        "network": {"nodes": {"a": {"attrs.metro": "west"}, "b": {"attrs.metro": "west"}}},
        "demands": {"d": {"source": grouped, "destination": "a", "rate": 2, "mode": "combine"}},
    }
    with pytest.raises(Refused) as error:
        build_model(document)
    (refusal,) = error.value.refusals
    assert refusal.rule == "missing-rule"
    assert refusal.places[0].key_path == ("demands", "d")
    assert "write disjoint sources and targets" in refusal.message.lower()
