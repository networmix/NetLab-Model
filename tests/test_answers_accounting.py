"""Check answer accounting, gate evidence and detached documents."""

import json
from copy import deepcopy
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
import yaml
from _netgraph import netgraph_replay
from test_answers_contract import (
    SIM,
    answer,
    capacity,
    case,
    project,
    run,
    scale_result,
    time_document,
    with_first,
)
from test_answers_document import VERSIONS, _time, static  # pyright: ignore[reportPrivateUsage]
from test_time_attach import e1_model, e1_rows
from test_timed_capture import diamond, healthy_result, two_demand_capture

import netlab_model as n


def test_reused_demand_buffers_do_not_change_attachment() -> None:
    model, request, supplied = static()
    attached = n.attach(model, request, supplied)
    original = n.project_answers(model, [attached], versions=VERSIONS)
    source = supplied.studies[0]
    for grid in (source.offered, source.delivered, source.lost_capacity, source.lost_path, source.excused):
        grid[1, 0] = 0
    assert attached.studies[0].value("delivered", 1) == [10]
    assert n.project_answers(model, [attached], versions=VERSIONS) == original


def test_bounded_replays_match_eligible_loss() -> None:
    timed_model, timed = _time()
    time = n.project_answers(timed_model, [timed], versions=SIM)
    captures = answer(time)["result"]["studies"][0]["records"]
    source: dict[str, Any] = yaml.safe_load(n.write_model(timed_model))
    for name, verdict, delivered in (("after", "held", 10), ("before", "violated", 5)):
        data = deepcopy(source)
        data["questions"][name]["max_loss"] = 0
        model = n.build_model(data)
        request = n.ask(model, name, results=n.build_results({"results": captures}))
        attached = n.attach(model, request, netgraph_replay(request))
        doc = n.project_answers(model, [attached], versions=VERSIONS)
        assert answer(doc)["verdict"] == verdict
        assert case(doc)["pairs"][0]["delivered_units"] == delivered
        assert "priorities" not in case(doc)


def test_static_breaks_match_eligible_loss() -> None:
    _, request, supplied = static()
    valid = project(request, supplied)
    bad = deepcopy(valid)
    case(bad, 1).update(chance=0, cause_weights=[])
    case(bad, 2).update(chance="1/2", cause_weights=[{"causes": [0], "weight": "1/2"}])
    with pytest.raises(ValueError, match="eligible case"):
        n.build_answers(bad)
    bad = deepcopy(valid)
    answer(bad)["violations"][0]["value"] = 3
    with pytest.raises(ValueError, match="measured loss"):
        n.build_answers(bad)
    bad = deepcopy(valid)
    case(bad, 1)["readings"]["demand.delivered_units"] = {"values": [0]}
    with pytest.raises(ValueError, match="delivered units disagree with the leaves"):
        n.build_answers(bad)


def test_overlapping_pair_edge_flows_match_authoritative_loads() -> None:
    request, supplied = capacity(diagonal=True)
    (raw,) = supplied.studies
    a = np.array([[[10, 2], [0, 0]], [[10, 0], [0, 0]]], dtype=np.int64)
    supplied = replace(supplied, studies=(replace(raw, from_a=a, from_b=np.zeros_like(a)),))
    assert raw.evidence is not None and raw.evidence[0] is not None and raw.evidence[0].rows is not None
    ordinary, diagonal = raw.evidence[0].rows

    def shaped(flows: list[list[int]]) -> n.Result[n.ResultStudy]:
        dense = n.DenseReading(np.array(flows, dtype=np.int64), (0, 1))
        return with_first(supplied, rows=(replace(ordinary, edge_flows=dense), diagonal))

    pair = case(project(request, shaped([[10, 2], [0, 0]])))["pairs"][0]
    assert pair["loads"] == {"large": {"A": 5, "B": 0}, "small": {"A": 1, "B": 0}}
    assert pair["edge_flows"]["links"] == {"large": {"A": 10, "B": 0}, "small": {"A": 2, "B": 0}}
    for flows in ([[0, 0], [0, 0]], [[10, 2], [0, 1]]):
        bad = shaped(flows)
        with pytest.raises(ValueError, match="edge flows disagree"):
            n.attach(request.model, request, bad)


def test_preparation_named_references_are_bound_in_the_model() -> None:
    _, request, supplied = static()
    assert supplied.evidence is not None and isinstance(supplied.evidence.units_report, n.UnitsReport)
    evidence = supplied.evidence
    preparation = evidence.units_report
    assert isinstance(preparation, n.UnitsReport)
    q = Fraction(1, 3)
    input_bound = n.InputBound("rate", 12, q, True, demand="gold", question="survives")
    split = n.SplitBound(10, 4, 8, n.RosterReference(("gold",)), 1, 1, 2, q, True)
    limit = n.RangeConstraint("amount", "rate", q, 36, 100, True, demand="gold", question="survives")
    report = replace(preparation, input_bound=input_bound, split_bound=split, range_limit=limit)

    def convert(changed: n.UnitsReport) -> dict[str, Any]:
        return answer(project(request, replace(supplied, evidence=replace(evidence, units_report=changed))))[
            "units_report"
        ]

    assert convert(report)["input_bound"]["demand"] == "gold"
    assert convert(report)["split_bound"]["group"] == {"demands": ["gold"]}
    for changed in (
        replace(report, input_bound=replace(input_bound, demand="no-such-demand")),
        replace(report, input_bound=replace(input_bound, question="no-such-question")),
        replace(report, split_bound=replace(split, group=n.RosterReference(("no-such-demand",)))),
        replace(report, split_bound=replace(split, group=n.QuestionReference("no-such-question"))),
        replace(report, range_limit=replace(limit, demand="no-such-demand")),
        replace(report, range_limit=replace(limit, question="no-such-question")),
    ):
        with pytest.raises(ValueError, match="unknown (demands|questions) address"):
            convert(changed)


def scheduled() -> tuple[n.Model, n.Request, n.Request]:
    doc, _, _ = diamond()
    doc["units"]["resolution"] = "auto"
    doc["domains"]["net"]["drain"] = {"hard": "exclude"}
    doc["questions"]["operating"] = {"questions": {"g": {"type": "placement", "demands": "d", "max_loss": 0}}}
    doc["maintenance"] = {
        "u": {"select": {"nodes": "B"}, "phases": [{"drain": "hard"}], "duration": 1, "gate": ["operating"]}
    }
    doc["questions"]["q"]["maintenance"] = ["u"]
    model = n.build_model(doc)
    return model, n.ask(model, "q"), n.ask(model, "operating/g", base=n.TimeCaseResolver(model).resolve(()))


def test_refused_scheduled_gate_keeps_its_quantum_and_reads_through_both_doors(tmp_path: Path) -> None:
    model, time, gate = scheduled()
    assert time.time is not None and time.time.maintenance[0].gate == (gate.question,)
    for q in (Fraction(1, 2), Fraction(1)):
        z = np.zeros((1, 1), dtype=np.int64)
        gate_study = n.ResultStudy(
            None,
            ("failed",),
            z,
            z,
            z,
            z,
            z,
            None,
            None,
            (10,),
            (10,),
            (0,),
            (None,),
            leaves=gate.leaves,
            leaf_amounts=dict(offered=z, delivered=z, lost_path=z, lost_capacity=z, excused=z),
            state=0,
            case_outputs=n.CaseOutputs(1, failures={0: n.ForwardingFailure("reaction", "no placement")}),
        )
        with pytest.raises(n.BoundRefused) as refused:
            n.attach(model, gate, n.Result(gate.token, q, (gate_study,)))
        assert refused.value.cases == ((0, 0),)
        reason = n.gate_reason(({**n.gate_refusal_reason(gate.question, refused.value), "at": 0},))
        row = healthy_result(time)
        row.update(loss=[], downtime=[], peak=None, convergence={"reason": reason}, events=[])
        del row["delivery"]
        row["run"].update(covered=[0, 0], status="gate_refused", reason=reason)
        attached = n.attach(
            model, time, n.Result(time.token, Fraction(1), (n.TimeStudy((n.TimeRunResult(**row),)),))
        )
        public = n.project_answers(model, [attached], versions=SIM)
        (saved,) = run(public)["run"]["reason"]["checks"]
        assert saved["cases"] == [{"state": [], "study": None, "case": 0}]
        assert Fraction(saved["q"]) == q and answer(public)["q"] == 1
        recorded = {"time_runs": [attached.studies[0].runs[0].record()]}
        data = json.dumps(recorded, default=dict)
        path = tmp_path / "time.json"
        path.write_text(data, encoding="utf-8")
        assert n.build_results(json.loads(data)).time_runs == n.read_results(path).time_runs
        assert n.read_results(path).time_runs[0].run["reason"] == attached.studies[0].runs[0].run["reason"]


def scheduled_row(time: n.Request, value: object, limit: int = 0) -> dict[str, Any]:
    row = healthy_result(time)
    row["events"].append(
        {
            "kind": "task_wait",
            "position": 2,
            "instant": 0,
            "element": {"task": ["u", "nodes", "B"]},
            "reason": {
                "kind": "gate",
                "checks": [
                    {
                        "question": "operating/g",
                        "at": 0,
                        "violations": [
                            {
                                "state": [],
                                "study": None,
                                "case": 0,
                                "bound": "max_loss",
                                "value": value,
                                "limit": limit,
                            }
                        ],
                    }
                ],
            },
        }
    )
    return row


def test_time_conversion_checks_change_identities_and_keeps_binary_amounts_exact() -> None:
    _, time, _ = scheduled()
    good = time_document(time, scheduled_row(time, Fraction(1, 8)))
    assert time_document(time, scheduled_row(time, 0.125)) == good
    reason = run(good)["events"][-1]["reason"]
    assert reason["checks"][0]["violations"][0]["value"] == "1/8"
    reason["checks"][0]["violations"][0]["value"] = 0.125
    with pytest.raises(ValueError, match="without floating-point"):
        n.build_answers(good)

    request, row, _ = two_demand_capture(8, circuit_cut=True, outage=True)

    def event(change: dict[str, Any]) -> dict[str, Any]:
        return {
            "kind": "outage_start",
            "instant": 0,
            "position": 1,
            "element": {"links": "ab"},
            "cause": {
                "cause": {"failure": "cut", "effect": "down", "element": {"link": "ab"}},
                "interval": [0, 1],
            },
            "change": change,
        }

    circuit = {"link": {"link": "ab"}, "carrier": "P", "down": 1}
    valid = time_document(request, {**row, "events": [event({"circuits": [circuit]})]})
    assert run(valid)["events"][0]["change"]["circuits"] == [circuit]
    for change, message in (
        ({"circuits": [{**circuit, "link": {"link": "nowhere"}}]}, "unknown wire"),
        ({"circuits": [{**circuit, "carrier": "missing"}]}, "unknown physical"),
        ({"circuits": [{**circuit, "down": 5}]}, "installed count"),
        ({"down": {"nodes": ["A", "/A"]}}, "nodes must be distinct"),
    ):
        with pytest.raises(ValueError, match=message):
            time_document(request, {**row, "events": [event(change)]})


def test_diagonal_rejects_nonzero_loads_and_ordinary_delivery_needs_a_list() -> None:
    request, supplied = capacity(diagonal=True)
    (raw,) = supplied.studies
    a = np.array([[[10, 2], [4, 0]], [[10, 0], [0, 0]]], dtype=np.int64)
    with pytest.raises(ValueError, match="diagonal pair loads must be zero"):
        n.attach(
            request.model,
            request,
            replace(supplied, studies=(replace(raw, from_a=a, from_b=np.zeros_like(a)),)),
        )
    a[0, 1, 0] = 0
    assert case(
        project(request, replace(supplied, studies=(replace(raw, from_a=a, from_b=np.zeros_like(a)),)))
    )["pairs"][1]["loads"] == {
        "unavailable": "inapplicable",
    }
    missing = n.OutputUnavailable("inapplicable")
    assert raw.evidence is not None and raw.evidence[0] is not None and raw.evidence[0].rows is not None
    ordinary, diagonal = raw.evidence[0].rows
    delivery = replace(diagonal.result, edge_drops=missing, call_edge_drops=missing)
    valid = case(project(request, with_first(supplied, rows=(ordinary, replace(diagonal, result=delivery)))))
    assert (
        valid["pairs"][1]["result"]["edge_drops"]
        == valid["pairs"][1]["result"]["call_edge_drops"]
        == {
            "unavailable": "inapplicable",
        }
    )
    _, request, placement = static()
    doc = project(request, placement)
    case(doc)["readings"]["delivery.by_tunnel"] = {"values": [{"unavailable": "engine_preparation"}]}
    with pytest.raises(ValueError, match=r"delivery\.by_tunnel"):
        n.build_answers(doc)


def test_failed_gate_and_direct_export_share_explicit_diagnostics() -> None:
    model, request, supplied = static(base=True)
    (raw,) = supplied.studies
    assert raw.evidence is not None
    counts: dict[str, Any] = {}
    leaves = {key: value.copy() for key, value in raw.leaf_amounts.items()}
    for key in ("offered", "delivered", "lost_capacity", "lost_path", "excused"):
        col = getattr(raw, key).copy()
        col[0, :] = 0
        counts[key] = col
        leaves[key][0, :] = 0
    failed = replace(
        raw,
        **counts,
        leaf_amounts=leaves,
        status=("reaction", *raw.status[1:]),
        evidence=(None, *raw.evidence[1:]),
    )
    with pytest.raises(ValueError, match="case 0 failed without a forwarding failure"):
        n.attach(model, request, replace(supplied, studies=(failed,)))
    actual = n.ForwardingFailure("reaction", "solver diagnostic", True)
    checked = replace(failed, case_outputs=n.CaseOutputs(5, failures={0: actual}))
    with pytest.raises(n.BoundRefused) as err:
        n.attach(model, request, replace(supplied, studies=(checked,)))
    message = n.gate_refusal_reason(request.question, err.value)["message"]
    assert isinstance(message, str) and message.endswith("solver diagnostic")

    request, supplied = capacity()
    (raw,) = supplied.studies
    assert raw.evidence is not None
    conflict = replace(
        raw,
        status=("ok", "reaction"),
        case_outputs=n.CaseOutputs(
            2, failures={1: n.ForwardingFailure("loss_iteration", "iterations exhausted", True)}
        ),
        evidence=(raw.evidence[0], None),
        flow=np.array([[12], [0]], dtype=np.int64),
    )
    with pytest.raises(ValueError, match="case 1 has status 'reaction' and a loss_iteration failure"):
        project(request, replace(supplied, studies=(conflict,)))


def test_search_checks_probe_outcome_and_repeated_best_rows() -> None:
    request, supplied = scale_result()
    doc = project(request, supplied)
    row = case(doc)
    row["stop_reason"] = "resolution"
    units = row["totals"]["reference_request_units"]
    short = {"delivered_units": 0, "source_drop_units": units, "reference_shortfall_units": units}
    lost = {**row["totals"], **short, "delivery_ratio": 0, "feasible": False}
    row["history"][1].update(outcome="infeasible", totals=lost, failure=None)
    row["probe_rows"] = [{"index": 0, "rows": deepcopy(row["rows"])}]
    assert n.build_answers(doc) == doc
    bad = deepcopy(doc)
    case(bad)["scale"] = case(bad)["history"][0]["scale"] = -1
    answer(bad)["result"]["scale"] = -1
    with pytest.raises(ValueError):
        n.build_answers(bad)
    bad = deepcopy(doc)
    case(bad)["totals"]["feasible"] = case(bad)["history"][0]["totals"]["feasible"] = False
    with pytest.raises(ValueError, match="probe 0 is feasible but its totals say feasible=False"):
        n.build_answers(bad)
    bad = deepcopy(doc)
    case(bad)["probe_rows"][0]["rows"][0]["result"]["delivered_units"] = 0
    with pytest.raises(ValueError, match="disagree with the best placement"):
        n.build_answers(bad)


def test_output_coordinates_are_python_integers_and_controller_members_send_from_router() -> None:
    zero = np.zeros((1, 1, 2, 1), dtype=np.int64)
    for value in (False, 0.0):
        with pytest.raises(ValueError, match="Python integers"):
            n.OutputRow(cast(int, value), 0, n.MinCut(()))
        with pytest.raises(ValueError, match="Python integers"):
            n.OutputRow(0, cast(int, value), n.MinCut(()))
        with pytest.raises(ValueError, match="Python integers"):
            n.DenseOutput(zero, (0,), (0,), ((cast(int, value), 0),))
    assert n.OutputRow(0, 0, n.MinCut(())).position == 0
    model, request, supplied = static()
    assert supplied.evidence is not None
    evidence = supplied.evidence
    a, b = map(int, model.nodes.rows(["A", "B"]))

    def controller(sender: int) -> dict[str, Any]:
        value = n.ControllerTable(
            "D", (n.ProgrammedRouter("A", (n.MemberWeight(n.DirectedEdge(0, sender), 2),)),), None
        )
        return answer(project(request, replace(supplied, evidence=replace(evidence, controller=(value,)))))

    member = controller(a)["result"]["controller"][0]["programmed"][0]["members"][0]
    assert member == {"edge": {"link": "A-B", "from": "A"}, "weight": 2}
    with pytest.raises(ValueError, match="send from its router"):
        controller(b)


def test_detached_shared_metadata_case_identity_priorities_and_gate_breaks() -> None:
    model = e1_model(drawn=True, task=True)
    time = n.ask(model, "loss")
    attached = n.attach(model, time, n.Result(time.token, Fraction(1), (n.TimeStudy(e1_rows(time)),)))
    doc = n.project_answers(model, [attached], versions=SIM)
    for field in ("causes", "time_unit"):
        bad = deepcopy(doc)
        runs = answer(bad)["result"]["studies"][0]["runs"]
        if field == "causes":
            runs[2]["case"]["causes"] = []
        else:
            runs[2]["run"]["time_unit"] = "ms"
        with pytest.raises(ValueError, match="share its causes and consequences|share their metadata"):
            n.build_answers(bad)
    _, request, supplied = static()
    doc = project(request, supplied)
    case(doc, 1)["priorities"] = [{"priority": 0, "proven": False}]
    with pytest.raises(ValueError, match="priorities"):
        n.build_answers(doc)
    _, time, _ = scheduled()
    with pytest.raises(ValueError, match="above its nonnegative limit"):
        time_document(time, scheduled_row(time, 0, 1))
