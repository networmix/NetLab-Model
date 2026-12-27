"""Rows of a time result: their keys, their coverage and the demand they belong to."""

from copy import deepcopy
from fractions import Fraction
from hashlib import sha256
from typing import Any

import pytest
from test_time_attach import e1_model, e1_rows
from test_time_results import answer_document

import netlab_model as n


def test_downtime_preserves_priority_order_at_read_and_checks_it_at_attach() -> None:
    doc: dict[str, Any] = {
        "units": {"time": "ms"},
        "network": {
            "nodes": {"A": {}, "B": {}},
            "links": {"ab": {"ends": ["A", "B"], "capacity": 10}},
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths", "admission": "none"}}},
        "demands": {
            name: {"source": "A", "destination": "B", "rate": 1, "priority": priority}
            for name, priority in (("a", 1), ("z", 0))
        },
        "questions": {"q": {"type": "loss_over_time", "demands": "**", "horizon": 100}},
    }
    model = n.build_model(doc)
    request = n.ask(model, "q")
    assert model.demands.address(request.demands.rows) == ["z", "a"]
    raw = answer_document("ms", written_precision="1/1000")["time_runs"][0]
    raw["context"] = {
        "model": {
            "digest": n.view_digest(model),
            "document_digest": "sha256:" + sha256(n.write_model(model).encode()).hexdigest(),
        },
        "question": "q",
        "case": 0,
    }
    for field in ("delivery", "peak"):
        del raw[field]
    raw["events"] = []
    raw["loss"] = [
        {"leaf": {"demand": name, "expansion": 0}, "period": [0, 100], "volume": duration}
        for name, duration in (("z", 1), ("a", 2))
    ]
    raw["downtime"] = [
        {"demand": name, "period": [0, 100], "duration": duration} for name, duration in (("z", 1), ("a", 2))
    ]
    (detached,) = n.build_results({"time_runs": [raw]}).time_studies
    assert detached.value("downtime", 0) == (1, 2)
    assert n.attach(model, request, n.Result(request.token, Fraction(1), (detached,))).studies[0].value(
        "downtime",
        0,
    ) == (1, 2)
    raw["downtime"].reverse()
    (reversed_rows,) = n.build_results({"time_runs": [raw]}).time_studies
    assert reversed_rows.value("downtime", 0) == (2, 1)
    with pytest.raises(ValueError, match="request demand order"):
        n.attach(model, request, n.Result(request.token, Fraction(1), (reversed_rows,)))
    raw["downtime"].clear()
    raw["loss"].clear()
    (empty,) = n.build_results({"time_runs": [raw]}).time_studies
    with pytest.raises(ValueError, match="request demand order"):
        n.attach(model, request, n.Result(request.token, Fraction(1), (empty,)))


def test_time_rows_require_covered_totals_and_nonconflicting_bounds() -> None:
    valid = answer_document("ms")
    assert n.build_results(valid).time_studies[0].value("lost", 1) == 250
    for defect, message in (
        ("loss", "covered-period loss"),
        ("downtime", "Downtime exceeds"),
        ("delivery", "Overlapping delivery"),
    ):
        doc = deepcopy(valid)
        run = doc["time_runs"][0]
        if defect == "loss":
            run["loss"][0]["period"] = [0, 50]
            run["loss"].append({**run["loss"][0], "period": [50, 100], "volume": 0})
        elif defect == "downtime":
            run["downtime"][0]["duration"] = 101
        else:
            run["delivery"][1]["interval"] = [25, 100]
        with pytest.raises(n.Refused, match=message):
            n.build_results(doc)


def test_recovery_checks_event_link_and_installation_time() -> None:
    doc = answer_document("ms")
    (run,) = doc["time_runs"]
    run["events"][0]["element"] = {"link": "B-D"}
    run["events"].append(
        {"instant": 0, "position": 2, "element": {"link": "Y-Z"}, "kind": "failed", "batch": 1}
    )
    detection = {"kind": "detection", "node": "B", "link": "B-D", "start": 0, "end": 10, "event": 0}
    install = {"kind": "fib_update", "node": "A", "start": 10, "end": 50, "event": 0, "after": 0}
    change: dict[str, Any] = {
        "instant": 50,
        "node": "A",
        "event": 0,
        "step": 1,
        "routes": [{"destination": "D", "next_hops": []}],
    }
    run["recovery"] = {"initial": [], "steps": [detection, install], "changes": [change]}
    n.build_results(doc)
    for row in (detection, install, change):
        row["event"] = 1
    with pytest.raises(n.Refused, match="different link"):
        n.build_results(doc)
    for row in (detection, install, change):
        row["event"] = 0
    change["instant"] = 51
    with pytest.raises(n.Refused, match="ending at its instant"):
        n.build_results(doc)
    change["instant"] = 50
    for row in (detection, install, change):
        del row["event"]
        row["cause"] = "unknown"
    n.build_results(doc)


def test_convergence_range_uses_quiet_time_and_reports_unestablished_reason() -> None:
    doc = answer_document("ms")
    row = doc["time_runs"][0]
    row["run"]["quiet_time"] = 50
    assert n.build_results(doc).time_studies[0].value("convergence", 1) == 50
    row["run"]["quiet_time"] = 51
    with pytest.raises(n.Refused, match="quiet time"):
        n.build_results(doc)
    row["run"]["status"] = "deadline_exceeded"
    row["convergence"] = {}
    (study,) = n.build_results(doc).time_studies
    assert study.value("convergence", 1) is None
    assert study.runs[0].convergence["reason"] == "deadline_exceeded"


def test_occurrence_is_unique_across_cases_and_is_never_a_control() -> None:
    doc = answer_document("ms")
    first = doc["time_runs"][0]
    first["context"]["occurrence"] = 0
    for edits in ({"control": False}, {"case": 2}):
        twin = deepcopy(first)
        twin["context"].update(edits)
        with pytest.raises(n.Refused, match="Duplicate.*occurrence"):
            n.build_results({"time_runs": [first, twin]})
    sampled_control = deepcopy(first)
    sampled_control["context"]["control"] = True
    with pytest.raises(n.Refused, match="occurrence cannot be an undrawn control"):
        n.build_results({"time_runs": [sampled_control]})
    second = {**first["context"], "case": 2, "occurrence": 1}
    control: dict[str, Any] = {"context": {**first["context"], "control": True}}
    del control["context"]["occurrence"]
    runs: list[dict[str, Any]] = [first, {**first, "context": second}, {**first, **control}]
    (study,) = n.build_results({"time_runs": runs}).time_studies
    assert study.value("lost", 1, occurrence=0) == 250
    assert study.value("lost", 2, occurrence=1) == 250
    assert study.value("lost", 1, control=True) == 250


def test_capture_checks_model_offers_and_stop_reason() -> None:
    doc = answer_document("ms")
    row = doc["time_runs"][0]
    row["run"]["requested_tables"] = [0]
    row["tables_at"] = [{"instant": 0, "table": "recorded"}]
    recorded: dict[str, Any] = {
        "model": {"digest": row["context"]["model"]["digest"]},
        "forwarding": [{"node": "A", "domain": "net", "destination": "D", "next_hops": [{"link": "A-C"}]}],
    }
    doc["results"] = {"recorded": recorded}
    with pytest.raises(n.Refused, match="capture quantum and source offers"):
        n.build_results(doc)
    recorded["offers"] = {
        "q": 0,
        "rows": [{"demand": "d", "expansion": 0, "sources": [{"node": "A", "units": 10}]}],
    }
    with pytest.raises(n.Refused, match="positive capture quantum"):
        n.build_results(doc)
    recorded["offers"] = {**recorded["offers"], "q": "1"}
    assert n.build_results(doc).time_runs[0].tables_at == ({"instant": 0, "table": "recorded"},)
    recorded["model"]["digest"] = "sha256:" + "f" * 64
    with pytest.raises(n.Refused, match="different model"):
        n.build_results(doc)
    row["run"].update(status="budget_exceeded", covered=[0, 0], requested_tables=[50])
    for key in ("peak", "delivery"):
        del row[key]
    row.update(convergence={}, loss=[], downtime=[], events=[], tables_at=[{"instant": 50, "reason": "loop"}])
    with pytest.raises(n.Refused, match="stop reason"):
        n.build_results(doc)
    row["tables_at"][0]["reason"] = "budget_exceeded"
    assert n.build_results(doc).time_runs[0].tables_at == ({"instant": 50, "reason": "budget_exceeded"},)


def test_events_require_a_change_inside_coverage_and_allow_terminal_reports() -> None:
    doc = answer_document("ms")
    row = doc["time_runs"][0]
    event = row["events"][0]
    event["instant"] = 100
    with pytest.raises(n.Refused, match="Only terminal"):
        n.build_results(doc)
    event["instant"] = 0
    change = event.pop("change")
    with pytest.raises(n.Refused, match="effective case change"):
        n.build_results(doc)
    event["change"] = change
    row["events"].extend(
        [
            {"instant": 0, "position": 2, "kind": "failed", "element": {"links": "C-D"}, "batch": 1},
            {"instant": 100, "position": 1, "kind": "task_still_running", "element": "upgrade/B"},
        ]
    )
    result = n.build_results(doc).time_runs[0]
    assert result.events[1]["batch"] == 1
    assert result.events[-1]["instant"] == 100
    assert "change" not in result.events[-1]


def test_documented_time_handoff_accepts_a_typed_solver_result() -> None:
    model = e1_model()
    request = n.ask(model, "loss")
    result = n.Result(request.token, Fraction(1), (n.TimeStudy(e1_rows(request)),))
    assert n.attach(model, request, result).studies[0].value("lost", 1) == Fraction(1, 4)
