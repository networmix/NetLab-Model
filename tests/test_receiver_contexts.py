"""Receiver contexts at the declaration and tool-selection boundaries."""

import pytest

from netlab_model import Refused, build_model, select


@pytest.mark.parametrize("axis", ({"count": 2}, {"expand": {"vars": [{"k": [1, 2]}]}}))
@pytest.mark.parametrize("wrapped", (False, True))
@pytest.mark.parametrize("receiving", ("question-demands", "domain-links"))
def test_bound_receiver_forms_share_the_declaring_row(
    receiving: str, wrapped: bool, axis: dict[str, object]
) -> None:
    records: dict[str, object]
    if receiving == "question-demands":
        expr = {"demands": "d[$k]"} if wrapped else "d[$k]"
        records = {
            "network": {"nodes": {"a": {}, "b": {}}},
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {"d": {"count": 2, "source": "a", "destination": "b", "rate": 1}},
            "questions": {"q": {**axis, "type": "placement", "demands": expr}},
        }
        if "count" in axis:
            _refuse_implicit_axis(records)
            return
        model = build_model(records)
        table, target = model.questions, model.demands
        relation = table.relation("demands")
        expected = ["d[1]", "d[2]"]
    else:
        expr = {"links": "site/w[$k]"} if wrapped else "site/w[$k]"
        records = {
            "network": {
                "nodes": {
                    "site": {
                        "nodes": {"a": {}, "b": {}},
                        "links": {"w": {"count": 2, "ends": ["a", "b"], "capacity": 10}},
                    }
                }
            },
            "domains": {"D": {**axis, "links": expr}},
        }
        if "count" in axis:
            _refuse_implicit_axis(records)
            return
        model = build_model(records)
        table, target = model.domains, model.links
        relation = table.relation("links")
        expected = ["site/w[1]", "site/w[2]"]
    assert [target.address(relation.targets_at(i)) for i in range(len(table))] == [[x] for x in expected]


def _refuse_implicit_axis(records: dict[str, object]) -> None:
    with pytest.raises(Refused, match="expand.vars") as error:
        build_model(records)
    assert error.value.refusals[0].rule == "unbound-variable"


def test_relative_match_operand_uses_repeated_holder() -> None:
    document = {
        "domains": {
            "g": {
                "count": 2,
                "domains": {"x": {}, "y": {"domains": {"domains": "x", "match": {"address": "x"}}}},
            }
        }
    }
    with pytest.raises(Refused) as error:
        build_model(document)
    assert error.value.refusals[0].elements == ("address",)
    model = build_model(
        {
            "physical": {"wing": {"physical": {"room": {}}}, "outside": {}},
            "network": {"nodes": {"a": {"location": "wing/room"}, "b": {"location": "outside"}}},
            "domains": {
                "g": {"count": 2, "domains": {"y": {"nodes": {"nodes": "**", "match": {"location": "wing"}}}}}
            },
        }
    )
    rows = model.domains.rows(["g/y"])
    relation = model.domains.relation("nodes")
    assert [model.nodes.address(relation.targets_at(int(row))) for row in rows] == [["a"], ["a"]]


@pytest.mark.parametrize(
    ("expression", "location"),
    (
        ("$s", "a"),
        ("$s/*", "a/room"),
        ("edge[$s]", "edge[a]"),
    ),
)
def test_bound_match_address_form_reads_declaring_scope(expression: str, location: str) -> None:
    model = build_model(
        {
            "physical": {"a": {"physical": {"room": {}}}, "edge": {"expand": {"vars": [{"label": ["a"]}]}}},
            "network": {"nodes": {"n": {"location": location}}},
            "domains": {
                "D": {"expand": {"vars": [{"s": ["a"]}]}, "nodes": {"match": {"location": expression}}}
            },
        }
    )
    assert model.nodes.address(model.domains.relation("nodes").targets) == ["n"]


@pytest.mark.parametrize("match", ({"attrs.x": {"a": 1}}, {"attrs": {"x": {"a": 1}}}))
def test_tag_map_condition_is_refused_in_both_spellings(match: object) -> None:
    model = build_model({"physical": {"p": {"attrs.x": {"a": 1}}}})
    with pytest.raises(Refused) as error:
        select(model, {"physical": "**", "match": match})
    assert [issue.rule for issue in error.value.refusals] == ["invalid-condition"]


@pytest.mark.parametrize("receiving", ("domains", "failures"))
def test_empty_rule_applies_to_each_bound_writer(receiving: str) -> None:
    doc = {
        "network": {"nodes": {"east": {"attrs.live": True}, "west": {"attrs.live": False}}},
        receiving: {
            "f": {
                "expand": {"vars": [{"site": ["east", "west"]}]},
                "nodes": {"nodes": "$site", "match": {"attrs.live": True}},
                **({"any": "all"} if receiving == "failures" else {}),
            }
        },
    }
    with pytest.raises(Refused) as error:
        build_model(doc)
    (refusal,) = error.value.refusals
    assert refusal.rule == "selection-finds-nothing"
    if receiving == "domains":
        assert refusal.elements == ("f[west]",)
    else:
        assert refusal.places[0].key_path == ("failures", "f", "nodes")
