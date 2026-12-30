"""A time producer gets document errors when it attaches a result."""

import json
from copy import deepcopy
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any, cast

import pytest
from test_timed_capture import diamond, healthy_result

import netlab_model as n
from netlab_model._answers_schema import AnswerError, Invalid, answer_field

VERSIONS = {"netlab-sim": "test-sim"}
RUN = "/answers/0/result/studies/0/runs/0"


def test_evidence_reason_and_location_are_separate():
    path = ("answers", 0, "a/b")
    for reason in (AnswerError("answers: verbatim"), ValueError("answers: verbatim")):
        with pytest.raises(Invalid) as caught, answer_field(path):
            raise reason
        assert caught.value.path == path
        assert caught.value.message == "answers: verbatim"
        assert str(caught.value) == "answers /answers/0/a~1b: answers: verbatim"


def test_recorded_intervals_and_quanta_can_hold_long_ratios():
    from netlab_model._answers import _interval  # pyright: ignore[reportPrivateUsage]
    from netlab_model._answers_schema import amount
    from netlab_model._time_results import capture_quantum

    denominator = 10**6000 + 1
    value = Fraction(denominator - 1, denominator)
    written = n.fraction_text(value)
    assert _interval((0, written)) == (0, value)
    assert amount(written) == value
    assert capture_quantum({"q": written}) == value


def _attach(request: n.Request, row: dict[str, Any]) -> n.Answer[n.TimeStudy]:
    return n.attach(
        request.model,
        request,
        n.Result(request.token, Fraction(1), (n.TimeStudy((n.TimeRunResult(**row),)),)),
    )


def _read(request: n.Request, row: dict[str, Any], path: Path) -> dict[str, Any]:
    document = n.project_answers(request.model, [_attach(request, row)], versions=VERSIONS)
    path.write_text(json.dumps(document), encoding="utf-8")
    restored = n.read_answers(path)
    assert restored == document
    return restored["answers"][0]["result"]["studies"][0]["runs"][0]


def _stop(row: dict[str, Any], reason: object) -> None:
    row["run"].update(covered=[0, 0], status="gate_refused", reason=reason, requested_tables=[0])
    row.update(
        loss=[],
        downtime=[],
        events=[],
        peak=None,
        convergence={},
        tables_at=[{"instant": 0, "reason": reason}],
    )
    del row["delivery"]


def _gated_request() -> n.Request:
    doc, _, _ = diamond()
    doc["domains"]["net"]["drain"] = {"hard": "exclude"}
    doc["maintenance"] = {
        "upgrade": {
            "select": {"nodes": "B"},
            "phases": [{"drain": "hard"}],
            "duration": 1,
            "gate": ["operating"],
        }
    }
    doc["failures"]["cuts"] = {"links": ["A-B", "A-C"], "any": 1}
    doc["questions"]["operating"] = {
        "questions": {
            "loss": {"type": "placement", "demands": "d", "max_loss": 0, "failures": "cuts"},
            "load": {"type": "placement", "demands": "d", "max_utilization": 0.6, "failures": "cuts"},
        }
    }
    doc["questions"]["q"]["maintenance"] = ["upgrade"]
    return n.ask(n.build_model(doc), "q")


@pytest.mark.parametrize(
    ("slot", "bad", "field"),
    [
        ("event", {"kind": "outage_started"}, "events/0/kind"),
        ("event", {"kind": "outage_ended"}, "events/0/kind"),
        ("event", {"kind": "mitigated"}, "events/0/kind"),
        ("event", {"kind": "mitigation_released"}, "events/0/kind"),
        ("event", {"element": ("upgrade", "nodes", "B")}, "events/0/element"),
        ("event", {"change": {"hard": {"nodes": ("B",)}}}, "events/0/change/hard"),
        (
            "event",
            {"change": {"drained": {"hard": {"nodes": ["unknown"]}}}},
            "events/0/change/drained/hard/nodes/0",
        ),
        (
            "event",
            {"change": {"drained": {"metric": [{"link": "A-B", "from": "B", "value": 101}]}}},
            "events/0/change/drained/metric",
        ),
        (
            "event",
            {"change": {"drained": {"prefix_metric": {"unknown": 100}}}},
            "events/0/change/drained/prefix_metric",
        ),
        (
            "event",
            {"change": {"drained": {"last_resort": {"nodes": ["B"]}}}},
            "events/0/change/drained/last_resort",
        ),
        (
            "event",
            {"cause": {"cause": {"failure": "cut"}, "interval": [0, 1]}},
            "events/0/cause/cause/effect",
        ),
        (
            "run",
            {"questions": ("gate/check",), "cases": ("case-1",), "reason": "unproved"},
            "run/reason/kind",
        ),
        (
            "run",
            {
                "kind": "gate",
                "checks": [
                    {
                        "kind": "gate_refused",
                        "at": 0,
                        "q": 1,
                        "message": "forwarding failed",
                        "cases": cast(list[object], []),
                    }
                ],
            },
            "run/reason/checks/0/question",
        ),
        (
            "run",
            {
                "kind": "gate",
                "checks": [
                    {
                        "kind": "gate_refused",
                        "question": "gate/check",
                        "at": 0,
                        "q": 1,
                        "message": "forwarding failed",
                        "cases": ["case-1"],
                    }
                ],
            },
            "run/reason/checks/0/cases/0",
        ),
        ("run", {"kind": "gate", "checks": []}, "run/reason/checks"),
        ("run", {"kind": "gate", "checks": 1}, "run/reason/checks"),
        ("run", "unproved", "run/reason"),
        ("convergence", {"kind": "other"}, "convergence/reason/kind"),
        ("event_reason", {"kind": "other"}, "events/0/reason/kind"),
        ("capture", {"kind": "other"}, "tables_at/0/reason/kind"),
    ],
)
def test_attachment_and_projection_report_the_same_time_field(slot: str, bad: Any, field: str) -> None:
    _, request, row = diamond()
    if slot in {"run", "convergence"}:
        request = _gated_request()
        row = healthy_result(request)
        _stop(
            row,
            {
                "kind": "gate",
                "checks": [
                    {
                        "kind": "gate_refused",
                        "question": "operating/load",
                        "at": 0,
                        "message": "forwarding failed",
                        "q": 1,
                        "cases": cast(list[object], []),
                    },
                ],
            },
        )
    elif slot == "capture":
        # At a covered instant this is a replay diagnostic, not the run's stop reason.
        row["run"]["requested_tables"] = [0]
        capture: dict[str, Any] = {"instant": 0, "reason": "loop"}
        row["tables_at"] = [capture]
    good = deepcopy(row)
    if slot == "event":
        row["events"][0].update(bad)
    elif slot == "event_reason":
        row["events"][0]["reason"] = bad
    elif slot == "capture":
        row["tables_at"][0]["reason"] = bad
    else:
        row[slot]["reason"] = bad
        if slot == "run":
            row["tables_at"][0]["reason"] = bad

    with pytest.raises(ValueError) as attached:
        _attach(request, row)
    assert str(attached.value).startswith(f"answers {RUN}/{field}:")

    control = _attach(request, good)
    n.project_answers(request.model, [control], versions=VERSIONS)
    # A caller can manufacture an Answer via dataclasses.replace. Export must still check it.
    runs = (n.TimeRunResult(**row),)
    invalid = replace(control, studies=(replace(control.studies[0], runs=runs),))
    with pytest.raises(ValueError) as exported:
        n.project_answers(request.model, [invalid], versions=VERSIONS)
    assert str(exported.value) == str(attached.value)


def test_outage_and_health_vocabulary_preserves_events_and_measurements(tmp_path: Path) -> None:
    doc, _, _ = diamond()
    doc["units"]["time"] = "ms"
    doc["questions"]["q"].update(horizon=100, outages=[{"failures": "cut", "start": 20, "end": 90}])
    request = n.ask(n.build_model(doc), "q")
    row = healthy_result(request)
    row["run"].update(covered=[0, 100], horizon=100, time_unit="ms")
    row.update(
        loss=[{"period": [0, 100], "leaf": {"demand": "d", "expansion": 0}, "volume": 250}],
        downtime=[{"period": [0, 100], "demand": "d", "duration": 50}],
        peak={
            "utilization": "10/11",
            "start": 70,
            "directions": [{"link": "A-C", "from": "A"}, {"link": "C-D", "from": "C"}],
        },
        convergence={"stable_from": 70, "last_fib_update": 70},
    )
    del row["delivery"]
    element = {"link": "B-D"}
    cause = {"failure": "cut", "effect": "down", "element": element}
    outage = {"cause": cause, "interval": [20, 90]}
    row["events"] = [
        {
            "instant": 20,
            "position": 1,
            "element": element,
            "kind": "outage_start",
            "cause": outage,
            "change": {"down": {"links": ["B-D"]}},
        },
        {
            "instant": 90,
            "position": 1,
            "element": element,
            "kind": "outage_end",
            "cause": outage,
            "change": {"down": {}},
        },
    ]
    got = _read(request, row, tmp_path / "outage.json")
    assert got["events"] == [
        {**row["events"][0], "change": {"down": {"nodes": [], "links": [element], "edges": []}}},
        {**row["events"][1], "change": {"down": {"nodes": [], "links": [], "edges": []}}},
    ]
    assert got["loss"] == row["loss"] and got["downtime"] == row["downtime"]
    assert got["peak"] == row["peak"] and got["convergence"] == row["convergence"]

    # A watched drop stays in the case after the policy drains the link. The release lifts only the drain.
    doc["failures"]["cut"]["effect"] = "drop"
    cause["effect"] = "drop"
    doc["health"] = {
        "watch": {
            "links": "B-D",
            "require": {"min_passing": "100%"},
            "for": 50,
            "phases": [{"drain": "hard"}],
        }
    }
    doc["domains"]["net"]["drain"] = {"hard": "exclude"}
    request = n.ask(n.build_model(doc), "q")
    row["context"] = healthy_result(request)["context"]
    group = {"group": ["watch", "links", "B-D"]}
    row["health"] = [{"group": group["group"], "broken": [[20, 90]], "drained": [[70, 90, 0]]}]
    row["events"][0]["change"] = {"drop": {"links": ["B-D"]}}
    del row["events"][1]["change"]
    row["events"][1]["position"] = 3
    row["events"][1]["batch"] = 2
    events: list[dict[str, Any]] = [
        {
            "instant": 20,
            "position": 2,
            "element": group,
            "kind": "health_broken",
            "cause": "watch",
            "breaches": [{"bound": "min_passing", "index": 0, "value": 0, "limit": 1}],
        },
        {
            "instant": 70,
            "position": 1,
            "element": group,
            "kind": "health_phase",
            "work_effect": "network",
            "cause": "watch",
            "phase": 0,
            "change": {"drained": {"hard": {"links": ["B-D"]}}},
        },
        {
            "instant": 90,
            "position": 1,
            "element": group,
            "kind": "health_restored",
            "cause": "watch",
        },
        {
            "instant": 90,
            "position": 2,
            "element": group,
            "kind": "health_end",
            "work_effect": "network",
            "cause": "watch",
            "change": {"drop": {}, "drained": {"hard": {}}},
        },
    ]
    row["events"][1:1] = events
    got = _read(request, row, tmp_path / "health.json")
    assert got["loss"] == row["loss"] and got["downtime"] == row["downtime"]
    empty: dict[str, list[str]] = {"nodes": [], "links": [], "edges": []}
    assert got["events"][1:] == [
        row["events"][1],
        {**row["events"][2], "change": {"drained": {"hard": {"nodes": [], "links": [element], "edges": []}}}},
        row["events"][3],
        {**row["events"][4], "change": {"drop": empty, "drained": {"hard": empty}}},
        row["events"][5],
    ]
    assert got["health"] == row["health"]


@pytest.mark.parametrize("mode", ["hard", "soft"])
def test_tagged_task_and_effective_drain(mode: str, tmp_path: Path) -> None:
    doc, _, _ = diamond()
    doc["network"]["nodes"]["E"] = {"detection_time": 0}
    for wire in ("A-E", "E-D"):
        doc["network"]["links"][wire] = {"ends": wire.split("-"), "capacity": 11}
    doc["maintenance"] = {"upgrade": {"select": {"nodes": "B"}, "phases": [{"drain": mode}], "duration": 60}}
    doc["domains"]["net"]["drain"] = {"hard": "exclude", "soft": {"metric": 100}}
    question = doc["questions"]["q"]
    del question["outages"]
    question.update(horizon=200, maintenance=["upgrade"])
    doc["units"]["time"] = "ms"
    request = n.ask(n.build_model(doc), "q")
    row = healthy_result(request)
    row["run"].update(covered=[0, 200], horizon=200, time_unit="ms")
    row.update(
        loss=[{"period": [0, 200], "leaf": {"demand": "d", "expansion": 0}, "volume": 0}],
        downtime=[{"period": [0, 200], "demand": "d", "duration": 0}],
        peak=None,
        convergence={"stable_from": 60},
    )
    del row["delivery"]
    element = {"task": ["upgrade", "nodes", "B"]}
    row["events"] = [
        {
            "instant": instant,
            "position": 1,
            "element": element,
            "kind": kind,
            "work_effect": "network",
            "cause": "upgrade",
            "change": {"drained": {mode: {"nodes": ["B"]} if instant == 0 else {}}},
        }
        for instant, kind in ((0, "task_start"), (60, "task_end"))
    ]
    row["tasks"] = [{"plan": "upgrade", "done": 1, "not_started": 0, "not_finished": 0, "end": 60}]
    got = _read(request, row, tmp_path / "drain.json")
    empty: dict[str, list[str]] = {"nodes": [], "links": [], "edges": []}
    assert got["events"] == [
        {**row["events"][0], "change": {"drained": {mode: {**empty, "nodes": ["B"]}}}},
        {**row["events"][1], "change": {"drained": {mode: empty}}},
    ]
    assert request.time is not None
    (task,) = request.time.maintenance[0].tasks
    resolved = n.TimeCaseResolver(request.model).resolve((), tasks=((task, 0),)).drains
    if mode == "soft":
        assert [
            (request.model.links.addresses[wire], request.model.nodes.addresses[sender], metric)
            for wire, sender, metric in resolved.metric
        ] == [("A-B", "B", 101), ("B-D", "B", 101)]
        assert [(request.model.nodes.addresses[node], value) for node, value in resolved.prefix_metric] == [
            ("B", 100)
        ]
    else:
        assert [request.model.nodes.addresses[node] for node in resolved.exclude.nodes] == ["B"]
    assert got["loss"] == row["loss"] and got["downtime"] == row["downtime"]


@pytest.mark.parametrize("stop", [False, True])
def test_each_blocking_gate_question_keeps_its_typed_evidence(stop: bool, tmp_path: Path) -> None:
    request = _gated_request()
    row = healthy_result(request)
    checks: n.GateResult = (
        {
            "question": "operating/loss",
            "at": 0,
            "violations": [
                {
                    "state": [],
                    "study": "cuts",
                    "case": 2,
                    "bound": "max_loss",
                    "value": 2,
                    "limit": 0,
                }
            ],
        },
        {
            "kind": "gate_refused",
            "question": "operating/load",
            "at": 0,
            "q": "1/2",
            "message": "forwarding failed",
            "cases": [{"state": [], "study": "cuts", "case": 1}],
        },
    )
    reason = n.gate_reason(checks)
    expected = {"kind": "gate", "checks": list(checks)}
    if stop:
        _stop(row, reason)
    else:
        row["events"] = [
            *row["events"],
            {
                "instant": 0,
                "position": 2,
                "kind": "task_wait",
                "element": {"task": ["upgrade", "nodes", "B"]},
                "cause": "upgrade",
                "reason": reason,
            },
        ]
    got = _read(request, row, tmp_path / "gate.json")
    if stop:
        assert got["run"]["covered"] == [0, 0]
        assert got["run"]["reason"] == expected
        assert got["convergence"] == {"stable_from": None, "reason": expected}
        assert got["tables_at"] == [{"instant": 0, "status": "not_captured", "reason": expected}]
        assert got["events"] == got["loss"] == got["downtime"] == []
        assert "peak" not in got and "delivery" not in got
    else:
        assert got["events"][1] == {**row["events"][1], "reason": expected}


@pytest.mark.parametrize("bad_element", ["other_task", "node"])
def test_expanded_task_target_keeps_the_wire_and_optional_direction(tmp_path: Path, bad_element: str) -> None:
    doc, _, _ = diamond()
    doc["units"]["time"] = "ms"
    links = doc["network"]["links"]
    del links["A-B"], links["A-C"]
    links["fan"] = {"ends": ["A", ["B", "C"]], "capacity": 11}
    doc["domains"]["net"]["drain"] = {"hard": "exclude"}
    doc["maintenance"] = {
        name: {"select": select, "phases": [{"drain": "hard"}], "duration": 30}
        for name, select in (("whole", {"links": "fan"}), ("send", {"links": "fan", "from": "A"}))
    }
    question = doc["questions"]["q"]
    del question["outages"]
    question.update(horizon=100, maintenance={"whole": {"any": 1}, "send": {"any": 1}})
    model = n.build_model(doc)
    request = n.ask(model, "q")
    studies: list[n.TimeStudy] = []
    for study in request.studies:
        (identity,) = request.states[study.state].tasks
        row = healthy_result(request)
        row["context"]["task"] = identity
        row["run"].update(covered=[0, 100], horizon=100, time_unit="ms")
        row.update(
            loss=[{"period": [0, 100], "leaf": {"demand": "d", "expansion": 0}, "volume": 0}],
            downtime=[{"period": [0, 100], "demand": "d", "duration": 0}],
            peak=None,
            convergence={"stable_from": 30},
        )
        del row["delivery"]
        plan, kind, target = identity[:3]
        assert kind == "links"
        field = "links" if plan == "whole" else "edges"
        row["events"] = [
            {
                "instant": instant,
                "position": 1,
                "element": {"task": identity},
                "kind": event,
                "work_effect": "network",
                "change": {"drained": {"hard": {field: targets}}},
            }
            for instant, event, targets in ((0, "task_start", [target]), (30, "task_end", []))
        ]
        row["tasks"] = [{"plan": plan, "done": 1, "not_started": 0, "not_finished": 0, "end": 30}]
        studies.append(n.TimeStudy((n.TimeRunResult(**row),)))
    result = n.Result(request.token, Fraction(1), tuple(studies))
    whole_index = next(
        i
        for i, study in enumerate(studies)
        if cast(tuple[str, ...], study.runs[0].context["task"])[0] == "whole"
    )
    whole = studies[whole_index]
    (run,) = whole.runs
    for target in ("fan", {"link": "fan"}):
        event = {**run.events[0], "element": {"task": ("whole", "links", target)}}
        invalid = replace(whole, runs=(replace(run, events=(event, *run.events[1:])),))
        bad = replace(result, studies=(*studies[:whole_index], invalid, *studies[whole_index + 1 :]))
        with pytest.raises(ValueError, match=r"/events/0/element/task:"):
            n.attach(model, request, bad)
    # The next whole-wire study belongs to A–C. A–B cannot use its task, or a bare node.
    other = studies[whole_index + 1].runs[0]
    event = other.events[0] if bad_element == "other_task" else {**run.events[0], "element": {"node": "B"}}
    invalid = replace(whole, runs=(replace(run, events=(event, *run.events[1:])),))
    bad = replace(result, studies=(*studies[:whole_index], invalid, *studies[whole_index + 1 :]))
    with pytest.raises(ValueError, match=r"/events/0/element/task:"):
        n.attach(model, request, bad)
    output = n.project_answers(model, [n.attach(model, request, result)], versions=VERSIONS)
    path = tmp_path / "fan.json"
    path.write_text(json.dumps(output), encoding="utf-8")
    restored = n.read_answers(path)
    runs = [study["runs"][0] for study in restored["answers"][0]["result"]["studies"]]
    wire_b, wire_c = ({"link": "fan", "ends": ["A", node]} for node in ("B", "C"))
    edge_b, edge_c = ({"link": "fan", "from": "A", "to": node} for node in ("B", "C"))
    assert [row["context"]["task"] for row in runs] == [
        ["send", "links", edge_b],
        ["send", "links", edge_c],
        ["whole", "links", wire_b],
        ["whole", "links", wire_c],
    ]
    for row in runs:
        assert [event["element"] for event in row["events"]] == [{"task": row["context"]["task"]}] * 2
        assert row["loss"][0]["volume"] == row["downtime"][0]["duration"] == 0


@pytest.mark.parametrize(
    ("section", "field", "new"),
    [
        ("run", "time_unit", "ms"),
        ("run", "horizon", 1),
        ("run", "precision", Fraction(1, 8)),
        ("run", "rate_unit", "Mb/s"),
        ("context", "question", "wrong"),
    ],
)
def test_bound_metadata_has_one_field_path(section: str, field: str, new: n.RecordValue) -> None:
    _, request, row = diamond()
    row["run"].update(covered=[0, 0], status="budget_exceeded")
    row.update(loss=[], downtime=[], events=[], peak=None, convergence={})
    del row["delivery"]
    good = _attach(request, row)
    (study,) = good.studies
    (run,) = study.runs
    modified = replace(run, **{section: {**getattr(run, section), field: new}})
    revised = replace(study, runs=(modified,))
    with pytest.raises(ValueError) as attached:
        n.attach(request.model, request, n.Result(request.token, Fraction(1), (revised,)))
    with pytest.raises(ValueError) as exported:
        n.project_answers(request.model, [replace(good, studies=(revised,))], versions=VERSIONS)
    assert str(attached.value).startswith(f"answers {RUN}/{section}/{field}:")
    assert str(attached.value) == str(exported.value)


@pytest.mark.parametrize(
    ("problem", "where"),
    [
        ("missing", "reason"),
        ("label", "reason"),
        ("question", "reason/checks/0/question"),
        ("study", "reason/checks/0/violations/0/study"),
        ("case", "reason/checks/0/violations/0/case"),
    ],
)
def test_wait_refuses_missing_or_impossible_cause(problem: str, where: str) -> None:
    request = _gated_request()
    row = healthy_result(request)
    violation: dict[str, Any] = {
        "state": [],
        "study": "cuts",
        "case": 2,
        "bound": "max_loss",
        "value": 2,
        "limit": 0,
    }
    check: dict[str, Any] = {"question": "operating/loss", "at": 0, "violations": [violation]}
    event: dict[str, Any] = {
        "instant": 0,
        "position": 2,
        "kind": "task_wait",
        "element": {"task": ["upgrade", "nodes", "B"]},
        "reason": {"kind": "gate", "checks": [check]},
    }
    row["events"].append(event)
    n.project_answers(request.model, [_attach(request, row)], versions=VERSIONS)
    if problem == "missing":
        del event["reason"]
    elif problem == "label":
        event["reason"] = "case-1"
    elif problem == "question":
        check["question"] = "absent"
    elif problem == "study":
        violation["study"] = "missing"
    else:
        violation["case"] = 987
    with pytest.raises(ValueError, match=rf"/events/1/{where}:"):
        _attach(request, row)


@pytest.mark.parametrize("problem", ["coverage", "quantum", "demand"])
def test_time_input_checks_precede_publication_in_the_same_order(problem: str) -> None:
    _, request, row = diamond()
    good = _attach(request, row)
    (study,) = good.studies
    (run,) = study.runs
    quantum = good.q
    if problem == "coverage":
        changed = replace(run, run={**run.run, "horizon": Fraction(1, 20)})
        field = r"run/covered"
    elif problem == "quantum":
        changed = run
        quantum = Fraction(2)
        field = r"/q:"
    else:

        def renamed(line: Any) -> Any:
            if "leaf" in line:
                return {**line, "leaf": {**line["leaf"], "demand": "other"}}
            return {**line, "demand": "other"}

        changed = replace(
            run,
            loss=tuple(map(renamed, run.loss)),
            downtime=tuple(map(renamed, run.downtime)),
            delivery=tuple(map(renamed, run.delivery or ())),
        )
        field = r"/downtime:"
    altered = replace(study, runs=(changed,))
    with pytest.raises(ValueError, match=field) as attached:
        n.attach(request.model, request, n.Result(request.token, quantum, (altered,)))
    with pytest.raises(ValueError, match=field) as projected:
        n.project_answers(request.model, [replace(good, q=quantum, studies=(altered,))], versions=VERSIONS)
    assert str(attached.value) == str(projected.value)


@pytest.mark.parametrize(
    ("problem", "field"),
    [
        ("foreign-plan", "state/0"),
        ("foreign-node", "state/0"),
        ("unbound-task", "state"),
        ("foreign-bound", "bound"),
        ("foreign-edge", "edge"),
        ("wrong-limit", "limit"),
        ("foreign-place", "key"),
        ("demand-address", "demands"),
    ],
)
def test_gate_entry_matches_the_question_and_bound_coordinates(problem: str, field: str) -> None:
    request = _gated_request()
    row = healthy_result(request)
    violation: dict[str, Any] = {
        "state": [],
        "study": "cuts",
        "case": 2,
        "bound": "max_loss",
        "value": 2,
        "limit": 0,
    }
    check = {"question": "operating/loss", "at": 0, "violations": [violation]}
    row["events"].append(
        {
            "instant": 0,
            "position": 2,
            "kind": "task_wait",
            "element": {"task": ["upgrade", "nodes", "B"]},
            "reason": {"kind": "gate", "checks": [check]},
        }
    )
    n.project_answers(request.model, [_attach(request, row)], versions=VERSIONS)
    if problem == "foreign-plan":
        violation["state"] = [["absent", "nodes", "B"]]
    elif problem == "foreign-node":
        violation["state"] = [["upgrade", "nodes", "absent"]]
    elif problem == "unbound-task":
        violation["state"] = [["upgrade", "nodes", "A"]]
    elif problem == "foreign-bound":
        violation.update(bound="max_utilization", edge={"link": "A-B", "from": "A"})
    elif problem == "foreign-edge":
        check["question"] = "operating/load"
        violation.update(bound="max_utilization", limit="3/5", edge={"link": "absent", "from": "A"})
    elif problem == "wrong-limit":
        violation["limit"] = 1
    elif problem == "foreign-place":
        violation["key"] = 0
    else:
        violation["demands"] = "d"
    with pytest.raises(ValueError, match=rf"/violations/0/{field}:"):
        _attach(request, row)


@pytest.mark.parametrize("from_file", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_recorded_quanta_keep_their_own_identity_through_attachment(
    from_file: bool, reverse: bool, tmp_path: Path
) -> None:
    doc, _, _ = diamond()
    doc["units"]["resolution"] = "auto"
    request = n.ask(n.build_model(doc), "q")
    row = healthy_result(request)
    row["run"]["requested_tables"] = [0]
    row["tables_at"] = [{"instant": 0, "table": "b"}]

    def record(q: int | float) -> dict[str, Any]:
        return {
            "model": {"digest": n.view_digest(request.model), "producer": "fixture", "captured_at": 0},
            "case": {"down": [{"links": "B-D"}]},
            "forwarding": [
                {"node": "A", "domain": "net", "destination": "D", "next_hops": [{"link": "A-C"}]},
                {"node": "C", "domain": "net", "destination": "D", "next_hops": [{"link": "C-D"}]},
                {"node": "D", "domain": "net", "destination": "D", "action": "receive"},
            ],
            "offers": {
                "q": q,
                "rows": [{"demand": "d", "expansion": 0, "sources": [{"node": "A", "units": 1}]}],
            },
        }

    integer, floating = 1_000_000_000_000_000_100, 1.0000000000000001e18
    first, second = (integer, floating) if reverse else (floating, integer)
    # The time run itself offers one whole unit at the selected quantum.
    lost, delivered = row["delivery"]
    lost.update(offered=int(second), delivered=0, loss={"down": int(second)})
    delivered.update(offered=int(second), delivered=int(second))
    row["loss"][0]["volume"] = str(Fraction(second) * Fraction(lost["interval"][1]))
    data = {"results": {"a": record(first), "b": record(second)}, "time_runs": [row]}
    path = tmp_path / "raw.json"
    if from_file:
        path.write_text(json.dumps(data), encoding="utf-8")
        reread = n.read_results(path)
    else:
        reread = n.build_results(data)
    table = reread.results
    offers = table.column("offers")
    decoded = cast(list[dict[str, int | float]], offers.decode(table.rows(["a", "b"])))
    assert [Fraction(item["q"]) for item in decoded] == [Fraction(first), Fraction(second)]
    study = reread.time_studies[0]
    q = Fraction(second)
    answer = n.attach(request.model, request, n.Result(request.token, q, (study,)))
    published = n.project_answers(request.model, [answer], versions=VERSIONS)
    path.write_text(json.dumps(published), encoding="utf-8")
    assert n.read_answers(path)["answers"][0]["result"]["studies"][0]["records"]["b"]["offers"]["q"] == q
