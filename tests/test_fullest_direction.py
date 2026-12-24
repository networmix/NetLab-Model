"""Check the direction that a utilization limit judges against the loads and capacities of its case."""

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
    right = n.Fullest((0, 0), 15, 20)
    assert result.studies[0].fullest == (right,)
    answer = n.attach(model, request, result)
    assert [(row.edge, row.value) for row in answer.violating] == [((0, 0), Fraction(3, 4))]
    for wrong in (
        None,
        replace(right, load=1),
        replace(right, load=16),
        replace(right, capacity=40),
        replace(right, edge=(0, 1)),
        replace(right, edge=(0, 7)),
        replace(right, edge=(7, 0)),
        n.Fullest((0, 1), 0, 20),
    ):
        with pytest.raises(ValueError, match=r"case 0 .*fullest direction"):
            n.attach(model, request, _with(result, wrong))


def test_capacity_of_the_fullest_direction_is_rounded_down_to_whole_units() -> None:
    model, request, result = _replay(2.5, 2, 0.9)
    assert result.q == 1
    assert result.studies[0].fullest == (n.Fullest((0, 0), 2, 2),)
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
    healthy, reduced = n.Fullest((0, 0), 8, 20), n.Fullest((0, 0), 8, 10)
    assert result.studies[0].fullest == (healthy, reduced)
    answer = n.attach(model, request, result)
    assert [(row.case, row.value) for row in answer.violating] == [(1, Fraction(4, 5))]
    with pytest.raises(ValueError, match=r"case 1 .*fullest direction"):
        n.attach(model, request, _with(result, healthy, n.Fullest((0, 0), *wrong)))
