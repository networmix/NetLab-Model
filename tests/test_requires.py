"""A node that needs a number of physical elements, such as the feeds that power it."""

from __future__ import annotations

from fractions import Fraction
from itertools import combinations
from pathlib import Path
from typing import Any

import pytest

import netlab_model as n


def network(limit: Any = 1, *feeds: str) -> dict[str, Any]:
    """Traffic from a to b crosses x, which feeds A and B power. The demand grows from 8 to 12 at 5."""
    return {
        "units": {"rate": "Gb/s", "time": "s", "resolution": 1},
        "physical": {"A": {}, "B": {}, "C": {}},
        "network": {
            "nodes": {
                "a": {},
                "b": {},
                "x": {"requires": {"min_up": [{"physical": list(feeds or ("A", "B")), "limit": limit}]}},
            },
            "links": {
                "ax": {"ends": ["a", "x"], "capacity": 20},
                "xb": {"ends": ["x", "b"], "capacity": 20},
            },
        },
        "rules": [{"nodes": "**", "set": {"detection_time": 0}}],
        "domains": {
            "net": {
                "nodes": "**",
                "forwarding": {"routing": "shortest_paths", "admission": "none"},
                "drain": {"soft": {"metric": 100}, "hard": "exclude"},
            }
        },
        "demands": {
            "d": {
                "source": "a",
                "destination": "b",
                "rate": 4,
                "scale": {"values": [2, 3], "every": 5, "period": 10},
            }
        },
        "failures": {"a-out": {"physical": "A"}, "b-out": {"physical": "B"}},
        "questions": {
            "q": {
                "type": "loss_over_time",
                "demands": "d",
                "horizon": 10,
                "outages": [
                    {"failures": "a-out", "start": 1, "end": 6},
                    {"failures": "b-out", "start": 4, "end": 8},
                ],
            }
        },
    }


def down(model: n.Model, rows: Any) -> tuple[list[str], list[str]]:
    return model.nodes.address(rows.nodes), model.links.address(rows.links)


def time_of(model: n.Model) -> tuple[n.TimeRequest, n.TimeCaseResolver]:
    time = n.ask(model, "q").time
    assert time is not None
    return time, n.TimeCaseResolver(model)


def feed_work(doc: dict[str, Any], **plan: Any) -> dict[str, Any]:
    """The work on B in place of its failure."""
    doc["maintenance"] = {
        "feed": {"select": {"physical": "B"}, "duration": 4, "phases": [{"effect": "down"}], **plan}
    }
    question = doc["questions"]["q"]
    question["maintenance"] = ["feed"]
    question["outages"] = question["outages"][:1]
    return doc


def refusals(doc: dict[str, Any]) -> list[tuple[str, list[tuple[Any, ...]]]]:
    with pytest.raises(n.Refused) as error:
        n.build_model(doc)
    return [(issue.rule, [place.key_path for place in issue.places]) for issue in error.value.refusals]


def test_a_node_is_down_only_while_too_few_feeds_are_up() -> None:
    model = n.build_model(network())
    request = n.ask(model, "q")
    time, resolver = time_of(model)
    timeline = request.demand_timeline(0, 0)
    assert timeline is not None
    lost = Fraction(0)
    states: list[list[str]] = []
    marks = [0, 1, 4, 5, 6, 8, 10]
    for start, end in zip(marks, marks[1:], strict=False):
        active = tuple(fault for fault in time.outages if fault.start <= start < fault.end)
        nodes, links = down(model, resolver.resolve(active).failures)
        states.append(nodes)
        assert links == (["ax", "xb"] if nodes else [])
        if nodes:
            lost += Fraction(timeline.amounts(start)[0]) * (end - start)
    # Both feeds are out from 4 to 6: 8 for a second, then 12 for a second.
    assert states == [[], [], ["x"], ["x"], [], []]
    assert lost == 20


@pytest.mark.parametrize(
    ("limit", "fallen"),
    # Of the seven sets of feeds that can be out: A, B, C, AB, AC, BC and ABC.
    [(0, 0), (1, 1), (2, 4), (3, 7), ("60%", 4), ("67%", 7), ("0%", 0)],
)
def test_the_limit_is_a_number_or_a_share_that_rounds_up(limit: int | str, fallen: int) -> None:
    doc = network(limit, "A", "B", "C")
    doc["failures"] = {feed: {"physical": feed} for feed in "ABC"}
    doc["questions"]["q"]["outages"] = [{"failures": feed, "start": 0} for feed in "ABC"]
    time, resolver = time_of(n.build_model(doc))
    out = [some for size in range(1, 4) for some in combinations(time.outages, size)]
    assert sum(bool(resolver.resolve(some).failures.nodes) for some in out) == fallen


def test_static_cases_and_states_of_work_lose_the_node() -> None:
    doc = feed_work(network())
    doc["failures"]["both"] = {"physical": ["A", "B"], "any": "all"}
    doc["questions"].update(
        cut={"type": "placement", "demands": "d", "at": 0, "failures": ["a-out", "both"]},
        work={"type": "placement", "demands": "d", "at": 0, "failures": ["a-out"], "maintenance": ["feed"]},
    )
    model = n.build_model(doc)
    cases = n.ask(model, "cut").studies
    # The loss of one feed changes nothing, so it is the healthy case.
    assert [
        [model.nodes.address(study.cases.nodes.targets_at(case)) for case in range(len(study.cases.causes))]
        for study in cases
    ] == [[[]], [[], ["x"]]]
    request = n.ask(model, "work")
    # Without work A takes nothing. While B is worked on, A takes the node.
    assert [
        [model.nodes.address(study.cases.nodes.targets_at(case)) for case in range(len(study.cases.causes))]
        for study in request.studies
    ] == [[[]], [[], ["x"]]]


def test_a_policy_and_a_limit_choose_their_causes_before_the_feeds_are_counted() -> None:
    doc = feed_work(network())
    doc["domains"]["net"]["max_unavailable"] = {"nodes": 0, "counts": ["failures", "maintenance"]}
    doc["domains"]["own"] = {"nodes": "x", "max_unavailable": {"nodes": 0, "counts": ["failures"]}}
    require = {"min_up": "100%"}
    doc["health"] = {
        "all": {"nodes": "x", "require": require},
        "faults": {"nodes": "x", "require": require, "counts": ["failures"]},
        "work": {"nodes": "x", "require": require, "counts": ["maintenance"]},
    }
    time, resolver = time_of(n.build_model(doc))
    (task,) = time.maintenance[0].tasks
    broken = resolver.broken(time.outages, [(task, 0)])
    assert [bool(breaches) for breaches in broken] == [True, False, False]
    assert resolver.usage(time.outages, [(task, 0)]) == (1, 0)
    assert resolver.usage((), [(task, 0)]) == (0, 0)
    # The work takes the node only while the other feed is out.
    assert resolver.touched(task, time.outages) == (0, 1, 2)
    assert resolver.touched(task) == ()


def test_work_reserves_the_node_in_all_phases_and_a_failure_does_not_widen_a_drain() -> None:
    phases = [{"drain": "soft"}, {"after": 2, "effect": "down"}]
    doc = feed_work(network(), phases=phases)
    doc["domains"]["net"]["max_unavailable"] = {"nodes": 0}
    doc["maintenance"]["other"] = {**doc["maintenance"]["feed"], "select": {"physical": "A"}}
    doc["questions"]["q"]["maintenance"] = ["feed", "other"]
    model = n.build_model(doc)
    time, resolver = time_of(model)
    feed, other = (plan.tasks[0] for plan in time.maintenance)
    x = model.nodes.addresses.index("x")
    assert resolver.usage(time.outages, [(feed, 0)]) == (1,)
    soft = resolver.resolve(time.outages, tasks=[(feed, 0)])
    assert (soft.failures.nodes, soft.drains.soft.nodes) == ((), ())
    assert resolver.resolve(time.outages, tasks=[(feed, 1)]).failures.nodes == (x,)
    # Work on both feeds acts together, as on both cables of a link.
    both = resolver.resolve((), tasks=[(feed, 0), (other, 0)])
    assert (both.failures.nodes, both.drains.soft.nodes) == ((), (x,))
    assert resolver.resolve((), tasks=[(feed, 1), (other, 0)]).drains.soft.nodes == (x,)


def test_only_down_takes_power_and_a_fallen_node_takes_no_feed() -> None:
    doc = network()
    doc["physical"]["site"] = {}
    doc["network"]["nodes"]["x"]["location"] = "A"
    doc["failures"] = {
        "drop": {"physical": ["B", "C"], "any": "all", "effect": "drop"},
        "x-out": {"nodes": "x"},
        "one": {"physical": "B"},
    }
    doc["questions"]["q"]["outages"] = [{"failures": name, "start": 0} for name in ("drop", "x-out", "one")]
    model = n.build_model(doc)
    time, resolver = time_of(model)
    drop, x_out, one = time.outages
    dropped = resolver.resolve((drop,)).failures
    assert (dropped.nodes, dropped.drop_nodes) == ((), ())
    assert model.nodes.address(resolver.resolve((x_out, one)).failures.nodes) == ["x"]


def test_a_holder_falls_with_all_it_holds_and_a_feed_falls_with_its_place() -> None:
    doc = network()
    doc["physical"] = {"room": {"physical": {"A": {}, "B": {}}}, "C": {}}
    doc["network"]["nodes"]["rack"] = {
        "requires": {"min_up": [{"physical": "room/*", "limit": 1}, {"physical": "C", "limit": 1}]},
        "nodes": {"r": {"count": 2}},
    }
    doc["network"]["nodes"]["x"] = {}
    doc["failures"] = {"room": {"physical": "room"}, "a": {"physical": "room/A"}, "c": {"physical": "C"}}
    doc["questions"]["q"]["outages"] = [{"failures": name, "start": 0} for name in ("room", "a", "c")]
    model = n.build_model(doc)
    time, resolver = time_of(model)
    rack = ["rack", "rack/r[1]", "rack/r[2]"]
    found = [sorted(model.nodes.address(resolver.resolve((fault,)).failures.nodes)) for fault in time.outages]
    # Every bound must hold: C alone takes the rack, and one feed of the room does not.
    assert found == [rack, [], rack]


def test_members_of_a_family_and_rules_name_their_own_feeds() -> None:
    doc = network()
    doc["physical"] = {"A": {}, "B": {}, "ups": {"count": 2}}
    doc["network"]["nodes"]["r"] = {
        "expand": {"vars": [{"i": [1, 2]}]},
        "requires": {"min_up": [{"physical": "ups[$i]", "limit": 1}]},
    }
    doc["network"]["nodes"]["s"] = {"attrs": {"fed": True}, "count": 2}
    doc["rules"].append(
        {
            "nodes": {"nodes": "**", "match": {"attrs.fed": True}},
            "set": {"requires": {"min_up": [{"physical": "ups", "limit": 2}]}},
        }
    )
    doc["failures"] = {"u": {"physical": "ups[2]"}}
    doc["questions"]["q"]["outages"] = [{"failures": "u", "start": 0}]
    model = n.build_model(doc)
    time, resolver = time_of(model)
    assert sorted(model.nodes.address(resolver.resolve(time.outages).failures.nodes)) == [
        "r[2]",
        "s[1]",
        "s[2]",
    ]


def ruled(form: str, *needs: dict[str, Any]) -> dict[str, Any]:
    """The network whose needs only rules state, one rule per need."""
    doc = network()
    del doc["network"]["nodes"]["x"]["requires"]
    for need in needs:
        value = {"min_up": [need]}
        stated = {"requires": value} if form == "record" else {"requires.min_up": value["min_up"]}
        doc["rules"].append({"nodes": need["node"], "set": stated})
        del need["node"]
    return doc


@pytest.mark.parametrize("form", ["record", "field"])
def test_a_need_that_only_rules_state_holds(form: str) -> None:
    doc = ruled(form, {"node": "x", "physical": ["A", "B"], "limit": 1})
    model = n.build_model(doc)
    direct, stated = (m.nodes.column("requires") for m in (n.build_model(network()), model))
    assert stated.state.tolist() == direct.state.tolist() == [0, 0, 1]
    assert stated.value_at(2) == direct.value_at(2)
    time, resolver = time_of(model)
    assert resolver.resolve(time.outages[:1]).failures.nodes == ()
    assert model.nodes.address(resolver.resolve(time.outages).failures.nodes) == ["x"]
    # Two rules in one pass, each for its own node.
    doc = ruled(
        form,
        {"node": "x", "physical": ["A", "B"], "limit": 2},
        {"node": "b", "physical": "B", "limit": 1},
    )
    model = n.build_model(doc)
    time, resolver = time_of(model)
    down = [model.nodes.address(resolver.resolve((fault,)).failures.nodes) for fault in time.outages]
    assert down == [["x"], ["b", "x"]]


@pytest.mark.parametrize("form", ["record", "field"])
@pytest.mark.parametrize(
    ("need", "rule", "last"),
    [
        ({"physical": ["A", "B"], "limit": 3}, "range", ("limit",)),
        ({"physical": "missing", "limit": 1}, "name-does-not-resolve", ("physical",)),
    ],
)
def test_a_wrong_need_of_a_rule_is_refused_in_the_rule(
    form: str, need: dict[str, Any], rule: str, last: tuple[str, ...]
) -> None:
    doc = ruled(form, {"node": "x", **need})
    ((found, (place,)),) = refusals(doc)
    assert found == rule
    assert place[:3] == ("rules", n.Index(1), "set") and place[-2:] == (n.Index(0), *last)


def test_a_named_value_sets_the_limit(tmp_path: Path) -> None:
    doc = network("$k")
    doc["vars"] = {"k": 1}
    first = n.build_model(doc)
    found: list[int] = []
    for model in (first, first.with_vars({"k": 2})):
        time, resolver = time_of(model)
        found.append(len(resolver.resolve(time.outages[:1]).failures.nodes))
        written = tmp_path / "written.yaml"
        written.write_text(n.write_model(model))
        n.save_model(model, tmp_path / "saved.zip")
        for again in (n.read_model(written), n.load_model(tmp_path / "saved.zip")):
            assert again == model
            time, resolver = time_of(again)
            assert len(resolver.resolve(time.outages[:1]).failures.nodes) == found[-1]
    assert found == [0, 1]
    assert first != first.with_vars({"k": 2})


_FIELD = ("network", "nodes", "x", "requires")
_ITEM = (*_FIELD, "min_up", n.Index(0))


@pytest.mark.parametrize(
    ("requires", "rule", "place"),
    [
        ({"min_up": [{"physical": ["A", "B"], "limit": 3}]}, "range", (*_ITEM, "limit")),
        ({"min_up": [{"physical": "D", "limit": 1}]}, "name-does-not-resolve", (*_ITEM, "physical")),
        (
            {"min_up": [{"physical": "*", "match": {"attrs.kind": "ups"}, "limit": 1}]},
            "selection-finds-nothing",
            (*_ITEM, "limit"),
        ),
        ({"min_up": [{"physical": "A"}]}, "presence", _ITEM),
        ({"min_up": [{"limit": 1}]}, "presence", _ITEM),
        ({"min_up": "100%"}, "type", (*_FIELD, "min_up")),
        ({"min_up": [{"nodes": "a", "limit": 1}]}, "unknown-key", (*_ITEM, "nodes")),
        ({"min_passing": [{"physical": "A", "limit": 1}]}, "unknown-key", (*_FIELD, "min_passing")),
        ({}, "presence", _FIELD),
    ],
)
def test_a_wrong_need_is_refused_at_its_field(
    requires: dict[str, Any], rule: str, place: tuple[Any, ...]
) -> None:
    doc = network()
    doc["network"]["nodes"]["x"]["requires"] = requires
    assert refusals(doc) == [(rule, [place])]


def test_a_required_element_keeps_its_own_failure_cause() -> None:
    # Leaves of the physical tree without effects share one action. A feed that some node needs does not.
    doc = network(2)
    doc["physical"]["D"] = {}
    doc["failures"] = {"pool": {"physical": ["A", "C", "D"], "any": 1}}
    doc["questions"] = {
        "s": {"type": "placement", "demands": "d", "at": 0, "failures": "pool"},
    }
    model = n.build_model(doc)
    from netlab_model._failure_effects import FailureEffects

    choices = list(FailureEffects(model).choices("s", "pool"))
    assert [choice.action.nodes for choice in choices] == [("x",), (), ()]
