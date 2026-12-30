"""What a run says about automation and work: events, reasons to wait, and the totals they add up to."""

from __future__ import annotations

import json
from copy import deepcopy
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from test_health import network
from test_time_results import not_started

import netlab_model as n

VERSIONS = {"netlab-sim": "0"}
RUN = "/answers/0/result/studies/0/runs/0"
BUNDLE = ["protect", "links", "bundle"]
FIRST, SECOND = (["swap", "links", {"link": "down", "ends": [f"p/leaf[{i}]", "p/router"]}] for i in (1, 2))


def works(**time: Any) -> n.Request:
    """A bundle loses a line over [1, 40) under a policy. Two leaf links are swapped in 10 s each."""
    doc = network()
    doc["health"] = {
        "protect": {
            "links": "bundle",
            "require": {"min_up": [{"links": "*", "limit": "100%"}]},
            "for": 5,
            "respect_limits": "pods",
            "phases": [{"drain": "soft"}, {"after": 3, "drain": "hard"}],
        }
    }
    doc["domains"]["pods"]["max_unavailable"] = {"domains": 1}
    doc["failures"] = {"cut": {"links": "bundle/line[1]"}}
    doc["questions"]["operating"] = {
        "questions": {"loss": {"type": "placement", "demands": "d", "max_loss": 0}}
    }
    doc["maintenance"] = {
        "swap": {
            "select": {"links": "down"},
            "duration": 10,
            "phases": [{"drain": "soft"}, {"after": 2, "effect": "down"}],
            "gate": ["operating", "protect"],
        }
    }
    doc["questions"]["q"].update(
        {"outages": [{"failures": "cut", "start": 1, "end": 40}], "maintenance": ["swap"], **time}
    )
    return n.ask(n.build_model(doc), "q")


def event(instant: Any, kind: str, position: int = 1, **fields: Any) -> dict[str, Any]:
    owner = fields.pop("of", BUNDLE if kind.startswith("health_") else FIRST)
    name = "group" if kind.startswith("health_") else "task"
    return {
        "instant": instant,
        "position": position,
        "element": {name: owner},
        "kind": kind,
        "cause": owner[0],
        **(
            {"work_effect": "none"}
            if kind
            in {
                "task_start",
                "task_phase",
                "task_end",
                "task_interrupt",
                "task_return",
                "health_phase",
                "health_end",
            }
            else {}
        ),
        **fields,
    }


def record(request: n.Request) -> dict[str, Any]:
    cut = {
        "cause": {"failure": "cut", "effect": "down", "element": {"link": "bundle/line[1]"}},
        "interval": [1, 40],
    }
    outage = {"position": 1, "element": {"link": "bundle/line[1]"}, "cause": cut}
    breach = {"bound": "min_up", "index": 0, "value": 1, "limit": 2}
    health = {"kind": "health", "policy": "protect", "group": BUNDLE, **breach, "at": "37/2"}
    limits = {"kind": "limits", "domain": "pods", "of": "domains", "limit": 1, "usage": 1}
    asked: dict[str, Any] = {
        "question": "operating/loss",
        "at": Fraction(43, 2),
        "violations": [{"state": [], "study": None, "case": 0, "bound": "max_loss", "value": 5, "limit": 0}],
    }
    empty: dict[str, Any] = {"drained": {"soft": {}, "hard": {}}}
    return {
        "context": {
            "model": {
                "digest": n.view_digest(request.model),
                "document_digest": request.model._answer_document_digest(),  # pyright: ignore[reportPrivateUsage]
            },
            "question": "q",
            "case": 0,
        },
        "run": {
            "status": "deadline_exceeded",
            "horizon": 100,
            "covered": [0, 100],
            "time_unit": "s",
            "rate_unit": "Gb/s",
            "precision": request.network.units.precision,
            "quiet_time": request.time.quiet_time if request.time else 0,
        },
        "loss": [{"period": [0, 100], "leaf": {"demand": "d", "expansion": 0}, "volume": 0}],
        "downtime": [{"period": [0, 100], "demand": "d", "duration": 0}],
        "peak": None,
        "convergence": {},
        "events": [
            {
                "instant": 1,
                "kind": "outage_start",
                **outage,
                "change": {"down": {"links": ["bundle/line[1]"]}},
            },
            event(1, "health_broken", 2, breaches=[breach]),
            event(6, "health_wait", reason=limits),
            event(8, "health_phase", phase=0, change=empty),
            event(11, "health_phase", phase=1, change=empty),
            event(12, "task_wait", reason={"kind": "windows"}),
            event(14, "task_start", change=empty),
            event(16, "task_phase", phase=1, change=empty),
            event(18, "task_return", reason=health, change=empty),
            event(20, "task_wait", reason={"kind": "horizon", "at": 120}),
            event(21, "task_wait", reason={"kind": "order", "at": 61, "members": [BUNDLE, SECOND]}),
            event(Fraction(43, 2), "task_wait", reason={"kind": "gate", "checks": [asked]}),
            {"instant": 40, "kind": "outage_end", **outage, "change": {"down": {}}},
            event(40, "health_restored", 2),
            event(40, "health_end", 3, change=empty),
            event(50, "task_start", change=empty),
            event(60, "task_end", change=empty),
            event(95, "task_start", of=SECOND, change=empty),
            event(100, "task_still_running", of=SECOND),
        ],
        "health": [{"group": BUNDLE, "broken": [[1, 40]], "drained": [[8, 11, 0], [11, 40, 1]]}],
        "tasks": [{"plan": "swap", "done": 1, "not_started": 0, "not_finished": 1, "end": None}],
    }


def attach(request: n.Request, row: dict[str, Any]) -> n.Answer[n.TimeStudy]:
    study = n.TimeStudy((n.TimeRunResult(**row),))
    return n.attach(request.model, request, n.Result(request.token, Fraction(1), (study,)))


def export(request: n.Request, row: dict[str, Any]) -> dict[str, Any]:
    return n.project_answers(request.model, [attach(request, row)], versions=VERSIONS)


def run_of(document: dict[str, Any]) -> dict[str, Any]:
    return document["answers"][0]["result"]["studies"][0]["runs"][0]


def test_a_run_keeps_its_automation_and_work_through_the_document(tmp_path: Path) -> None:
    request = works()
    row = record(request)
    (run,) = attach(request, row).studies[0].runs
    assert run.health == (
        {"group": ("protect", "links", "bundle"), "broken": ((1, 40),), "drained": ((8, 11, 0), (11, 40, 1))},
    )
    assert run.tasks == ({"plan": "swap", "done": 1, "not_started": 0, "not_finished": 1, "end": None},)
    assert n.build_results({"time_runs": [run.record()]}).time_runs == (run,)

    document = export(request, row)
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    assert n.read_answers(path) == document
    saved = run_of(document)
    assert saved["health"] == row["health"] and saved["tasks"] == row["tasks"]
    reasons = {e["instant"]: e["reason"] for e in saved["events"] if "reason" in e}
    assert reasons[6] == {"kind": "limits", "domain": "pods", "of": "domains", "limit": 1, "usage": 1}
    assert reasons[18]["at"] == "37/2" and reasons[18]["group"] == BUNDLE
    assert reasons[20] == {"kind": "horizon", "at": 120}
    assert reasons[21] == {"kind": "order", "at": 61, "members": [BUNDLE, SECOND]}
    assert reasons["43/2"]["checks"][0]["at"] == "43/2"


def test_work_that_ends_with_the_coverage_is_done() -> None:
    request = works()
    row = record(request)
    row["events"][-2:] = [event(90, "task_start", of=SECOND, change={"drained": {}})]
    total: dict[str, Any] = {"plan": "swap", "done": 2, "not_started": 0, "not_finished": 0, "end": 100}
    row["tasks"] = [total]
    assert run_of(export(request, row))["tasks"] == row["tasks"]
    total["end"] = None
    with pytest.raises(ValueError, match=f"{RUN}/tasks: recorded"):
        attach(request, row)


def test_tasks_taken_alone_count_only_their_own_task() -> None:
    request = works(maintenance={"swap": {"any": 1}})
    leaves = [request.states[study.state].tasks[0][2] for study in request.studies]
    assert leaves == [{"link": "down", "ends": (f"p/leaf[{i}]", "p/router")} for i in (1, 2)]
    studies: list[n.TimeStudy] = []
    for owner in (FIRST, SECOND):
        row = record(request)
        row["context"]["task"] = owner
        # Each run holds the bundle's events and the ten seconds of its own task.
        row["events"] = [e for e in row["events"] if "task" not in e["element"]]
        row["events"] += [
            event(50, "task_start", of=owner, change={}),
            event(60, "task_end", of=owner, change={}),
        ]
        row["tasks"] = [{"plan": "swap", "done": 1, "not_started": 0, "not_finished": 0, "end": 60}]
        studies.append(n.TimeStudy((n.TimeRunResult(**row),)))
    answer = n.attach(request.model, request, n.Result(request.token, Fraction(1), tuple(studies)))
    assert [study.runs[0].tasks[0]["done"] for study in answer.studies] == [1, 1]

    # The document names the task of each study, so its events can be about no other, also without the model.
    document = n.project_answers(request.model, [answer], versions=VERSIONS)
    n.build_answers(document)
    for other in (SECOND, ["swap", "links", "missing"]):
        changed = deepcopy(document)
        for entry in run_of(changed)["events"]:
            if "task" in entry["element"]:
                entry["element"] = {"task": other}
        with pytest.raises(ValueError, match="/element/task: the task does not match the study's task"):
            n.build_answers(changed)


CHANGES: list[tuple[tuple[str | int, ...], Any, str]] = [
    (("health",), (), "health"),
    (("tasks",), (), "tasks"),
    (("health", 0, "broken"), [[1, 39]], "health"),
    (("health", 0, "drained"), [[8, 40, 0]], "health"),
    (("health", 0, "group"), ["protect", "links", "spare"], "health/0/group"),
    (("tasks", 0, "done"), 2, "tasks"),
    (("events", 1, "breaches"), [], "events/1/breaches"),
    (("events", 1, "cause"), "swap", "events/1/cause"),
    (("events", 1, "element"), {"task": FIRST}, "events/1/element/group"),
    (("events", 2, "reason"), {"kind": "windows"}, "events/2/reason"),
    (("events", 2, "reason", "limit"), 2, "events/2/reason"),
    (("events", 2, "reason", "of"), "links", "events/2/reason"),
    (("events", 8, "reason", "group"), ["protect", "links", "spare"], "events/8/reason/group"),
    (("events", 8, "reason", "policy"), "swap", "events/8/reason/policy"),
    (("events", 8, "reason", "at"), 17, "events/8/reason/at"),
    (("events", 8, "reason"), "tired", "events/8/reason"),
    (("events", 10, "reason", "instant"), 61, "events/10/reason/at"),
    (("events", 10, "reason", "members", 1), ["swap", "links", "spare"], "events/10/reason/members/1"),
    (("events", 11, "reason", "checks", 0, "at"), 21, "events/11/reason/checks/0/at"),
]


@pytest.mark.parametrize(
    ("path", "value", "where"), CHANGES, ids=[f"{c[2]}-{i}" for i, c in enumerate(CHANGES)]
)
def test_attachment_refuses_a_record_that_the_request_or_its_events_deny(
    path: tuple[str | int, ...], value: Any, where: str
) -> None:
    request = works()
    row = record(request)
    attach(request, row)
    target: Any = row
    for step in path[:-1]:
        target = target[step]
    target[path[-1]] = value
    with pytest.raises(ValueError, match=rf"{RUN}/{where}:"):
        attach(request, row)


@pytest.mark.parametrize("change", [{"limit": 3}, {"value": 2}, {"index": 1}])
def test_a_document_states_the_limits_that_the_health_policy_has(change: dict[str, int]) -> None:
    request = works()
    document = export(request, record(request))
    n.build_answers(document, model=request.model)
    run_of(document)["events"][1]["breaches"][0].update(change)
    with pytest.raises(ValueError, match="events/1/breaches: .*limit of the health policy"):
        n.build_answers(document, model=request.model)


def disputed(request: n.Request) -> dict[str, Any]:
    row = record(request)
    reason = {"kind": "order", "instant": 0, "members": [FIRST, SECOND]}
    row["run"].update(status="disputed", covered=[0, 0], reason=reason)
    row.update(loss=[], downtime=[], events=[], tasks=not_started(request))
    row["health"] = [{"group": BUNDLE, "broken": [], "drained": []}]
    return row


def test_a_disputed_run_keeps_the_order_that_stopped_it() -> None:
    request = works()
    row = disputed(request)
    saved = run_of(export(request, row))
    assert saved["run"]["status"] == "disputed" and saved["run"]["reason"] == row["run"]["reason"]
    assert saved["convergence"] == {"stable_from": None, "reason": row["run"]["reason"]}
    for reason in (
        {**row["run"]["reason"], "instant": 1},
        {"kind": "order", "at": 0, "members": [FIRST, SECOND]},
        {"kind": "windows"},
    ):
        bad = deepcopy(row)
        bad["run"]["reason"] = reason
        with pytest.raises(ValueError, match=f"{RUN}/run/reason"):
            attach(request, bad)
    del row["run"]["reason"]
    with pytest.raises(ValueError, match="disputed order must record its reason"):
        attach(request, row)


def test_a_run_without_a_baseline_has_no_health_or_tasks() -> None:
    request = works()
    row = disputed(request)
    row["run"].update(status="incomplete_baseline")
    del row["run"]["reason"]
    with pytest.raises(ValueError, match="without a baseline"):
        attach(request, row)
    del row["health"], row["tasks"]
    (run,) = attach(request, row).studies[0].runs
    assert run.health == run.tasks == ()
    assert not run_of(export(request, row)).keys() & {"health", "tasks"}
