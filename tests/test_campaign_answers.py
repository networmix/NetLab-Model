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
HURT, OTHER = A[1:], B[1:]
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
            **(
                {"work_effect": "none"}
                if kind in {"task_start", "task_phase", "task_end", "task_interrupt", "task_return"}
                else {}
            ),
            **({"campaigns": ["sw"]} if kind == "task_start" and more and "set" in more[0] else {}),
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
    (3600, "sw", "campaign_affected", {"affected": 1, "targets": [HURT]}),
    (3600, "sw", "campaign_sick", {"ill": 1, "of": 2, "targets": [HURT]}),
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
    }
    doc = deepcopy(projected(request, row))
    (answer,) = doc["answers"]
    (run,) = answer["result"]["studies"][0]["runs"]
    run["events"] = events
    run.update(campaigns=campaigns, values=values, tasks=tasks)
    answer["result"].update(
        campaigns=[
            {
                "campaign": "sw",
                "start": 0,
                "stages": 1,
                "targets": 2,
                "plans": ["reload", "urgent"],
                "set": {"attrs.version": NEW},
            }
        ],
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


def two_values() -> dict[str, Any]:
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
        (350, "sw", "campaign_affected", {"affected": 1, "targets": [HURT]}),
        (400, "sw", "campaign_sick", {"ill": 1, "of": 2, "targets": [HURT]}),
        (420, "sw", "campaign_affected", {"affected": 2, "targets": [OTHER]}),
        (420, "sw", "campaign_sick", {"ill": 2, "of": 2, "targets": [HURT, OTHER]}),
        (450, "sw", "campaign_closed", {"stage": 0}),
        (450, undo(A), "task_start", sets(OLD)),
        (500, undo(A), "task_still_running"),
        (500, undo(B), "task_never_started"),
    )
    return document(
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


def test_two_versions_at_once_and_a_late_closing() -> None:
    doc = two_values()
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
    (lambda run, _: run["events"][1].pop("campaigns"), "events/1/campaigns: required field"),
    (lambda run, _: run["events"][1].pop("set"), "events/1/set: required field"),
    (put("events", [3, "campaigns"], ["sw"]), "events/3/campaigns: unknown field"),
    (put("events", [1, "campaigns"], ["other"]), "campaign work starts for campaigns that use its plan"),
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
        "no campaign of the result has this target",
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


def test_the_order_of_values_in_a_step_has_no_meaning() -> None:
    doc = deepcopy(two_values())
    run = run_of(doc)
    mixed = [row for row in run["values"][0]["steps"] if len(row["counts"]) > 1]
    assert mixed
    for row in mixed:
        row["counts"].reverse()
    assert n.build_answers(doc) == doc
    # Each value still has one count, and it is the right one.
    counts = mixed[0]["counts"]
    for wrong in (
        [*counts, counts[0]],
        counts[1:],
        [{**counts[0], "count": counts[0]["count"] + 1}, *counts[1:]],
    ):
        mixed[0]["counts"] = wrong
        with pytest.raises(ValueError, match="the values disagree"):
            n.build_answers(doc)


def test_a_value_inside_a_value_has_its_own_form() -> None:
    form = '{"value": {"tag": {"number": "1/2"}, "on": {"value": true}}}'
    text = json.dumps(closed()).replace(json.dumps(OLD)[1:-1], form[1:-1])
    doc = json.loads(text)
    assert n.build_answers(doc) == doc
    for wrong in ('"1/2"', "0.5", '{"number": "2/4"}', '{"absent": true}'):
        with pytest.raises(ValueError):
            n.build_answers(json.loads(text.replace('{"number": "1/2"}', wrong)))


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
        event.pop("campaigns", None)
    with pytest.raises(ValueError, match="the event names a campaign that the result does not state"):
        n.build_answers(doc)
    run["events"] = [event for event in run["events"] if "campaign" not in event["element"]]
    assert n.build_answers(doc) == doc


@pytest.mark.parametrize(("old", "new"), [(True, 1), ([{"value": False}], [{"value": 0}]), ("1", 1)])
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
                (4, "sw", "campaign_affected", {"affected": 2, "targets": [HURT, OTHER]}),
                (5, "sw", "campaign_sick", {"ill": 3, "of": 9, "targets": [HURT, OTHER, ["nodes", "C"]]}),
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


@pytest.mark.parametrize("instant", [4000, 4500])
def test_work_that_a_gate_sent_back_can_leave_at_once(instant: int) -> None:
    """The gate returns the work that starts, and by then nothing needs it."""
    doc = waiting()
    run = run_of(doc)
    other = ["other", *A[1:]]
    doc["answers"][0]["result"]["campaigns"][0]["plans"].append("other")
    run["tasks"].append({"plan": "other", "done": 0, "not_started": 0, "not_finished": 0, "end": 0})
    more = rows(
        (4000, other, "task_start", sets(NEW)),
        (4000, other, "task_return", {"reason": {"kind": "busy"}, "change": {}}),
        (instant, other, "task_withdrawn"),
    )
    at = next(i for i, event in enumerate(run["events"]) if event["instant"] > 4000)
    run["events"][at:at] = more
    for i, event in enumerate(run["events"], 1):
        event["position"] = i
    if instant == 4000:
        assert n.build_answers(doc) == doc
    else:
        with pytest.raises(ValueError, match="a target leaves the queue when"):
            n.build_answers(doc)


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
    with pytest.raises(ValueError, match="no campaign of the result has this target"):
        n.build_answers(doc)


def test_a_campaign_hurts_no_new_target_while_another_has_them_all() -> None:
    taken = [
        (0, "sw", "campaign_stage", {"stage": 0}),
        (20, "sw", "campaign_displaced"),
        (30, "sw", "campaign_affected", {"affected": 1, "targets": [HURT]}),
        (40, "sw", "campaign_restored"),
        (50, "sw", "campaign_affected", {"affected": 1, "targets": [HURT]}),
    ]

    def course(events: list[tuple[Any, ...]]) -> list[list[int]]:
        return campaign_course("sw", 0, 1, 2, rows(*events), 100)["affected"]

    before = [taken[0], (20, *taken[2][1:]), *taken[1:2], taken[3]]
    assert course(before) == [[20, 1]]
    assert course([*taken[:2], *taken[3:]]) == [[50, 1]]
    for late in (taken[:3], [*taken[:2], (20, *taken[2][1:])]):
        with pytest.raises(ValueError, match="campaign_affected at .* does not follow"):
            course(late)


def test_campaigns_have_all_the_targets_that_their_work_changes() -> None:
    doc = deepcopy(closed())
    result = doc["answers"][0]["result"]
    run = run_of(doc)
    result["campaigns"][0]["targets"] = 1
    for event in run["events"]:
        if event["kind"] == "campaign_sick":
            event["of"] = 1
    run["campaigns"][0]["sick"] = [[3600, 7200, 1, 1]]
    with pytest.raises(ValueError, match="more targets than the campaigns have"):
        n.build_answers(doc)
    # Another campaign has the second target, but not the plan that works on it.
    late: dict[str, Any] = {"campaign": "late", "start": 12000, "stages": 1, "targets": 1, "plans": ["x"]}
    late["set"] = {"attrs.version": NEW}
    result["campaigns"].append(late)
    row: dict[str, Any] = {
        "campaign": "late",
        "stages": [],
        "sick": [],
        "affected": [],
        "displaced": [],
        "finished": None,
    }
    run["campaigns"].append({**row, "outcome": "not_started", "end": None})
    run["tasks"].append({"plan": "x", "done": 0, "not_started": 0, "not_finished": 0, "end": 0})
    with pytest.raises(ValueError, match="plan 'reload' works on more targets than its campaigns have"):
        n.build_answers(doc)
    late["plans"] = ["reload", "urgent", "x"]
    assert n.build_answers(doc) == doc


@pytest.mark.parametrize(
    ("events", "fits"),
    [
        # The campaign is closed at 7200, and the target no longer needs the work it waits for.
        ([(4000, A, "task_wait", HELD), (7200, A, "task_withdrawn")], True),
        # Nothing happens at 4500 that could change what the target needs.
        ([(4000, A, "task_wait", HELD), (4500, A, "task_withdrawn")], False),
        # Work through another plan of the same target ends then, and gives it what it needs.
        ([(8000, A, "task_wait", {"reason": {"kind": "busy"}}), (10800, A, "task_withdrawn")], True),
    ],
)
def test_a_target_leaves_the_queue_when_its_need_ends(events: list[tuple[Any, ...]], fits: bool) -> None:
    doc = waiting(*events)
    if fits:
        assert n.build_answers(doc) == doc
        run = run_of(doc)
        left = next(event for event in run["events"] if event["kind"] == "task_withdrawn")
        run["events"].remove(left)
        first = next(i for i, event in enumerate(run["events"]) if event["instant"] == left["instant"])
        run["events"].insert(first, left)
        for i, event in enumerate(run["events"], 1):
            event["position"] = i
    with pytest.raises(ValueError, match="a target leaves the queue when"):
        n.build_answers(doc)


def test_work_of_a_campaign_names_its_plan_and_target() -> None:
    foreign = ["reload", "nodes", "Z"]
    with pytest.raises(ValueError, match="no campaign of the result has this target"):
        n.build_answers(waiting((4000, foreign, "task_wait", HELD), (7200, foreign, "task_withdrawn")))
    doc = waiting((4000, A, "task_wait", HELD), (7200, A, "task_withdrawn"))
    next(event for event in run_of(doc)["events"] if event["kind"] == "task_withdrawn")["cause"] = "urgent"
    with pytest.raises(ValueError, match="the cause of a task's event is its plan"):
        n.build_answers(doc)


def test_a_withdrawal_needs_a_campaign_even_without_a_table_of_tasks() -> None:
    doc = deepcopy(closed())
    result, run = doc["answers"][0]["result"], run_of(doc)
    del result["campaigns"], result["fields"], run["campaigns"], run["values"], run["tasks"]
    run["events"] = rows((7200, A, "task_withdrawn"))
    with pytest.raises(ValueError, match="only the work of a campaign"):
        n.build_answers(doc)
    run["events"] = []
    assert n.build_answers(doc) == doc


def test_events_name_the_targets_that_are_hurt_and_ill() -> None:
    def course(*events: tuple[Any, ...]) -> dict[str, Any]:
        first = (0, "sw", "campaign_stage", {"stage": 0})
        return campaign_course("sw", 0, 1, 2, rows(first, *events), 100)

    def hurt(instant: int, affected: int, *targets: list[str]) -> tuple[Any, ...]:
        return instant, "sw", "campaign_affected", {"affected": affected, "targets": list(targets)}

    def ill(instant: int, count: int, *targets: list[str]) -> tuple[Any, ...]:
        return instant, "sw", "campaign_sick", {"ill": count, "of": 2, "targets": list(targets)}

    # B falls ill as A gets well: another target, the same number, and one interval.
    row = course(hurt(10, 1, HURT), ill(10, 1, HURT), hurt(20, 2, OTHER), ill(20, 1, OTHER))
    assert (row["sick"], row["affected"]) == ([[10, 100, 1, 2]], [[10, 1], [20, 2]])
    for events in (
        [hurt(10, 2, HURT)],
        [hurt(10, 1, HURT), hurt(20, 2, HURT)],
        [hurt(10, 1, HURT, OTHER)],
        [hurt(10, 1)],
        [hurt(10, 1, HURT), ill(10, 1, OTHER)],
        [hurt(10, 2, HURT, OTHER), ill(10, 1, HURT, OTHER)],
        [hurt(10, 2, HURT, OTHER), ill(10, 2, HURT)],
    ):
        with pytest.raises(ValueError, match="does not follow"):
            course(*events)
    with pytest.raises(ValueError, match="names a target twice"):
        course(hurt(10, 2, HURT, HURT))


def test_a_hurt_target_is_one_of_the_campaigns() -> None:
    doc = deepcopy(closed())
    for event in run_of(doc)["events"]:
        if "targets" in event:
            event["targets"] = [["nodes", "Z"]]
    with pytest.raises(ValueError, match="no campaign of the result has this target"):
        n.build_answers(doc)


def test_work_gives_a_target_its_own_first_value_or_that_of_a_campaign() -> None:
    doc = deepcopy(closed())
    result = doc["answers"][0]["result"]
    # `B` starts with 39, which only `B` can go back to.
    result["fields"][0]["initial"] = [
        {**OLD, "targets": [["nodes", "A"]]},
        {"value": 39, "targets": [["nodes", "B"]]},
    ]
    for event in run_of(doc)["events"]:
        if event["element"].get("task") == ["urgent", "nodes", "A"] and "set" in event:
            event["set"] = {"attrs.version": {"value": 39}}
    with pytest.raises(ValueError, match="did not have it at zero"):
        n.build_answers(doc)
    unknown = deepcopy(closed())
    unknown["answers"][0]["result"]["campaigns"][0]["set"]["attrs.other"] = NEW
    with pytest.raises(ValueError, match="states no such field"):
        n.build_answers(unknown)


@pytest.mark.parametrize(
    ("given", "message"),
    [
        ({}, "set: write at least one field"),
        ({"capacity": {"value": -1}}, "set/capacity: a capacity is a number above zero"),
        ({"capacity": {"number": "-1/2"}}, "set/capacity: a capacity is a number above zero"),
        ({"capacity": {"value": 0}}, "set/capacity: a capacity is a number above zero"),
        ({"capacity": {"value": True}}, "set/capacity: a capacity is a number above zero"),
        ({"capacity": {"value": "hi"}}, "set/capacity: a capacity is a number above zero"),
        ({"capacity": {"absent": True}}, "set/capacity: a campaign gives a value"),
        ({"capacity": {"number": "41/2"}}, None),
    ],
)
def test_the_values_of_a_campaign_are_checked_without_any_work(
    given: dict[str, Any], message: str | None
) -> None:
    doc = document([], 1000, [], [], [])
    result = doc["answers"][0]["result"]
    run = run_of(doc)
    result["campaigns"][0].update(start=1000, set=given)
    initial = [{"value": 20, "targets": [["links", "A-B"], ["links", "A-C"]]}]
    result["fields"] = [{"field": "capacity", "initial": initial}]
    stated: dict[str, Any] = {"campaign": "sw", "stages": [], "sick": [], "affected": [], "displaced": []}
    run["campaigns"] = [{**stated, "finished": None, "outcome": "not_started", "end": None}]
    steps = [step(0, 1000, ({"value": 20}, 2))]
    run["values"] = [{"field": "capacity", "steps": steps, "most": 1, "most_time": 1000}]
    zero = {"done": 0, "not_started": 0, "not_finished": 0, "end": 0}
    run["tasks"] = [{"plan": "reload", **zero}, {"plan": "urgent", **zero}]
    if message is None:
        assert n.build_answers(doc) == doc
        initial[0]["value"] = 0
        with pytest.raises(ValueError, match="fields/0/initial/0: a capacity is a number above zero"):
            n.build_answers(doc)
        initial[0].update(value=20, targets=[["links", "A-B"], ["nodes", "A"]])
        with pytest.raises(ValueError, match="only links have a capacity"):
            n.build_answers(doc)
    else:
        with pytest.raises(ValueError, match=message):
            n.build_answers(doc)
