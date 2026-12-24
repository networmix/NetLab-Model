"""A gate question asks about the network of the moment, so it cannot select by what a campaign changes."""

from __future__ import annotations

from typing import Any

import pytest
from test_campaigns import network

import netlab_model as n

NEW = {"attrs.version": 41}
OLD = {"attrs.version": 40}


def gated(failure: dict[str, Any] | None = None, **question: Any) -> dict[str, Any]:
    """The campaign takes the leaves to version 41, and `b2` has 40. The gate `safe` holds one question."""
    doc = network()
    doc["maintenance"]["push"]["gate"] = ["safe"]
    asked = {"type": "placement", "demands": "**", "max_loss": 0, **question}
    if failure is not None:
        doc["failures"] = {"bad": {"any": "all", **failure}}
        asked["failures"] = ["bad"]
    doc["questions"]["safe"] = {"questions": {"fit": asked}}
    return doc


def refusal(doc: dict[str, Any]) -> n.Refusal:
    with pytest.raises(n.Refused) as error:
        n.build_model(doc)
    (issue,) = error.value.refusals
    return issue


@pytest.mark.parametrize(
    ("failure", "at"),
    [
        ({"nodes": "**", "match": OLD}, ("match",)),
        ({"nodes": "**", "match": NEW}, ("match",)),
        ({"nodes": "**", "match": {"attrs.version": {"exists": False}}}, ("match",)),
        ({"nodes": {"nodes": "**", "match": OLD}}, ("nodes", "match")),
        ({"nodes": ["spine", {"nodes": "**", "match": OLD}]}, ("nodes", n.Index(1), "match")),
        ({"domains": "**", "match": {"nodes.attrs.version": 40}}, ("match",)),
    ],
)
def test_a_gate_question_that_fails_elements_by_a_changing_attribute_is_refused(
    failure: dict[str, Any], at: tuple[Any, ...]
) -> None:
    doc = gated(failure)
    doc["domains"]["last"] = {"nodes": "leaf/b2", "failure": {}}
    issue = refusal(doc)
    assert (issue.rule, issue.elements) == ("not-implemented", ("safe", "safe/fit"))
    assert "attrs.version" in issue.message
    assert [place.key_path for place in issue.places] == [
        ("failures", "bad", *at),
        ("maintenance", "push", "gate", n.Index(0)),
        ("questions", "q", "campaigns"),
    ]


SOME = {"demands": "**", "match": {"source.attrs.version": 40}}


@pytest.mark.parametrize(
    "question",
    [
        {"demands": SOME},
        {"max_loss": [{"demands": SOME, "limit": 0}]},
        {"max_loss": None, "max_delay": [{"demands": SOME, "limit": 1}]},
    ],
)
def test_a_gate_question_that_selects_traffic_by_a_changing_attribute_is_refused(
    question: dict[str, Any],
) -> None:
    doc = gated(**question)
    doc["demands"]["e"] = {"source": "leaf/b2", "destination": "spine", "rate": 1}
    doc["questions"]["safe"]["questions"]["fit"] = {
        key: value for key, value in doc["questions"]["safe"]["questions"]["fit"].items() if value is not None
    }
    for link in doc["network"]["links"].values():
        link["delay"] = 1
    issue = refusal(doc)
    assert issue.rule == "not-implemented"
    (at,) = (place.key_path for place in issue.places if "match" in place.key_path)
    assert at[:5] == ("questions", "safe", "questions", "fit", next(reversed(question)))


@pytest.mark.parametrize(
    "failure",
    [
        # The run changes nothing of what these take.
        {"nodes": "spine", "match": {"attrs.version": {"exists": False}}},
        {"nodes": "**", "match": {"attrs.hall": "a"}},
        {"nodes": ["leaf/a1", "leaf/b2"]},
        {"nodes": "leaf/b2", "match": {"attrs.version": {">=": 40}}},
    ],
)
def test_a_gate_question_can_match_what_stays(failure: dict[str, Any]) -> None:
    model = n.build_model(gated(failure))
    time = n.ask(model, "q").time
    assert time is not None and time.maintenance[0].gate == ("safe/fit",)


def tagged(chosen: Any, **domains: Any) -> dict[str, Any]:
    """The campaign changes the version of two leaves, and the gate fails domains by the versions in them."""
    doc = gated({"domains": chosen, "match": {"nodes.attrs.version": 40}})
    doc["campaigns"]["sw"]["select"] = {"nodes": ["leaf/a1", "leaf/a2"]}
    for name, body in domains.items():
        doc["domains"][name] = {"failure": {}, **body}
    return doc


STAYS = {"nodes": "leaf/b2", "attrs": {"keep": 1}}
MOVES = {"nodes": ["leaf/b2", "leaf/a1"]}


@pytest.mark.parametrize(
    "chosen",
    [
        "stays",
        {"domains": "**", "match": {"attrs.keep": 1}},
        ["stays", {"domains": "stays", "match": {"nodes.attrs.version": 40}}],
    ],
)
def test_a_gate_question_can_match_a_domain_whose_elements_stay(chosen: Any) -> None:
    n.ask(n.build_model(tagged(chosen, stays=STAYS, moves=MOVES)), "q")


@pytest.mark.parametrize("chosen", ["moves", ["stays", "moves"], "**"])
def test_a_gate_question_cannot_match_a_domain_with_a_changing_element(chosen: Any) -> None:
    issue = refusal(tagged(chosen, stays=STAYS, moves=MOVES))
    assert issue.rule == "not-implemented" and "nodes.attrs.version" in issue.message


def test_a_selection_that_can_grow_in_the_run_is_checked_with_all_it_can_have() -> None:
    # At the start no domain has a link of 20, so the outer condition reads nothing. Later it reads `moves`.
    doc = tagged({"domains": "**", "match": {"links.capacity": 20}}, moves={**MOVES, "links": "up-a1"})
    doc["maintenance"]["swap"] = {"duration": 60, "phases": []}
    ports = {"select": {"links": "up-a1"}, "set": {"capacity": 20}, "via": ["swap"]}
    doc["campaigns"]["ports"] = {**doc["campaigns"]["sw"], **ports}
    doc["questions"]["q"]["campaigns"] = ["sw", "ports"]
    assert "nodes.attrs.version" in refusal(doc).message


def test_a_bundle_whose_sum_grows_in_the_run_is_checked_too() -> None:
    # The bundle has 20 at the start and 30 once `p` has 20.
    doc = tagged({"domains": "**", "match": {"links.capacity": 30}}, moves={**MOVES, "links": "bun"})
    links = doc["network"]["links"]
    links["bun"] = {
        "ends": links.pop("up-a1")["ends"],
        "links": {"p": {"capacity": 10}, "q": {"capacity": 10}},
    }
    doc["maintenance"]["swap"] = {"duration": 60, "phases": []}
    ports = {"select": {"links": "bun/p"}, "set": {"capacity": 20}, "via": ["swap"]}
    doc["campaigns"]["ports"] = {**doc["campaigns"]["sw"], **ports}
    doc["questions"]["q"]["campaigns"] = ["sw", "ports"]
    assert "nodes.attrs.version" in refusal(doc).message


def test_a_gate_question_can_select_traffic_by_an_end_that_stays() -> None:
    doc = gated(demands={"demands": "e", "match": {"source.attrs.version": 40}})
    doc["campaigns"]["sw"]["select"] = {"nodes": ["leaf/a1", "leaf/a2"]}
    doc["network"]["nodes"]["leaf"]["nodes"]["a1"]["attrs"]["version"] = 40
    doc["demands"]["e"] = {"source": "leaf/b2", "destination": "spine", "rate": 1}
    n.ask(n.build_model(doc), "q")
    doc["demands"]["e"]["source"] = "leaf/a1"
    assert refusal(doc).rule == "not-implemented"


def test_a_gate_question_can_match_a_field_that_the_campaigns_of_its_run_leave_alone() -> None:
    doc = gated({"nodes": "**", "match": {"attrs.tier": 1}})
    doc["network"]["nodes"]["leaf"]["nodes"]["a1"]["attrs"]["tier"] = 1
    other = {**doc["campaigns"]["sw"], "set": {"attrs.tier": 1}}
    doc["campaigns"]["other"] = other
    n.build_model(doc)
    doc["questions"]["q"]["campaigns"] = ["sw", "other"]
    assert "attrs.tier" in refusal(doc).message
