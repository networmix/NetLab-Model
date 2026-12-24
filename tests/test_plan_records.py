"""Plans as ordinary records: attributes, expansion, rules, and one name for a family of them."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

import netlab_model as n

PHASES = [{"drain": "soft"}, {"after": 5, "effect": "down"}]


def pods(**plan: Any) -> dict[str, Any]:
    """Two pods of two routers in a ring, one plan per pod by expansion and one written plan."""
    return {
        "units": {"time": "s"},
        "network": {
            "nodes": {"pod": {"count": 2, "nodes": {"r": {"count": 2, "attrs": {"turn": 1}}}}},
            "links": {"l": {"ends": ["pod[1]/r[1]", "pod[2]/r[1]"], "capacity": 1}},
        },
        "domains": {
            "net": {
                "nodes": "**",
                "forwarding": {"routing": "shortest_paths"},
                "drain": {"soft": {"metric": 10}, "hard": "exclude"},
            }
        },
        "maintenance": {
            "os": {
                "expand": {"vars": [{"p": [1, 2]}]},
                "attrs": {"team": "net", "pod": "$p"},
                "select": {"nodes": "pod[$p]/r"},
                **plan,
            },
            "fans": {"select": {"nodes": "pod[1]/r[2]"}, "duration": 7, "phases": [{"drain": "hard"}]},
        },
        "demands": {"d": {"source": "pod[1]/r[1]", "destination": "pod[2]/r[1]", "rate": 1}},
        "questions": {
            "q": {"type": "loss_over_time", "demands": "d", "horizon": 100, "maintenance": ["os"]},
            "fit": {"type": "placement", "demands": "d", "maintenance": {"fans": {"any": 1}}},
        },
    }


def plans(doc: dict[str, Any]) -> tuple[n.TimedPlan, ...]:
    time = n.ask(n.build_model(doc), "q").time
    assert time is not None
    return time.maintenance


def refusal(doc: dict[str, Any]) -> n.Refusal:
    with pytest.raises(n.Refused) as error:
        n.ask(n.build_model(doc), "q")
    return error.value.refusals[0]


def test_rules_give_expanded_plans_what_a_record_can_state() -> None:
    fields = {"duration": 50, "phases": PHASES, "order": ["attrs.turn"], "windows": [{"start": 0, "end": 60}]}
    stated = plans(pods(**fields))
    ruled = pods()
    ruled["rules"] = [{"maintenance": "*", "match": {"attrs.team": "net"}, "set": deepcopy(fields)}]
    assert plans(ruled) == stated
    assert [plan.name for plan in stated] == ["os[1]", "os[2]"]
    assert [[task.identity[2] for task in plan.tasks] for plan in stated] == [
        ["pod[1]/r[1]", "pod[1]/r[2]"],
        ["pod[2]/r[1]", "pod[2]/r[2]"],
    ]
    assert stated[0].tasks[0].phases == (n.Phase(0, "soft", False), n.Phase(5, None, True))
    assert stated[0].windows == (n.Window(0, 60, None),)


def test_a_rule_may_reach_one_member_and_read_its_variable() -> None:
    doc = pods(phases=PHASES)
    doc["vars"] = {"long": 40}
    doc["rules"] = [
        {"maintenance": "os[1]", "set": {"duration": "$long"}},
        {"maintenance": "os[2]", "set": {"duration": 20}},
    ]
    assert [plan.tasks[0].duration for plan in plans(doc)] == [40, 20]
    model = n.build_model(doc)
    assert [
        model.maintenance.column("attrs.pod").value_at(row) for row in model.maintenance.rows(("os",))
    ] == [1, 2]


def test_a_family_in_a_question_takes_every_plan_of_it() -> None:
    doc = pods(phases=[{"drain": "soft"}], duration=10)
    whole = plans(doc)
    doc["questions"]["q"]["maintenance"] = ["os[1]", "os[2]"]
    assert plans(doc) == whole
    doc["questions"]["q"]["maintenance"] = {"os": {"any": 1}}
    alone = n.ask(n.build_model(doc), "q")
    assert len(alone.studies) == 4
    doc["questions"]["q"]["maintenance"] = ["os[1]", "os"]
    issue = refusal(doc)
    assert (issue.rule, "'os[1]' is named twice" in issue.message) == ("stated-twice", True)


@pytest.mark.parametrize(
    ("rule", "refused", "field"),
    [
        ({"duration": 30}, "stated-twice", "duration"),
        ({"phases": []}, "stated-twice", "phases"),
        ({"phases": [{"after": 3, "drain": "soft"}]}, "stated-twice", "phases"),
        ({"select": {"nodes": "**"}}, "not-settable", "select"),
        ({"speed": 1}, "unknown-key", "speed"),
    ],
)
def test_a_rule_cannot_override_a_plan(rule: dict[str, Any], refused: str, field: str) -> None:
    doc = pods(phases=PHASES, duration=20)
    doc["rules"] = [{"maintenance": "os", "set": rule}]
    issue = refusal(doc)
    assert issue.rule == refused
    assert any(field in place.key_path for place in issue.places)


def test_wrong_phases_are_named_where_the_rule_wrote_them() -> None:
    doc = pods(duration=20)
    assert refusal(doc).rule == "presence"
    doc["rules"] = [
        {"maintenance": "os", "set": {"phases": [{"drain": "soft"}, {"after": 0, "drain": "hard"}]}}
    ]
    issue = refusal(doc)
    assert issue.rule == "range"
    assert issue.places[0].key_path == ("rules", n.Index(0), "set", "phases", n.Index(1), "after")


def test_a_written_model_keeps_plans_and_rules(tmp_path: Any) -> None:
    doc = pods()
    doc["rules"] = [{"maintenance": "os", "set": {"duration": 50, "phases": PHASES}}]
    model = n.build_model(doc)
    path = tmp_path / "written.yaml"
    path.write_text(n.write_model(model), encoding="utf-8")
    again = n.read_model(path)
    assert n.view_digest(again) == n.view_digest(model)
    assert n.ask(again, "q").time == n.ask(model, "q").time


def cable(phases: list[dict[str, Any]]) -> n.Model:
    """Link `whole` rides the cable. Link `half` has one of its two circuits on it."""
    return n.build_model(
        {
            "units": {"time": "s"},
            "physical": {
                "x": {},
                "y": {},
                "c1": {"ends": ["x", "y"], "length": 1, "attrs": {"rank": 2}},
                "c2": {"ends": ["x", "y"], "length": 1},
            },
            "network": {
                "nodes": {
                    "a": {"location": "x", "detection_time": 0},
                    "b": {"location": "y", "detection_time": 0},
                },
                "links": {
                    "whole": {"ends": ["a", "b"], "capacity": 10, "via": "c1"},
                    "half": {"ends": ["a", "b"], "capacity": 10, "via": {"c1": 1, "c2": 1}},
                },
            },
            "domains": {
                "net": {
                    "nodes": "**",
                    "forwarding": {"routing": "shortest_paths", "admission": "none"},
                    "drain": {"soft": {"metric": 10}},
                }
            },
            "maintenance": {
                "dig": {
                    "select": {"physical": "c1"},
                    "duration": 10,
                    "order": ["attrs.rank"],
                    "phases": phases,
                }
            },
            "demands": {"d": {"source": "a", "destination": "b", "rate": 1}},
            "questions": {
                "q": {"type": "loss_over_time", "demands": "d", "horizon": 100, "maintenance": ["dig"]}
            },
        }
    )


def test_work_on_a_cable_drains_what_it_would_take_down_and_then_cuts_it() -> None:
    model = cable([{"drain": "soft"}, {"after": 5, "effect": "down"}])
    time = n.ask(model, "q").time
    assert time is not None
    (task,) = time.maintenance[0].tasks
    assert (task.identity, task.rank) == (("dig", "physical", "c1"), (2,))
    resolver = n.TimeCaseResolver(model)
    drained = resolver.resolve((), tasks=[(task, 0)])
    # `half` keeps its other circuit, so it stays in service with less capacity.
    assert model.links.address(drained.drains.soft.links) == ["whole"]
    assert not drained.failures.links
    cut = resolver.resolve((), tasks=[(task, 1)])
    assert model.links.address(cut.failures.links) == ["whole"]
    assert not cut.drains.soft.links


@pytest.mark.parametrize("selectors", [("os[1]", "os[2]"), ("*", "os[2]"), ("os[1]", "*")])
def test_several_rules_state_the_phases_of_a_family(selectors: tuple[str, str]) -> None:
    doc = pods()
    down: dict[str, Any] = {"phases": [{"effect": "down"}]}
    del doc["maintenance"]["fans"]
    rules: list[dict[str, Any]] = [{"maintenance": selector, "set": down} for selector in selectors]
    doc["rules"] = [*rules, {"maintenance": "*", "set": {"duration": 9}}]
    doc["questions"]["q"]["maintenance"] = ["os"]
    time = n.ask(n.build_model(doc), "q").time
    assert time is not None
    assert [[phase.down for phase in plan.tasks[0].phases] for plan in time.maintenance] == [[True], [True]]


def test_rules_that_name_plans_apart_keep_a_written_plan() -> None:
    doc = pods()
    doc["questions"]["q"]["maintenance"] = ["os", "fans"]
    rules: list[dict[str, Any]] = [
        {"maintenance": f"os[{i}]", "set": {"duration": 8 + i, "phases": [phase]}}
        for i, phase in ((1, {"effect": "down"}), (2, {"drain": "soft"}))
    ]
    doc["rules"] = rules
    time = n.ask(n.build_model(doc), "q").time
    assert time is not None
    read = {plan.name: (plan.tasks[0].duration, plan.tasks[0].phases[0].drain) for plan in time.maintenance}
    assert read == {"os[1]": (9, None), "os[2]": (10, "soft"), "fans": (7, "hard")}
    # A bad phase is still refused where its own rule states it.
    rules[1]["set"]["phases"] = [{"after": 5, "drain": "soft"}]
    with pytest.raises(n.Refused) as error:
        n.build_model(doc)
    assert {place.key_path[1].position for issue in error.value.refusals for place in issue.places} == {1}  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
