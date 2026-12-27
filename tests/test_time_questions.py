"""Time declarations and question binding without any simulator."""

from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
import yaml

import netlab_model as n

EXAMPLE = Path(__file__).parent / "data" / "time-maintenance.yaml"


@pytest.mark.parametrize("from_yaml", [True, False])
def test_time_maintenance_programme(from_yaml: bool, tmp_path: Path) -> None:
    model = n.read_model(EXAMPLE) if from_yaml else n.build_model(yaml.safe_load(EXAMPLE.read_text()))
    saved = tmp_path / "model.netlab"
    n.save_model(model, saved)
    request = n.ask(n.load_model(saved), "programme")
    time = request.time
    assert request.solver == "netlab-sim" and time is not None
    assert (time.unit, time.horizon) == ("s", 172800)
    assert time.detection_time(model, 0) == Fraction(1, 20)
    assert time.fib_update_time(model, 0) == Fraction(1, 5)
    assert time.spf_delay(model, 0) == Fraction(1, 20)
    assert [(fault.start, fault.end, fault.causes) for fault in time.outages] == [
        (7200, 10800, (("down", ("carrier-cd", "links", 4)),))
    ]
    (process,) = time.processes
    assert (process.kind, model.links.addresses[process.row]) == ("links", "C-D")
    assert (process.uptime.mean, process.uptime.distribution, process.uptime.parameter) == (
        1000000,
        "exponential",
        None,
    )
    assert (process.repair.mean, process.repair.distribution, process.repair.parameter) == (
        7200,
        "exponential",
        None,
    )
    (plan,) = time.maintenance
    assert plan.name == "upgrade"
    assert time.limits == (n.AvailabilityLimit("west", "nodes", 1),)
    assert plan.windows == (n.Window(0, 28800), n.Window(86400, 115200))
    assert plan.gate == ("operating/one-more-cut",)
    assert [(task.identity, task.duration, task.rank) for task in plan.tasks] == [
        (("upgrade", "nodes", name), 1800, (rank,)) for name, rank in (("B", 1), ("C", 2), ("E", 3))
    ]
    each = n.ask(model, "each-task")
    assert each.time is not None and each.time.task_alone
    assert tuple(state.tasks for state in each.states) == tuple(
        (("upgrade", "nodes", name),) for name in ("B", "C", "E")
    )
    assert tuple(study.state for study in each.studies) == (0, 1, 2)
    assert each.time.maintenance[0].gate == ()
    assert each.time.maintenance[0].windows is None


def time_document() -> dict[str, Any]:
    return {
        "network": {
            "nodes": {"A": {"detection_time": 0}, "B": {"detection_time": 0}},
            "links": {"ab": {"ends": ["A", "B"], "capacity": 10}},
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths", "admission": "none"}}},
        "demands": {"d": {"source": "A", "destination": "B", "rate": 5}},
        "questions": {"q": {"type": "loss_over_time", "demands": "d", "horizon": 250}},
    }


def test_cut_requires_detection_on_live_ends() -> None:
    doc = time_document()
    doc["failures"] = {"cut": {"links": "ab"}}
    doc["questions"]["q"]["failures"] = ["cut"]
    request = n.ask(n.build_model(doc), "q")
    assert request.time is not None and request.time.detection_time(request.model, 1) == 0
    del doc["network"]["nodes"]["B"]["detection_time"]
    with pytest.raises(n.Refused) as exc:
        n.ask(n.build_model(doc), "q")
    (issue,) = exc.value.refusals
    assert (issue.rule, issue.elements, issue.places[0].key_path) == (
        "missing-fact",
        ("B",),
        ("network", "nodes", "B", "detection_time"),
    )


@pytest.mark.parametrize(
    ("field", "value", "rule", "path"),
    [
        ("horizon", None, "missing-fact", ("questions", "q", "horizon")),
        ("horizon", 0, "range", ("questions", "q", "horizon")),
        ("detection_time", -1, "range", ("network", "nodes", "A", "detection_time")),
        (
            "time_to_failure",
            {"mean": 100, "distribution": "weibull"},
            "missing-fact",
            ("network", "nodes", "A", "time_to_failure", "shape"),
        ),
        (
            "time_to_failure",
            {"mean": 100, "distribution": "exponential", "sigma": 1},
            "rule-refused",
            ("network", "nodes", "A", "time_to_failure", "sigma"),
        ),
    ],
)
def test_time_operands_refused_at_the_field(
    field: str,
    value: object,
    rule: str,
    path: tuple[str, ...],
) -> None:
    doc = time_document()
    if field == "horizon":
        if value is None:
            del doc["questions"]["q"][field]
        else:
            doc["questions"]["q"][field] = value
    else:
        doc["network"]["nodes"]["A"][field] = value
    with pytest.raises(n.Refused) as exc:
        n.build_model(doc)
    assert [(issue.rule, issue.places[0].key_path) for issue in exc.value.refusals] == [(rule, path)]


@pytest.mark.parametrize("effect", ["drop", "down"])
def test_nobody_drains_a_failure_unless_a_policy_says_so(effect: str) -> None:
    doc = time_document()
    doc["failures"] = {"fault": {"links": "ab", "effect": effect}}
    question = doc["questions"]["q"]
    question.pop("failures", None)
    question["outages"] = [{"failures": "fault", "start": 0}]
    unwritten = n.build_model(doc)
    doc["health"] = {"report": {"links": "ab", "require": {"min_passing": "100%"}}}
    reported = n.build_model(doc)
    for model, policies in ((unwritten, 0), (reported, 1)):
        time = n.ask(model, "q").time
        assert time is not None
        # A policy without phases only reports.
        assert [policy.phases for policy in time.health] == [()] * policies
        resolver = n.TimeCaseResolver(model)
        assert resolver.resolve(time.outages).drains == n.PlanState()
        assert [len(breaches) for breaches in resolver.broken(time.outages)] == [1] * policies


def test_tasks_need_no_order() -> None:
    doc = yaml.safe_load(EXAMPLE.read_text())
    plan = doc["maintenance"]["upgrade"]
    del plan["gate"], plan["order"]
    request = n.ask(n.build_model(doc), "programme")
    assert request.time is not None
    assert [task.rank for task in request.time.maintenance[0].tasks] == [(), (), ()]


def test_ranks_of_competing_tasks_are_left_to_the_run() -> None:
    # Whether two tasks compete is known only at the instant when one of them has to wait.
    doc = yaml.safe_load(EXAMPLE.read_text())
    doc["maintenance"]["upgrade"]["order"] = ["attrs.site", "attrs.depot"]
    time = n.ask(n.build_model(doc), "programme").time
    assert time is not None
    assert [task.rank for task in time.maintenance[0].tasks] == [
        ("west", None),
        ("west", None),
        ("east", None),
    ]


def test_time_task_map_refuses_any_two() -> None:
    doc = yaml.safe_load(EXAMPLE.read_text())
    doc["questions"]["each-task"]["maintenance"]["upgrade"]["any"] = 2
    with pytest.raises(n.Refused) as exc:
        n.build_model(doc)
    (issue,) = exc.value.refusals
    assert issue.rule == "range"
    assert issue.places[0].key_path == ("questions", "each-task", "maintenance", "upgrade", "any")


def test_each_task_only_reads_the_task_duration() -> None:
    doc = yaml.safe_load(EXAMPLE.read_text())
    del doc["questions"]["programme"]
    plan = doc["maintenance"]["upgrade"]
    plan.update(order=["attrs.missing"], gate=["does-not-exist"])
    request = n.ask(n.build_model(doc), "each-task")
    assert len(request.states) == 3 and request.time is not None
    assert request.time.maintenance[0].gate == ()
    assert [task.rank for task in request.time.maintenance[0].tasks] == [(), (), ()]


def test_task_rank_keeps_numeric_decimal_order_through_both_doors(tmp_path: Path) -> None:
    text = EXAMPLE.read_text().replace("rank: 1,", "rank: 0.100000000000000001,")
    path = tmp_path / "ranks.yaml"
    path.write_text(text, encoding="utf-8")
    for model in (n.read_model(path), n.build_model(yaml.safe_load(text))):
        request = n.ask(model, "programme")
        assert request.time is not None
        before, after, _ = request.time.maintenance[0].tasks
        assert before.rank == (Fraction(1, 10),) and after.rank == (2,)
        assert before.rank < after.rank


@pytest.mark.parametrize("stated", [{"random_failures": {"links": "ab"}}, {"random_failures.links": "ab"}])
def test_random_failures_that_only_a_rule_states_run(stated: dict[str, Any]) -> None:
    doc = time_document()
    law = {"time_to_failure": {"mean": 5}, "time_to_repair": {"mean": 1}}
    doc["rules"] = [*doc.get("rules", []), {"links": "ab", "set": law}, {"questions": "q", "set": stated}]
    doc["failures"] = {**doc.get("failures", {}), "half": {"links": "ab", "probability": 0.5}}
    doc["questions"]["q"].update(failures="half", seed=1, iterations=2)
    time = n.ask(n.build_model(doc), "q").time
    assert time is not None
    assert [process.kind for process in time.processes] == ["links"]
