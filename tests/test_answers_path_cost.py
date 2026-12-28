"""Delivered volume by path cost on placement rows, beside the capacity pair's own cost readings."""

from copy import deepcopy
from dataclasses import replace
from fractions import Fraction
from typing import Any

import pytest
from test_answers_contract import capacity, case, project, scale_result
from test_answers_document import VERSIONS, static

import netlab_model as n

ROW = "answers /answers/0/result/studies/0/cases/0/rows/0/cost_distribution"
COLUMN = "answers /answers/0/result/studies/0/cases/0/readings/leaf.cost_distribution/values/0"


def histogram(*bins: tuple[int, int, int]) -> dict[str, Any]:
    return {
        "kind": "delivered_by_path_cost",
        "cost_domain": "physical_network",
        "bins": [{"cost": c, "physical_path_cost": p, "delivered_units": u} for c, p, u in bins],
    }


def placement() -> dict[str, Any]:
    model, request, supplied = static()
    return n.project_answers(model, [n.attach(model, request, supplied)], versions=VERSIONS)


def delivering(units: int, reading: dict[str, Any]) -> dict[str, Any]:
    """The healthy diamond case alone and without a limit, where one demand asks and gets `units`."""
    document = placement()
    answer = document["answers"][0]
    del answer["verdict"], answer["violations"], answer["result"]["loss_bounds"]
    first = case(document)
    first.update(chance=1, cause_weights=[{"causes": [], "weight": "1/1"}])
    answer["result"]["studies"][0]["cases"] = [first]
    for field in (
        "delivery.requested_units",
        "delivery.admitted_units",
        "delivery.delivered_units",
        "leaf.reference_request_units",
        "leaf.offered_units",
        "demand.offered_units",
        "demand.delivered_units",
    ):
        first["readings"][field] = {"values": [units]}
    (scope,) = first["scopes"]
    scope.update(offered_units=units, delivered_units=units)
    first["totals"].update(reference_request_units=units, delivered_units=units)
    rate = units * Fraction(answer["q"])
    rate = int(rate) if rate.denominator == 1 else str(rate)
    answer["result"]["accounting"][0].update(declared=rate, resolved=rate)
    first["readings"]["leaf.cost_distribution"] = {"values": [reading]}
    return document


def refusal(document: dict[str, Any]) -> str:
    with pytest.raises(ValueError) as error:
        n.build_answers(document)
    return str(error.value)


def test_an_equal_cost_split_is_one_bin_of_the_row_delivery() -> None:
    # Healthy diamond at q = 1/3: 36 units, 18 on A-B-D and 18 on A-C-D, each path two unit-metric links.
    model, request, supplied = static()
    (study,) = supplied.studies
    split = n.DeliveredByPathCost("physical_network", (n.PathCostBin(2, 2, 36),))
    outputs = n.CaseOutputs(5, cost_distribution={0: (n.OutputRow(0, 0, split),)})
    measured = n.attach(model, request, replace(supplied, studies=(replace(study, case_outputs=outputs),)))
    document = n.project_answers(model, [measured], versions=VERSIONS)
    row = n.unfold_case(document["answers"][0], 0, 0)["rows"][0]
    assert row["result"]["delivered_units"] == 36
    assert row["cost_distribution"] == histogram((2, 2, 36))
    assert refusal(delivering(36, histogram((2, 2, 18), (2, 2, 18)))) == (
        f"{ROW}/bins/1/cost: path costs must be distinct and ascending"
    )


def test_bins_conserve_the_row_delivery_in_ascending_positive_costs() -> None:
    accepted = [
        (4, histogram((1, 1, 4))),
        (16, histogram((2, 2, 5), (4, 4, 11))),  # the cost diamond: cheap branch limited to 5
        (2, histogram((5, 5, 2))),  # Crossed: both units at cost 5, not 1 at 3 and 1 at 7
        (2, {**histogram((4, 3, 2)), "cost_domain": "analysis_graph"}),  # pool ingress adds 1
        (0, histogram()),
        (2**64, histogram((1, 1, 2**63), (2, 2, 2**63))),
    ]
    for units, reading in accepted:
        document = n.build_answers(delivering(units, reading))
        assert n.unfold_case(document["answers"][0], 0, 0)["rows"][0]["cost_distribution"] == reading
    refused = [
        (4, histogram((1, 1, 3)), "/bins: path cost bins must add up to the row's delivered units"),
        (4, histogram((1, 1, 5)), "/bins: path cost bins must add up to the row's delivered units"),
        (2**64 - 1, histogram((1, 1, 2**63), (2, 2, 2**63)), "/bins: path cost bins must add up"),
        (16, histogram((4, 4, 11), (2, 2, 5)), "/bins/1/cost: path costs must be distinct and ascending"),
        (0, histogram((2, 2, 0)), "/bins/0/delivered_units: a path cost bin must deliver units"),
        (5, histogram((2, 2, 5), (3, 3, 0)), "/bins/1/delivered_units: a path cost bin must deliver units"),
    ]
    for units, reading, message in refused:
        assert refusal(delivering(units, reading)).startswith(f"{ROW}{message}")


def test_a_placement_row_takes_no_other_cost_form() -> None:
    marginal = {
        "kind": "marginal_curve",
        "cost_domain": "physical_network",
        "bins": [{"marginal_cost": 2, "units": 36}],
    }
    for reading in (marginal, {"unavailable": "controller_table"}, {"unavailable": "mixed_cost_dag"}):
        assert refusal(delivering(36, reading)).startswith(f"{COLUMN}/")


def test_best_scale_and_probe_rows_are_checked_where_they_are() -> None:
    request, supplied = scale_result()
    document = project(request, supplied)
    first = case(document)
    assert first["rows"][0]["result"]["delivered_units"] == 4
    first["rows"][0]["cost_distribution"] = histogram((1, 1, 4))
    probe: dict[str, Any] = {"index": 0, "rows": deepcopy(first["rows"])}
    first["probe_rows"] = [probe]
    assert n.build_answers(document) == document
    probe["rows"][0]["cost_distribution"] = histogram((1, 1, 3))
    assert refusal(document) == (
        "answers /answers/0/result/studies/0/cases/0/probe_rows/0/rows/0/cost_distribution/bins: "
        "path cost bins must add up to the row's delivered units"
    )
    probe["rows"][0]["cost_distribution"] = histogram((1, 1, 4))
    first["rows"][0]["cost_distribution"] = histogram((1, 1, 3))
    assert refusal(document).startswith(f"{ROW}/bins: path cost bins must add up")


def test_the_capacity_pair_keeps_its_own_cost_readings() -> None:
    request, supplied = capacity(diagonal=True)
    document = project(request, supplied)
    pair, diagonal = case(document)["pairs"]
    assert pair["result"]["delivered_units"] == 12
    for reading in (
        {
            "kind": "marginal_curve",
            "cost_domain": "physical_network",
            "bins": [{"marginal_cost": 1, "units": 12}],
        },
        histogram((1, 1, 5)),  # a pair's histogram is not checked against its delivery
        {"unavailable": "controller_table"},
    ):
        pair["cost_distribution"] = reading
        assert case(n.build_answers(document))["pairs"][0]["cost_distribution"] == reading
    pair["cost_distribution"] = {"unavailable": "inapplicable"}
    assert "pairs/0/cost_distribution/unavailable: expected one of" in refusal(document)
    del pair["cost_distribution"]
    diagonal["cost_distribution"] = histogram()
    assert refusal(document) == (
        "answers /answers/0/result/studies/0/cases/0/pairs/1/cost_distribution: "
        "a diagonal pair has no such measurement"
    )
