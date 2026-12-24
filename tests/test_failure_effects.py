"""Small networks with independently known actions of individual answer causes."""

from fractions import Fraction
from typing import Any
from unittest.mock import patch

import pytest

from netlab_model import FailureAction, FailureChoice, FailureEffects, ask, build_model
from netlab_model._consequences import Consequences


def _document() -> dict[str, Any]:
    return {
        "network": {"nodes": {"a": {}, "b": {}}, "links": {"ab": {"ends": ["a", "b"], "capacity": 10}}},
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "a", "destination": "b", "rate": 1}},
        "failures": {"pick": {"links": "ab"}},
        "questions": {"q": {"type": "placement", "demands": "d", "failures": "pick"}},
    }


def _cause(**element: object) -> dict[str, object]:
    return {"failure": "pick", "effect": "down", "element": element}


def _action(effects: FailureEffects, **element: str) -> FailureAction:
    choice = effects.resolve(_cause(**element))
    assert isinstance(choice, FailureChoice) and choice.action.resolved
    return choice.action


def test_nested_holders_compare_by_the_largest_complete_unit() -> None:
    doc = _document()
    simple = FailureEffects(build_model(doc))
    doc["network"] = {
        "nodes": {name: {"nodes": {"pop": {"nodes": {"r": {"count": 2}}}}} for name in "ab"},
        "links": {
            "ab": {
                "ends": ["a", "b"],
                "links": {
                    "middle": {
                        "ends": ["a/pop", "b/pop"],
                        "links": {"wire": {"ends": ["a/pop/r", "b/pop/r"], "capacity": 5}},
                    }
                },
            }
        },
    }
    doc["demands"]["d"].update(source="a/pop/r[1]", destination="b/pop/r[1]")
    model = build_model(doc)
    nested = FailureEffects(model)
    full = _action(nested, link="ab/middle")
    assert full.links == (("ab", "a", "b", 1, 1),)
    assert len(full.wire_rows) == 4
    assert {full, _action(simple, link="ab")} == {full}
    one_way = _action(nested, link="ab", **{"from": "b"})
    assert one_way.links == (("ab", "a", "b", 0, 1),)
    assert one_way != full
    assert one_way == _action(simple, link="ab", **{"from": "b"})
    partial = nested.resolve(_cause(link="ab/middle/wire", ends=["a/pop/r[1]", "b/pop/r[2]"]))
    assert partial and partial.action.links == (("ab/middle/wire", "a/pop/r[1]", "b/pop/r[2]", 1, 1),)
    assert partial.action != full
    nodes = _action(nested, node="a/pop")
    assert nodes == _action(simple, node="a")
    assert nodes.nodes == ("a",) and len(nodes.node_rows) == 3
    assert _action(nested, node="a/pop/r[1]").nodes == ("a/pop/r[1]",)


def test_direction_keeps_the_wire_and_sorts_addresses_independently_of_rows() -> None:
    doc = _document()
    doc["network"] = {
        "nodes": {"r": {"count": 10}},
        "links": {
            "fan": {"ends": [["r[10]", "r[3]"], "r[2]"], "capacity": {"r[2]": 7, "r[3]": 4, "r[10]": 6}}
        },
    }
    doc["demands"]["d"].update(source="r[2]", destination="r[3]")
    doc["failures"]["pick"] = {"links": "fan", "from": "r[2]", "any": 1}
    model = build_model(doc)
    effects = FailureEffects(model)
    choices = list(effects.choices("q", "pick"))
    assert len(choices) == 2
    for hit in choices:
        assert hit.section == "links"
        assert effects.resolve(hit.cause) == hit
        assert list(effects.choices("q", "pick", like=hit.cause)) == [hit]
    hit = next(c for c in choices if c.cause["element"]["to"] == "r[10]")
    assert hit.action.links == (("fan", "r[10]", "r[2]", 0, 1),)
    assert hit.action.wire_rows == ((hit.row, 1, 0),)
    assert model.nodes.address(effects.ends(hit.row)) == ["r[2]", "r[10]"]
    assert effects.capacities(hit.row) == (7, 6)
    assert effects.resolve(_cause(link="fan")) is None
    assert effects.resolve(_cause(link="fan", **{"from": "r[2]"})) is None
    assert effects.resolve(_cause(link="fan", **{"from": "r[2]", "to": "r[4]"})) is None


def test_circuit_fractions_and_a_drop_that_needs_a_simultaneous_down() -> None:
    doc = _document()
    doc["physical"] = {"P": {}, "Q": {}, "path": {"ends": ["P", "Q"], "physical": {"rail": {"count": 2}}}}
    doc["network"]["nodes"] = {"a": {"location": "P"}, "b": {"location": "Q"}}
    doc["network"]["links"]["ab"]["via"] = {"path/rail[1]": 2, "path/rail[2]": 3}
    doc["failures"] = {
        "pick": {"physical": "path/rail[1]"},
        "both": {
            "modes": [
                {"weight": 1, "failures": [{"links": "ab"}, {"physical": "path/rail[1]", "effect": "drop"}]}
            ]
        },
    }
    doc["questions"]["q"]["failures"] = ["pick", "both"]
    model = build_model(doc)
    effects = FailureEffects(model)
    first, second = ask(model, "q").studies
    assert first.cases.circuits[1][0][2] == 2
    assert second.cases.links.targets_at(1).tolist() == [0]
    (part,) = effects.choices("q", "pick")
    assert part.action.links == (("ab", "a", "b", Fraction(2, 5), Fraction(2, 5)),)
    assert part.action.wire_rows == ((0, Fraction(2, 5), Fraction(2, 5)),)
    assert _action(effects, physical="path").links == (("ab", "a", "b", 1, 1),)
    dropped = next(c for c in effects.choices("q", "both") if c.action.effect == "drop")
    assert dropped.cause["failure"] == "both/modes/[0]/failures/[1]"
    isolated = effects.resolve(dropped.cause)
    assert isolated and isolated.row == part.row and isolated.section == "physical"
    assert not isolated.action.resolved and not isolated.action.wire_rows


def test_matching_uses_the_study_policy_rule_and_effect() -> None:
    doc = _document()
    doc["network"]["links"]["other"] = {"ends": ["a", "b"], "capacity": 20}
    doc["domains"]["pair"] = {"links": ["ab", "other"], "failure": {}}
    doc["failures"] = {
        "pick": {"links": "*", "any": 1},
        "policy": {
            "expand_groups": True,
            "modes": [
                {"weight": 1, "failures": ["pick"]},
                {"weight": 1, "failures": ["pick"]},
                {"weight": 1, "effect": "drop", "failures": ["pick"]},
                {"weight": 1, "failures": [{"links": "ab"}]},
                {"weight": 0, "failures": [{"links": "other"}]},
            ],
        },
    }
    doc["questions"]["q"]["failures"] = ["pick", "policy"]
    effects = FailureEffects(build_model(doc))
    cause = _cause(link="ab")
    assert effects.expands("policy") and not any(map(effects.expands, ("pick", None, "absent")))
    assert len(list(effects.choices("q", "pick", like=cause))) == 1
    assert len(list(effects.choices("q", "policy"))) == 5
    assert len(list(effects.choices("q", "policy", include_zero=True))) == 5
    matches = list(effects.choices("q", "policy", like=cause))
    assert {c.cause["element"]["link"] for c in matches} == {"ab", "other"}
    assert len(matches) == 2 and matches[0].action == matches[1].action == _action(effects, domain="pair")
    assert len(matches[0].action.links) == 2
    assert effects.resolve(cause, expand_groups=True) in matches
    drop = effects.resolve(cause | {"effect": "drop"}, expand_groups=True)
    assert drop and drop.action != matches[0].action


def test_only_selectable_causes_and_no_substitutes_for_inert_elements() -> None:
    doc = _document()
    doc["physical"] = {"left": {"attrs.risk": 1}, "right": {"attrs.risk": 2}, "zero": {"attrs.risk": 0}}
    doc["failures"] = {
        "pick": {"physical": "*", "any": 1, "weight_by": "attrs.risk"},
        "never": {"links": "ab", "probability": 0},
    }
    doc["questions"]["q"]["failures"] = ["pick", "never"]
    effects = FailureEffects(build_model(doc))
    choices = list(effects.choices("q", "pick"))
    assert {c.cause["element"]["physical"] for c in choices} == {"left", "right"}
    declared = list(effects.choices("q", "pick", include_zero=True))
    assert {c.cause["element"]["physical"] for c in declared} == {"left", "right", "zero"}
    assert list(effects.choices("q", "pick")) == choices
    for hit in choices:
        assert hit.action.resolved and not hit.action.links and not hit.action.nodes
        assert list(effects.choices("q", "pick", like=hit.cause)) == [hit]
    for q, study in (("bad", "pick"), ("q", "never"), ("q", None), ("q", "other")):
        assert not list(effects.choices(q, study))
    for cause in (
        {},
        _cause(node="absent"),
        _cause(task="task"),
        _cause(physical="*"),
        _cause(node="a", domain="net"),
    ):
        assert effects.resolve(cause) is None
        assert not list(effects.choices("q", "pick", like=cause))


def test_segments_of_one_course_need_only_one_resolution() -> None:
    doc = _document()
    doc["physical"] = {
        "P": {},
        "Q": {},
        "R": {},
        "left": {"ends": ["P", "Q"]},
        "right": {"ends": ["Q", "R"]},
        "path": {"segments": ["left", "right"]},
    }
    doc["network"]["nodes"] = {"a": {"location": "P"}, "b": {"location": "R"}}
    doc["network"]["links"]["ab"]["via"] = "path"
    doc["failures"]["pick"] = {"physical": ["left", "right"], "any": 1}
    effects = FailureEffects(build_model(doc))
    with patch.object(Consequences, "resolve", autospec=True, side_effect=Consequences.resolve) as calls:
        choices = list(effects.choices("q", "pick"))
        assert len(choices) == 2
        assert choices[0].action.links == (("ab", "a", "b", 1, 1),)
        assert list(effects.choices("q", "pick", like=choices[0].cause)) == choices
        assert calls.call_count == 1


def test_unaligned_one_way_loss_stays_on_the_child() -> None:
    doc = _document()
    doc["network"] = {
        "nodes": {"A": {"nodes": {"B": {"nodes": {"r": {}, "s": {}}}}}},
        "links": {
            "ab": {"ends": ["A", "A/B"], "links": {"wire": {"ends": ["A/B/r", "A/B/s"], "capacity": 10}}}
        },
    }
    doc["demands"]["d"].update(source="A/B/r", destination="A/B/s")
    effects = FailureEffects(build_model(doc))
    assert _action(effects, link="ab/wire").links == (("ab", "A", "A/B", 1, 1),)
    loss = _action(effects, link="ab/wire", **{"from": "A/B/s"})
    assert loss.links == (("ab/wire", "A/B/r", "A/B/s", 0, 1),)


def test_physical_membership_changes_only_the_expanded_action() -> None:
    doc = _document()
    doc["physical"] = {"x": {}, "y": {}}
    doc["domains"]["pair"] = {"physical": "x", "links": "ab", "failure": {}}
    doc["failures"] = {
        "pick": {"physical": "*", "any": 1},
        "policy": {"expand_groups": True, "modes": [{"weight": 1, "failures": ["pick"]}]},
    }
    doc["questions"]["q"]["failures"] = ["pick", "policy"]
    effects = FailureEffects(build_model(doc))
    assert all(not c.action.links for c in effects.choices("q", "pick"))
    assert [c.cause for c in effects.choices("q", "policy") if c.action.links] == [_cause(physical="x")]


def test_declared_pool_includes_a_zero_probability_rule_and_zero_weight_siblings() -> None:
    doc = _document()
    doc["network"]["links"]["ab"]["attrs.risk"] = 1
    doc["network"]["links"]["other"] = {"ends": ["a", "b"], "capacity": 10, "attrs.risk": 0}
    doc["domains"]["pair"] = {"links": ["ab", "other"], "failure": {}}
    doc["failures"] = {
        "pick": {"links": "*", "weight_by": "attrs.risk", "any": 1},
        "never": {"links": "ab", "probability": 0},
        "policy": {"expand_groups": True, "modes": [{"weight": 1, "failures": ["pick", "never"]}]},
    }
    doc["questions"]["q"]["failures"] = ["policy"]
    model = build_model(doc)
    effects = FailureEffects(model)
    cause = _cause(link="ab")
    never = cause | {"failure": "never"}
    all_members = list(effects.choices("q", "policy", include_zero=True))
    assert len(all_members) == 3
    assert [c.cause for c in effects.choices("q", "policy")] == [cause]
    assert [c.cause for c in effects.choices("q", "policy", like=never, include_zero=True)] == [never]
    matches = effects.choices("q", "policy", like=cause, include_zero=True)
    assert {c.cause["element"]["link"] for c in matches} == {"ab", "other"}
    assert not list(effects.choices("q", "policy", like=never))
    assert ask(model, "q").studies[0].cases.causes == ((), (("down", ("pick", "links", 0)),))


@pytest.mark.parametrize("failing", [False, True], ids=["plain", "failure domain"])
@pytest.mark.parametrize("form", ["held", "named"])
def test_a_group_fails_with_the_same_elements_whatever_fails_it(form: str, failing: bool) -> None:
    # g has a itself, b through inner, and c and the line over q through what inner holds. h follows inner.
    doc = _document()
    line = {"ends": ["a", "b"], "capacity": 20}
    doc["failures"]["pick"]["links"] = "other"
    doc["physical"] = {"p": {}, "q": {}, "x": {}, "y": {}, "over": {"ends": ["x", "y"]}}
    doc["network"] = {
        "nodes": {"a": {"location": "x"}, "b": {"location": "y"}},
        "links": {name: dict(line) for name in ("a1", "b1", "c1", "h1", "other")}
        | {"q1": line | {"via": "over"}},
    }
    inner: dict[str, Any] = {"links": "b1", "domains": {"deep": {"links": "c1", "physical": ["q", "over"]}}}
    if failing:
        inner["failure"] = {}
    group: dict[str, Any] = {"links": "a1", "physical": "p", "failure": {}}
    name = "g/inner" if form == "held" else "inner"
    if form == "held":
        group["domains"] = {"inner": inner}
    else:
        group["domains"] = ["inner"]
        doc["domains"]["inner"] = inner
    doc["domains"] |= {"g": group, "h": {"links": "h1", "domains": [name], "failure": {}}}
    effects = FailureEffects(build_model(doc))

    def links(element: dict[str, str], effect: str = "down", expand: bool = True) -> list[str]:
        found = effects.resolve(_cause(**element) | {"effect": effect}, expand_groups=expand)
        assert found is not None
        return [link for link, *_ in found.action.links]

    whole = ["a1", "b1", "c1", "h1", "q1"]
    for element in ({"domain": "g"}, {"link": "a1"}, {"physical": "p"}, {"domain": name}, {"domain": "h"}):
        for effect in ("down", "drop"):
            assert links(element, effect) == whole, (element, effect)
    # A member of inner is no direct member of g, so it fails inner alone, if that is a failure domain.
    assert links({"link": "b1"}) == (whole if failing else ["b1"])
    assert links({"link": "other"}) == ["other"]
    assert links({"domain": "g"}, expand=False) == ["a1", "b1", "c1", "q1"]


def test_a_group_of_a_physical_object_fails_the_groups_of_what_lies_inside_it() -> None:
    # g has a1 and the conduit p. h has b1 and the cable c inside p. No domain holds or names another.
    doc = _document()
    line = {"ends": ["a", "b"], "capacity": 20}
    doc["physical"] = {"p": {"physical": {"c": {}}}, "elsewhere": {}}
    doc["network"]["links"] = {name: dict(line) for name in ("a1", "b1", "other")}
    doc["domains"] |= {
        "g": {"links": "a1", "physical": "p", "failure": {}},
        "h": {"links": "b1", "physical": "p/c", "failure": {}},
    }
    doc["failures"]["pick"]["links"] = "other"
    effects = FailureEffects(build_model(doc))

    def links(element: dict[str, str]) -> list[str]:
        found = effects.resolve(_cause(**element), expand_groups=True)
        assert found is not None
        return [link for link, *_ in found.action.links]

    for element in ({"domain": "g"}, {"link": "a1"}, {"physical": "p"}):
        assert links(element) == ["a1", "b1"], element
    # The cable is no direct member of g, so g stays up.
    for element in ({"domain": "h"}, {"link": "b1"}, {"physical": "p/c"}):
        assert links(element) == ["b1"], element
    assert links({"physical": "elsewhere"}) == []


def test_groups_fail_one_after_another_through_any_number_of_domains() -> None:
    # Each group names the one before it, and only the first has the failed link.
    doc = _document()
    names = [f"l{i}" for i in range(5)]
    doc["network"]["links"] = {name: {"ends": ["a", "b"], "capacity": 20} for name in names}
    for i, name in enumerate(names):
        doc["domains"][f"g{i}"] = {"links": name, "failure": {}} | ({"domains": [f"g{i - 1}"]} if i else {})
    doc["failures"]["pick"]["links"] = "l0"
    found = FailureEffects(build_model(doc)).resolve(_cause(link="l0"), expand_groups=True)
    assert found is not None
    assert [link for link, *_ in found.action.links] == names


def test_the_content_of_a_group_is_read_once_for_all_cases() -> None:
    doc = _document()
    names = [f"l{i}" for i in range(12)]
    doc["network"]["links"] = {name: {"ends": ["a", "b"], "capacity": 20} for name in names}
    doc["domains"]["g"] = {"links": names, "failure": {}}
    doc["failures"]["pick"].update(links="**", any=2)
    doc["failures"]["policy"] = {"expand_groups": True, "modes": [{"weight": 1, "failures": ["pick"]}]}
    doc["questions"]["q"]["failures"] = "policy"
    model = build_model(doc)
    contained = model.domains.relation("contains_links")
    read: list[int] = []
    group = model.domains.addresses.index("g")
    targets_at = type(contained).targets_at

    def counted(self: Any, row: int) -> Any:
        if self is contained and row == group:
            read.append(row)
        return targets_at(self, row)

    with patch.object(type(contained), "targets_at", counted):
        (study,) = ask(model, "q").studies
    assert len(study.cases.links.targets_at(1)) == 12
    # Once for the group itself, not again for each of the 66 cases.
    assert len(read) == 1
