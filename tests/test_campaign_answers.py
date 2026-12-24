"""The campaigns of a time answer: what a document states and what its events give."""

from __future__ import annotations

import json
from collections.abc import Callable
from copy import deepcopy
from typing import Any

import pytest
from test_answers_contract import time_document as projected
from test_time_questions import time_document as question

import netlab_model as n
from netlab_model._time_results import campaign_course, campaign_work, value_steps

A, B = ["reload", "nodes", "A"], ["reload", "nodes", "B"]
OLD, NEW = {"value": 40}, {"value": 41}


def undo(task: list[str]) -> list[str]:
    return ["urgent", *task[1:]]


def rows(*events: tuple[Any, ...]) -> list[dict[str, Any]]:
    """Number events given as instant, element, kind and further fields."""
    return [
        {
            "instant": instant,
            "position": i,
            "element": {"campaign": element} if isinstance(element, str) else {"task": element},
            "kind": kind,
            **({} if isinstance(element, str) else {"cause": element[0]}),
            **(more[0] if more else {}),
        }
        for i, (instant, element, kind, *more) in enumerate(events, 1)
    ]


def sets(form: dict[str, Any]) -> dict[str, Any]:
    return {"set": {"attrs.version": form}, "change": {}}


# Version 41 goes to A and B at once, an hour of work. It takes A down when installed. After an hour of
# that the campaign is closed, and an hour of work puts 40 back.
CLOSED = rows(
    (0, "sw", "campaign_stage", {"stage": 0}),
    (0, A, "task_start", sets(NEW)),
    (0, B, "task_start", sets(NEW)),
    (3600, A, "task_end", sets(NEW)),
    (3600, B, "task_end", sets(NEW)),
    (3600, "sw", "campaign_affected", {"affected": 1}),
    (3600, "sw", "campaign_sick", {"ill": 1, "of": 2}),
    (7200, "sw", "campaign_closed", {"stage": 0}),
    (7200, undo(A), "task_start", sets(OLD)),
    (7200, undo(B), "task_start", sets(OLD)),
    (10800, undo(A), "task_end", sets(OLD)),
    (10800, undo(B), "task_end", sets(OLD)),
)


def document(
    events: list[dict[str, Any]],
    end: int,
    campaigns: list[dict[str, Any]],
    values: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    **result: Any,
) -> dict[str, Any]:
    """One run over [0, end) of two nodes that start on version 40."""
    source = question()
    source["questions"]["q"]["horizon"] = end
    model = n.build_model(source)
    request = n.ask(model, "q")
    assert request.time is not None
    row: dict[str, Any] = {
        "context": {
            "model": {
                "digest": n.view_digest(model),
                "document_digest": model._answer_document_digest(),  # pyright: ignore[reportPrivateUsage]
            },
            "question": "q",
            "case": 0,
        },
        "run": {
            "status": "deadline_exceeded",
            "horizon": end,
            "covered": [0, end],
            "time_unit": "s",
            "rate_unit": request.network.units.rate,
            "precision": request.network.units.precision,
            "quiet_time": request.time.quiet_time,
        },
        "loss": [{"period": [0, end], "leaf": {"demand": "d", "expansion": 0}, "volume": 0}],
        "downtime": [{"period": [0, end], "demand": "d", "duration": 0}],
        "peak": None,
        "convergence": {},
        "events": [],
        "delivery": [],
    }
    doc = deepcopy(projected(request, row))
    (answer,) = doc["answers"]
    (run,) = answer["result"]["studies"][0]["runs"]
    doc["schema"] = "netlab-answers/7"
    run["events"] = events
    run.update(campaigns=campaigns, values=values, tasks=tasks)
    answer["result"].update(
        campaigns=[{"campaign": "sw", "start": 0, "stages": 1, "targets": 2, "plans": ["reload", "urgent"]}],
        fields=[
            {"field": "attrs.version", "initial": [{**OLD, "targets": [["nodes", "A"], ["nodes", "B"]]}]}
        ],
        **result,
    )
    return doc


def step(start: int, stop: int, *counts: tuple[dict[str, Any], int]) -> dict[str, Any]:
    return {"start": start, "stop": stop, "counts": [{**form, "count": count} for form, count in counts]}


def closed() -> dict[str, Any]:
    return document(
        CLOSED,
        12000,
        [
            {
                "campaign": "sw",
                "stages": [{"stage": 0, "start": 0}],
                "sick": [[3600, 7200, 1, 2]],
                "affected": [[3600, 1]],
                "displaced": [],
                "finished": None,
                "outcome": "closed",
                "end": 7200,
            }
        ],
        [
            {
                "field": "attrs.version",
                "steps": [step(0, 3600, (OLD, 2)), step(3600, 10800, (NEW, 2)), step(10800, 12000, (OLD, 2))],
                "most": 1,
                "most_time": 12000,
            }
        ],
        [
            {"plan": "reload", "done": 2, "not_started": 0, "not_finished": 0, "end": 3600},
            {"plan": "urgent", "done": 2, "not_started": 0, "not_finished": 0, "end": 10800},
        ],
    )


def test_a_campaign_that_a_bad_version_closes_reads_back() -> None:
    assert n.build_answers(closed()) == closed()


def run_of(doc: dict[str, Any]) -> dict[str, Any]:
    return doc["answers"][0]["result"]["studies"][0]["runs"][0]


def test_two_versions_at_once_and_a_late_closing() -> None:
    """A second target follows by itself, the campaign finishes, and the version turns bad only later."""
    events = rows(
        (0, "sw", "campaign_stage", {"stage": 0}),
        (0, A, "task_start", sets(NEW)),
        (100, A, "task_end", sets(NEW)),
        (100, B, "task_start", sets(NEW)),
        (150, B, "task_interrupt", {"change": {}}),
        (170, B, "task_start", sets(NEW)),
        (270, B, "task_end", sets(NEW)),
        (300, "sw", "campaign_finished", {"stage": 0}),
        (350, "sw", "campaign_affected", {"affected": 1}),
        (400, "sw", "campaign_sick", {"ill": 1, "of": 2}),
        (420, "sw", "campaign_affected", {"affected": 2}),
        (420, "sw", "campaign_sick", {"ill": 2, "of": 2}),
        (450, "sw", "campaign_closed", {"stage": 0}),
        (450, undo(A), "task_start", sets(OLD)),
        (500, undo(A), "task_still_running"),
        (500, undo(B), "task_never_started"),
    )
    doc = document(
        events,
        500,
        [
            {
                "campaign": "sw",
                "stages": [{"stage": 0, "start": 0}],
                "sick": [[400, 420, 1, 2], [420, 450, 2, 2]],
                "affected": [[350, 1], [420, 2]],
                "displaced": [],
                "finished": 300,
                "outcome": "closed",
                "end": 450,
            }
        ],
        [
            {
                "field": "attrs.version",
                "steps": [
                    step(0, 100, (OLD, 2)),
                    step(100, 270, (OLD, 1), (NEW, 1)),
                    step(270, 500, (NEW, 2)),
                ],
                "most": 2,
                "most_time": 170,
            }
        ],
        [
            {"plan": "reload", "done": 2, "not_started": 0, "not_finished": 0, "end": 270},
            {"plan": "urgent", "done": 0, "not_started": 1, "not_finished": 1, "end": None},
        ],
    )
    assert n.build_answers(doc) == doc


def test_a_displaced_campaign_is_restored_and_holds_again() -> None:
    events = rows(
        (0, "sw", "campaign_stage", {"stage": 0}),
        (10, "sw", "campaign_finished", {"stage": 0}),
        (20, "sw", "campaign_displaced"),
        (50, "sw", "campaign_restored"),
        (70, "sw", "campaign_finished", {"stage": 0}),
    )

    def course(events: list[dict[str, Any]], end: int) -> dict[str, Any]:
        return campaign_course("sw", 0, 1, 2, events, end)

    row = course(events, 100)
    assert (row["finished"], row["displaced"], row["outcome"], row["end"]) == (10, [[20, 50]], "finished", 70)
    assert course(events[:4], 100)["outcome"] == "running"
    assert course(events[:3], 100)["outcome"] == "displaced"
    assert course([], 0)["outcome"] == "not_started"


Change = Callable[[dict[str, Any], dict[str, Any]], None]


def drop(position: int) -> Change:
    return lambda run, _: run["events"].pop(position)


def put(field: str, path: list[Any], value: object) -> Change:
    def change(run: dict[str, Any], _: dict[str, Any]) -> None:
        target = run[field]
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value

    return change


DAMAGE: list[tuple[Change, str]] = [
    (put("events", [1, "set", "attrs.version"], {"number": "4/1"}), "whole integer or reduced fraction"),
    (put("events", [1, "set", "attrs.version"], {"value": None}), "set/attrs.version/value: expected"),
    (put("events", [6, "of"], 0), "expected at least 1"),
    (put("events", [6, "ill"], 3), "campaign_sick at 3600 does not follow"),
    (put("campaigns", [0, "outcome"], "finished"), "runs/0/campaigns: the campaigns disagree"),
    (put("campaigns", [0, "sick"], []), "runs/0/campaigns: the campaigns disagree"),
    (put("campaigns", [0, "affected"], [[3600, 2]]), "runs/0/campaigns: the campaigns disagree"),
    (put("events", [5, "affected"], 3), "campaign_affected at 3600 does not follow"),
    (lambda _, result: result["campaigns"][0].update(targets=3), "the fields name fewer targets"),
    (lambda run, _: run["tasks"].append(dict(run["tasks"][0])), "duplicate plan"),
    (put("campaigns", [0, "end"], 7201), "runs/0/campaigns: the campaigns disagree"),
    (put("values", [0, "steps", 1, "counts", 0, "count"], 1), "runs/0/values: the values disagree"),
    (put("values", [0, "most_time"], 7200), "runs/0/values: the values disagree"),
    (put("tasks", [0, "done"], 1), "runs/0/tasks/0: the totals of a plan disagree"),
    (put("tasks", [1, "end"], 10801), "runs/0/tasks/1: the totals of a plan disagree"),
    (put("events", [1, "set", "attrs.version"], OLD), "sets other values than its task_start"),
    (put("events", [1, "set"], {"attrs.model": NEW}), "sets other values than its task_start"),
    (put("events", [7, "element", "campaign"], "other"), "the event names a campaign"),
    (drop(0), "campaign_affected at 3600 does not follow"),
    (drop(1), "task_end at 3600 does not follow"),
    (drop(5), "campaign_sick at 3600 does not follow"),
    (drop(6), "campaign_closed at 7200 does not follow"),
    (lambda run, _: run.pop("values"), "required field when 'campaigns' is present"),
    (lambda _, result: result["campaigns"][0].update(start=1), "campaign_stage at 0 does not follow"),
    (
        lambda _, result: result["campaigns"][0].update(plans=["reload"]),
        "only the work of a campaign sets values",
    ),
    (
        lambda _, result: result["fields"][0]["initial"][0].update(targets=[["nodes", "A"], ["nodes", "C"]]),
        "no campaign sets 'attrs.version' on",
    ),
    (
        lambda _, result: result["fields"][0]["initial"].append(
            {"absent": True, "targets": [["nodes", "A"]]}
        ),
        "each target has one initial value",
    ),
    (lambda _, result: result["campaigns"].append(result["campaigns"][0]), "duplicate campaign"),
]


@pytest.mark.parametrize(("change", "message"), DAMAGE)
def test_rows_that_the_events_do_not_give_are_refused(change: Change, message: str) -> None:
    doc = closed()
    # The builder shares its constants between rows.
    doc = deepcopy(doc)
    result = doc["answers"][0]["result"]
    change(run_of(doc), result)
    with pytest.raises(ValueError, match=message):
        n.build_answers(doc)


def test_work_of_campaigns_on_one_target_does_not_overlap() -> None:
    doc = deepcopy(closed())
    events: list[dict[str, Any]] = run_of(doc)["events"]
    # B goes back to 40 while it still installs 41.
    late = next(event for event in events if event["kind"] == "task_end" and event["element"]["task"] == B)
    late["instant"] = 7300
    events.sort(key=lambda event: event["instant"])
    for i, event in enumerate(events, 1):
        event["position"] = i
    run_of(doc)["tasks"][0]["end"] = 7300
    with pytest.raises(ValueError, match="campaign work on .* overlaps"):
        n.build_answers(doc)


def test_true_and_one_are_different_values() -> None:
    yes, one = {"value": True}, {"value": 1}
    start, stop = rows((0, A, "task_start", sets(yes)), (5, A, "task_end", sets(one)))
    with pytest.raises(ValueError, match="sets other values"):
        campaign_work([start, stop], 10)
    row = value_steps("attrs.x", [(yes, 1), (one, 1), ({"absent": True}, 1)], [(5, yes, one)], 10)
    assert row["most"] == 3 and row["most_time"] == 5
    assert row["steps"][1]["counts"] == [{"value": 1, "count": 2}, {"absent": True, "count": 1}]


def test_a_decimal_value_is_exact_and_differs_from_text() -> None:
    text = json.dumps(closed()).replace(json.dumps(OLD)[1:-1], '"number": "41/10"')
    doc = json.loads(text.replace(json.dumps(NEW)[1:-1], '"value": "41/10"'))
    result = doc["answers"][0]["result"]
    assert result["fields"][0]["initial"][0]["number"] == "41/10"
    assert run_of(doc)["events"][1]["set"] == {"attrs.version": {"value": "41/10"}}
    assert n.build_answers(doc) == doc
    assert [len(row["counts"]) for row in run_of(doc)["values"][0]["steps"]] == [1, 1, 1]


def test_a_plain_answer_does_not_take_the_events_of_a_campaign() -> None:
    """Without the check, the work of a closed campaign read as maintenance that met its deadline."""
    doc = deepcopy(closed())
    result, run = doc["answers"][0]["result"], run_of(doc)
    for owner, keys in ((result, ("campaigns", "fields")), (run, ("campaigns", "values"))):
        for key in keys:
            del owner[key]
    for event in run["events"]:
        event.pop("set", None)
    with pytest.raises(ValueError, match="the event names a campaign that the result does not state"):
        n.build_answers(doc)
    run["events"] = [event for event in run["events"] if "campaign" not in event["element"]]
    assert n.build_answers(doc) == doc


@pytest.mark.parametrize(("old", "new"), [(True, 1), ([False], [0]), ("1", 1)])
def test_equal_in_python_is_not_equal_in_a_field(old: object, new: object) -> None:
    """Both targets change at once, so only the value tells one step from the next."""
    text = json.dumps(closed()).replace('"value": 40', f'"value": {json.dumps(old)}')
    doc = json.loads(text.replace('"value": 41', f'"value": {json.dumps(new)}'))
    assert json.dumps(n.build_answers(doc), sort_keys=True) == json.dumps(doc, sort_keys=True)
    row = run_of(doc)["values"][0]
    row["steps"] = [{**row["steps"][0], "stop": 12000}]
    with pytest.raises(ValueError, match="the values disagree"):
        n.build_answers(doc)


def test_a_campaign_has_no_more_unhealthy_targets_than_targets() -> None:
    doc = deepcopy(closed())
    run_of(doc)["events"][5]["affected"] = 3
    run_of(doc)["events"][6].update(ill=3, of=3)
    run_of(doc)["campaigns"][0].update(sick=[[3600, 7200, 3, 3]], affected=[[3600, 3]])
    with pytest.raises(ValueError, match="campaign_affected at 3600 does not follow"):
        n.build_answers(doc)
    # Without a third target affected, three cannot be unhealthy at once.
    with pytest.raises(ValueError, match="campaign_sick at 5 does not follow"):
        campaign_course(
            "sw",
            0,
            1,
            9,
            rows(
                (0, "sw", "campaign_stage", {"stage": 0}),
                (4, "sw", "campaign_affected", {"affected": 2}),
                (5, "sw", "campaign_sick", {"ill": 3, "of": 9}),
            ),
            10,
        )


def waiting(*events: tuple[Any, ...]) -> dict[str, Any]:
    """The closed campaign, with more events in the course of its work."""
    doc = deepcopy(closed())
    run = run_of(doc)
    run["events"] = sorted(
        [*run["events"], *rows(*events)], key=lambda event: (event["instant"], "task" in event["element"])
    )
    for i, event in enumerate(run["events"], 1):
        event["position"] = i
    return doc


HELD = {"reason": {"kind": "campaign", "campaign": "sw"}}


def test_only_a_sick_campaign_that_uses_the_plan_holds_a_job() -> None:
    wait = (4000, A, "task_wait", HELD)
    doc = waiting(wait, (7200, A, "task_withdrawn"))
    assert n.build_answers(doc) == doc
    other = {"reason": {"kind": "campaign", "campaign": "other"}}
    for damage in (
        waiting((3700, A, "task_wait", other), (7200, A, "task_withdrawn")),
        waiting((11000, A, "task_wait", HELD), (11500, A, "task_withdrawn")),
    ):
        with pytest.raises(ValueError, match="only a campaign that is sick and uses the plan"):
            n.build_answers(damage)


def test_a_wait_ends_with_work_or_a_withdrawal() -> None:
    wait = rows((4, A, "task_wait", HELD), (5, A, "task_wait", HELD))
    withdrawn = rows((7, A, "task_withdrawn"))
    never = rows((10, A, "task_never_started"))
    start = rows((7, A, "task_start", sets(NEW)), (9, A, "task_end", sets(NEW)))
    assert campaign_work([*wait, *withdrawn], 10).jobs == ()
    assert not campaign_work([*wait, *withdrawn], 10).waiting
    assert campaign_work([*wait, *withdrawn, *rows((8, A, "task_wait", HELD)), *never], 10).waiting
    assert len(campaign_work([*wait, *start], 10).jobs) == 1
    with pytest.raises(ValueError, match="needs its task_start, task_withdrawn or task_never_started"):
        campaign_work(wait, 10)
    for events in (withdrawn, [*wait, *withdrawn, *withdrawn], [*start, *withdrawn]):
        with pytest.raises(ValueError, match="task_withdrawn at 7 does not follow"):
            campaign_work(events, 10)


def test_an_interrupted_job_also_sets_a_field_of_a_target() -> None:
    doc = deepcopy(closed())
    run = run_of(doc)
    third = ["reload", "nodes", "C"]
    run["events"] += rows(
        (11000, third, "task_start", sets(NEW)), (11500, third, "task_interrupt", {"change": {}})
    )
    for i, event in enumerate(run["events"], 1):
        event["position"] = i
    with pytest.raises(ValueError, match="no campaign sets 'attrs.version' on"):
        n.build_answers(doc)
