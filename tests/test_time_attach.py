"""Contract between a time solver and the module, without a simulator."""

import json
import re
from dataclasses import replace
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest
from test_time_results import answer_document, not_started

import netlab_model as n


def e1_model(*, drawn: bool = False, task: bool = False) -> n.Model:
    settings: dict[str, Any] = {
        "type": "loss_over_time",
        "demands": "d",
        "horizon": 0.1,
        "failures": ["cut-bd"],
    }
    doc: dict[str, Any] = {
        "network": {
            "nodes": {node: {"detection_time": 0, "fib_update_time": 0.05} for node in "ABCD"},
            "links": {f"{a}-{b}": {"ends": [a, b], "capacity": 11} for a, b in ("AB", "AC", "BD", "CD")},
        },
        "demands": {"d": {"source": "A", "destination": "D", "rate": 10}},
        "domains": {
            "net": {
                "nodes": "**",
                "spf_delay": 0,
                "forwarding": {"routing": "shortest_paths", "admission": "none"},
                "drain": {"hard": "exclude"},
            }
        },
        "failures": {"cut-bd": {"links": "B-D"}},
        "questions": {"loss": settings},
    }
    if drawn:
        doc["network"]["links"]["B-D"].update(
            time_to_failure={"mean": 100, "distribution": "constant"},
            time_to_repair={"mean": 10},
        )
        settings.update(random_failures={"links": "B-D"}, seed=3, iterations=2)
    if task:
        doc["maintenance"] = {"x": {"select": {"links": "B-D"}, "phases": [{"drain": "hard"}], "duration": 1}}
        settings["maintenance"] = {"x": {"any": 1}}
    return n.build_model(doc)


def e1_rows(request: n.Request, row: dict[str, Any] | None = None) -> tuple[n.TimeRunResult, ...]:
    supplied = (
        answer_document("s", written_horizon="1/10", written_precision="1/1000")["time_runs"][0]
        if row is None
        else row
    )
    result: list[n.TimeRunResult] = []
    digest = "sha256:" + sha256(n.write_model(request.model).encode()).hexdigest()
    for planned in request.studies[0].time_runs:
        context: dict[str, Any] = {
            "model": {"digest": n.view_digest(request.model), "document_digest": digest},
            "question": request.question,
            "study": "cut-bd",
            "case": planned.case,
        }
        if planned.control:
            context["control"] = True
        if planned.occurrence is not None:
            context["occurrence"] = planned.occurrence
        if request.states[0].tasks:
            context["task"] = request.states[0].tasks[0]
        # A result file leaves out the end of an unfinished plan.
        tasks = [{k: v for k, v in entry.items() if v is not None} for entry in not_started(request)]
        events = [{**event, "cause": {"kind": "case", "failure": "cut-bd"}} for event in supplied["events"]]
        row = {**supplied, "context": context, "tasks": tasks, "events": events}
        if planned.control:
            row.update(
                events=[],
                loss=[{"period": [0, "1/10"], "leaf": {"demand": "d", "expansion": 0}, "volume": 0}],
                downtime=[{"period": [0, "1/10"], "demand": "d", "duration": 0}],
                convergence={"stable_from": 0},
                peak={"utilization": "5/11", "start": 0, "directions": [{"link": "A-C", "from": "A"}]},
            )
            del row["delivery"]
        (run,) = n.build_results({"time_runs": [row]}).time_runs
        result.append(run)
    return tuple(result)


def test_a_time_request_and_its_runs_are_read_only_on_their_model() -> None:
    model = e1_model()
    request = n.ask(model, "loss")
    result = n.Result(request.token, Fraction(1), (n.TimeStudy(e1_rows(request)),))
    answer = n.attach(model, request, result)
    # The other model adds a task, so its document, and so its identity, differs.
    foreign = n.ask(e1_model(task=True), "loss")
    assert foreign.time is not None
    mixed = (
        (replace(request, time=foreign.time), "the time request"),
        (replace(request, network=foreign.network), "the network"),
        (
            replace(request, studies=(replace(request.studies[0], time_runs=foreign.studies[0].time_runs),)),
            "study 0 ('cut-bd') run 0",
        ),
    )
    # Both are refused before a run's rows are read.
    unread = AssertionError("a run's rows were read")
    for swapped, what in mixed:
        message = f"^question 'loss': {re.escape(what)} comes from another model; ask this model for it$"
        with (
            patch("netlab_model._placement.check_time_input", side_effect=unread),
            patch("netlab_model._answers.check_time_input", side_effect=unread),
        ):
            with pytest.raises(ValueError, match=message):
                n.attach(model, swapped, result)
            with pytest.raises(ValueError, match=message):
                n.project_answers(model, [replace(answer, request=swapped)], versions={"netlab-sim": "sim"})


def test_typed_time_result_attaches_on_the_ordinary_result_boundary(tmp_path: Path) -> None:
    model = e1_model()
    request = n.ask(model, "loss")
    rows = e1_rows(request)
    answer = n.attach(model, request, n.Result(request.token, Fraction(1), (n.TimeStudy(rows),)))
    (attached,) = answer.studies
    assert attached.value("lost", 1) == Fraction(1, 4)
    assert attached.value("downtime", 1) == (Fraction(1, 20),)
    assert attached.value("peak", 1) == Fraction(10, 11)
    assert attached.value("stable_from", 1) == Fraction(1, 20)
    assert attached.runs[1].peak == {
        "utilization": Fraction(10, 11),
        "start": Fraction(1, 20),
        "directions": ({"link": "A-C", "from": "A"}, {"link": "C-D", "from": "C"}),
    }
    path = tmp_path / "answer.yaml"
    path.write_text(json.dumps({"time_runs": [run.record() for run in rows]}, default=dict))
    assert n.read_results(path).time_studies == answer.studies

    control_row, case_row = rows
    revised = replace(
        case_row,
        run={**case_row.run, "requested_tables": (0.06,)},
        tables_at=({"instant": 0.06, "table": "after"},),
    )
    captures: dict[str, n.RecordValue] = {
        "after": {
            "model": {"digest": n.view_digest(model), "producer": "fixture", "captured_at": 0.06},
            "case": {"down": [{"links": "B-D"}]},
            "forwarding": [
                {"node": "A", "domain": "net", "destination": "D", "next_hops": [{"link": "A-C"}]},
                {"node": "C", "domain": "net", "destination": "D", "next_hops": [{"link": "C-D"}]},
                {"node": "D", "domain": "net", "destination": "D", "action": "receive"},
            ],
            "offers": {
                "q": 1,
                "rows": [{"demand": "d", "expansion": 0, "sources": [{"node": "A", "units": 10}]}],
            },
        }
    }
    payload = n.TimeStudy((control_row, revised), records=captures)
    with_capture = n.attach(model, request, n.Result(request.token, Fraction(1), (payload,))).studies[0]
    detached = n.build_results(
        {"time_runs": [run.record() for run in with_capture.runs], "results": with_capture.records}
    )
    assert detached.time_studies == (with_capture,)
    assert with_capture.runs[1].tables_at == ({"instant": 0.06, "table": "after"},)
    with pytest.raises(ValueError, match="capture quantum"):
        n.attach(model, request, n.Result(request.token, Fraction(2), (payload,)))

    drawn = e1_model(drawn=True, task=True)
    sampled = n.ask(drawn, "loss")
    control, first, second = e1_rows(sampled)
    reading = n.attach(
        drawn, sampled, n.Result(sampled.token, Fraction(1), (n.TimeStudy((control, first, second)),))
    ).studies[0]
    assert reading.value("lost", 0, control=True) == 0
    assert reading.value("lost", 1, occurrence=0) == reading.value("lost", 1, occurrence=1) == Fraction(1, 4)
    with pytest.raises(n.Refused, match="give its occurrence"):
        reading.value("lost", 1)
    wrong_task = replace(second, context={**second.context, "task": ("y", "links", "B-D")})
    wrong_context = replace(
        second,
        context={
            **second.context,
            "model": {"digest": "sha256:" + "0" * 64, "document_digest": "sha256:" + "0" * 64},
        },
    )
    for token, runs, reason in [
        (object(), (control, first, second), "another request"),
        (sampled.token, (control, first, wrong_task), "context"),
        (sampled.token, (control, first, wrong_context), "context"),
        (sampled.token, (control, first, first), "Duplicate"),
        (sampled.token, (control, first), "Missing"),
    ]:
        with pytest.raises(ValueError, match=reason):
            n.attach(
                drawn,
                sampled,
                n.Result(token, Fraction(1), (n.TimeStudy(cast(tuple[n.TimeRunResult, ...], runs)),)),
            )


def test_attach_refuses_delivery_with_a_different_constant_offer() -> None:
    model = e1_model()
    request = n.ask(model, "loss")
    *other_runs, run = e1_rows(request)
    assert run.delivery is not None
    changed: list[dict[str, n.RecordValue]] = []
    for row in run.delivery:
        offered, delivered = row["offered"], row["delivered"]
        assert isinstance(offered, int) and isinstance(delivered, int)
        changed.append({**row, "offered": offered + 1, "delivered": delivered + 1})
    supplied = n.Result(
        request.token, Fraction(1), (n.TimeStudy((*other_runs, replace(run, delivery=tuple(changed)))),)
    )
    with pytest.raises(ValueError, match="the run offers and excuses 11 of demand 'd'"):
        n.attach(model, request, supplied)


def test_recovery_refuses_two_routes_to_one_destination() -> None:
    document = answer_document("s", written_horizon="1/10", written_precision="1/1000")
    route = {"destination": "D", "next_hops": [{"link": "A-B", "weight": 1}]}
    row = document["time_runs"][0]
    row["recovery"] = {"initial": [{"node": "A", "routes": [route]}], "steps": [], "changes": []}
    n.build_results(document)
    row["recovery"]["initial"][0]["routes"].append({"destination": "D", "next_hops": []})
    with pytest.raises(n.Refused, match="Duplicate recovery route"):
        n.build_results(document)
