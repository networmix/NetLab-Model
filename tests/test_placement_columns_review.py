"""Verify independent checks on rows, coordinates and retained placements."""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from typing import Any, cast

import numpy as np
import pytest
from _netgraph import netgraph_document

import netlab_model as n

Document = dict[str, Any]


@pytest.fixture
def diamond_document() -> Document:
    document: Document = {
        "units": {"resolution": 1},
        "network": {
            "nodes": {node: {} for node in "ABCD"},
            "links": {
                "ab": {"ends": ["A", "B"], "capacity": 11},
                "bd": {"ends": ["B", "D"], "capacity": 11},
                "ac": {"ends": ["A", "C"], "capacity": 11, "metric": 3},
                "cd": {"ends": ["C", "D"], "capacity": 11, "metric": 3},
                "spare": {"ends": ["A", "D"], "capacity": 11, "metric": 20},
            },
        },
        "domains": {
            "net": {
                "nodes": "**",
                "forwarding": {"routing": "shortest_paths", "admission": "none"},
                "meshes": {
                    "red": {
                        "routing": "centralized_te",
                        "demands": "zero",
                        "count": 2,
                        "admission": "none",
                    }
                },
            }
        },
        "demands": {
            "d": {"source": "A", "destination": "D", "rate": 10},
            "zero": {"source": "A", "destination": "D", "rate": 0},
        },
        "failures": {"spare": {"links": "spare"}, "cut": {"links": "bd"}},
        "questions": {
            "q": {"type": "placement", "demands": "**", "failures": ["spare", "cut"]},
            "simple": {"type": "placement", "demands": "d", "failures": "cut"},
        },
    }
    return document


def test_a_column_tells_whether_every_row_has_its_reading() -> None:
    from netlab_model._placement_document import PlacementRowView

    missing = {"unavailable": "not_recorded"}
    columns: Document = {"leaf.whole": [1, 2], "leaf.part": [1, missing], "delivery.plan": [{}, {}]}
    rows = PlacementRowView([{"demand": "a"}, {"demand": "b"}], columns, demands=False)
    assert [rows.covers(name) for name in ("whole", "part", "plan")] == [True, False, None]
    assert rows.covers("plan", delivery=True) is True
    assert rows.names == ["a", "b"]


@pytest.fixture
def diamond(diamond_document: Document) -> n.Model:
    return n.build_model(diamond_document)


def _placement(model: n.Model, *, full: bool = False) -> tuple[n.Request, n.Result[n.ResultStudy]]:
    ngraph = pytest.importorskip("ngraph")
    run = cast(Callable[..., n.Result[n.ResultStudy]], pytest.importorskip("ngraph.frontend").run)
    request = n.ask(model, "q")
    required = [int(i == 0) for study in request.studies for i in range(len(study.cases.causes))]
    return request, run(
        request,
        workers=1,
        evidence=True,
        outputs=ngraph.Outputs(loads=full),
        load_selection=(required, [0] * len(required), [0] * len(required)),
    )


@pytest.fixture
def retained(diamond: n.Model) -> Document:
    request, result = _placement(diamond)
    document = n.project_answers(
        diamond, [n.attach(diamond, request, result)], versions={"ngraph": "test", "netgraph-core": "test"}
    )
    assert n.build_answers(document, model=diamond) == document
    return document


def studies(document: Document) -> list[Document]:
    return document["answers"][0]["result"]["studies"]


@pytest.mark.parametrize(
    ("field", "value"),
    [("sources", ["B"]), ("destinations", ["C"]), ("expansion", 6)],
)
def test_model_checks_leaf_coordinates(
    diamond: n.Model, retained: Document, field: str, value: object
) -> None:
    for study in studies(retained):
        study["registry"]["leaves"][0][field] = value
    n.build_answers(retained)
    with pytest.raises(ValueError, match=rf"registry/leaves/0/{field}: .*model question"):
        n.build_answers(retained, model=diamond)


def test_scope_of_is_checked_against_other_studies_and_the_question(
    diamond: n.Model, retained: Document
) -> None:
    first, second = studies(retained)
    second["registry"]["scope_of"][1] = 0
    with pytest.raises(ValueError, match=r"registry/scope_of/1: .*first study"):
        n.build_answers(retained)
    first["registry"]["scope_of"][1] = 0
    with pytest.raises(ValueError, match=r"registry/scope_of/1: .*model question"):
        n.build_answers(retained, model=diamond)


def test_no_load_is_invented_for_an_unselected_case(retained: Document) -> None:
    first = studies(retained)[0]
    control, spare = first["cases"]
    assert first["selected_cases"] == [0]
    assert spare["readings"]["case.selected_loads"] == {"unavailable": "not_recorded"}
    spare["readings"]["case.selected_loads"] = "control"
    with pytest.raises(ValueError, match=r"case.selected_loads: .*listed selected_cases"):
        n.build_answers(retained)
    assert control["readings"]["case.selected_loads"]["values"]


@pytest.mark.parametrize(
    ("mutation", "message"),
    [("omit_link", "nonzero directions"), ("empty", "no nonzero direction"), ("zero", "explicit zero loads")],
)
def test_sparse_loads_have_one_encoding(retained: Document, mutation: str, message: str) -> None:
    reads = studies(retained)[0]["cases"][0]["readings"]
    loads = reads["case.selected_loads"]["values"][0][0]["loads"]
    if mutation == "omit_link":
        del loads["bd"]
    elif mutation == "empty":
        loads["bd"].clear()
    else:
        loads["bd"]["D"] = 0
    with pytest.raises(ValueError, match=message):
        n.build_answers(retained)


def test_a_scope_of_zero_offer_has_no_load(retained: Document) -> None:
    reads = studies(retained)[0]["cases"][0]["readings"]
    active, empty = reads["case.selected_loads"]["values"][0]
    for key in ("loads", "nonzero_directions"):
        active[key], empty[key] = empty[key], active[key]
    with pytest.raises(ValueError, match="scope with no offered units"):
        n.build_answers(retained)


@pytest.mark.parametrize("full", [False, True])
def test_attach_checks_kept_scope_loads(diamond: n.Model, full: bool) -> None:
    request, result = _placement(diamond, full=full)
    assert result.selected_loads is not None
    coverage = tuple(dict(study) for study in result.selected_loads)
    kept = coverage[0][0]
    assert kept[0].any() and not kept[1].any()
    coverage[0][0] = np.zeros_like(kept) if full else kept[::-1]
    message = "selected loads differ from the full loads" if full else "scope with no offered units"
    with pytest.raises(ValueError, match=message):
        n.attach(diamond, request, replace(result, selected_loads=coverage))


def test_delivery_offer_and_path_cost_are_checked_separately(diamond: n.Model) -> None:
    document = netgraph_document(diamond, "simple", edge_flows=True, cost_distribution=True)
    assert n.build_answers(document, model=diamond) == document
    wrong_offer = deepcopy(document)
    studies(wrong_offer)[0]["cases"][1]["readings"]["delivery.offered_units"] = {"values": [99]}
    with pytest.raises(ValueError, match=r"result/offered_units: the delivery offer"):
        n.build_answers(wrong_offer)
    studies(document)[0]["cases"][1]["readings"]["leaf.cost_distribution"] = "control"
    with pytest.raises(ValueError, match="path cost disagrees with the measured flows"):
        n.build_answers(document, model=diamond)


def test_positive_planned_bandwidth_needs_a_pair(diamond_document: Document) -> None:
    diamond_document["domains"]["net"]["meshes"]["red"]["demands"] = "d"
    model = n.build_model(diamond_document)
    document = netgraph_document(model, "simple", plan=True)
    plan = studies(document)[0]["cases"][0]["readings"]["delivery.plan"]["values"][0]
    assert plan["pairs"] and plan["total_planned_bandwidth_units"] > 0
    plan["pairs"].clear()
    with pytest.raises(ValueError, match="positive planned bandwidth needs a pair"):
        n.build_answers(document)


def test_a_positive_delivery_cannot_have_an_empty_source_account(diamond_document: Document) -> None:
    diamond_document["demands"]["d"].update(source=["B", "C"], mode="combine")
    model = n.build_model(diamond_document)
    document = netgraph_document(model, "simple", by_source=True)
    flow = studies(document)[0]["cases"][0]["readings"]["delivery.by_source"]["values"][0]
    assert sum(entry["delivered_units"] for entry in flow) > 0
    flow.clear()
    with pytest.raises(ValueError, match="an empty source account cannot deliver units"):
        n.build_answers(document)
