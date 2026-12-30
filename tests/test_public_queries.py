"""Queries that other packages use instead of repeating a rule of the model."""

from __future__ import annotations

import dataclasses
import importlib
import sys
from copy import deepcopy
from fractions import Fraction
from pathlib import Path
from typing import Any, cast

import pytest

import netlab_model as n


def _document(**sections: Any) -> dict[str, Any]:
    return {
        "network": {"nodes": {"a": {}, "b": {}}, "links": {"ab": {"ends": ["a", "b"], "capacity": 10}}},
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "a", "destination": "b", "rate": 3}},
        "questions": {"q": {"type": "placement", "demands": "**"}},
        **sections,
    }


def _refusal(call: Any) -> n.Refusal:
    with pytest.raises(n.Refused) as error:
        call()
    (issue,) = error.value.refusals
    return issue


# What fails together


def _shared_plant() -> n.Model:
    """A conduit with two cables, a course over the conduit, and a domain of one cable and the link."""
    cables = {"one": {"ends": ["/W", "/E"]}, "two": {"ends": ["/W", "/E"]}}
    document = _document(
        physical={
            "W": {},
            "E": {},
            "conduit": {"ends": ["W", "E"], "physical": cables},
            "course": {"segments": ["conduit"]},
        }
    )
    document["domains"]["pair"] = {"links": "ab", "physical": "conduit/one", "failure": {}}
    return n.build_model(document)


@pytest.mark.parametrize(
    ("chosen", "fallen", "partial"),
    [
        # A conduit outlives one of its cables, and falls with the last. The course over it falls then.
        (["conduit/one"], ["conduit/one"], {"conduit": ["conduit/one", "conduit/two"]}),
        (
            ["conduit/one", "conduit/two"],
            ["conduit", "conduit/one", "conduit/two", "course"],
            {},
        ),
        (["conduit"], ["conduit", "conduit/one", "conduit/two", "course"], {}),
        ([], [], {}),
    ],
)
def test_elements_that_fail_together_take_a_holder_only_with_its_last_carrier(
    chosen: list[str], fallen: list[str], partial: dict[str, list[str]]
) -> None:
    model = _shared_plant()
    physical = model.physical

    def names(rows: tuple[int, ...]) -> list[str]:
        return [physical.addresses[row] for row in rows]

    elements = [("physical", int(row)) for name in chosen for row in physical.rows((name,))]
    found = n.FailureEffects(model).shared(elements)
    # The domain of a cable stays up, and so does the link in it.
    assert found.members["links"] == found.members["nodes"] == found.members["domains"] == ()
    assert names(found.members["physical"]) == chosen
    assert names(found.physical) == fallen
    assert {physical.addresses[holder]: names(rows) for holder, rows in found.partial.items()} == partial


def test_a_failed_domain_names_all_that_it_contains() -> None:
    model = _shared_plant()
    pair = int(model.domains.rows(("pair",))[0])
    found = n.FailureEffects(model).shared([("domains", pair)])
    assert found.members["domains"] == (pair,)
    assert [model.links.addresses[row] for row in found.members["links"]] == ["ab"]
    assert [model.physical.addresses[row] for row in found.members["physical"]] == ["conduit/one"]


@pytest.mark.parametrize(
    "element",
    [
        ("links", 15),
        ("links", 2),
        ("nodes", -1),
        ("physical", 100),
        ("domains", 7),
        ("nodes", True),
        ("links", 0.0),
    ],
)
def test_an_element_that_the_model_does_not_have_cannot_fail(element: tuple[str, Any]) -> None:
    kind, row = element
    with pytest.raises(ValueError, match=f"no row of {kind} {row!r}"):
        n.FailureEffects(_shared_plant()).shared([element])


def test_only_elements_of_the_network_fail_together() -> None:
    with pytest.raises(ValueError, match="No demands can fail"):
        n.FailureEffects(_shared_plant()).shared([("demands", 0)])


def test_a_policy_names_the_sets_that_its_modes_name() -> None:
    policy = {"modes": [{"weight": 1, "failures": ["cut", {"links": "ab"}]}]}
    model = n.build_model(
        _document(failures={"group": {"failures": {"cut": {"links": "ab"}, "all": policy}}})
    )
    (mode,) = n.failure_policy(model, "group/all")
    assert [item.name for item in mode.failures] == ["group/cut", None]


# Limits


def test_the_limits_of_a_question_stand_in_the_order_of_its_answer() -> None:
    document = _document()
    document["demands"] = {
        name: {"source": "a", "destination": "b", "rate": 3, "priority": i, "attrs.gold": i == 0}
        for i, name in enumerate(("x", "y"))
    }
    document["questions"]["q"] |= {
        "max_utilization": 0.9,
        "max_excused": 1,
        "max_loss": [{"demands": "y", "limit": 0.1}, {"demands": {"match": {"priority": 0}}, "limit": 0}],
        "max_loss_ratio": 0.25,
    }
    model = n.build_model(document)
    x, y = (int(model.demands.rows((name,))[0]) for name in ("x", "y"))
    assert n.question_limits(model, "q") == (
        n.QuestionLimit("max_loss", 0, Fraction(1, 10), "y", (y,)),
        n.QuestionLimit("max_loss", 1, 0, {"match": {"priority": 0}}, (x,)),
        n.QuestionLimit("max_loss_ratio", None, Fraction(1, 4), None, (x, y)),
        n.QuestionLimit("max_excused", None, 1, None, (x, y)),
        n.QuestionLimit("max_utilization", None, Fraction(9, 10), None, None),
    )
    assert n.QUESTION_LIMITS == ("max_loss", "max_loss_ratio", "max_excused", "max_utilization", "max_delay")
    assert n.question_limits(n.build_model(_document()), "q") == ()


# Demand


STEPS = {"values": [1, 2, 1], "every": 5}


def test_planned_demand_needs_no_answer_for_the_scale_of_the_question() -> None:
    document = _document()
    document["demands"]["d"]["scale"] = {"distribution": "lognormal", "mean": 0.5, "sigma": 0.4}
    document["questions"] = {
        "most": {"type": "max_scale", "demands": "**", "resolution": 0.1},
        "q": {"type": "placement", "demands": "**", "scale": "most", "iterations": 2, "seed": 1},
    }
    model = n.build_model(document)
    with pytest.raises(n.MissingInput):
        n.ask(model, "q")
    planned = n.planned_demands(model, "q")
    # The rate 3 at the mean 0.5 of its scale, whatever multiplies the whole question.
    assert planned.rates == (Fraction(3, 2),) and planned.timeline is None
    assert [scale.address for scale in planned.demands.drawn_scales] == ["d"]


def test_planned_demand_has_the_mean_of_its_time() -> None:
    document = _document()
    document["demands"]["d"]["scale"] = {"distribution": "lognormal", "mean": STEPS, "sigma": 0.4}
    draws = {"iterations": 2, "seed": 1}
    document["questions"] = {
        "early": {"type": "placement", "demands": "**", "at": 1, **draws},
        "late": {"type": "placement", "demands": "**", "at": 6, **draws},
        "none": {"type": "placement", "demands": "**", **draws},
        "run": {"type": "loss_over_time", "demands": "**", "horizon": 15, **draws},
        "flow": {"type": "max_flow", "source": "a", "destination": "b"},
    }
    model = n.build_model(document)
    assert n.planned_demands(model, "early").rates == (3,)
    assert n.planned_demands(model, "late").rates == (6,)
    planned = n.planned_demands(model, "run")
    timeline = planned.timeline
    assert planned.rates == (3,) and timeline is not None
    steps: list[tuple[Any, Any]] = []
    at: Any = 0
    while at is not None:
        steps.append((at, timeline.amounts(at)))
        at = timeline.next_change(at)
    assert steps == [(0, (3,)), (5, (6,)), (10, (3,))]
    assert "Supply at" in _refusal(lambda: n.planned_demands(model, "none")).message
    assert _refusal(lambda: n.planned_demands(model, "flow")).rule == "wrong-kind"


# Whether a time question can follow a placement


_IGP = {"routing": "shortest_paths", "admission": "none"}
_OPEN_R = {"routing": "open_r", "admission": "none"}


def _mesh(demands: str = "**", **fields: Any) -> dict[str, Any]:
    return {
        "gold": {
            "demands": demands,
            "count": 2,
            "routing": "centralized_te",
            "admission": "none",
            **fields,
        }
    }


def _placed(
    forwarding: dict[str, Any], meshes: dict[str, Any] | None = None, **demand: Any
) -> dict[str, Any]:
    """A placement, and the time question with the same demands."""
    document = _document()
    document["domains"]["net"] |= {"forwarding": forwarding} | ({"meshes": meshes} if meshes else {})
    document["demands"]["d"] |= demand
    document["demands"]["gold"] = {"source": "b", "destination": "a", "rate": 1}
    document["questions"]["run"] = {"type": "loss_over_time", "demands": "**", "horizon": 15}
    return document


def _two_domains(forwarding: dict[str, Any], *meshes: dict[str, Any]) -> dict[str, Any]:
    document = _placed(forwarding)
    document["network"]["nodes"] |= {"c": {}, "e": {}}
    document["network"]["links"]["ce"] = {"ends": ["c", "e"], "capacity": 10}
    document["demands"]["f"] = {"source": "c", "destination": "e", "rate": 1}
    names = [{"meshes": one} for one in meshes] or [{}, {}]
    document["domains"] = {
        "net": {"nodes": ["a", "b"], "forwarding": forwarding} | names[0],
        "far": {"nodes": ["c", "e"], "forwarding": _IGP} | names[1],
    }
    return document


@pytest.mark.parametrize(
    ("document", "message", "place"),
    [
        (_placed(_IGP, exclude={"links": "ab"}), "Time questions cannot use exclude", ("demands", "d")),
        (
            _placed({"routing": "centralized_te"}),
            "does not implement centralized_te for this scope",
            ("domains", "net", "forwarding", "routing"),
        ),
        (
            _placed(_IGP, _mesh(routing="distributed_te")),
            "does not implement distributed_te for a mesh",
            ("domains", "net", "meshes", "gold", "routing"),
        ),
        (
            _placed({"routing": "centralized_te"}, _mesh()),
            "does not implement centralized_te for this scope",
            ("domains", "net", "forwarding", "routing"),
        ),
        (
            _placed(_IGP, _mesh(traffic_matrix="forecast", headroom=2)),
            "Time questions cannot read headroom of 'net'",
            ("domains", "net", "meshes", "gold", "headroom"),
        ),
        (
            _two_domains(_IGP, _mesh("d"), _mesh("f")),
            "Time questions use the meshes of one domain. Found far, net",
            ("domains", "far", "meshes", "gold"),
        ),
        (
            _two_domains(_OPEN_R),
            "open_r needs one routing domain. Found far, net",
            ("domains", "net", "forwarding", "routing"),
        ),
    ],
)
def test_what_no_time_question_can_have_is_known_before_it_is_written(
    document: dict[str, Any], message: str, place: tuple[str, ...]
) -> None:
    model = n.build_model(document)
    refused = n.time_question_refusal(model, "q")
    assert refused is not None and message in refused.message
    assert place in [one.key_path for one in refused.places]
    # The question itself is refused with the same words and places. Each refusal names its own question.
    asked = _refusal(lambda: n.ask(model, "run"))
    assert (refused.elements[0], asked.elements[0]) == ("q", "run")
    assert dataclasses.replace(asked, elements=refused.elements) == refused
    assert asked.elements[1:] == refused.elements[1:]


@pytest.mark.parametrize(
    ("document", "lacks"),
    [
        (_placed(_OPEN_R), "delay"),
        # A placement cannot combine these two, and a time question can.
        (_placed(_OPEN_R, _mesh("gold")), "controller_delay"),
        (_placed(_OPEN_R, _mesh()), "controller_delay"),
        (_placed(_IGP, _mesh()), "controller_delay"),
        # No domain carries the demand of `b`.
        (_placed(_IGP) | {"domains": {"net": {"nodes": ["a"], "forwarding": _IGP}}}, "no routing domain"),
        # Only a time question computes BGP.
        (_placed({"routing": "bgp"}), "delay"),
    ],
)
def test_a_fact_that_the_model_lacks_does_not_rule_out_a_time_question(
    document: dict[str, Any], lacks: str
) -> None:
    model = n.build_model(document)
    assert n.time_question_refusal(model, "q") is None
    with pytest.raises(n.Refused, match=lacks) as error:
        n.ask(model, "run")
    assert "not-implemented" not in [issue.rule for issue in error.value.refusals]


_DRAWN = {"distribution": "lognormal", "mean": 1, "sigma": 0.4}


@pytest.mark.parametrize(
    ("question", "scale", "message", "place"),
    [
        ({"scale": 2}, None, "has no scale", ("questions", "q", "scale")),
        ({"scale": "most"}, None, "has no scale", ("questions", "q", "scale")),
        ({"maintenance": ["work"]}, None, "with maintenance", ("questions", "q", "maintenance")),
        ({"forwarding": {"from": "other"}}, None, "with forwarding", ("questions", "q", "forwarding")),
        ({"at": 6}, None, "with at", ("questions", "q", "at")),
        ({}, STEPS, "scale of 'd'", ("demands", "d", "scale")),
        ({"iterations": 2, "seed": 1}, _DRAWN, "scale of 'd'", ("demands", "d", "scale")),
        ({"scale": 1, "failures": "cut", "iterations": 2, "seed": 1}, None, None, ()),
        ({"max_loss": 0}, 2, None, ()),
    ],
)
def test_a_time_question_offers_what_the_placement_offers(
    question: dict[str, Any], scale: Any, message: str | None, place: tuple[str, ...]
) -> None:
    document = _document(
        failures={"cut": {"links": "ab", "effect": "down"}},
        maintenance={"work": {"select": {"links": "ab"}, "duration": 1, "phases": [{"effect": "down"}]}},
    )
    if scale is not None:
        document["demands"]["d"]["scale"] = scale
    document["questions"] = {
        "q": {"type": "placement", "demands": "**"} | question,
        "other": {"type": "placement", "demands": "**"},
        "most": {"type": "max_scale", "demands": "**", "resolution": 0.1},
    }
    refused = n.time_question_refusal(n.build_model(document), "q")
    if message is None:
        assert refused is None
    else:
        assert refused is not None and message in refused.message
        assert [one.key_path[:3] for one in refused.places] == [place]


def test_a_time_question_offers_a_multiple_through_the_scale_of_its_demands() -> None:
    document = _placed(_IGP)
    document["questions"]["q"]["scale"] = 2
    refused = n.time_question_refusal(n.build_model(document), "q")
    assert refused is not None and "Multiply the scale of its demands by 2 instead" in refused.message
    offered = n.ask(n.build_model(document), "q").case_amounts(0, 0)
    del document["questions"]["q"]["scale"]
    for demand in document["demands"].values():
        demand["scale"] = 2
    model = n.build_model(document)
    assert n.time_question_refusal(model, "q") is None
    assert n.ask(model, "q").case_amounts(0, 0) == offered == (6, 2)
    assert n.planned_demands(model, "run").rates == offered

    document["questions"]["run"]["scale"] = 2
    with pytest.raises(n.Refused, match="does not take scale; multiply the scale of its demands instead"):
        n.build_model(document)


@pytest.mark.parametrize(
    ("placement", "scale", "advice", "run"),
    [
        (
            {"maintenance": ["work"]},
            None,
            "Write a loss_over_time question with this maintenance",
            {"maintenance": ["work"]},
        ),
        ({"at": 6}, STEPS, "Write a loss_over_time question with the same demands", {}),
        (
            {"iterations": 2, "seed": 1},
            _DRAWN,
            "Write a loss_over_time question with the same demands",
            {"iterations": 2, "seed": 1},
        ),
        ({"forwarding": {"from": "other"}}, None, "Follow a placement without forwarding", {}),
    ],
)
def test_the_question_that_a_refusal_advises_is_answered(
    placement: dict[str, Any], scale: Any, advice: str, run: dict[str, Any]
) -> None:
    document = _placed(_IGP)
    document["maintenance"] = {
        "work": {"select": {"links": "ab"}, "duration": 1, "phases": [{"effect": "down"}]}
    }
    if scale is not None:
        document["demands"]["d"]["scale"] = scale
    document["questions"]["other"] = {"type": "placement", "demands": "**"}
    document["questions"]["q"] |= placement
    document["questions"]["run"] |= run
    model = n.build_model(document)
    refused = n.time_question_refusal(model, "q")
    assert refused is not None and refused.message.endswith((advice, f"{advice}: it reads such a scale"))
    assert n.ask(model, "run").time is not None


def _delivered(document: dict[str, Any]) -> tuple[Any, ...]:
    """What the run of a document delivers, with timers that the refusals do not speak about."""
    sim: Any = pytest.importorskip("netlab_sim.frontend")
    engine: Any = pytest.importorskip("ngraph.frontend")
    timed = deepcopy(document)
    timed["units"] = {"resolution": 1, "time": "s"}
    for node in timed["network"]["nodes"].values():
        node |= {"detection_time": 1, "local_repair": False, "fib_update_time": 1}
    for link in timed["network"]["links"].values():
        link["delay"] = 1
    for domain in timed["domains"].values():
        domain |= {"spf_delay": 1, "controller_period": 5, "controller_delay": 1}
    model = n.build_model(timed)
    request = n.ask(model, "run")

    def controller(call: Any) -> Any:
        return engine.place_tunnels(request, call.topology, call.offers)

    result: Any = sim.run(
        request,
        controller=controller,
        repeatable_controller=True,
        outputs=sim.Outputs(delivery=True),
    )
    (run,) = cast(Any, n.attach(model, request, result)).studies[0].runs
    return tuple(row["delivered"] for row in run.delivery)


def test_the_forwarding_that_a_refusal_advises_is_answered() -> None:
    document = _placed({"routing": "centralized_te"}, _mesh(routing="distributed_te"))
    messages: list[str] = []
    for place, routing in (("meshes", "centralized_te"), ("forwarding", "shortest_paths")):
        refused = n.time_question_refusal(n.build_model(document), "q")
        assert refused is not None and routing in refused.message
        messages.append(refused.message)
        assert "admission: none" in refused.message
        part = document["domains"]["net"][place]
        (part if place == "forwarding" else part["gold"])["routing"] = routing
    assert len(set(messages)) == 2
    assert n.time_question_refusal(n.build_model(document), "q") is None
    document["domains"]["net"]["forwarding"]["admission"] = "none"
    assert _delivered(document) == (3, 1)


def test_the_models_that_a_refusal_of_two_domains_with_meshes_advises_are_answered() -> None:
    document = _two_domains(_IGP, _mesh("d"), _mesh("f"))
    refused = n.time_question_refusal(n.build_model(document), "q")
    assert refused is not None and "NetLab-Sim runs one routing domain" in refused.message

    united = deepcopy(document)
    far = united["domains"].pop("far")
    united["domains"]["net"]["nodes"] = "**"
    united["domains"]["net"]["meshes"]["far"] = far["meshes"]["gold"]
    del united["demands"]["gold"]
    assert n.time_question_refusal(n.build_model(united), "q") is None
    assert _delivered(united) == (3, 1)

    for name, demand, nodes, link, rate in (("net", "d", "ab", "ab", 3), ("far", "f", "ce", "ce", 1)):
        one = deepcopy(document)
        one["domains"] = {name: one["domains"][name]}
        one["demands"] = {demand: one["demands"][demand]}
        one["network"] = {
            "nodes": {node: one["network"]["nodes"][node] for node in nodes},
            "links": {link: one["network"]["links"][link]},
        }
        assert n.time_question_refusal(n.build_model(one), "q") is None
        assert _delivered(one) == (rate,)


def test_a_time_question_cannot_drop_a_whole_domain() -> None:
    document = _placed(_IGP)
    document["domains"]["pair"] = {"links": "ab", "failure": {}}
    document["failures"] = {effect: {"domains": "pair", "effect": effect} for effect in ("down", "drop")} | {
        "one": {"links": "ab", "effect": "drop"}
    }
    del document["questions"]["run"]
    for name in document["failures"]:
        document["questions"][name] = {"type": "placement", "demands": "**", "failures": name}
    model = n.build_model(document)
    found: dict[str, n.Refusal | None] = {}
    for name in document["failures"]:
        (causes,) = [causes for causes in n.ask(model, name).studies[0].cases.causes if causes]
        assert n.time_question_refusal(model, name) is None
        found[name] = n.time_question_refusal(model, name, causes)
    refused = found.pop("drop")
    assert found == {"down": None, "one": None}
    assert refused is not None and "'drop' cannot drop domain 'pair'" in refused.message
    assert [one.key_path for one in refused.places] == [("questions", "drop", "failures")]
    assert refused.elements[0] == "drop"


def test_a_case_of_several_combinations_is_judged_one_at_a_time() -> None:
    document = _placed(_IGP)
    document["domains"]["single"] = {"nodes": "b", "failure": {}}
    document["failures"] = {
        "whole": {"domains": "single", "effect": "drop"},
        "node": {"nodes": "b", "effect": "drop"},
        "either": {"modes": [{"weight": 3, "failures": ["whole"]}, {"weight": 2, "failures": ["node"]}]},
    }
    document["questions"]["q"]["failures"] = "either"
    del document["questions"]["run"]
    model = n.build_model(document)
    cases = n.ask(model, "q").studies[0].cases
    (at,) = [at for at, causes in enumerate(cases.causes) if len(causes) == 2]
    combinations = [[cases.causes[at][i] for i in members] for members, _ in cases.cause_weights[at]]
    assert len(combinations) == 2
    allowed = {one[0][1][1]: n.time_question_refusal(model, "q", one) is None for one in combinations}
    assert allowed == {"domains": False, "nodes": True}
    assert n.time_question_refusal(model, "q", cases.causes[at]) is not None


def test_a_time_question_follows_only_a_placement() -> None:
    document = _placed(_IGP)
    document["questions"]["most"] = {"type": "max_scale", "demands": "**", "resolution": 0.1}
    model = n.build_model(document)
    for name in ("most", "run"):
        refused = n.time_question_refusal(model, name)
        assert refused is not None and (refused.rule, refused.elements) == ("wrong-kind", (name,))
    assert _refusal(lambda: n.time_question_refusal(model, "none")).rule == "name-does-not-resolve"


# Failures that follow values


def _release(version: dict[str, int] | None = None, **fields: Any) -> n.Model:
    document = _document()
    versions = {"a": 40, "b": 40, "c": 40} | (version or {})
    document["network"]["nodes"] = {name: {"attrs": {"version": number}} for name, number in versions.items()}
    document["network"]["links"] |= {
        "bc": {"ends": ["b", "c"], "capacity": 5},
        "ac": {"ends": ["a", "c"], "capacity": {"a": 5, "c": 6}},
    }
    document["maintenance"] = {"push": {"duration": 1, "phases": []}}
    document["campaigns"] = {
        "up": {
            "select": {"nodes": "a"},
            "set": {"attrs.version": 41},
            "start": 0,
            "via": ["push"],
            "stages": [{"first": "100%", "order": ["name"]}],
        }
    }
    document["failures"] = {"defect": {"nodes": "**", "match": {"attrs.version": 41}, "any": "all"}}
    document["questions"]["t"] = {
        "type": "loss_over_time",
        "demands": "**",
        "horizon": 10,
        "campaigns": ["up"],
        "outages": [{"failures": "defect", "start": 2, "while": "matches"}],
        **fields,
    }
    return n.build_model(document)


def _taken(model: n.Model, sources: tuple[n.ValueSource, ...]) -> dict[tuple[str, ...], list[str]]:
    return {
        case.label: [
            model.nodes.addresses[row]
            for (pick,) in case.modes
            for _, (_, _, row) in pick.causes
            if isinstance(row, int)
        ]
        for source in sources
        for case in source.cases
    }


def test_failures_by_value_can_be_read_beyond_what_the_campaigns_reach() -> None:
    model = _release()
    request = n.ask(model, "t")
    assert request.time is not None
    (label,) = _taken(model, request.time.value_sources)
    assert _taken(model, request.time.value_sources) == {label: ["a"]}
    # The own values of the elements stay possible, so 40 takes nobody and 41 takes both.
    key = "nodes", "attrs.version"
    wide = n.value_sources(model, "t", {key: (["a", "c"], [41, 42])})
    assert _taken(model, wide) == {label: ["a", "c"]}
    assert n.value_sources(model, "t", {}) == ()
    # Nothing was changed in the model or in what its own question reads.
    again = n.ask(model, "t").time
    assert again is not None and _taken(model, again.value_sources) == {label: ["a"]}


@pytest.mark.parametrize("addresses", [list, iter])
@pytest.mark.parametrize("values", [list, iter])
def test_failures_by_value_read_their_arguments_once(addresses: Any, values: Any) -> None:
    # b has the version already, so its failure is found in a second look at what a can reach.
    model = _release(version={"b": 41})
    key = "nodes", "attrs.version"
    for elements in (addresses(["a"]), "a"):
        found = n.value_sources(model, "t", {key: (elements, values([41]))})
        assert list(_taken(model, found).values()) == [["a", "b"]]


def test_values_that_no_campaign_can_set_are_refused() -> None:
    model = _release()
    issue = _refusal(lambda: n.value_sources(model, "t", {("nodes", "attrs.version"): (["z"], [41])}))
    assert issue.rule == "name-does-not-resolve" and "z" in issue.message
    issue = _refusal(lambda: n.value_sources(model, "t", {("links", "capacity"): (["ac"], [3])}))
    assert issue.rule == "rule-refused" and issue.elements == ("ac (a, c)",)
    with pytest.raises(ValueError, match="No campaign sets 'metric' of links"):
        n.value_sources(model, "t", {("links", "metric"): (["ab"], [3])})
    for kind, name in (("nodes", "a"), ("nodes", "c"), ("domains", "one")):
        with pytest.raises(ValueError, match=f"No campaign sets 'capacity' of {kind}"):
            n.value_sources(model, "t", {(kind, "capacity"): ([name], [3])})
    amounts: tuple[Any, ...] = (0, -1, True, "3", None)
    for amount in amounts:
        with pytest.raises(ValueError, match=f"A capacity must be a number above zero, not {amount!r}"):
            n.value_sources(model, "t", {("links", "capacity"): (["ab"], [amount])})
    assert _refusal(lambda: n.value_sources(model, "q", {})).rule == "wrong-kind"


# Sections and versions


def test_every_listed_section_is_one_that_a_model_can_have() -> None:
    document = _document()
    for section in n.MODEL_SECTIONS:
        assert n.build_model({section: [] if section == "rules" else {}, **deepcopy(document)})
    assert len(n.MODEL_SECTIONS) == len(set(n.MODEL_SECTIONS))
    assert _refusal(lambda: n.build_model({"device": {}, **document})).rule == "unknown-key"


def _install(
    site: Path, module: str, version: str, *requires: str, record: bool = True, files: bool = True
) -> None:
    """Write the metadata that pip leaves, and the package beside it."""
    info = site / f"{module}-{version}.dist-info"
    info.mkdir()
    lines = ["Metadata-Version: 2.1", f"Name: {module.replace('_', '-')}", f"Version: {version}"]
    lines += [f"Requires-Dist: {requirement}" for requirement in requires]
    (info / "METADATA").write_text("\n".join(lines) + "\n")
    if record:
        (info / "RECORD").write_text(f"{module}/__init__.py,,\n")
    if files:
        (site / module).mkdir()
        (site / module / "__init__.py").write_text("")


NEEDED = 'asked-one<0.8,>=0.7.2; extra == "more"'
OTHER = 'ruff==0.11.13; extra == "dev"'


@pytest.mark.parametrize(
    ("version", "low", "high", "fits"),
    [
        ("0.4", "0.4.0", "0.5.0", True),
        ("0.4.0", "0.4", "0.5", True),
        ("0.5", "0.4.0", "0.5.0", False),
        ("0.5.0", "0.4.0", "0.5", False),
        ("1", "0.4", "1.0", False),
        ("1.0.0.1", "1.0.0.2", "2", False),
        ("1.0.0.2", "1.0.0.2", "2", True),
        ("0.4.9", "0.4.0", "0.5", True),
        ("0.4.0.post1", "0.4", "0.5", True),
        ("0.4.0rc1", "0.4", "0.5", True),
    ],
)
def test_a_version_fits_whatever_zeros_it_ends_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, version: str, low: str, high: str, fits: bool
) -> None:
    _install(tmp_path, "asking_one", "1.0", f"asked-one>={low},<{high}")
    _install(tmp_path, "asked_one", version)
    monkeypatch.setattr(sys, "path", [str(tmp_path), *sys.path])
    importlib.invalidate_caches()
    found = n.version_mismatch("asking_one", "asked_one")
    assert found == (None if fits else n.VersionMismatch("1.0", f">={low},<{high}", version))


@pytest.mark.parametrize("version", ["0.6.9", "0.7.1", "0.8", "0.8.0", "0.10.0"])
def test_an_installed_package_of_another_version_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, version: str
) -> None:
    _install(tmp_path, "asking_one", "0.99.0", OTHER, NEEDED)
    _install(tmp_path, "asked_one", version)
    monkeypatch.setattr(sys, "path", [str(tmp_path), *sys.path])
    importlib.invalidate_caches()
    assert n.version_mismatch("asking_one", "asked_one") == n.VersionMismatch(
        "0.99.0", ">=0.7.2,<0.8", version
    )


@pytest.mark.parametrize(
    ("version", "needed", "asking", "asked"),
    [
        ("0.7.2", NEEDED, {}, {}),
        ("0.7.2.dev3", NEEDED, {}, {}),  # A build before the release it leads to.
        ("0.7.10", NEEDED, {}, {}),
        # The metadata is not that of the code that runs, as with a source tree.
        ("0.6.9", NEEDED, {"files": False}, {}),
        ("0.6.9", NEEDED, {}, {"files": False}),
        ("0.6.9", NEEDED, {}, {"record": False}),
        ("0.6.9", OTHER, {}, {}),
    ],
)
def test_a_fitting_or_unknown_version_is_no_mismatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    version: str,
    needed: str,
    asking: dict[str, bool],
    asked: dict[str, bool],
) -> None:
    _install(tmp_path, "asking_one", "0.99.0", needed, **asking)
    _install(tmp_path, "asked_one", version, **asked)
    monkeypatch.setattr(sys, "path", [str(tmp_path), *sys.path])
    importlib.invalidate_caches()
    assert n.version_mismatch("asking_one", "asked_one") is None


def test_a_package_that_is_not_installed_is_no_mismatch() -> None:
    assert n.version_mismatch("asking_one", "asked_one") is None
