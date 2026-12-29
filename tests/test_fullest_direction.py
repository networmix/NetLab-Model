"""Check the direction that a utilization limit judges against the loads and capacities of its case."""

from collections.abc import Callable
from dataclasses import replace
from fractions import Fraction
from typing import Any

import pytest
from _netgraph import netgraph_replay
from test_replay_capacity import (
    _network,  # pyright: ignore[reportPrivateUsage]
    _seal,  # pyright: ignore[reportPrivateUsage]
    _snapshot,  # pyright: ignore[reportPrivateUsage]
)

import netlab_model as n


def _replay(capacity: float, rate: float, limit: float) -> tuple[n.Model, n.Request, n.Result[n.ResultStudy]]:
    document = _network(capacity, rate, 1)
    document["questions"]["replay"]["max_utilization"] = limit
    _snapshot(document)
    _seal(document)
    model = n.build_model(document)
    request = n.ask(model, "replay")
    return model, request, netgraph_replay(request)


def _with(result: n.Result[n.ResultStudy], *fullest: n.Fullest | None) -> n.Result[n.ResultStudy]:
    return replace(result, studies=(replace(result.studies[0], fullest=fullest),))


def test_replay_with_another_fullest_direction_is_refused() -> None:
    model, request, result = _replay(20, 15, 0.5)
    right = n.Fullest((0, 0), 15, 20, 0)
    assert result.studies[0].fullest == (right,)
    answer = n.attach(model, request, result)
    assert [(row.edge, row.value) for row in answer.violating] == [((0, 0), Fraction(3, 4))]
    for wrong in (
        None,
        replace(right, load=1),
        replace(right, load=16),
        replace(right, capacity=40),
        replace(right, load=21),
        replace(right, ties=1),
        replace(right, ties=2),
        replace(right, ties=-1),
        replace(right, edge=(0, 1)),
        replace(right, edge=(0, 7)),
        replace(right, edge=(7, 0)),
        n.Fullest((0, 1), 0, 20, 0),
    ):
        with pytest.raises(ValueError, match=r"case 0 .*fullest direction"):
            n.attach(model, request, _with(result, wrong))


def test_capacity_of_the_fullest_direction_is_rounded_down_to_whole_units() -> None:
    model, request, result = _replay(2.5, 2, 0.9)
    assert result.q == 1
    assert result.studies[0].fullest == (n.Fullest((0, 0), 2, 2, 0),)
    answer = n.attach(model, request, result)
    assert [(row.value, row.limit) for row in answer.violating] == [(1, Fraction(9, 10))]


def _circuits() -> dict[str, Any]:
    """A link of two circuits of 10 each carries 8, and one of them fails."""
    document = _network(20, 8, 1)
    document["physical"] = {"x": {}, "y": {}, "east": {"ends": ["x", "y"]}, "west": {"ends": ["x", "y"]}}
    document["network"]["nodes"] = {"s": {"location": "x"}, "t": {"location": "y"}}
    document["network"]["links"]["st"]["via"] = {"east": 1, "west": 1}
    document["failures"] = {"circuit": {"physical": "east"}}
    return document


@pytest.mark.parametrize("wrong", [(8, 20), (8, 5), (4, 10)])
def test_a_case_judges_its_own_capacity(wrong: tuple[int, int]) -> None:
    document = _circuits()
    document["questions"]["replay"] |= {"max_utilization": 0.5, "failures": "circuit"}
    _snapshot(document)
    _seal(document)
    model = n.build_model(document)
    request = n.ask(model, "replay")
    result = netgraph_replay(request)
    healthy, reduced = n.Fullest((0, 0), 8, 20, 0), n.Fullest((0, 0), 8, 10, 0)
    assert result.studies[0].fullest == (healthy, reduced)
    answer = n.attach(model, request, result)
    assert [(row.case, row.value) for row in answer.violating] == [(1, Fraction(4, 5))]
    with pytest.raises(ValueError, match=r"case 1 .*fullest direction"):
        n.attach(model, request, _with(result, healthy, n.Fullest((0, 0), *wrong, 0)))


@pytest.mark.parametrize(
    ("load", "message"),
    [(8, None), (9, "a fuller direction"), (11, r"load of 11 .* above its capacity of 10")],
)
def test_a_replay_that_names_only_its_greatest_loads_is_compared_with_the_capacity(
    load: int, message: str | None
) -> None:
    document = _circuits()
    document["questions"]["replay"] |= {"failures": "circuit"}
    _snapshot(document)
    _seal(document)
    model = n.build_model(document)
    request = n.ask(model, "replay")
    answer = n.attach(model, request, netgraph_replay(request))
    answers = n.project_answers(model, [answer], versions={"ngraph": "fixture", "netgraph-core": "fixture"})
    case = answers["answers"][0]["result"]["studies"][0]["cases"][1]
    del case["edge_flows"]
    # One circuit is left. The recorded capacity of 20 is that of both.
    (wire,) = case["most_loaded_wires"]
    case["most_loaded_wires"] = [wire | {"from": "t", "load_units": load}, wire]
    if message is None:
        n.build_answers(answers, model=model)
        return
    with pytest.raises(ValueError, match=message):
        n.build_answers(answers, model=model)


REPLAY_MISTAKES: dict[str, tuple[Callable[[dict[str, Any]], object], str]] = {
    "table": (lambda case: case.update(table="other"), "table: the question replays another table"),
    "producer": (lambda case: case["digest_check"].update(producer="other"), "replays another table"),
    "capacity": (lambda case: case["most_loaded_wires"][0].update(configured=21), "gives another capacity"),
}


@pytest.mark.parametrize(("change", "message"), REPLAY_MISTAKES.values(), ids=REPLAY_MISTAKES)
def test_a_replay_states_the_table_and_the_capacities_of_the_model(
    change: Callable[[dict[str, Any]], object], message: str
) -> None:
    document = _circuits()
    _snapshot(document)
    _seal(document)
    model = n.build_model(document)
    request = n.ask(model, "replay")
    answer = n.attach(model, request, netgraph_replay(request))
    answers = n.project_answers(model, [answer], versions={"ngraph": "fixture", "netgraph-core": "fixture"})
    assert n.build_answers(answers, model=model) == answers
    change(answers["answers"][0]["result"]["studies"][0]["cases"][0])
    with pytest.raises(ValueError, match=message):
        n.build_answers(answers, model=model)


def _document() -> dict[str, Any]:
    model, request, result = _replay(20, 15, 0.5)
    answer = n.attach(model, request, result)
    return n.project_answers(model, [answer], versions={"ngraph": "fixture", "netgraph-core": "fixture"})


def test_document_keeps_the_limit_and_the_fullest_direction() -> None:
    (answer,) = _document()["answers"]
    case = answer["result"]["studies"][0]["cases"][0]
    assert answer["result"]["max_utilization"] == "1/2"
    assert case["fullest"] == {
        "link": "st",
        "from": "s",
        "load_units": 15,
        "capacity_units": 20,
        "ties": 0,
    }
    assert [(row["edge"], row["value"], row["limit"]) for row in answer["violations"]] == [
        ({"link": "st", "from": "s"}, "3/4", "1/2")
    ]


def _change(answer: dict[str, Any], what: str) -> None:
    case = answer["result"]["studies"][0]["cases"][0]
    (violation,) = answer["violations"]
    match what:
        case "another value":
            violation["value"] = 999
        case "another limit":
            violation["limit"] = "1/4"
        case "a link of no case":
            violation["edge"]["link"] = "phantom"
        case "the other direction":
            violation["edge"]["from"] = "t"
        case "no violation":
            answer.update(violations=[], verdict="held")
        case "a smaller load":
            case["fullest"]["load_units"] = 1
            answer.update(violations=[], verdict="held")
        case "a larger capacity":
            case["fullest"]["capacity_units"] = 40
            answer.update(violations=[], verdict="held")
        case "an idle direction":
            case["fullest"] |= {"from": "t", "load_units": 0}
            answer.update(violations=[], verdict="held")
        case "no fullest direction":
            case["fullest"] = None
            answer.update(violations=[], verdict="held")
        case "no reading":
            del case["fullest"]
            answer.update(violations=[], verdict="held")
        case "no limit":
            del answer["result"]["max_utilization"]
        case _:
            raise AssertionError(what)


@pytest.mark.parametrize(
    "what",
    [
        "another value",
        "another limit",
        "a link of no case",
        "the other direction",
        "no violation",
        "a smaller load",
        "a larger capacity",
        "an idle direction",
        "no fullest direction",
        "no reading",
        "no limit",
    ],
)
def test_reading_refuses_a_violation_that_the_measurements_do_not_give(what: str) -> None:
    document = _document()
    n.build_answers(document)
    _change(document["answers"][0], what)
    with pytest.raises(ValueError, match="answers /answers/0/"):
        n.build_answers(document)


def test_violations_of_a_case_stand_in_the_order_of_the_limits() -> None:
    document = _network(10, 15, 1)
    document["questions"]["replay"] |= {"max_utilization": 0.5, "max_loss": 1}
    _snapshot(document)
    _seal(document)
    model = n.build_model(document)
    answer = n.attach(model, request := n.ask(model, "replay"), netgraph_replay(request))
    versions = {"ngraph": "fixture", "netgraph-core": "fixture"}
    projected = n.project_answers(model, [answer], versions=versions)
    violations = projected["answers"][0]["violations"]
    assert [(row["bound"], row["value"]) for row in violations] == [("max_loss", 5), ("max_utilization", 1)]
    n.build_answers(projected)
    violations.reverse()
    with pytest.raises(ValueError, match="order of studies, cases and limits"):
        n.build_answers(projected)
