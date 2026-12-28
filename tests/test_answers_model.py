"""An answers document read with its model has the limits and the capacities of that model."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from _netgraph import netgraph_document
from test_answers_boundary import (
    VERSIONS,
    _attach,  # pyright: ignore[reportPrivateUsage]
    _gated_request,  # pyright: ignore[reportPrivateUsage]
)
from test_timed_capture import healthy_result

import netlab_model as n

Change = Callable[[dict[str, Any]], object]
LIMIT = {"max_utilization": 0.9}


def model(capacity: int = 41, /, **question: Any) -> n.Model:
    """Two circuits of a link carry 20 from `a` to `b`, and a cut of one leaves half of the capacity."""
    return n.build_model(
        {
            "units": {"resolution": 1, "time": "ms"},
            "physical": {
                "A": {},
                "B": {},
                "d1": {"ends": ["A", "B"], "delay": 5},
                "d2": {"ends": ["A", "B"], "delay": 5},
            },
            "network": {
                "nodes": {"a": {"location": "A"}, "b": {"location": "B"}},
                "links": {"ab": {"ends": ["a", "b"], "capacity": capacity, "via": {"d1": 1, "d2": 1}}},
            },
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {
                "gold": {"source": "a", "destination": "b", "rate": 20},
                "back": {"source": "b", "destination": "a", "rate": 1},
            },
            "failures": {"cut": {"physical": "d1"}},
            "questions": {
                "q": question
                if "type" in question
                else {"type": "placement", "demands": "**", "failures": "cut", **question}
            },
        }
    )


def held(document: dict[str, Any]) -> dict[str, Any]:
    """The document without the breaks of its utilization limit."""
    (answer,) = document["answers"]
    answer.update(verdict="held", violations=[])
    return document


def cases(document: dict[str, Any]) -> list[dict[str, Any]]:
    return document["answers"][0]["result"]["studies"][0]["cases"]


def result(document: dict[str, Any]) -> dict[str, Any]:
    return document["answers"][0]["result"]


def unfolded(document: dict[str, Any]) -> list[dict[str, Any]]:
    return [n.unfold_case(document["answers"][0], 0, index) for index in range(len(cases(document)))]


def test_a_true_answer_reads_the_same_with_its_model(tmp_path: Path) -> None:
    m = model(max_loss=0, **LIMIT)
    document = netgraph_document(m, "q", edge_flows=True, loads=True)
    # The cut leaves whole units only: 20 of 20.5.
    assert [case["fullest"]["capacity_units"] for case in unfolded(document)] == [41, 20]
    assert document["answers"][0]["verdict"] == "violated"
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    assert n.build_answers(document, model=m) == n.read_answers(path, model=m) == n.read_answers(path)


def _raise_limit(document: dict[str, Any]) -> None:
    result(document)["max_utilization"] = 1


def _drop_limit(document: dict[str, Any]) -> None:
    del result(document)["max_utilization"], document["answers"][0]["verdict"]
    del document["answers"][0]["violations"]
    for case in cases(document):
        case["readings"]["case.fullest"] = {"unavailable": "not_recorded"}


def _widen_link(document: dict[str, Any]) -> None:
    cases(document)[1]["readings"]["case.fullest"] = "control"


@pytest.mark.parametrize(
    ("change", "where"),
    [
        (_raise_limit, "result/max_utilization"),
        (_drop_limit, "result/max_utilization"),
        (_widen_link, "cases/1/fullest"),
    ],
)
def test_a_document_that_hides_a_full_link_is_refused_with_its_model(change: Change, where: str) -> None:
    m = model(**LIMIT)
    document = held(netgraph_document(m, "q"))
    change(document)
    n.build_answers(document)
    with pytest.raises(ValueError, match=rf"^answers /answers/0/\S*{where}: "):
        n.build_answers(document, model=m)


def test_a_case_with_capacity_has_a_fullest_direction() -> None:
    m = n.build_model(
        {
            "units": {"resolution": 1},
            "network": {
                "nodes": {"a": {}, "b": {}, "c": {}},
                "links": {"ab": {"ends": ["a", "b"], "capacity": 41}},
            },
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {"lost": {"source": "a", "destination": "c", "rate": 20}},
            "questions": {"q": {"type": "placement", "demands": "**", **LIMIT}},
        }
    )
    document = netgraph_document(m, "q")
    (case,) = unfolded(document)
    assert (case["fullest"]["load_units"], case["fullest"]["capacity_units"]) == (0, 41)
    cases(document)[0]["readings"]["case.fullest"] = {"values": [None]}
    n.build_answers(document)
    with pytest.raises(ValueError, match="has capacity but no fullest direction"):
        n.build_answers(document, model=m)


def _zero(document: dict[str, Any]) -> None:
    result(document)["loss_bounds"][0]["limit"] = 0


def _other_demands(document: dict[str, Any]) -> None:
    result(document)["loss_bounds"][0]["demands"] = ["back", "gold"]


def _fewer_groups(document: dict[str, Any]) -> None:
    del result(document)["loss_bounds"][1]


def _other_field(document: dict[str, Any]) -> None:
    result(document)["loss_bounds"][1]["bound"] = "max_excused"


def _percentile(document: dict[str, Any]) -> None:
    result(document)["delay_percentile"] = 99


def _delay(document: dict[str, Any]) -> None:
    result(document)["delay_bounds"][0]["limit"] = 8


@pytest.mark.parametrize(
    ("change", "where"),
    [
        (_zero, "loss_bounds"),
        (_other_demands, "loss_bounds"),
        (_fewer_groups, "loss_bounds"),
        (_other_field, "loss_bounds"),
        (_percentile, "delay_percentile"),
        (_delay, "delay_bounds"),
    ],
)
def test_the_limits_and_their_demands_are_those_of_the_question(change: Change, where: str) -> None:
    m = model(
        max_loss=[{"demands": "gold", "limit": 5}],
        max_loss_ratio=[{"demands": "back", "limit": 0.5}],
        max_delay=[{"demands": "gold", "limit": 9}],
        delay_percentile=90,
    )
    document = netgraph_document(m, "q")
    n.build_answers(document, model=m)
    change(document)
    n.build_answers(document)
    with pytest.raises(ValueError, match=rf"^answers /answers/0/result/{where}: "):
        n.build_answers(document, model=m)


def test_a_document_of_another_network_is_refused() -> None:
    document = netgraph_document(model(**LIMIT), "q")
    with pytest.raises(ValueError, match=r"^answers /provenance/view_digest: "):
        n.build_answers(document, model=model(42, **LIMIT))


def test_the_model_has_the_question_and_its_type() -> None:
    document = netgraph_document(model(), "q")
    flow = model(type="max_flow", source="a", destination="b")
    with pytest.raises(ValueError, match=r"^answers /answers/0/type: "):
        n.build_answers(document, model=flow)
    document["answers"][0]["question"] = "other"
    with pytest.raises(ValueError, match=r"^answers /answers/0/question: .*'other'"):
        n.build_answers(document, model=model())


def test_the_limits_that_a_gate_quotes_are_those_of_its_question() -> None:
    request = _gated_request()
    row = healthy_result(request)
    violation: dict[str, Any] = {"state": [], "study": "cuts", "case": 2, "bound": "max_loss"}
    check = {"question": "operating/loss", "at": 0, "violations": [{**violation, "value": 2, "limit": 0}]}
    row["events"].append(
        {
            "instant": 0,
            "position": 2,
            "kind": "task_wait",
            "element": {"task": ["upgrade", "nodes", "B"]},
            "reason": {"kind": "gate", "checks": [check]},
        }
    )
    document = n.project_answers(request.model, [_attach(request, row)], versions=VERSIONS)
    n.build_answers(document, model=request.model)
    reason = result(document)["studies"][0]["runs"][0]["events"][-1]["reason"]
    reason["checks"][0]["violations"][0]["limit"] = 1
    n.build_answers(document)
    with pytest.raises(ValueError, match=r"/events/1/reason/checks/0/violations/0/limit: .*max_loss"):
        n.build_answers(document, model=request.model)
