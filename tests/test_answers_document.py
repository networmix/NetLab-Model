"""Read the public answers document through both writers' typed boundary."""

import json
import subprocess
import sys
from copy import deepcopy
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
from _netgraph import netgraph_replay
from test_time_results import answer_document
from test_timed_capture import diamond, healthy_result

import netlab_model as n
from netlab_model._columns import RowsLike

VERSIONS = {"ngraph": "test-netgraph", "netgraph-core": "test-core"}
LINKS = ("A-B", "A-C", "B-D", "C-D")


def units(request: n.Request, q: Fraction) -> n.StaticEvidence:
    """The report of an engine on the quantum and on the network of a request without pools."""
    network = request.network
    mode = "auto" if network.units.resolution == "auto" else "manual"
    capacity = sum(
        Fraction(str(value)) // q
        for side in (network.capacity.from_a, network.capacity.from_b)
        for value in side.values()
    )
    return n.StaticEvidence(
        n.UnitsReport(q, mode, Fraction(1, 1000), True, "declared", None, None, None, None, capacity, 0, ())
    )


def placement_row(asked: int, delivered: int) -> n.RowEvidence:
    return n.RowEvidence(
        n.RowDelivery(asked, None, asked - delivered, 2 * delivered, delivered, delivered, 0, 0, "delivered"),
        reference_request_units=asked,
        reference_shortfall_units=asked - delivered,
    )


def totals(asked: int, delivered: int) -> n.PlacementTotals:
    return n.PlacementTotals(
        asked,
        delivered,
        asked - delivered,
        0,
        0,
        asked - delivered,
        Fraction(delivered, asked) if asked else 1,
        delivered == asked,
    )


def static(
    offered: int = 12,
    *,
    options: bool = True,
    base: bool = False,
) -> tuple[n.Model, n.Request, n.Result[n.ResultStudy]]:
    # An automatic resolution: the solver answers at q = 1/3.
    model = n.build_model(
        {
            "network": {
                "nodes": {name: dict[str, object]() for name in "ABCD"},
                "links": {name: {"ends": name.split("-"), "capacity": 10} for name in LINKS},
            },
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {"gold": {"source": "A", "destination": "D", "rate": offered}},
            "failures": {"one-cut": {"links": list(LINKS), "any": 1}},
            "questions": {
                "survives": {
                    "type": "placement",
                    "demands": "gold",
                    "failures": "one-cut",
                    "max_loss": 0,
                }
            },
        }
    )
    request = n.ask(model, "survives", base=n.TimeCaseResolver(model).resolve(()) if base else None)
    q = Fraction(1, 3)
    delivered = (offered, *(min(offered, 10) for _ in LINKS))
    offered_grid = np.full((5, 1), 3 * offered, dtype=np.int64)
    delivered_grid = np.array(delivered, dtype=np.int64).reshape(5, 1) * 3
    zeros = np.zeros_like(delivered_grid)
    arrays = dict(
        offered=offered_grid,
        delivered=delivered_grid,
        lost_capacity=offered_grid - delivered_grid,
        lost_path=zeros,
        excused=zeros,
    )
    counts = np.asarray(
        [
            [3 * offered // 2, 3 * offered // 2, 3 * offered // 2, 3 * offered // 2],
            [0, 3 * min(offered, 10), 0, 3 * min(offered, 10)],
            [3 * min(offered, 10), 0, 3 * min(offered, 10), 0],
            [0, 3 * min(offered, 10), 0, 3 * min(offered, 10)],
            [3 * min(offered, 10), 0, 3 * min(offered, 10), 0],
        ],
        dtype=np.int64,
    )
    reverse = np.zeros_like(counts)
    study = n.ResultStudy(
        "one-cut",
        ("ok",) * 5,
        offered=offered_grid,
        delivered=delivered_grid,
        lost_capacity=offered_grid - delivered_grid,
        lost_path=zeros,
        excused=zeros,
        from_a=counts,
        from_b=reverse,
        declared=(offered,),
        resolved=(offered,),
        discarded=(0,),
        discard_reason=(None,),
        scope_from_a=counts[:, None, :],
        scope_from_b=reverse[:, None, :],
        load_scopes=(("domain", "net"),),
        leaves=request.leaves,
        leaf_amounts=arrays,
        state=0,
        case_outputs=n.CaseOutputs(5, min_cut={0: (n.OutputRow(0, 0, n.MinCut(())),)}) if options else None,
        evidence=tuple(
            n.CaseEvidence(
                (placement_row(3 * offered, 3 * value),),
                totals(3 * offered, 3 * value),
                n.OutputUnavailable("scope"),
            )
            for value in delivered
        ),
    )
    return model, request, n.Result(request.token, q, (study,), object(), evidence=units(request, q))


def test_projecting_several_cases_reads_the_demand_names_once(monkeypatch: pytest.MonkeyPatch) -> None:
    model, request, result = static()
    answer = n.attach(model, request, result)
    address = n.Table.address
    reads = 0

    def count_reads(table: n.Table, rows: RowsLike) -> list[str]:
        nonlocal reads
        if table is model.demands:
            reads += 1
        return address(table, rows)

    monkeypatch.setattr(n.Table, "address", count_reads)
    document = n.project_answers(model, [answer], versions=VERSIONS)
    (study,) = document["answers"][0]["result"]["studies"]
    assert len(study["cases"]) == 5
    # Once to write the document and once to compare its limits with the question.
    assert reads == 2
    assert request.demand_names == ("gold",)
    assert study["registry"]["demands"] == ["gold"]
    assert request.for_case(0, 1).demand_names == request.demand_names
    assert reads == 3


@pytest.mark.parametrize("offer", [8, 12])
def test_static_diamond_and_order(offer: int, tmp_path: Path) -> None:
    model, request, result = static(offer)
    document = n.project_answers(model, [n.attach(model, request, result)], versions=VERSIONS)
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    assert n.read_answers(path) == document
    assert n.build_answers(document) == json.loads(
        subprocess.check_output(
            [
                sys.executable,
                "-c",
                ("import json, sys, netlab_model; print(json.dumps(netlab_model.read_answers(sys.argv[1])))"),
                str(path),
            ],
            text=True,
        )
    )
    (answer,) = document["answers"]
    assert answer["q"] == "1/3"
    assert answer["load_basis"] == "traffic"
    assert answer["units_report"] == {
        "q": "1/3",
        "mode": "auto",
        "precision": "1/1000",
        "target_met": True,
        "limited_by": "declared",
        "achieved_precision": None,
        "input_bound": None,
        "split_bound": None,
        "range_limit": None,
        "augmented_capacity_sum_units": 240,
        "augmented_cost_sum": 0,
        "weight_approximations": [],
    }
    assert answer["result"]["accounting"] == [
        {
            "demand": "gold",
            "declared": offer,
            "resolved": offer,
            "discarded": 0,
            "reason": None,
        }
    ]
    (study,) = answer["result"]["studies"]
    assert study["state"] == []
    empty: dict[str, list[str]] = {"nodes": [], "links": [], "edges": []}
    assert study["drained"] == {"soft": empty, "hard": empty}
    base, *cuts = [n.unfold_case(answer, 0, i) for i in range(len(study["cases"]))]
    assert base["chance"] == 0
    assert base["rows"][0]["min_cut"] == []
    assert base["scopes"][0]["loads"]["A-B"] == {"A": offer // 2, "B": 0}
    assert [entry["down"] for entry in cuts] == [
        {"nodes": [], "links": [{"link": wire}], "edges": []} for wire in LINKS
    ]
    assert [entry["causes"] for entry in cuts] == [
        [{"failure": "one-cut", "effect": "down", "element": {"link": wire}}] for wire in LINKS
    ]
    assert all(entry["chance"] == "1/4" for entry in cuts)
    cut = cuts[0]
    delivered = min(offer, 10)
    assert cut["scopes"] == [
        {
            "scope": {"kind": "domain", "address": "net"},
            "offered_units": 3 * offer,
            "delivered_units": 3 * delivered,
            "lost_capacity_units": 3 * (offer - delivered),
            "lost_path_units": 0,
            "loads": {
                "A-B": {"A": 0, "B": 0},
                "A-C": {"A": delivered, "C": 0},
                "B-D": {"B": 0, "D": 0},
                "C-D": {"C": delivered, "D": 0},
            },
        }
    ]
    assert cut["rows"] == [
        {
            "demand": "gold",
            "expansion": 0,
            "sources": ["A"],
            "destinations": ["D"],
            "pool": None,
            "reference_request_units": 3 * offer,
            "offered_units": 3 * offer,
            "reference_shortfall_units": 3 * (offer - delivered),
            "result": {
                "requested_units": 3 * offer,
                "offered_units": None,
                "unadmitted_units": 3 * (offer - delivered),
                "total_cost": 6 * delivered,
                "admitted_units": 3 * delivered,
                "delivered_units": 3 * delivered,
                "source_drop_units": 0,
                "edge_drop_units": 0,
                "termination": "delivered",
            },
        }
    ]
    assert cut["totals"]["delivery_ratio"] == (1 if offer == 8 else "5/6")
    assert cut["dead_caps"] == {"unavailable": "scope"}
    assert "priorities" not in cut
    assert answer["verdict"] == ("held" if offer == 8 else "violated")
    assert answer["violations"] == [
        {
            "state": [],
            "study": "one-cut",
            "case": i,
            "bound": "max_loss",
            "value": 2,
            "limit": 0,
        }
        for i in (range(1, 5) if offer == 12 else ())
    ]


def _time() -> tuple[n.Model, n.Answer[n.TimeStudy]]:
    doc, _, _ = diamond()
    doc["units"]["time"] = "ms"
    doc["questions"]["q"]["horizon"] = 100
    doc["questions"].update(
        {
            name: {"type": "placement", "demands": "d", "forwarding": {"table": name}}
            for name in ("before", "after")
        }
    )
    model = n.build_model(doc)
    request = n.ask(model, "q")
    row: dict[str, Any] = answer_document("ms", written_precision="1/1000")["time_runs"][0]
    identity = healthy_result(request)
    row.update(context=identity["context"], events=identity["events"])
    row["run"]["requested_tables"] = [0, 60, 70]
    row["tables_at"] = [
        {"instant": i, "table": name} for i, name in ((0, "before"), (60, "after"), (70, "incomplete"))
    ]

    def forward(node: str, *hops: str, action: str | None = None) -> dict[str, Any]:
        return {
            "node": node,
            "domain": "net",
            "destination": "D",
            **({"action": action} if action else {"next_hops": [{"link": link} for link in hops]}),
        }

    common = {
        "case": {"down": [{"links": "B-D"}]},
        "offers": {
            "q": "1",
            "rows": [{"demand": "d", "expansion": 0, "sources": [{"node": "A", "units": 10}]}],
        },
    }
    c = forward("C", "C-D")
    d = forward("D", action="receive")
    records: dict[str, Any] = {
        "before": {**common, "forwarding": [forward("A", "A-B", "A-C"), forward("B", action="drop"), c, d]},
        "after": {**common, "forwarding": [forward("A", "A-C"), c, d]},
        "incomplete": {**common, "forwarding": [forward("A", "A-C")]},
    }
    for name, instant in (("before", 0), ("after", 60), ("incomplete", 70)):
        records[name]["model"] = {
            "digest": n.view_digest(model),
            "producer": "fixture",
            "captured_at": instant,
        }
    return model, n.attach(
        model,
        request,
        n.Result(
            request.token,
            Fraction(1),
            (n.TimeStudy((n.TimeRunResult(**row),), records),),
        ),
    )


def test_time_e1_replays_from_the_public_document(tmp_path: Path) -> None:
    model, attached = _time()
    document = n.project_answers(model, [attached], versions={"netlab-sim": "test-sim"})
    path = tmp_path / "time.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    restored = n.read_answers(path)
    assert set(restored["provenance"]["versions"]) == {"netlab-model", "netlab-sim"}
    (answer,) = restored["answers"]
    assert answer["solver"] == "netlab-sim" and answer["q"] == 1
    (study,) = answer["result"]["studies"]
    (run,) = study["runs"]
    assert run["run"] == {
        "status": "converged",
        "covered": [0, 100],
        "horizon": 100,
        "time_unit": "ms",
        "rate_unit": "Gb/s",
        "precision": "1/1000",
        "quiet_time": 0,
        "requested_tables": [0, 60, 70],
    }
    # The fixed outage active at zero is part of the source case, as in a static case of the same cause.
    empty: dict[str, list[Any]] = {"nodes": [], "links": [], "edges": []}
    assert run["case"] == {
        "chance": 1,
        "causes": [{"failure": "cut", "effect": "down", "element": {"link": "B-D"}}],
        "down": {**empty, "links": [{"link": "B-D"}]},
        "drop": empty,
        "circuits": [],
    }
    assert run["loss"] == [{"period": [0, 100], "leaf": {"demand": "d", "expansion": 0}, "volume": 250}]
    assert run["downtime"] == [{"period": [0, 100], "demand": "d", "duration": 50}]
    assert Fraction(run["loss"][0]["volume"], 1000) == Fraction(1, 4)
    assert Fraction(run["downtime"][0]["duration"], 1000) == Fraction(1, 20)
    assert run["convergence"] == {"stable_from": 50, "last_fib_update": 50}
    assert run["peak"] == {
        "utilization": "10/11",
        "start": 50,
        "directions": [{"link": "A-C", "from": "A"}, {"link": "C-D", "from": "C"}],
    }
    assert run["events"] == [
        {
            "instant": 0,
            "position": 1,
            "kind": "outage_start",
            "element": {"link": "B-D"},
            "cause": {
                "cause": {"failure": "cut", "effect": "down", "element": {"link": "B-D"}},
                "interval": [0, 100],
            },
            "change": {"down": {"nodes": [], "links": [{"link": "B-D"}], "edges": []}},
        }
    ]
    assert run["tables_at"] == [
        {"instant": 0, "status": "recorded", "table": "before"},
        {"instant": 60, "status": "recorded", "table": "after"},
        {
            "instant": 70,
            "status": "not_replayable",
            "reason": "Missing row at ('C', 'net', 'D'), reached by d A → D. Write a row for this key",
        },
    ]
    snapshots = n.build_results({"results": study["records"]})
    replays: list[n.Answer[n.Study]] = []
    for name, value in (("before", 5), ("after", 10)):
        request = n.ask(model, name, results=snapshots)
        replay = n.attach(model, request, netgraph_replay(request))
        assert replay.studies[0].value("delivered", 0) == [value]
        replays.append(replay)
    mixed = n.project_answers(model, [attached, *replays], versions={"netlab-sim": "test-sim", **VERSIONS})
    assert mixed["answers"][1]["result"]["studies"][0]["cases"][0]["pairs"] == [
        {
            "demand": "d",
            "sources": ["A"],
            "destinations": ["D"],
            "offered_units": 10,
            "delivered_units": 5,
            "excused_units": 0,
            "dropped_units": 5,
        },
    ]
    assert mixed["answers"][2]["result"]["studies"][0]["cases"][0]["pairs"][0]["delivered_units"] == 10


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("q", None),
        ("reports", []),
        ("load_basis", "wire"),
        ("type", "network_stats"),
        ("q", 0.5),
        ("q", "1/0"),
        ("q", "2/6"),
        ("q", True),
    ],
)
def test_bad_public_fields_are_refused(field: str, value: Any) -> None:
    model, request, supplied = static()
    valid = n.project_answers(model, [n.attach(model, request, supplied)], versions=VERSIONS)
    assert n.build_answers(valid) == valid
    broken = deepcopy(valid)
    item = broken["answers"][0]
    if field == "q" and value is None:
        del item[field]
    else:
        item[field] = value
    with pytest.raises(ValueError, match=rf"/answers/0/{field}"):
        n.build_answers(broken)


@pytest.mark.parametrize("version", [None, 7, "netlab-answers/7", "netlab-answers/9"])
def test_another_version_of_the_document_is_named_and_refused(version: object) -> None:
    model, request, result = static()
    document = n.project_answers(model, [n.attach(model, request, result)], versions=VERSIONS)
    assert document["schema"] == "netlab-answers/10"
    document["schema"] = version
    with pytest.raises(ValueError) as error:
        n.build_answers(document)
    assert str(error.value) == (
        f"answers /schema: the document is {version!r}, and this NetLab-Model reads "
        "'netlab-answers/10' only. Compute the answers again"
    )


@pytest.mark.parametrize("case", [0, 1])
def test_every_static_case_states_the_weight_of_its_causes(case: int) -> None:
    model, request, result = static()
    document = n.project_answers(model, [n.attach(model, request, result)], versions=VERSIONS)
    cases = document["answers"][0]["result"]["studies"][0]["cases"]
    assert cases[0]["cause_weights"] == [] and cases[0]["chance"] == 0
    assert cases[1]["cause_weights"] == [{"causes": [0], "weight": "1/4"}]
    del cases[case]["cause_weights"]
    with pytest.raises(ValueError, match=rf"/cases/{case}/cause_weights: required field is missing"):
        n.build_answers(document)


def test_same_schema_checks_projector_and_reader(tmp_path: Path) -> None:
    model, request, result = static()
    answer = n.attach(model, request, result)
    document = n.project_answers(model, [answer], versions=VERSIONS)
    document["answers"][0]["result"]["studies"][0]["cases"][1]["down"]["links"][0]["alias"] = "wrong"
    with pytest.raises(ValueError, match=r"/down/links/0/alias"):
        n.build_answers(document)
    path = tmp_path / "duplicate.json"
    path.write_text('{"schema":"netlab-answers/10","schema":"netlab-answers/10"}', encoding="utf-8")
    with pytest.raises(ValueError, match=r"duplicate JSON member 'schema'"):
        n.read_answers(path)
    evidence = units(request, result.q)
    assert isinstance(evidence.units_report, n.UnitsReport)
    answer = replace(answer, evidence=replace(evidence, units_report=replace(evidence.units_report, q=1)))
    with pytest.raises(ValueError, match="units report quantum differs"):
        n.project_answers(model, [answer], versions=VERSIONS)
    with pytest.raises(ValueError, match="missing units report"):
        n.project_answers(model, [replace(answer, evidence=None)], versions=VERSIONS)


def _capacity_request(question: dict[str, Any], failure: dict[str, str] | None = None) -> n.Request:
    doc: dict[str, Any] = {
        "network": {
            "nodes": {"A": {}, "B": {}},
            "links": {
                "large": {"ends": ["A", "B"], "capacity": 5},
                "small": {"ends": ["A", "B"], "capacity": 1},
            },
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "A", "destination": "B", "rate": 4}},
        "failures": {"cut": failure or {"links": "small"}},
        "questions": {"q": {**question, "failures": "cut"}},
    }
    return n.ask(n.build_model(doc), "q")


def _bare(
    request: n.Request,
    first: n.CaseEvidence,
    second: n.CaseEvidence | None,
) -> n.ResultStudy:
    qty = np.zeros((2, len(request.demands.rows)), dtype=np.int64)
    roster = (4,) if len(request.demands.rows) else ()
    reasons = (None,) if roster else ()
    return n.ResultStudy(
        "cut",
        ("ok", "ok"),
        qty,
        qty,
        qty,
        qty,
        qty,
        None,
        None,
        roster,
        roster,
        (0,) if roster else (),
        reasons,
        leaves=request.leaves,
        leaf_amounts={},
        state=0,
        evidence=(first, second),
    )


def test_capacity_keeps_empty_unasked_inapplicable_and_failed_distinct() -> None:
    request = _capacity_request(
        {
            "type": "max_flow",
            "source": ["A", "B"],
            "destination": "B",
            "mode": "pairwise",
        }
    )
    directed = n.RowEvidence(n.RowDelivery(None, None, None, 6, 6, 6, 0, 0, "delivered"))
    diagonal = n.RowEvidence(n.RowDelivery(None, None, None, None, 0, 0, 0, 0, "not_run"))
    supplied = replace(
        _bare(request, n.CaseEvidence((directed, diagonal)), None),
        status=("ok", "reaction"),
        pairs=((("A",), ("B",)), (("B",), ("B",))),
        flow=np.array([[6, 0], [0, 0]], dtype=np.int64),
        case_outputs=n.CaseOutputs(
            2,
            min_cut={
                0: (
                    n.OutputRow(0, 0, n.MinCut(())),
                    n.OutputRow(1, 0, n.OutputUnavailable("inapplicable")),
                )
            },
            failures={1: n.ForwardingFailure("reaction", "source forwarding failed", True)},
        ),
    )
    model = request.model
    result = n.Result(request.token, Fraction(1), (supplied,), evidence=units(request, Fraction(1)))
    document = n.project_answers(model, [n.attach(model, request, result)], versions=VERSIONS)
    answer = document["answers"][0]
    assert answer["offer"] is None
    good, failed = answer["result"]["studies"][0]["cases"]
    first, self_pair = good["pairs"]
    assert first["kind"] == self_pair["kind"] == "capacity"
    assert first["result"]["delivered_units"] == 6 and first["result"]["requested_units"] is None
    assert first["sources"] == ["A"] and first["destinations"] == ["B"]
    assert first["min_cut"] == []
    assert self_pair["min_cut"] == {"unavailable": "inapplicable"}
    assert "edge_reservations" not in first and "edge_reservations" not in self_pair
    assert failed["failed"] == {"kind": "reaction", "message": "source forwarding failed", "in_source": True}
    assert "pairs" not in failed
    # Only a max_scale case can fail as an unfinished search.
    searching = deepcopy(document)
    searching["answers"][0]["result"]["studies"][0]["cases"][1]["failed"]["kind"] = "search"
    with pytest.raises(ValueError, match="cases/1/failed/kind: only a max_scale case fails its search"):
        n.build_answers(searching)
    self_pair["min_cut"] = []
    with pytest.raises(ValueError, match="diagonal pair"):
        n.build_answers(document)


def test_each_case_keeps_its_own_search_and_establishes_its_scale() -> None:
    # Rate 4 on the grid of 1/4. Healthy, capacity 6 carries 6 units at 3/2 but not 7 at 7/4; with `small`
    # cut, capacity 5 carries 5 units at 5/4 but not 6 at 3/2. The answer is the smaller, 5/4.
    request = _capacity_request({"type": "max_scale", "demands": "d", "resolution": 0.25})
    model = request.model
    best_large, best_small = placement_row(6, 6), placement_row(5, 5)
    large, small = Fraction(3, 2), Fraction(5, 4)

    def searched(
        stop: str, probes: tuple[n.ScaleProbe, ...], rows: n.RowEvidence, measured: int
    ) -> n.CaseEvidence:
        # No factor above capacity / 4 fits.
        search = n.ScaleSearch(
            cast(Any, stop), 0, probes, (n.ProbeRows(0, (rows,)),), bound=Fraction(measured, 4)
        )
        return n.CaseEvidence((rows,), totals(measured, measured), search=search)

    first = searched(
        "resolution",
        (
            n.ScaleProbe(0, large, "feasible", totals(6, 6)),
            n.ScaleProbe(1, Fraction(7, 4), "infeasible", totals(7, 6)),
        ),
        best_large,
        6,
    )
    second = searched(
        "resolution",
        (
            n.ScaleProbe(0, small, "feasible", totals(5, 5)),
            n.ScaleProbe(1, large, "infeasible", totals(6, 5)),
        ),
        best_small,
        5,
    )

    def project(supplied: n.ResultStudy) -> dict[str, Any]:
        result = n.Result(request.token, Fraction(1), (supplied,), evidence=units(request, Fraction(1)))
        return n.project_answers(model, [n.attach(model, request, result)], versions=VERSIONS)

    supplied = replace(_bare(request, first, second), scale=(large, small))
    document = project(supplied)
    result = document["answers"][0]["result"]
    assert result["scale"] == "5/4"
    a, b = result["studies"][0]["cases"]
    assert (a["scale"], a["best_probe"], a["stop_reason"]) == ("3/2", 0, "resolution")
    assert a["history"][1]["scale"] == "7/4" and a["history"][1]["outcome"] == "infeasible"
    assert a["probe_rows"] == [{"index": 0, "rows": a["rows"]}]
    assert b["scale"] == "5/4" and b["rows"][0]["result"]["delivered_units"] == 5
    assert b["history"][1]["scale"] == "3/2" and b["history"][1]["outcome"] == "infeasible"
    invalid = deepcopy(document)
    invalid["answers"][0]["result"]["studies"][0]["cases"][1]["best_probe"] = 2
    with pytest.raises(ValueError, match="best_probe: no probe 2 gives its scale"):
        n.build_answers(invalid)
    # Nothing is offered even at the first step of 1/4: no factor fits, and the answer has none.
    refused = n.CaseEvidence(
        search=n.ScaleSearch(
            "offer_range",
            None,
            (
                n.ScaleProbe(
                    0,
                    Fraction(1, 4),
                    "range",
                    range_refusal=n.RangeRefusal(
                        "demands.d.rate", "amount", "too many units", 2**64, 1, 2**64
                    ),
                ),
            ),
            bound=None,
        )
    )
    result = project(replace(supplied, scale=(large, None), evidence=(first, refused)))["answers"][0][
        "result"
    ]
    assert result["scale"] is None
    case = result["studies"][0]["cases"][1]
    assert case["scale"] is None and case["best_probe"] is None
    assert "rows" not in case and "totals" not in case
    assert case["history"][0]["range_refusal"]["units"] == 18446744073709551616


def test_time_early_stop_has_no_peak_or_fake_snapshot() -> None:
    _, request, row = diamond()
    row.update(
        loss=[],
        downtime=[],
        convergence={},
        events=[],
        tables_at=[{"instant": "3/100", "reason": "budget_exceeded"}],
    )
    row["peak"] = None
    del row["delivery"]
    row["run"].update(covered=[0, 0], status="budget_exceeded", requested_tables=["3/100"])
    model = request.model
    answer = n.attach(
        model,
        request,
        n.Result(
            request.token,
            Fraction(1),
            (n.TimeStudy((n.TimeRunResult(**row),)),),
        ),
    )
    document = n.project_answers(model, [answer], versions={"netlab-sim": "test-sim"})
    (study,) = document["answers"][0]["result"]["studies"]
    (run,) = study["runs"]
    assert run["run"]["horizon"] == "1/10"
    assert run["run"]["covered"] == [0, 0]
    assert run["run"]["status"] == "budget_exceeded"
    assert "peak" not in run and study["records"] == {}
    assert run["convergence"] == {"stable_from": None, "reason": "budget_exceeded"}
    assert run["tables_at"] == [{"instant": "3/100", "status": "not_captured", "reason": "budget_exceeded"}]
    run["tables_at"][0]["status"] = "not_replayable"
    with pytest.raises(ValueError, match="capture status disagrees"):
        n.build_answers(document)


def test_drawn_multiwire_keeps_which_end_and_first_trace() -> None:
    doc: dict[str, Any] = {
        "network": {
            "nodes": {name: {} for name in "ABC"},
            "links": {"fan": {"ends": ["A", ["B", "C"]], "capacity": 10}},
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "A", "destination": "B", "rate": 4}},
        "failures": {"cut": {"links": "fan", "from": "A", "any": 1}},
        "questions": {
            "q": {"type": "placement", "demands": "d", "failures": "cut", "iterations": 3, "seed": 0}
        },
    }
    model = n.build_model(doc)
    request = n.ask(model, "q")
    # With one mode, the draw consumes its first uniform then samples one wire.
    # The streams for [0,0], [0,1] and [0,2] choose B, B, C. Only the cut to B interrupts the demand.
    asked = np.array([[4], [4], [4]], dtype=np.int64)
    delivered = np.array([[4], [0], [4]], dtype=np.int64)
    no_loss = np.zeros_like(asked)
    quantities = dict(
        offered=asked,
        delivered=delivered,
        lost_capacity=no_loss,
        lost_path=asked - delivered,
        excused=no_loss,
    )
    result_study = n.ResultStudy(
        "cut",
        ("ok",) * 3,
        asked,
        delivered,
        no_loss,
        asked - delivered,
        no_loss,
        None,
        None,
        (4,),
        (4,),
        (0,),
        (None,),
        kind="drawn",
        leaves=request.leaves,
        leaf_amounts=quantities,
        state=0,
        evidence=tuple(
            n.CaseEvidence((placement_row(4, value),), totals(4, value), ()) for value in (4, 0, 4)
        ),
    )
    result = n.Result(request.token, Fraction(1), (result_study,), evidence=units(request, Fraction(1)))
    document = n.project_answers(model, [n.attach(model, request, result)], versions=VERSIONS)
    study = document["answers"][0]["result"]["studies"][0]
    assert study["kind"] == "drawn" and study["iterations"] == 3 and study["seed"] == 0
    base, to_b, to_c = study["cases"]
    assert [case["occurrences"] for case in (base, to_b, to_c)] == [0, 2, 1]
    assert base["down"]["edges"] == [] and "trace" not in base
    for case, receiver, draw, received in ((to_b, "B", 0, 0), (to_c, "C", 2, 4)):
        edge = {"link": "fan", "from": "A", "to": receiver}
        cause = {"failure": "cut", "effect": "down", "element": edge}
        assert case["down"] == {"nodes": [], "links": [], "edges": [edge]}
        assert case["causes"] == [cause]
        assert case["trace"] == {"draw": draw, "mode": 0, "causes": [cause]}
        assert (
            n.unfold_case(document["answers"][0], 0, case["index"])["demands"][0]["delivered_units"]
            == received
        )
    to_c["index"], to_b["index"] = to_b["index"], to_c["index"]
    with pytest.raises(ValueError, match="expected case index 1"):
        n.build_answers(document)


def test_timed_draws_keep_control_occurrence_and_task() -> None:
    from test_time_attach import e1_model, e1_rows

    model = e1_model(drawn=True, task=True)
    request = n.ask(model, "loss")
    result = n.Result(request.token, Fraction(1), (n.TimeStudy(e1_rows(request)),))
    document = n.project_answers(model, [n.attach(model, request, result)], versions={"netlab-sim": "sim"})
    runs = document["answers"][0]["result"]["studies"][0]["runs"]
    assert [row["case"]["count"] for row in runs] == [0, 1, 1]
    assert [row["context"]["case"] for row in runs] == [0, 1, 1]
    assert [row["context"].get("occurrence") for row in runs] == [None, 0, 1]
    assert [row["context"].get("control") for row in runs] == [True, None, None]
    assert [row["context"]["task"] for row in runs] == [["x", "links", "B-D"]] * 3
    assert [row["case"]["causes"] for row in runs] == [
        [],
        *([[{"failure": "cut-bd", "effect": "down", "element": {"link": "B-D"}}]] * 2),
    ]
    runs[2]["context"]["occurrence"] = 0
    with pytest.raises(ValueError, match="Duplicate time-run context or occurrence"):
        n.build_answers(document)


def test_separate_pools_keep_their_delivery_and_residuals(tmp_path: Path) -> None:
    doc: dict[str, Any] = {
        "network": {
            "nodes": {"A": {}, "B": {}, "T": {}},
            "links": {"wire": {"ends": ["A", "T"], "capacity": 10}},
        },
        "domains": {
            "net": {
                "nodes": "**",
                "meshes": {
                    name: {"demands": name, "routing": "centralized_te", "count": 1}
                    for name in ("first", "second")
                },
            }
        },
        "demands": {
            "first": {"source": ["A", "B"], "destination": "T", "mode": "combine", "rate": 8, "priority": 0},
            "second": {"source": ["A", "B"], "destination": "T", "mode": "combine", "rate": 6, "priority": 1},
        },
        "questions": {"q": {"type": "placement", "demands": "**"}},
    }
    model = n.build_model(doc)
    request = n.ask(model, "q")
    a, b, tail = map(int, model.nodes.rows(["A", "B", "T"]))
    pool = (a, b)
    ingress = n.PoolIngress(pool, a, tail)
    rows = tuple(
        replace(
            placement_row(asked, sent),
            pool=pool,
            edge_flows=n.DenseReading(np.array([[sent], [0]], dtype=np.int64), (0,), ((ingress, sent),)),
        )
        for asked, sent in ((8, 8), (6, 2))
    )
    asked = np.array([[8, 6]], dtype=np.int64)
    delivered = np.array([[8, 2]], dtype=np.int64)
    zero = np.zeros_like(asked)
    amounts = dict(
        offered=asked, delivered=delivered, lost_capacity=asked - delivered, lost_path=zero, excused=zero
    )
    row_residual = n.DenseOutput(
        np.array([[[[2], [10]], [[0], [10]]]], dtype=np.int64),
        (0,),
        (0,),
        ((0, 0), (1, 0)),
    )
    case_residual = n.DenseReading(np.array([[0], [10]], dtype=np.int64), (0,))
    case_reserved = n.DenseReading(np.array([[10], [0]], dtype=np.int64), (0,))
    typed = n.ResultStudy(
        None,
        ("ok",),
        asked,
        delivered,
        asked - delivered,
        zero,
        zero,
        None,
        None,
        (8, 6),
        (8, 6),
        (0, 0),
        (None, None),
        leaves=request.leaves,
        leaf_amounts=amounts,
        state=0,
        case_outputs=n.CaseOutputs(1, residual=row_residual),
        evidence=(
            n.CaseEvidence(
                rows,
                totals(14, 10),
                n.OutputUnavailable("scope"),
                edge_reservations=case_reserved,
                residual=case_residual,
            ),
        ),
    )
    result = n.Result(request.token, Fraction(1), (typed,), evidence=units(request, Fraction(1)))
    document = n.project_answers(model, [n.attach(model, request, result)], versions=VERSIONS)
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    case = n.unfold_case(n.read_answers(path)["answers"][0], 0, 0)
    assert [row["residual"] for row in case["rows"]] == [
        {"wire": {"A": 2, "T": 10}},
        {"wire": {"A": 0, "T": 10}},
    ]
    assert [row["result"]["delivered_units"] for row in case["rows"]] == [8, 2]
    assert [row["edge_flows"]["pool_ingress"] for row in case["rows"]] == [
        [{"edge": {"sources": ["A", "B"], "source": "A", "tail": "T"}, "units": sent}] for sent in (8, 2)
    ]
    assert case["residual"] == {"wire": {"A": 0, "T": 10}}
    assert case["edge_reservations"] == {"wire": {"A": 10, "T": 0}}


@pytest.mark.parametrize(
    ("link_name", "pooled"), [("wire", True), ("pool_ingress", True), ("pool_ingress", False)]
)
def test_pool_ingress_is_separate_from_named_links(link_name: str, pooled: bool, tmp_path: Path) -> None:
    doc: dict[str, Any] = {
        "network": {
            "nodes": {"A": {}, "B": {}, "Z": {}},
            "links": {
                link_name: {"ends": ["A", "Z"], "capacity": 10},
                "other": {"ends": ["B", "Z"], "capacity": 10},
            },
        },
        "domains": {
            "net": {
                "nodes": "**",
                "forwarding": {"routing": "shortest_paths"},
                "meshes": {
                    "m": {
                        "demands": "d",
                        "count": 1,
                        "routing": "centralized_te",
                        "source_allocation": "optimized",
                    }
                },
            },
        },
        "demands": {
            "d": {"source": ["A", "B"] if pooled else "A", "destination": "Z", "mode": "combine", "rate": 8}
        },
        "questions": {"q": {"type": "placement", "demands": "d"}},
    }
    model = n.build_model(doc)
    request = n.ask(model, "q")
    a, b, z = map(int, model.nodes.rows(["A", "B", "Z"]))
    links = tuple(map(int, model.links.rows([link_name, "other"])))
    pool = (a, b) if pooled else None
    # Send eight units, either five through A and three through B or all eight through A.
    values = np.array([[5, 3] if pooled else [8, 0], [0, 0]], dtype=np.int64)
    ingress = ((n.PoolIngress((a, b), a, z), 5), (n.PoolIngress((a, b), b, z), 3)) if pooled else ()
    reservations = n.DenseOutput(
        values.reshape(1, 1, 2, 2), (0,), links, ((0, 0),), ingress={0: {(0, 0): ingress}}
    )
    eight = np.array([[8]], dtype=np.int64)
    zero = np.zeros_like(eight)
    study = n.ResultStudy(
        None,
        ("ok",),
        eight,
        eight,
        zero,
        zero,
        zero,
        None,
        None,
        (8,),
        (8,),
        (0,),
        (None,),
        leaves=request.leaves,
        leaf_amounts=dict(offered=eight, delivered=eight, lost_capacity=zero, lost_path=zero, excused=zero),
        state=0,
        case_outputs=n.CaseOutputs(1, edge_reservations=reservations),
        evidence=(
            n.CaseEvidence(
                (replace(placement_row(8, 8), pool=pool, edge_flows=n.DenseReading(values, links, ingress)),),
                totals(8, 8),
                n.OutputUnavailable("scope"),
                edge_flows=n.DenseReading(values, links),
            ),
        ),
    )
    result = n.Result(request.token, Fraction(1), (study,), evidence=units(request, Fraction(1)))
    document = n.project_answers(model, [n.attach(model, request, result)], versions=VERSIONS)
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    restored = n.read_answers(path)
    case = n.unfold_case(restored["answers"][0], 0, 0)
    (row,) = case["rows"]
    physical = {link_name: {"A": 5 if pooled else 8, "Z": 0}, "other": {"B": 3 if pooled else 0, "Z": 0}}
    expected: dict[str, Any] = {"links": physical}
    if pooled:
        expected["pool_ingress"] = [
            {"edge": {"sources": ["A", "B"], "source": "A", "tail": "Z"}, "units": 5},
            {"edge": {"sources": ["A", "B"], "source": "B", "tail": "Z"}, "units": 3},
        ]
    assert row["edge_flows"] == row["edge_reservations"] == expected
    assert case["edge_flows"] == physical

    flows = restored["answers"][0]["result"]["studies"][0]["cases"][0]["readings"]["leaf.edge_flows"][
        "values"
    ]
    flows[0] = {**physical, **({"pool_ingress": expected["pool_ingress"]} if pooled else {})}
    with pytest.raises(ValueError, match=r"/readings/leaf.edge_flows/values/0"):
        n.build_answers(restored)
    flows[0] = {**expected, "unexpected": []}
    with pytest.raises(ValueError, match=r"/readings/leaf.edge_flows/values/0"):
        n.build_answers(restored)


def test_combined_row_keeps_ingress_to_two_pools_separate(tmp_path: Path) -> None:
    doc: dict[str, Any] = {
        "units": {"resolution": 1},
        "network": {
            "nodes": {name: {} for name in ("A", "B", "U", "V")},
            "links": {
                source + tail: {"ends": [source, tail], "capacity": capacity, "metric": metric}
                for source, capacity, metric in (("A", 2, 1), ("B", 1, 2))
                for tail in ("U", "V")
            },
        },
        "domains": {
            "net": {
                "nodes": "**",
                "meshes": {"te": {"demands": "d", "routing": "centralized_te", "count": 1}},
            }
        },
        "demands": {"d": {"source": ["A", "B"], "destination": ["U", "V"], "mode": "combine", "rate": 4}},
        "questions": {"q": {"type": "placement", "demands": "d"}},
    }
    model = n.build_model(doc)
    request = n.ask(model, "q")
    a, b, u, v = map(int, model.nodes.rows(["A", "B", "U", "V"]))
    links = tuple(map(int, model.links.rows(["AU", "AV", "BU", "BV"])))
    pool = (a, b)
    readings = tuple((n.PoolIngress(pool, a, tail), 2) for tail in (u, v))
    values = np.array([[2, 2, 0, 0], [0, 0, 0, 0]], dtype=np.int64)
    four = np.array([[4]], dtype=np.int64)
    zero = np.zeros_like(four)
    study = n.ResultStudy(
        None,
        ("ok",),
        four,
        four,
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
        leaf_amounts=dict(offered=four, delivered=four, lost_capacity=zero, lost_path=zero, excused=zero),
        state=0,
        evidence=(
            n.CaseEvidence(
                (
                    replace(
                        placement_row(4, 4), pool=pool, edge_flows=n.DenseReading(values, links, readings)
                    ),
                ),
                totals(4, 4),
                n.OutputUnavailable("scope"),
            ),
        ),
    )
    answer = n.attach(
        model, request, n.Result(request.token, Fraction(1), (study,), evidence=units(request, Fraction(1)))
    )
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(n.project_answers(model, [answer], versions=VERSIONS)), encoding="utf-8")
    restored = n.read_answers(path)
    (row,) = n.unfold_case(restored["answers"][0], 0, 0)["rows"]
    assert row["result"]["delivered_units"] == 4
    readings_on_disk = restored["answers"][0]["result"]["studies"][0]["cases"][0]["readings"]
    ingress = readings_on_disk["leaf.edge_flows"]["values"][0]["pool_ingress"]
    assert ingress == [
        {"edge": {"sources": ["A", "B"], "source": "A", "tail": tail}, "units": 2} for tail in ("U", "V")
    ]
    with pytest.raises(ValueError, match="pool ingress directions must be distinct"):
        n.DenseReading(values, links, (readings[0], readings[0]))
    ingress[1]["edge"]["sources"] = ["A"]
    with pytest.raises(ValueError, match="owning pool's source set"):
        n.build_answers(restored)
    ingress[1]["edge"]["sources"] = ["A", "B"]
    ingress[1]["edge"]["tail"] = "A"
    with pytest.raises(ValueError, match="tail must belong"):
        n.build_answers(restored)
    ingress[1]["edge"]["sources"] = []
    with pytest.raises(ValueError, match="nonempty set of distinct sources"):
        n.build_answers(restored)
    ingress[1]["edge"]["sources"] = ["B", "A"]
    ingress[1]["edge"]["tail"] = "U"
    with pytest.raises(ValueError, match="pool_ingress/1/edge"):
        n.build_answers(restored)
    del ingress[1]["edge"]["tail"]
    with pytest.raises(ValueError, match="pool_ingress/1/edge/tail"):
        n.build_answers(restored)
    assert n.PoolIngress((b, a), a, u) == readings[0][0]
    with pytest.raises(ValueError, match="pool ingress directions must be distinct"):
        n.DenseReading(values, links, (readings[0], (n.PoolIngress((b, a), a, u), 2)))
    subset = replace(
        study,
        evidence=(
            n.CaseEvidence(
                (
                    replace(
                        placement_row(4, 4),
                        pool=pool,
                        edge_flows=n.DenseReading(values, links, ((n.PoolIngress((a,), a, u), 2),)),
                    ),
                ),
                totals(4, 4),
                n.OutputUnavailable("scope"),
            ),
        ),
    )
    with pytest.raises(ValueError, match="owning pool's source set"):
        n.attach(
            model,
            request,
            n.Result(request.token, Fraction(1), (subset,), evidence=units(request, Fraction(1))),
        )
    with pytest.raises(ValueError, match="tail must belong"):
        invalid = replace(
            study,
            evidence=(
                n.CaseEvidence(
                    (
                        replace(
                            placement_row(4, 4),
                            pool=pool,
                            edge_flows=n.DenseReading(values, links, ((n.PoolIngress(pool, a, a), 2),)),
                        ),
                    ),
                    totals(4, 4),
                    n.OutputUnavailable("scope"),
                ),
            ),
        )
        n.attach(
            model,
            request,
            n.Result(request.token, Fraction(1), (invalid,), evidence=units(request, Fraction(1))),
        )


def test_gate_callback_gets_typed_violations_in_original_units() -> None:
    model, request, supplied = static(base=True)
    answer = n.attach(model, request, supplied)
    checks: n.GateResult = ({**n.gate_violations(answer), "at": Fraction(1, 3)},)
    assert n.gate_reason(checks) == {
        "kind": "gate",
        "checks": (
            {
                "question": "survives",
                "at": Fraction(1, 3),
                "violations": [
                    {
                        "state": [],
                        "study": "one-cut",
                        "case": i,
                        "bound": "max_loss",
                        "value": 2,
                        "limit": 0,
                    }
                    for i in range(1, 5)
                ],
            },
        ),
    }
    model, request, supplied = static(8, base=True)
    with pytest.raises(ValueError, match="requires a violated answer"):
        n.gate_violations(n.attach(model, request, supplied))


def test_an_up_to_stop_round_trips_without_a_proof(tmp_path: Path) -> None:
    doc: dict[str, Any] = {
        "units": {"resolution": 1},
        "network": {
            "nodes": {"A": {}, "B": {}},
            "links": {"ab": {"ends": ["A", "B"], "capacity": 1000}},
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "A", "destination": "B", "rate": 0.00000001}},
        "questions": {"q": {"type": "max_scale", "demands": "d", "resolution": 1, "up_to": 1_000_000_000}},
    }
    model = n.build_model(doc)
    request = n.ask(model, "q")
    scale = 1_000_000_000
    zero = np.zeros((1, 1), dtype=np.int64)
    measured = totals(10, 10)
    search = n.ScaleSearch("up_to", 0, (n.ScaleProbe(0, scale, "feasible", measured),), bound=None)
    report = n.CaseEvidence((placement_row(10, 10),), measured, search=search)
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
        (Fraction(1, 100_000_000),),
        (Fraction(1, 100_000_000),),
        (0,),
        (None,),
        leaves=request.leaves,
        leaf_amounts={},
        state=0,
        scale=(scale,),
        evidence=(report,),
    )
    result = n.Result(request.token, Fraction(1), (study,), evidence=units(request, Fraction(1)))
    attached = n.attach(model, request, result)
    assert attached.scalar == scale
    path = tmp_path / "scale.json"
    document = n.project_answers(model, [attached], versions=VERSIONS)
    path.write_text(json.dumps(document), encoding="utf-8")
    restored = n.read_answers(path)
    body = restored["answers"][0]["result"]
    assert body["scale"] == scale
    assert [(entry["declared"], entry["resolved"]) for entry in body["accounting"]] == [
        ("1/100000000", "1/100000000")
    ]
    bad_search = replace(report, search=replace(search, stop_reason=cast(Any, "alpha_bound")))
    invalid = replace(result, studies=(replace(study, evidence=(bad_search,)),))
    with pytest.raises(ValueError, match="case 0: stop reason 'alpha_bound' is none of resolution, up_to"):
        n.attach(model, request, invalid)

    (row,) = body["studies"][0]["cases"]
    assert (row["stop_reason"], row["scale"], row["best_probe"]) == ("up_to", scale, 0)
    assert row["history"] == [
        {
            "index": 0,
            "scale": scale,
            "outcome": "feasible",
            "totals": row["totals"],
            "range_refusal": None,
            "failure": None,
        }
    ]
    assert row["totals"]["delivered_units"] == row["rows"][0]["result"]["delivered_units"] == 10
    assert "proof" not in row and "certificate" not in row
    for field, value in (("stop_reason", "alpha_bound"), ("proof", "unproved"), ("certificate", None)):
        bad = deepcopy(restored)
        bad["answers"][0]["result"]["studies"][0]["cases"][0][field] = value
        with pytest.raises(ValueError, match=f"/cases/0/{field}"):
            n.build_answers(bad)
    assert not hasattr(n, "UpperCertificate")
    # The probe asks for 10 units, so the case cannot excuse all of its demand.
    bad = deepcopy(restored)
    bad["answers"][0]["result"]["studies"][0]["cases"][0]["offer"] = {"offered": 0, "excused": "1/100000000"}
    with pytest.raises(ValueError, match="a probe asks for units, and the case offers nothing"):
        n.build_answers(bad)


def test_forwarding_from_a_recorded_table_is_a_replay_for_netgraph(tmp_path: Path) -> None:
    doc: dict[str, Any] = {
        "units": {"resolution": 1},
        "network": {"nodes": {"A": {}, "B": {}}, "links": {"ab": {"ends": ["A", "B"], "capacity": 10}}},
        "domains": {
            "net": {"nodes": "**", "forwarding": {"routing": "shortest_paths", "admission": "controlled"}}
        },
        "demands": {"d": {"source": "A", "destination": "B", "rate": 1}},
        "questions": {
            "recorded": {"type": "placement", "demands": "d", "forwarding": {"table": "installed"}},
            "relay": {"type": "placement", "demands": "d", "forwarding": {"from": "recorded"}},
            "computed": {"type": "placement", "demands": "d"},
            "computed-relay": {"type": "placement", "demands": "d", "forwarding": {"from": "computed"}},
        },
    }
    digest = n.view_digest(n.build_model(doc))
    doc["results"] = {
        "installed": {
            "model": {"digest": digest, "producer": "fixture"},
            "forwarding": [
                {"node": "A", "domain": "net", "destination": "B", "next_hops": [{"link": "ab"}]},
                {"node": "B", "domain": "net", "destination": "B", "action": "receive"},
            ],
        }
    }
    model = n.build_model(doc)
    recorded = netgraph_replay(n.ask(model, "recorded"))
    request = n.ask(model, "relay")
    assert request.solver == "netgraph" and isinstance(request.forwarding, n.InstalledBefore)
    assert request.forwarding.table is not None
    attached = n.attach(model, request, replace(recorded, token=request.token))
    assert attached.studies[0].value("delivered", 0) == [1]

    # The same delivery with computed (not recorded) forwarding uses placement evidence.
    computed = n.ask(model, "computed-relay")
    assert isinstance(computed.forwarding, n.InstalledBefore) and computed.forwarding.table is None
    (raw,) = recorded.studies
    placement = replace(
        raw,
        replay=None,
        tables=(),
        leaf_amounts={
            name: raw.leaf_amounts[name]
            for name in (
                "offered",
                "delivered",
                "lost_capacity",
                "lost_path",
                "excused",
            )
        },
        evidence=(n.CaseEvidence((placement_row(1, 1),), totals(1, 1), ()),),
    )
    ordinary = n.attach(
        model,
        computed,
        n.Result(computed.token, Fraction(1), (placement,), evidence=units(computed, Fraction(1))),
    )
    output = n.project_answers(model, [attached, ordinary], versions=VERSIONS)
    path = tmp_path / "replay.json"
    path.write_text(json.dumps(output), encoding="utf-8")
    restored = n.read_answers(path)
    recorded_versions = restored["provenance"]["versions"]
    assert set(recorded_versions) == {"netlab-model", *VERSIONS}
    assert {engine: recorded_versions[engine] for engine in VERSIONS} == VERSIONS
    replay, placement_result = restored["answers"]
    assert replay["solver"] == placement_result["solver"] == "netgraph"
    assert replay["type"] == placement_result["type"] == "placement"
    assert replay["result"]["kind"] == "replay" and placement_result["result"]["kind"] == "placement"
    (reading,) = replay["result"]["studies"][0]["cases"]
    assert reading["table"] == "installed"
    assert reading["digest_check"] == {
        "recorded_view": digest,
        "actual_view": digest,
        "verified": True,
        "producer": "fixture",
    }
    assert reading["demands"] == [
        {
            "demand": "d",
            "offered_units": 1,
            "delivered_units": 1,
            "excused_units": 0,
            "dropped_units": 0,
            "admitted_units": 1,
            "unadmitted_units": 0,
        }
    ]
    assert reading["edge_flows"] == {"ab": {"A": 1, "B": 0}}
    assert n.unfold_case(placement_result, 0, 0)["rows"][0]["result"]["delivered_units"] == 1
    # Only NetGraph answers a replay.
    stale = deepcopy(output)
    stale["answers"][0]["solver"] = "module"
    with pytest.raises(ValueError, match=r"/answers/0/solver"):
        n.build_answers(stale)


def _searched(cap: int) -> dict[str, Any]:
    """Two units on a 10-unit wire, searched up to `cap` by doubling from 1: every probe fits."""
    model = n.build_model(
        {
            "units": {"resolution": 1},
            "network": {"nodes": {"A": {}, "B": {}}, "links": {"ab": {"ends": ["A", "B"], "capacity": 10}}},
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {"d": {"source": "A", "destination": "B", "rate": 2}},
            "questions": {"q": {"type": "max_scale", "demands": "d", "resolution": 1, "up_to": cap}},
        }
    )
    request = n.ask(model, "q")
    scales = [1 << i for i in range(cap.bit_length())]
    history = tuple(n.ScaleProbe(i, s, "feasible", totals(2 * s, 2 * s)) for i, s in enumerate(scales))
    search_evidence = n.ScaleSearch("up_to", len(history) - 1, history, bound=None)
    report = n.CaseEvidence(
        (placement_row(2 * cap, 2 * cap),), totals(2 * cap, 2 * cap), search=search_evidence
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
        (2,),
        (2,),
        (0,),
        (None,),
        leaves=request.leaves,
        leaf_amounts={},
        state=0,
        scale=(cap,),
        evidence=(report,),
    )
    result = n.Result(request.token, Fraction(1), (study,), evidence=units(request, Fraction(1)))
    return n.project_answers(model, [n.attach(model, request, result)], versions=VERSIONS)


def test_a_searched_answer_reads_back_without_search_settings(tmp_path: Path) -> None:
    document = _searched(4)
    result = document["answers"][0]["result"]
    assert result["scale"] == 4
    assert result["studies"][0]["cases"][0]["stop_reason"] == "up_to"
    assert [probe["scale"] for probe in result["studies"][0]["cases"][0]["history"]] == [1, 2, 4]
    assert "search" not in result
    path = tmp_path / "scale.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    assert n.read_answers(path) == document


def test_a_search_setting_in_an_answers_document_is_an_unknown_field() -> None:
    document = _searched(4)
    document["answers"][0]["result"]["search"] = {"scale_tolerance": "1/20"}
    with pytest.raises(ValueError, match=r"^answers /answers/0/result/search: unknown field$"):
        n.build_answers(document)


@pytest.mark.parametrize(
    ("edge", "diagnostic", "cause"),
    [
        pytest.param({"tail": "B", "source": "A", "sources": ["A"]}, None, None, id="valid-pool-ingress"),
        ({}, "link: required field is missing", None),
        ({"tail": "B"}, "sources: required field is missing", None),
        ({"tail": "B", "source": "A", "sources": [False]}, "sources/0: expected string", None),
        (
            {"tail": "B", "source": "A", "sources": []},
            "sources: pool ingress needs a nonempty set of distinct sources",
            "pool ingress needs a nonempty set of distinct sources",
        ),
    ],
)
def test_edge_alternatives_accept_pool_ingress_and_rank_refusals(
    edge: dict[str, object], diagnostic: str | None, cause: str | None
) -> None:
    document = _searched(4)
    row = document["answers"][0]["result"]["studies"][0]["cases"][0]["rows"][0]
    row["result"]["edge_drops"] = [{"edge": edge, "units": 0}]
    if diagnostic is None:
        row["pool"] = {"sources": ["A"]}
        assert n.build_answers(document) == document
        return
    with pytest.raises(ValueError) as error:
        n.build_answers(document)
    path = "answers /answers/0/result/studies/0/cases/0/rows/0/result/edge_drops/0/edge/"
    assert str(error.value) == path + diagnostic
    if cause is None:
        assert error.value.__cause__ is None
    else:
        assert isinstance(error.value.__cause__, ValueError)
        assert str(error.value.__cause__) == cause


def test_read_answers_preserves_pool_ingress_cause_and_caller_context(tmp_path: Path) -> None:
    document = _searched(4)
    row = document["answers"][0]["result"]["studies"][0]["cases"][0]["rows"][0]["result"]
    row["edge_drops"] = [{"edge": {"tail": "B", "source": "A", "sources": []}, "units": 0}]
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(document), encoding="utf-8")

    try:
        raise LookupError("error already being handled by the caller")
    except LookupError as caller:
        with pytest.raises(ValueError) as error:
            n.read_answers(path)
        cause = error.value.__cause__
        assert isinstance(cause, ValueError)
        assert str(cause) == "pool ingress needs a nonempty set of distinct sources"
        assert str(error.value) == (
            "answers /answers/0/result/studies/0/cases/0/rows/0/result/edge_drops/0/edge/sources: "
            "pool ingress needs a nonempty set of distinct sources"
        )
        assert error.value.__context__ is caller and error.value.__suppress_context__
        assert cause.__context__ is caller and cause.__cause__ is None


def _key_orders(document: dict[str, Any]) -> list[dict[str, Any]]:
    """The producer's key order, sorted keys, and the result with its studies ahead of the answer type."""
    answer = document["answers"][0]
    result = answer["result"]
    early = deepcopy(document)
    early["answers"][0] = {
        "result": {"studies": result["studies"], **result},
        **{key: value for key, value in answer.items() if key != "result"},
    }
    return [deepcopy(document), json.loads(json.dumps(document, sort_keys=True)), early]


def _without_scale(document: dict[str, Any]) -> None:
    del document["answers"][0]["result"]["scale"]


def _unreduced_scale(document: dict[str, Any]) -> None:
    document["answers"][0]["result"]["scale"] = "8/2"


@pytest.mark.parametrize(
    ("change", "refusal"),
    [
        (_without_scale, "answers /answers/0/result/scale: required field is missing"),
        (_unreduced_scale, "answers /answers/0/result/scale: write a whole integer or reduced fraction"),
    ],
)
def test_the_declared_answer_type_chooses_the_reading_in_any_key_order(change: Any, refusal: str) -> None:
    valid = _searched(4)
    malformed = deepcopy(valid)
    change(malformed)
    for good, bad in zip(_key_orders(valid), _key_orders(malformed), strict=True):
        assert n.build_answers(good) == good
        with pytest.raises(ValueError) as error:
            n.build_answers(bad)
        assert str(error.value) == refusal


def test_a_time_result_with_static_evidence_is_refused() -> None:
    _, request, row = diamond()
    model = request.model
    result = n.Result(request.token, Fraction(1), (n.TimeStudy((n.TimeRunResult(**row),)),))
    control = n.project_answers(
        model, [n.attach(model, request, result)], versions={"netlab-sim": "test-sim"}
    )
    assert "search" not in control["answers"][0]["result"]
    with pytest.raises(ValueError, match="^a time result carries no static evidence$"):
        n.attach(model, request, replace(result, evidence=units(request, Fraction(1))))


def test_every_placement_reading_and_column_value_is_required() -> None:
    model, request, supplied = static()
    document = n.project_answers(model, [n.attach(model, request, supplied)], versions=VERSIONS)

    def study(saved: dict[str, Any]) -> dict[str, Any]:
        return saved["answers"][0]["result"]["studies"][0]

    for index, case in enumerate(study(document)["cases"]):
        assert "rows" not in case and "demands" not in case
        for field in case:
            broken = deepcopy(document)
            study(broken)["cases"][index].pop(field)
            with pytest.raises(ValueError, match=r"/cases/"):
                n.build_answers(broken)
        for name, state in case["readings"].items():
            broken = deepcopy(document)
            study(broken)["cases"][index]["readings"].pop(name)
            with pytest.raises(ValueError, match="required placement reading"):
                n.build_answers(broken)
            if isinstance(state, dict) and "values" in state:
                for position in range(len(cast(list[object], state["values"]))):
                    broken = deepcopy(document)
                    study(broken)["cases"][index]["readings"][name]["values"].pop(position)
                    with pytest.raises(ValueError, match="wrong column length"):
                        n.build_answers(broken)

    control, failed, *_ = study(document)["cases"]
    use_control = next(name for name, state in failed["readings"].items() if state == "control")
    bad = deepcopy(document)
    study(bad)["cases"][1]["readings"][use_control] = control["readings"][use_control]
    with pytest.raises(ValueError, match="column equal to the control"):
        n.build_answers(bad)
    bad = deepcopy(document)
    study(bad)["cases"][1]["totals"]["delivered_units"] += 1
    with pytest.raises(ValueError, match=r"/totals/delivered_units"):
        n.build_answers(bad)


class _IntSubclass(int):
    pass


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (True, "expected integer"),
        (None, "expected integer"),
        ([], "expected integer"),
        (-1, "expected at least 0"),
        (1.0, "expected JSON data without floating-point values"),
        (float("nan"), "expected JSON data without floating-point values"),
        (float("inf"), "expected JSON data without floating-point values"),
        (np.int64(1), "expected JSON data without floating-point values"),
        (_IntSubclass(1), "expected JSON data without floating-point values"),
    ],
)
def test_invalid_integer_column_values_keep_their_item_diagnostic(value: object, message: str) -> None:
    model, request, supplied = static()
    document = n.project_answers(model, [n.attach(model, request, supplied)], versions=VERSIONS)
    control = document["answers"][0]["result"]["studies"][0]["cases"][0]
    control["readings"]["demand.delivered_units"]["values"][0] = value
    with pytest.raises(ValueError) as error:
        n.build_answers(document, model=model)
    assert str(error.value) == (
        "answers /answers/0/result/studies/0/cases/0/readings/demand.delivered_units/values/0: " + message
    )


def test_column_copy_preserves_json_bytes_and_detaches_nested_sequences() -> None:
    model, request, supplied = static()
    document = n.project_answers(model, [n.attach(model, request, supplied)], versions=VERSIONS)
    original = json.dumps(document)
    study = document["answers"][0]["result"]["studies"][0]
    readings = study["cases"][0]["readings"]
    delivered = readings["demand.delivered_units"]
    delivered["values"] = tuple(delivered["values"])
    leaves = study["registry"]["leaves"]
    leaves[0]["sources"] = tuple(leaves[0]["sources"])
    checked = n.build_answers(document, model=model)
    assert json.dumps(checked) == original

    checked_study = checked["answers"][0]["result"]["studies"][0]
    checked_readings = checked_study["cases"][0]["readings"]
    checked_readings["demand.delivered_units"]["values"][0] = 0
    assert json.dumps(document) == original
    leaves[0]["destinations"][0] = "A"
    assert checked_study["registry"]["leaves"][0]["destinations"] == ["D"]


def test_a_failed_control_has_no_measurements_to_inherit() -> None:
    model, request, supplied = static()
    saved = n.project_answers(model, [n.attach(model, request, supplied)], versions=VERSIONS)
    (answer,) = saved["answers"]
    answer.pop("verdict")
    answer.pop("violations")
    result = answer["result"]
    result.pop("loss_bounds")
    cases = result["studies"][0]["cases"]
    control = cases[0]
    readings = control["readings"]
    control["readings"] = dict.fromkeys(readings, {"unavailable": "failed"})
    control.pop("totals")
    control.pop("scopes")
    diagnostic = {"kind": "reaction", "message": "control failed", "in_source": False}
    control["failed"] = diagnostic
    for case in cases[1:]:
        for name, state in case["readings"].items():
            if state == "control":
                case["readings"][name] = readings[name]
    (checked,) = n.build_answers(saved)["answers"]
    assert n.unfold_case(checked, 0, 0)["failed"] == diagnostic
    assert "demands" not in n.unfold_case(checked, 0, 0)
    assert n.unfold_case(checked, 0, 1)["demands"][0]["delivered_units"] == 30
    cases[1]["readings"]["demand.delivered_units"] = "control"
    with pytest.raises(ValueError, match="no measured control column"):
        n.build_answers(saved)
