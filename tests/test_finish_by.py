"""The deadline of maintenance: the share of runs in which all work met it, and the runs left unfinished."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from test_drawn_demand import refusal
from test_drawn_runs import result, timed

import netlab_model as n


def works(**question: Any) -> dict[str, Any]:
    """Two plans of one 10 s task each over 100 s, with four draws of the demand."""
    doc = timed(iterations=4, maintenance=["one", "two"], finish_by=30, **question)
    doc["domains"]["net"]["drain"] = {"hard": "exclude"}
    task = {"duration": 10, "phases": [{"drain": "hard"}]}
    doc["maintenance"] = {
        "one": {"select": {"links": "ab"}, **task},
        "two": {"select": {"links": "bc"}, **task},
    }
    return doc


def attach(request: n.Request, starts: list[tuple[Any, Any]]) -> n.Answer[n.TimeStudy]:
    """Attach runs whose tasks start at these times, or never."""
    assert request.time is not None
    supplied = result(request)
    runs: list[n.TimeRunResult] = []
    for run, times in zip(supplied.studies[0].runs, starts, strict=True):
        events: list[dict[str, Any]] = []
        tasks: list[dict[str, Any]] = []
        for plan, start in zip(request.time.maintenance, times, strict=True):
            row: dict[str, Any] = {"plan": plan.name, "done": 0, "not_started": 0, "not_finished": 0}
            if start is None:
                tasks.append({**row, "not_started": 1, "end": None})
                continue
            identity = list(plan.tasks[0].identity)
            events.append(
                {
                    "instant": start,
                    "element": {"task": identity},
                    "kind": "task_start",
                    "cause": plan.name,
                    "change": {"drained": {}},
                }
            )
            done = start + 10 <= 100
            tasks.append({**row, "done" if done else "not_finished": 1, "end": start + 10 if done else None})
        events.sort(key=lambda event: event["instant"])
        numbered = tuple({**event, "position": i} for i, event in enumerate(events, 1))
        runs.append(replace(run, events=numbered, tasks=tuple(tasks)))
    return n.attach(request.model, request, replace(supplied, studies=(n.TimeStudy(tuple(runs)),)))


# The control is late. Of the four draws one ends at the deadline, one a second later,
# one has a task that never started, and one has a task that runs past the horizon.
STARTS: list[tuple[Any, Any]] = [(0, 60), (0, 20), (21, 0), (5, None), (0, 95)]


def test_the_share_in_time_and_the_unfinished_runs_leave_out_the_control() -> None:
    request = n.ask(n.build_model(works()), "t")
    assert request.time is not None and request.time.finish_by == 30
    answer = attach(request, STARTS)
    assert answer.maintenance_finish() == (n.MaintenanceFinish(Fraction(1, 4), 2),)


def test_the_answer_document_repeats_the_finish_and_derives_it_again(tmp_path: Path) -> None:
    model = n.build_model(works())
    answer = attach(n.ask(model, "t"), STARTS)
    document = n.project_answers(model, [answer], versions={"netlab-sim": "0"})
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    assert n.read_answers(path) == document
    body = document["answers"][0]["result"]
    assert body["finish_by"] == 30
    assert body["studies"][0]["finish"] == {"in_time": "1/4", "unfinished": 2}
    for field, value in (("in_time", "1/2"), ("unfinished", 1)):
        bad = deepcopy(document)
        bad["answers"][0]["result"]["studies"][0]["finish"][field] = value
        with pytest.raises(ValueError, match="disagrees with the tasks"):
            n.build_answers(bad)
    bad = deepcopy(document)
    bad["answers"][0]["result"]["finish_by"] = 31
    with pytest.raises(ValueError, match="disagrees with the tasks"):
        n.build_answers(bad)
    del bad["answers"][0]["result"]["finish_by"]
    with pytest.raises(ValueError, match="exactly when it has a deadline"):
        n.build_answers(bad)


def test_cases_of_an_exact_study_weigh_by_their_chance() -> None:
    doc = works(failures="cut")
    del doc["demands"]["m"]["scale"], doc["questions"]["q"]
    del doc["questions"]["t"]["iterations"], doc["questions"]["t"]["seed"]
    doc["failures"]["cut"] = {"links": "bc", "probability": 0.25}
    request = n.ask(n.build_model(doc), "t")
    assert [run.chance for run in request.studies[0].time_runs] == [Fraction(3, 4), Fraction(1, 4)]
    finish = attach(request, [(0, 0), (None, 0)]).maintenance_finish()
    assert finish == (n.MaintenanceFinish(Fraction(3, 4), Fraction(1, 4)),)


def test_a_run_without_a_baseline_finished_nothing() -> None:
    request = n.ask(n.build_model(works()), "t")
    supplied = result(request)
    status = {**supplied.studies[0].runs[0].run, "status": "incomplete_baseline", "covered": [0, 0]}
    empty = result(request, run=status, loss=[], downtime=[], delivery=None)
    answer = n.attach(request.model, request, empty)
    assert answer.maintenance_finish() == (n.MaintenanceFinish(Fraction(0), 4),)


def test_without_a_deadline_only_the_unfinished_runs_are_known() -> None:
    doc = works()
    del doc["questions"]["t"]["finish_by"]
    model = n.build_model(doc)
    answer = attach(n.ask(model, "t"), STARTS)
    assert answer.maintenance_finish() == (n.MaintenanceFinish(None, 2),)
    body = n.project_answers(model, [answer], versions={"netlab-sim": "0"})["answers"][0]["result"]
    assert "finish_by" not in body and "finish" not in body["studies"][0]


def test_a_deadline_needs_work_and_a_run_that_reaches_it() -> None:
    doc = works()
    doc["questions"]["t"]["finish_by"] = 100
    n.build_model(doc)
    doc["questions"]["t"]["finish_by"] = 101
    issue = refusal(doc)
    assert (issue.rule, issue.places[0].key_path[-1]) == ("range", "finish_by")
    doc = works()
    del doc["questions"]["t"]["maintenance"]
    issue = refusal(doc)
    assert (issue.rule, issue.places[0].key_path[-1]) == ("presence", "finish_by")
    with pytest.raises(ValueError, match="with maintenance"):
        plain = n.ask(n.build_model(timed()), "t")
        n.attach(plain.model, plain, result(plain)).maintenance_finish()
