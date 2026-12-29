"""Check wire identities, pair buffers and optional outputs in answers documents."""

from dataclasses import replace
from fractions import Fraction
from typing import Any

import numpy as np
import pytest
from test_answers_contract import capacity, case, project, run, time_document, with_first
from test_answers_document import VERSIONS, placement_row, static, totals, units
from test_timed_capture import two_demand_capture

import netlab_model as n


def test_repeated_best_compares_wire_directions_instead_of_column_order() -> None:
    data: dict[str, Any] = {
        "network": {
            "nodes": {"A": {}, "B": {}, "C": {}},
            "links": {"fan": {"ends": ["A", ["B", "C"]], "capacity": 4}},
        },
        "demands": {"d": {"source": "A", "destination": "B", "rate": 4}},
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "questions": {"q": {"type": "max_scale", "demands": "d", "resolution": 1, "up_to": 1}},
    }
    request = n.ask(n.build_model(data), "q")
    values = np.array([[4, 0], [0, 0]], dtype=np.int64)
    best = replace(placement_row(4, 4), edge_flows=n.DenseReading(values, (0, 1)))
    measured = n.DeliveredByPathCost("physical_network", (n.PathCostBin(1, 1, 4),))
    published = n.CaseOutputs(1, cost_distribution={0: (n.OutputRow(0, 0, measured),)})
    totals_ = totals(4, 4)

    def publish(
        repeated: n.DenseReading | None,
        distribution: n.DeliveredByPathCost | n.OutputUnavailable | None = None,
    ) -> dict[str, Any]:
        row = replace(placement_row(4, 4), edge_flows=repeated)
        options = (
            None
            if distribution is None
            else n.CaseOutputs(1, cost_distribution={0: (n.OutputRow(0, 0, distribution),)})
        )
        search = n.ScaleSearch(
            "up_to",
            0,
            (n.ScaleProbe(0, 1, "feasible", totals_),),
            (n.ProbeRows(0, (row,), options),),
            bound=None,
        )
        zero = np.zeros((1, 1), dtype=np.int64)
        study = n.ResultStudy(
            None,
            ("ok",),
            zero,
            zero,
            zero,
            zero,
            zero,
            None,
            None,
            (4,),
            (4,),
            (0,),
            (None,),
            leaves=request.leaves,
            leaf_amounts={},
            state=0,
            scale=(1,),
            case_outputs=published,
            evidence=(n.CaseEvidence((best,), totals_, search=search),),
        )
        result = n.Result(request.token, Fraction(1), (study,), evidence=units(request, Fraction(1)))
        return case(project(request, result))

    def directions(row: dict[str, Any]) -> dict[tuple[str, str], int]:
        entries: list[dict[str, Any]] = row["edge_flows"]["links"]["fan"]
        return {(value["from"], value["to"]): value["units"] for value in entries}

    expected = {("A", "B"): 4, ("B", "A"): 0, ("A", "C"): 0, ("C", "A"): 0}
    assert directions(publish(n.DenseReading(values, (0, 1)))["rows"][0]) == expected
    reversed_reading = n.DenseReading(values[:, ::-1], (1, 0))
    good = publish(reversed_reading, measured)
    assert directions(good["rows"][0]) == directions(good["probe_rows"][0]["rows"][0]) == expected
    assert "edge_flows" not in publish(None)["probe_rows"][0]["rows"][0]
    with pytest.raises(ValueError, match="disagree with the best placement"):
        publish(n.DenseReading(np.zeros_like(values), (0, 1)))
    elsewhere = n.DeliveredByPathCost("physical_network", (n.PathCostBin(2, 2, 4),))
    with pytest.raises(ValueError, match="disagree with the best placement"):
        publish(reversed_reading, elsewhere)


def test_checked_pair_carriers_own_readonly_views_of_producer_buffers() -> None:
    request, supplied = capacity()
    raw = supplied.studies[0]
    assert raw.evidence is not None and raw.evidence[0] is not None and raw.evidence[0].rows is not None
    physical = np.array([[10, 2], [0, 0]], dtype=np.int64)
    edge_view = physical.view()
    edge_view.flags.writeable = False
    forward = np.array([[[10, 2]], [[10, 0]]], dtype=np.int64)
    forward_view = forward.view()
    forward_view.flags.writeable = False
    given = with_first(
        supplied,
        rows=(replace(raw.evidence[0].rows[0], edge_flows=n.DenseReading(edge_view, (0, 1))),),
    )
    study = replace(given.studies[0], from_a=forward_view, from_b=np.zeros_like(forward_view))
    attached = n.attach(request.model, request, replace(given, studies=(study,)))
    before = n.project_answers(request.model, [attached], versions=VERSIONS)
    pair = case(before)["pairs"][0]
    assert pair["loads"]["large"]["A"] == 5
    assert pair["edge_flows"]["links"]["large"]["A"] == 10
    physical.fill(0)
    forward.fill(0)
    assert n.project_answers(request.model, [attached], versions=VERSIONS) == before


def test_effective_wire_changes_bind_members_and_expand_only_whole_records() -> None:
    single, one, _ = two_demand_capture(8, outage=True)
    expanded, two, _ = two_demand_capture(8, expanded=True, outage=True)
    b = {"link": "ab", "ends": ["A", "B"]}
    c = {"link": "ab", "ends": ["A", "C"]}

    def wire_change(request: n.Request, row: dict[str, Any], entries: list[Any]) -> list[dict[str, Any]]:
        event = {
            "kind": "outage_start",
            "instant": 0,
            "position": 1,
            "element": b,
            "cause": {"cause": {"failure": "cut", "effect": "down", "element": b}, "interval": [0, 1]},
            "change": {"down": {"links": entries}},
        }
        published = time_document(request, {**row, "events": [event]})
        return run(published)["events"][0]["change"]["down"]["links"]

    assert wire_change(single, one, ["ab"]) == [{"link": "ab"}]
    assert wire_change(expanded, two, [b]) == [b]
    with pytest.raises(ValueError, match="one concrete wire"):
        wire_change(expanded, two, ["ab"])
    with pytest.raises(ValueError, match="one concrete wire"):
        wire_change(expanded, two, [{"link": "ab"}])
    assert wire_change(expanded, two, [{"links": "ab"}]) == [b, c]
    with pytest.raises(ValueError, match="links must be distinct"):
        wire_change(single, one, ["ab", b])
    with pytest.raises(ValueError, match="links must be distinct"):
        wire_change(expanded, two, [{"links": "ab"}, {"link": "/ab", "ends": ["B", "A"]}])


def test_diagonal_cost_and_ordinary_availability_follow_the_output_contract() -> None:
    request, supplied = capacity(diagonal=True)
    raw = supplied.studies[0]
    assert raw.evidence is not None and raw.evidence[0] is not None and raw.evidence[0].rows is not None
    ordinary, diagonal = raw.evidence[0].rows
    for cost in (None, 0):
        evidence = replace(diagonal, result=replace(diagonal.result, total_cost=cost))
        assert (
            case(project(request, with_first(supplied, rows=(ordinary, evidence))))["pairs"][1]["result"][
                "total_cost"
            ]
            == cost
        )
    evidence = replace(diagonal, result=replace(diagonal.result, total_cost=7))
    with pytest.raises(ValueError, match="total_cost"):
        project(request, with_first(supplied, rows=(ordinary, evidence)))

    _, request, supplied = static(0)
    raw = supplied.studies[0]

    def project_options(options: n.CaseOutputs) -> dict[str, Any]:
        document = project(request, replace(supplied, studies=(replace(raw, case_outputs=options),)))
        return n.unfold_case(document["answers"][0], 0, 0)["rows"][0]

    for field, reason in (
        ("by_source", "engine_preparation"),
        ("plan", "scope"),
        ("min_cut", "unsupported_model"),
        ("saturated_boundary_edges", "inapplicable"),
        ("cost_distribution", "scope"),
    ):
        options: dict[str, Any] = {field: {0: (n.OutputRow(0, 0, n.OutputUnavailable(reason)),)}}
        with pytest.raises(ValueError, match=field):
            project_options(n.CaseOutputs(5, **options))

    zero = np.zeros((1, 1, 2, 1), dtype=np.int64)
    missing = n.OutputUnavailable("scope")
    dense = n.DenseOutput(zero, (0,), (0,), ((0, 0),), unavailable={0: {(0, 0): missing}})
    with pytest.raises(ValueError, match="edge_reservations"):
        project_options(n.CaseOutputs(5, edge_reservations=dense))
    marker = n.OutputUnavailable("inapplicable")
    valid = project_options(
        n.CaseOutputs(
            5,
            plan={0: (n.OutputRow(0, 0, marker),)},
            min_cut={0: (n.OutputRow(0, 0, marker),)},
            by_source={0: (n.OutputRow(0, 0, ()),)},
            edge_reservations=n.DenseOutput(zero, (0,), (0,), ((0, 0),)),
        )
    )
    assert valid["min_cut"] == valid["result"]["plan"] == {"unavailable": "inapplicable"}
    assert "cost_distribution" not in valid
    for distribution in (
        n.OutputUnavailable("controller_table"),
        n.MarginalCurve("physical_network", (n.MarginalCostBin(2, 0),)),
    ):
        with pytest.raises(ValueError, match=r"/readings/leaf\.cost_distribution/values/0/"):
            project_options(n.CaseOutputs(5, cost_distribution={0: (n.OutputRow(0, 0, distribution),)}))
    assert valid["result"]["delivered_units"] == 0
    assert valid["result"]["by_source"] == []
    assert valid["edge_reservations"] == {"links": {"A-B": {"A": 0, "B": 0}}}
