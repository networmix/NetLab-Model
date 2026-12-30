"""The deadline of maintenance: the share of runs in which all work met it, and the runs left unfinished."""

from __future__ import annotations

import json
from collections.abc import Callable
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
            identity = list(plan.tasks[0].identity)
            report = {"instant": 100, "element": {"task": identity}, "cause": plan.name}
            if start is None:
                events.append({**report, "kind": "task_never_started"})
                tasks.append({**row, "not_started": 1, "end": None})
                continue
            events.append(
                {
                    "instant": start,
                    "element": {"task": identity},
                    "kind": "task_start",
                    "work_effect": "none",
                    "cause": plan.name,
                    "change": {"drained": {}},
                }
            )
            done = start + 10 <= 100
            if start + 10 < 100:
                events.append(
                    {
                        "instant": start + 10,
                        "element": {"task": identity},
                        "kind": "task_end",
                        "work_effect": "none",
                        "cause": plan.name,
                        "change": {"drained": {}},
                    }
                )
            if not done:
                events.append({**report, "kind": "task_still_running"})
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


def drawn(document: dict[str, Any]) -> list[dict[str, Any]]:
    return document["answers"][0]["result"]["studies"][0]["runs"][1:]


def altered(start: tuple[Any, Any], change: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    """The document of four equal draws, with one change to each and a claim that every one is in time."""
    model = n.build_model(works())
    answer = attach(n.ask(model, "t"), [start] * 5)
    document = json.loads(json.dumps(n.project_answers(model, [answer], versions={"netlab-sim": "0"})))
    n.build_answers(document)
    for run in drawn(document):
        change(run)
    document["answers"][0]["result"]["studies"][0]["finish"] = {"in_time": 1, "unfinished": 0}
    return document


@pytest.mark.parametrize(
    ("start", "row", "at"),
    [
        # The second task runs over [40, 50), after the deadline of 30.
        ((0, 40), {"end": 10}, "tasks/1/end"),
        ((0, 40), {"end": 30}, "tasks/1/end"),
        ((0, 40), {"done": 0, "not_started": 1, "end": 10}, "tasks/1"),
        ((0, 40), {"done": 0, "not_started": 1}, "tasks/1"),
        # It never starts, or it is still running at the horizon.
        ((0, None), {"done": 1, "not_started": 0, "end": 10}, "tasks/1"),
        ((0, 95), {"done": 1, "not_finished": 0, "end": 10}, "tasks/1"),
        ((0, 95), {"end": 10}, "tasks/1/end"),
    ],
)
def test_the_saved_totals_of_work_follow_its_events(
    start: tuple[Any, Any], row: dict[str, Any], at: str
) -> None:
    def change(run: dict[str, Any]) -> None:
        run["tasks"][1].update(row)

    with pytest.raises(ValueError, match=f"runs/1/{at}"):
        n.build_answers(altered(start, change))


def test_every_measured_run_of_a_study_keeps_all_its_plans() -> None:
    def omit(run: dict[str, Any]) -> None:
        del run["tasks"][1]

    def empty(run: dict[str, Any]) -> None:
        del run["tasks"]

    def more(run: dict[str, Any]) -> None:
        run["tasks"][0]["not_started"] = 1
        del run["tasks"][0]["end"]

    for change in (omit, empty, more):
        with pytest.raises(ValueError, match="runs/1/tasks"):
            n.build_answers(altered((0, 40), change))


def test_attach_needs_the_end_of_each_task_at_its_time() -> None:
    request = n.ask(n.build_model(works()), "t")
    answer = attach(request, STARTS)
    study = answer.studies[0]
    (first, *rest) = study.runs
    ends = [i for i, event in enumerate(first.events) if event["kind"] == "task_end"]
    for events in (
        tuple(event for i, event in enumerate(first.events) if i != ends[0]),
        tuple({**event, "instant": 11} if i == ends[0] else event for i, event in enumerate(first.events)),
    ):
        bad = replace(result(request), studies=(n.TimeStudy((replace(first, events=events), *rest)),))
        with pytest.raises(ValueError, match="task_end"):
            n.attach(request.model, request, bad)


def test_a_task_reported_unfinished_is_not_done_at_the_deadline() -> None:
    doc = works()
    doc["questions"]["t"]["finish_by"] = 100
    model = n.build_model(doc)

    def saved(start: Any) -> dict[str, Any]:
        answer = attach(n.ask(model, "t"), [(0, start)] * 5)
        return json.loads(json.dumps(n.project_answers(model, [answer], versions={"netlab-sim": "0"})))

    # The work of [90, 100) is done at 100, and that of [95, 105) is not.
    done, running, waiting = saved(90), saved(95), saved(None)
    finish = [d["answers"][0]["result"]["studies"][0]["finish"] for d in (done, running, waiting)]
    assert finish == [{"in_time": 1, "unfinished": 0}] + [{"in_time": 0, "unfinished": 4}] * 2
    for document in (done, running, waiting):
        n.build_answers(document)
    for document in (running, waiting):
        for run in drawn(document):
            run["tasks"][1].update(done=1, not_started=0, not_finished=0, end=100)
        document["answers"][0]["result"]["studies"][0]["finish"] = {"in_time": 1, "unfinished": 0}
        with pytest.raises(ValueError, match="runs/1/tasks/1"):
            n.build_answers(document)


@pytest.mark.parametrize(
    ("start", "kinds", "message"),
    [
        (20, ["task_end"], "task_end at 30"),
        (20, ["task_start", "task_start", "task_end"], "task_start at 20"),
        (20, ["task_start", "task_end", "task_end"], "task_end at 30"),
        (20, ["task_start", "task_end", "task_still_running"], "task_still_running at 100"),
        (20, ["task_start", "task_end", "task_never_started"], "task_never_started at 100"),
        (20, [], "runs/1/tasks"),
        (None, ["task_still_running"], "task_still_running at 100"),
        (95, ["task_start", "task_never_started"], "task_never_started at 100"),
    ],
)
def test_the_events_of_a_task_follow_one_another(start: Any, kinds: list[str], message: str) -> None:
    def rewrite(run: dict[str, Any]) -> None:
        rows = [event for event in run["events"] if event["cause"] != "two"]
        two = {"element": {"task": ["two", "links", "bc"]}, "cause": "two"}
        for kind in kinds:
            instant = {"task_start": start, "task_end": 30}.get(kind, 100)
            change: dict[str, Any] = (
                {"change": {"drained": {}}, "work_effect": "none"}
                if kind in ("task_start", "task_end")
                else {}
            )
            rows.append({"instant": instant, "kind": kind, **two, **change})
        rows.sort(key=lambda event: event["instant"])
        run["events"] = [{**event, "position": i} for i, event in enumerate(rows, 1)]

    document = altered((0, start), lambda run: None)
    runs = drawn(document)
    rewrite(runs[0])
    with pytest.raises(ValueError, match=message):
        n.build_answers(document)
    # The same run is refused when its result is attached.
    request = n.ask(n.build_model(works()), "t")
    good = attach(request, [(0, start)] * 5).studies[0].runs
    bad = replace(good[1], events=tuple(runs[0]["events"]))
    with pytest.raises(ValueError, match=message):
        n.attach(
            request.model,
            request,
            replace(result(request), studies=(n.TimeStudy((good[0], bad, *good[2:])),)),
        )


def test_an_unfinished_task_of_a_run_needs_its_report() -> None:
    request = n.ask(n.build_model(works()), "t")
    good = attach(request, [(0, 95)] * 5).studies[0].runs
    bad = replace(good[1], events=good[1].events[:-1])
    study = n.TimeStudy((good[0], bad, *good[2:]))
    with pytest.raises(ValueError, match="task_still_running"):
        n.attach(request.model, request, replace(result(request), studies=(study,)))
