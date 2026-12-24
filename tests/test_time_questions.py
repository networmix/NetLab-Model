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
    assert plan.limits == ((1, (0, 0, 1)),)
    assert plan.windows == ((0, 28800), (86400, 115200))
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
    assert each.time.maintenance[0].limits == ()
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
def test_nobody_mitigates_a_drop_unless_a_time_is_written(effect: str) -> None:
    doc = time_document()
    doc["failures"] = {"fault": {"links": "ab", "effect": effect}}
    question = doc["questions"]["q"]
    question.pop("failures", None)
    question["outages"] = [{"failures": "fault", "start": 0}]
    unwritten = n.build_model(doc)
    doc["network"]["links"]["ab"]["mitigation_time"] = "never"
    never = n.build_model(doc)
    cases: list[n.EffectiveTimeCase] = []
    for model in (unwritten, never):
        time = n.ask(model, "q").time
        assert time is not None
        (fault,) = time.outages
        resolver = n.TimeCaseResolver(model)
        assert resolver.mitigation_time(fault, 0) == "never"
        case = resolver.resolve((fault,), mitigations=(fault,))
        assert case.drains == n.PlanState()
        cases.append(case)
    assert cases[0].failures == cases[1].failures


@pytest.mark.parametrize("limits", [False, True])
def test_independent_tasks_need_no_order(limits: bool) -> None:
    doc = yaml.safe_load(EXAMPLE.read_text())
    plan = doc["maintenance"]["upgrade"]
    del plan["gate"], plan["order"]
    if limits:
        doc["network"]["nodes"]["C"]["attrs"]["site"] = "centre"
    else:
        del plan["limits"]
    request = n.ask(n.build_model(doc), "programme")
    assert request.time is not None
    assert [task.rank for task in request.time.maintenance[0].tasks] == [(), (), ()]


def test_competing_tasks_tie_on_site() -> None:
    doc = yaml.safe_load(EXAMPLE.read_text())
    plan = doc["maintenance"]["upgrade"]
    del plan["gate"]
    plan["order"] = ["attrs.site"]
    with pytest.raises(n.Refused, match="tied ranks") as exc:
        n.build_model(doc)
    assert exc.value.refusals[0].elements == ("B", "C")


def test_gate_requires_ranks_across_records() -> None:
    doc = yaml.safe_load(EXAMPLE.read_text())
    plan = doc["maintenance"]["upgrade"]
    plan["select"]["nodes"] = ["B"]
    doc["maintenance"]["second"] = {"select": {"nodes": "C"}, "drain": "hard", "duration": 1800}
    doc["questions"]["programme"]["maintenance"] += ["second"]
    with pytest.raises(n.Refused, match="missing ranks") as exc:
        n.build_model(doc)
    assert exc.value.refusals[0].elements == ("C", "B")
    doc["maintenance"]["second"]["order"] = ["attrs.rank"]
    assert n.ask(n.build_model(doc), "programme").time is not None


def test_gate_compares_tasks_even_if_their_start_order_would_not_change() -> None:
    doc = yaml.safe_load(EXAMPLE.read_text())
    doc["network"]["nodes"]["S"] = {"detection_time": 0.05, "fib_update_time": 0.2}
    for node in ("B", "C"):
        doc["network"]["links"][f"S-{node}"] = {"ends": ["S", node], "capacity": 10}
    doc["demands"]["side"] = {"source": "A", "destination": "S", "rate": 1}
    doc["questions"]["operating"]["questions"]["one-more-cut"]["max_loss"].append(
        {"demands": "side", "limit": 0}
    )
    plan = doc["maintenance"]["upgrade"]
    plan["select"]["nodes"] = ["B", "E"]
    del plan["limits"], plan["order"]
    with pytest.raises(n.Refused, match="missing ranks") as exc:
        n.build_model(doc)
    assert exc.value.refusals[0].elements == ("B", "E")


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
    del doc["network"]["nodes"]["B"]["attrs"]["site"]
    plan = doc["maintenance"]["upgrade"]
    plan.update(order=["attrs.missing"], gate="does-not-exist")
    request = n.ask(n.build_model(doc), "each-task")
    assert len(request.states) == 3 and request.time is not None
    assert request.time.maintenance[0].limits == ()
    assert request.time.maintenance[0].gate == ()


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
