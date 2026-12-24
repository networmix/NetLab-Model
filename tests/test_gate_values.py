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
    assert (issue.rule, issue.elements) == ("release-1", ("safe", "safe/fit"))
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
    assert issue.rule == "release-1"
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


def test_a_gate_question_can_match_a_field_that_the_campaigns_of_its_run_leave_alone() -> None:
    doc = gated({"nodes": "**", "match": {"attrs.tier": 1}})
    doc["network"]["nodes"]["leaf"]["nodes"]["a1"]["attrs"]["tier"] = 1
    other = {**doc["campaigns"]["sw"], "set": {"attrs.tier": 1}}
    doc["campaigns"]["other"] = other
    n.build_model(doc)
    doc["questions"]["q"]["campaigns"] = ["sw", "other"]
    assert "attrs.tier" in refusal(doc).message
