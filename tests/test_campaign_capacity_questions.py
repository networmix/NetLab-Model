"""Failure sets that match or weigh a capacity which campaigns change, in gate questions and in a run."""

from __future__ import annotations

from collections import Counter
from fractions import Fraction
from typing import Any

import pytest
from test_campaign_capacity import bundled, network, row, timed

import netlab_model as n
from netlab_model._placement import gate_coordinates


def failing(doc: dict[str, Any], *installed: tuple[str, n.Number]) -> dict[tuple[str, ...], Fraction]:
    """The links that each case of `fit` takes, with its chance, on a state with these capacities."""
    model = n.build_model(doc)
    capacities = [(row(model, name), amount) for name, amount in installed]
    base = n.TimeCaseResolver(model).resolve((), capacities=capacities)
    (study,) = n.ask(model, "fit", base=base).studies
    cases = study.cases
    assert cases.chances is not None
    return {
        tuple(model.links.address(cases.links.targets_at(case))): cases.chances[case]
        for case in range(len(cases.causes))
        if cases.causes[case]
    }


def third(**failure: Any) -> dict[str, Any]:
    """`x` goes from 10 to 20, `y` has 20 and `z` has 10. A static question fails links by their capacity."""
    doc = network(y={"capacity": 20})
    doc["network"]["links"]["z"] = {"ends": ["a", "b"], "capacity": 10}
    doc["campaigns"]["up"]["select"] = {"links": "x"}
    doc["failures"] = {"bad": {"links": "**", "match": {"capacity": 20}, "any": "all", **failure}}
    doc["questions"]["fit"]["failures"] = ["bad"]
    return doc


def test_a_question_on_a_state_fails_the_links_that_have_the_capacity_now() -> None:
    assert failing(third()) == {("y",): 1}
    assert failing(third(), ("x", 20)) == {("x", "y"): 1}
    old = third(match={"capacity": 10})
    assert failing(old) == {("x", "z"): 1}
    assert failing(old, ("x", 20)) == {("z",): 1}
    # The other links of the group fail with the one that has the capacity.
    doc = third()
    doc["domains"]["duct"] = {"links": ["x", "z"], "failure": {}}
    doc["failures"]["all"] = {"expand_groups": True, "modes": [{"weight": 1, "failures": ["bad"]}]}
    doc["questions"]["fit"]["failures"] = ["all"]
    assert failing(doc) == {("y",): 1}
    assert failing(doc, ("x", 20)) == {("x", "y", "z"): 1}


def test_a_question_on_a_state_picks_by_the_weights_at_the_start() -> None:
    assert failing(third(any=1), ("x", 20)) == {("x",): Fraction(1, 2), ("y",): Fraction(1, 2)}
    # `x` had 10 and `y` had 20, so one is picked with 1 to 2 although both have 20 now.
    heavy = third(any=1, weight_by="capacity")
    assert failing(heavy, ("x", 20)) == {("x",): Fraction(1, 3), ("y",): Fraction(2, 3)}


@pytest.mark.parametrize(
    ("failure", "rule"),
    [
        ({"match": {"capacity": 40}, "any": "all"}, "selection-finds-nothing"),
        ({"match": {"capacity": 20}}, "presence"),
        ({"match": {"capacity": 10}, "any": 2}, "range"),
    ],
)
def test_a_question_on_a_state_refuses_a_pick_that_the_links_do_not_allow_now(
    failure: dict[str, Any], rule: str
) -> None:
    doc = third()
    doc["failures"]["bad"] = {"links": "**", **failure}
    with pytest.raises(n.Refused) as error:
        failing(doc, ("x", 20))
    assert [issue.rule for issue in error.value.refusals] == [rule]


def test_a_question_on_a_state_reads_the_new_sum_of_a_bundle() -> None:
    doc = bundled("bun/one")
    doc["failures"] = {"bad": {"links": ["bun", "y"], "match": {"capacity": 30}, "any": "all"}}
    doc["network"]["links"]["y"]["capacity"] = 30
    doc["questions"]["fit"]["failures"] = ["bad"]
    assert failing(doc) == {("y",): 1}
    assert failing(doc, ("bun/one", 20)) == {("bun", "bun/one", "bun/two", "y"): 1}


def test_the_cases_of_a_gate_question_that_reads_capacity_are_not_counted_in_advance() -> None:
    doc = third(any=1)
    assert gate_coordinates(n.build_model(doc), "fit").cases == {"bad": None}
    doc["questions"]["fit"].update(iterations=5, seed=1)
    assert gate_coordinates(n.build_model(doc), "fit").cases == {"bad": 6}


def test_a_failure_by_capacity_picks_by_the_weights_at_the_start() -> None:
    doc = network(x={"capacity": 1}, y={"capacity": 99})
    doc["campaigns"]["up"]["set"] = {"capacity": 100}
    doc["failures"] = {"bad": {"links": "**", "match": {"capacity": 100}, "any": 1, "weight_by": "capacity"}}
    doc["questions"]["q"].update(outages=[{"failures": "bad", "while": "matches"}], iterations=400, seed=7)
    _, request, time = timed(doc)
    picked = Counter(
        str(time.targets[fault.target].name)
        for run in range(1, 401)
        for fault in request.run_value_faults(0, run)
    )
    # Four of the 400 are expected for `x`.
    assert picked.total() == 400 and picked["x"] < 15


@pytest.mark.parametrize("links", ["**", ["bun/*", "x", "y"]])
def test_a_failure_by_capacity_draws_from_the_links_in_a_bundle(links: object) -> None:
    doc = bundled("bun/*")
    doc["questions"]["q"]["outages"] = [{"failures": "bad", "while": "matches"}]
    doc["failures"] = {"bad": {"links": links, "match": {"capacity": 20}, "any": "all"}}
    _, request, time = timed(doc)
    faults = request.run_value_faults(0, 0)
    assert [str(time.targets[fault.target].name) for fault in faults] == ["bun/one", "bun/two"]


def test_a_model_whose_work_changes_no_capacity_has_no_state_with_another() -> None:
    doc = network()
    doc["campaigns"]["up"]["set"] = {"attrs.version": 2}
    resolver = n.TimeCaseResolver(n.build_model(doc))
    assert resolver.resolve((), capacities=[(0, 10)]).capacities == ()
    with pytest.raises(ValueError, match="no campaign"):
        resolver.resolve((), capacities=[(0, 20)])
