"""Resolve timed changes and test the independent renewal streams."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from fractions import Fraction
from math import exp, log, log1p, sqrt
from pathlib import Path
from random import Random
from statistics import NormalDist
from typing import Any, TypeVar

import pytest
from _case_labels import case_labels
from test_time_questions import time_document

import netlab_model as n


def draw(doc: dict[str, Any]) -> tuple[n.Request, tuple[tuple[n.TimedFault, ...], ...]]:
    request = n.ask(n.build_model(doc), "q")
    (study,) = request.studies
    time = request.time
    assert time is not None
    assert study.kind == "drawn" and study.iterations == 2 and study.seed == 3
    assert study.cases.occurrences == (2,) and study.cases.chances is None
    control, *runs = study.time_runs
    assert control.control and control.initial.causes == () and control.occurrence is None
    assert control.count == 0 and not tuple(control.process_faults(request.model, time))
    assert [(run.case, run.occurrence, run.count, run.control) for run in runs] == [
        (0, 0, 1, False),
        (0, 1, 1, False),
    ]
    return request, tuple(tuple(item.process_faults(request.model, time)) for item in runs)


def streams(seed: int, occurrence: int) -> tuple[Random, Random]:
    """The uptimes and the repairs of link ab have a stream each."""
    uptime, repair = (
        Random(f'[{seed},{occurrence},["links","ab","{field}"]]'.encode())
        for field in ("time_to_failure", "time_to_repair")
    )
    return uptime, repair


_Time = TypeVar("_Time", float, Fraction)


def renewals(
    uptime: Callable[[], _Time], repair: Callable[[], _Time], horizon: float
) -> list[tuple[_Time, _Time]]:
    """Alternate the two durations from a healthy start until a failure would start at the horizon."""
    faults: list[tuple[_Time, _Time]] = []
    start = uptime()
    while start < horizon:
        end = start + repair()
        faults.append((start, end))
        start = end + uptime()
    return faults


def link_process(uptime: Mapping[str, object], repair: Mapping[str, object]) -> dict[str, Any]:
    doc = time_document()
    doc["network"]["links"]["ab"].update(time_to_failure=uptime, time_to_repair=repair)
    doc["questions"]["q"].update(random_failures={"links": "**"}, seed=3, iterations=2)
    return doc


_MODE_NODES = ("C", "D", "E", "F")


def _initial_mode_studies() -> dict[str, Any]:
    # A renewal process makes the time study retain every draw, not just case counts and first traces.
    doc = link_process({"mean": 100}, {"mean": 10})
    doc["network"]["nodes"].update({node: {"detection_time": 0} for node in _MODE_NODES})
    doc["failures"] = {
        "p": {"modes": [{"weight": 1, "failures": [{"nodes": node}]} for node in _MODE_NODES]},
    }
    doc["questions"]["q"].update(failures="p", iterations=999, seed=11)
    doc["questions"]["exact"] = {"type": "placement", "demands": "d", "failures": "p"}
    return doc


def _drawn_nodes(model: n.Model) -> list[str]:
    (study,) = n.ask(model, "q").studies
    control, *runs = study.time_runs
    assert control.control and control.occurrence is None
    assert [run.occurrence for run in runs] == list(range(999))
    return [case_labels(model, study.cases)[run.case][0][1] for run in runs]


def test_adjacent_study_seeds_draw_independent_modes(tmp_path: Path) -> None:
    doc = _initial_mode_studies()
    model = n.build_model(doc)
    first = _drawn_nodes(model)
    doc["questions"]["q"]["seed"] = 12
    second = _drawn_nodes(n.build_model(doc))

    for left in (first, first[1:]):
        pairs = list(zip(left, second[: len(left)], strict=True))
        matches = sum(a == b for a, b in pairs)
        # Independent equal-weight modes match with probability 4 * (1/4)**2 = 1/4.
        mean = len(pairs) / 4
        sigma = sqrt(len(pairs) * (1 / 4) * (3 / 4))
        assert abs(matches - mean) <= 4 * sigma, (len(pairs), matches, mean)

    for seed, observed in [(11, first), (12, second)]:
        # The first uniform falls in one of four intervals of width 1/4.
        expected = [_MODE_NODES[int(4 * Random(f"[{seed},{i}]".encode()).random())] for i in range(999)]
        assert observed == expected

    assert _drawn_nodes(model) == first
    path = tmp_path / "study.yaml"
    path.write_text(n.write_model(model), encoding="utf-8")
    script = """
import json
import sys
import netlab_model as n

assert n.__file__ == sys.argv[2]
model = n.read_model(sys.argv[1])
study, = n.ask(model, "q").studies
labels = [n.cause_labels(model, causes) for causes in study.cases.causes]
print(json.dumps([labels[run.case][0][1] for run in study.time_runs if not run.control]))
"""
    assert n.__file__ is not None
    for hash_seed in ("1", "2"):
        output = subprocess.check_output(
            [sys.executable, "-c", script, str(path), n.__file__],
            env={**os.environ, "PYTHONHASHSEED": hash_seed},
            text=True,
            timeout=5,
        )
        assert json.loads(output) == first


def test_exact_study_needs_no_draw_stream() -> None:
    model = n.build_model(_initial_mode_studies())
    (study,) = n.ask(model, "exact").studies
    assert (study.kind, study.seed, study.iterations) == ("exact", None, None)
    assert study.cases.chances == (0, *(Fraction(1, 4) for _ in _MODE_NODES))
    assert study.cases.occurrences is None and study.cases.traces is None
    assert tuple(model.nodes.address(study.cases.nodes.targets_at(i)) for i in range(5)) == (
        [],
        *([node] for node in _MODE_NODES),
    )


@pytest.mark.parametrize("horizon", [250, 210])
def test_constant_process_has_two_faults_then_restores_the_case(horizon: int) -> None:
    doc = link_process(
        {"mean": 100, "distribution": "constant"},
        {"mean": 10, "distribution": "constant"},
    )
    doc["questions"]["q"]["horizon"] = horizon
    request, histories = draw(doc)
    resolver = n.TimeCaseResolver(request.model)
    intact = resolver.resolve(())
    assert intact == n.EffectiveTimeCase(n.CaseRows(), n.PlanState())
    expected = [(100, 110, (("down", ("ab", "links", 0)),))]
    if horizon == 250:
        expected.append((210, 220, (("down", ("ab", "links", 0)),)))
    for history in histories:
        assert [(fault.start, fault.end, fault.causes) for fault in history] == expected
        for fault in history:
            assert resolver.resolve((fault,)) == n.EffectiveTimeCase(n.CaseRows(links=(0,)), n.PlanState())
            assert resolver.resolve(()) == intact


@pytest.mark.parametrize(
    ("horizon", "uptime", "start"),
    [
        (0.1, 0.1, None),
        (0.25, 0.25, None),
        (0.3, 0.3, None),
        (0.7, 0.7, None),
        (0.3, 0.29999999999999993, Fraction("0.29999999999999993")),
        (0.3, 0.30000000000000004, None),
    ],
)
def test_constant_failure_starts_strictly_before_horizon(
    horizon: float, uptime: float, start: Fraction | None
) -> None:
    doc = link_process({"mean": uptime, "distribution": "constant"}, {"mean": 1, "distribution": "constant"})
    doc["questions"]["q"]["horizon"] = horizon
    _, histories = draw(doc)
    expected = [] if start is None else [(start, start + 1)]
    for history in histories:
        assert [(fault.start, fault.end) for fault in history] == expected


@pytest.mark.parametrize("horizon", [0.25, 0.7])
def test_constant_repairs_and_later_starts_use_exact_times(horizon: float) -> None:
    doc = link_process({"mean": 0.1, "distribution": "constant"}, {"mean": 0.2, "distribution": "constant"})
    doc["questions"]["q"]["horizon"] = horizon
    _, histories = draw(doc)
    # The first repair ends at 0.3 even if it is past the horizon. The third start is exactly 0.7.
    expected = [(Fraction(1, 10), Fraction(3, 10))]
    if horizon == 0.7:
        expected.append((Fraction(2, 5), Fraction(3, 5)))
    for history in histories:
        assert [(fault.start, fault.end) for fault in history] == expected


@pytest.mark.parametrize(
    ("repair", "horizon", "end"), [(1e16, 10**16 + 1, 10**16 + 1), (1e20, 2, 10**20 + 1)]
)
def test_process_stops_at_a_repair_that_covers_the_horizon(repair: float, horizon: int, end: int) -> None:
    doc = link_process({"mean": 1, "distribution": "constant"}, {"mean": repair, "distribution": "constant"})
    doc["questions"]["q"]["horizon"] = horizon
    _, histories = draw(doc)
    for history in histories:
        assert [(fault.start, fault.end) for fault in history] == [(1, end)]


@pytest.mark.parametrize(("constant_uptime", "horizon"), [(True, 2), (False, 3)])
def test_mixed_process_adds_the_same_draws_to_exact_constants(constant_uptime: bool, horizon: int) -> None:
    constant = {"mean": 0.3, "distribution": "constant"}
    sampled = {"mean": 1}
    uptime, repair = (constant, sampled) if constant_uptime else (sampled, constant)
    doc = link_process(uptime, repair)
    doc["questions"]["q"]["horizon"] = horizon
    _, histories = draw(doc)
    assert any(histories)
    c = Fraction(3, 10)
    for i, history in enumerate(histories):
        rng = streams(3, i)[constant_uptime]

        def drawn() -> Fraction:
            return Fraction(-log1p(-rng.random()))

        expected = renewals(*((lambda: c, drawn) if constant_uptime else (drawn, lambda: c)), horizon)
        assert [(fault.start, fault.end) for fault in history] == expected


def test_physical_process_only_cuts_two_of_three_circuits() -> None:
    doc = time_document()
    doc["physical"] = {
        "A-site": {},
        "B-site": {},
        "P": {
            "ends": ["A-site", "B-site"],
            "time_to_failure": {"mean": 100, "distribution": "constant"},
            "time_to_repair": {"mean": 10, "distribution": "constant"},
        },
        "Q": {"ends": ["A-site", "B-site"]},
    }
    doc["network"]["nodes"]["A"]["location"] = "A-site"
    doc["network"]["nodes"]["B"]["location"] = "B-site"
    doc["network"]["links"]["ab"].update(capacity=75, via={"P": 2, "Q": 1})
    doc["demands"]["d"]["rate"] = 50
    doc["questions"]["q"].update(random_failures={"physical": "P"}, seed=3, iterations=2)
    request, histories = draw(doc)
    resolver = n.TimeCaseResolver(request.model)
    for history in histories:
        for fault, period in zip(history, [(100, 110), (210, 220)], strict=True):
            assert (fault.start, fault.end) == period
            effect, (_, kind, row) = fault.causes[0]
            assert effect == "down" and kind == "physical" and isinstance(row, int)
            assert request.model.physical.addresses[row] == "P"
            cut = resolver.resolve((fault,))
            assert cut.failures == n.CaseRows(circuits=((0, row, 2),))
            assert cut.drains == n.PlanState()
            assert n.case_capacities(request.model, request.network, cut.failures.circuits) == {0: (25, 25)}
        assert resolver.resolve(()).failures == n.CaseRows()


_EXPONENTIAL = (
    [
        (81.727835, 91.727835),
        (93.150683, 103.150683),
        (269.381679, 279.381679),
        (491.188207, 501.188207),
    ],
    [(369.50318, 379.50318), (453.163867, 463.163867)],
)
_WEIBULL_LOGNORMAL: tuple[list[tuple[float, float]], ...] = (
    [
        (33.397195, 34.451521),
        (34.461643, 37.164549),
        (175.328269, 179.373427),
        (403.683454, 408.957247),
        (412.249127, 435.616744),
    ],
    [],
)


@pytest.mark.parametrize(
    ("uptime", "repair", "expected"),
    [
        ({"mean": 100}, {"mean": 10, "distribution": "constant"}, _EXPONENTIAL),
        (
            {"mean": 100, "distribution": "weibull", "shape": 1},
            {"mean": 10, "distribution": "constant"},
            _EXPONENTIAL,
        ),
        (
            {"mean": 100, "distribution": "weibull", "shape": 0.5},
            {"mean": 10, "distribution": "lognormal", "sigma": 1},
            _WEIBULL_LOGNORMAL,
        ),
    ],
)
def test_reference_streams_survive_another_link(
    uptime: dict[str, object],
    repair: dict[str, object],
    expected: tuple[list[tuple[float, float]], ...],
) -> None:
    reference = tuple([(Fraction(str(start)), Fraction(str(end))) for start, end in run] for run in expected)
    doc = link_process(uptime, repair)
    doc["questions"]["q"]["horizon"] = 500
    histories: list[tuple[tuple[n.TimedFault, ...], ...]] = []
    for added in (False, True):
        if added:
            # Sort before ab so the original link is no longer at the same row.
            doc["network"]["links"]["aa"] = {
                "ends": ["A", "B"],
                "capacity": 10,
                "time_to_failure": uptime,
                "time_to_repair": repair,
            }
        model, faults = draw(doc)
        ab = model.model.links.addresses.index("ab")
        picked = tuple(
            tuple(fault for fault in history if fault.causes == (("down", ("ab", "links", ab)),))
            for history in faults
        )
        assert (
            tuple(
                [(round(Fraction(fault.start), 6), round(Fraction(fault.end), 6)) for fault in run]
                for run in picked
            )
            == reference
        )
        histories.append(picked)
    assert tuple(tuple((item.start, item.end) for item in seq) for seq in histories[0]) == tuple(
        tuple((item.start, item.end) for item in seq) for seq in histories[1]
    )


def test_another_repair_law_keeps_every_uptime() -> None:
    laws: list[dict[str, object]] = [
        {"mean": 10, "distribution": "constant"},
        {"mean": 10},
        {"mean": 30, "distribution": "lognormal", "sigma": 1},
    ]
    uptimes: list[list[list[float]]] = []
    for law in laws:
        doc = link_process({"mean": 100}, law)
        doc["questions"]["q"]["horizon"] = 5000
        _, histories = draw(doc)
        runs: list[list[float]] = []
        for history in histories:
            ends = [0.0, *(float(fault.end) for fault in history)]
            runs.append([float(fault.start) - end for fault, end in zip(history, ends)])
        uptimes.append(runs)
    for run in range(2):
        count = min(len(law[run]) for law in uptimes)
        assert count > 20
        ups, _ = streams(3, run)
        expected = [-log1p(-ups.random()) * 100 for _ in range(count)]
        for law in uptimes:
            assert law[run][:count] == pytest.approx(expected, rel=1e-9)


def test_shape_one_draws_exactly_the_exponential_up_times() -> None:
    repair = {"mean": 10, "distribution": "constant"}
    _, exp = draw(link_process({"mean": 100}, repair))
    _, weibull = draw(link_process({"mean": 100, "distribution": "weibull", "shape": 1}, repair))
    assert weibull == exp


def test_lognormal_uses_arithmetic_means_in_both_streams() -> None:
    uptime = {"mean": 30, "distribution": "lognormal", "sigma": 1.1}
    repair = {"mean": 10, "distribution": "lognormal", "sigma": 0.8}
    _, histories = draw(link_process(uptime, repair))
    for i, history in enumerate(histories):
        ups, repairs = streams(3, i)
        normal = NormalDist()
        expected = renewals(
            lambda: exp(log(30) - 1.1 * 1.1 / 2 + 1.1 * normal.inv_cdf(ups.random())),
            lambda: exp(log(10) - 0.8 * 0.8 / 2 + 0.8 * normal.inv_cdf(repairs.random())),
            250,
        )
        assert expected and [(fault.start, fault.end) for fault in history] == expected


def test_sampled_uptime_and_repair_accumulate_binary64_times() -> None:
    doc = link_process({"mean": 1}, {"mean": 20})
    doc["questions"]["q"]["horizon"] = 29.5
    _, histories = draw(doc)
    assert any(histories)
    for i, history in enumerate(histories):
        ups, repairs = streams(3, i)
        expected = renewals(
            lambda: -log1p(-ups.random()),
            lambda: -log1p(-repairs.random()) * 20,
            29.5,
        )
        assert [(fault.start, fault.end) for fault in history] == expected


@pytest.mark.parametrize(
    ("uptime", "horizon", "starts"), [(100, 250, [100, 200]), (0.1, 0.3, [Fraction(1, 10), Fraction(1, 5)])]
)
def test_empty_fault_intervals_advance_without_a_physical_change(
    uptime: int | float, horizon: int | float, starts: list[int | Fraction]
) -> None:
    doc = link_process({"mean": uptime, "distribution": "constant"}, {"mean": 0})
    doc["questions"]["q"]["horizon"] = horizon
    request, histories = draw(doc)
    resolver = n.TimeCaseResolver(request.model)
    for history in histories:
        assert [(fault.start, fault.end) for fault in history] == [(start, start) for start in starts]
        assert all(resolver.resolve((fault,)).failures == n.CaseRows() for fault in history)


@pytest.mark.parametrize("distribution", ["exponential", "constant"])
def test_zero_repair_preserves_sampled_clock_and_draw_order(distribution: str) -> None:
    doc = link_process({"mean": 1}, {"mean": 0, "distribution": distribution})
    doc["questions"]["q"]["horizon"] = 2.5
    _, histories = draw(doc)
    assert any(histories)
    for i, history in enumerate(histories):
        ups, _ = streams(3, i)
        expected = renewals(lambda: -log1p(-ups.random()), lambda: 0.0, 2.5)
        assert [(fault.start, fault.end) for fault in history] == expected


@pytest.mark.parametrize(
    ("uptime", "repair", "horizon", "field", "offset"),
    [
        (100, 1e-20, 250, "time_to_repair", "100.0"),
        (1, 1e20, 2e20, "time_to_failure", "1e+20"),
        # Rounding the exact endpoint would advance at 10**16 + 1, but the local binary64 step does not.
        (1, 1e16, 2e16, "time_to_failure", "1e+16"),
        (1e308, 1e308, 1.7e308, "time_to_repair", "1e+308"),
        # The rounded inputs add to the largest finite float. Their stated decimals overflow.
        (1.1610709804966482e307, 1.681586036812651e308, 1.7e308, "time_to_repair", "1.1610709804966482e+307"),
    ],
)
def test_process_refuses_unrepresentable_clock_step(
    uptime: int | float, repair: int | float, horizon: int | float, field: str, offset: str
) -> None:
    doc = link_process(
        {"mean": uptime, "distribution": "constant"}, {"mean": repair, "distribution": "constant"}
    )
    doc["questions"]["q"]["horizon"] = horizon
    request = n.ask(n.build_model(doc), "q")
    (study,) = request.studies
    run = study.time_runs[1]
    assert request.time is not None
    with pytest.raises(n.Refused) as exc:
        tuple(run.process_faults(request.model, request.time))
    (issue,) = exc.value.refusals
    assert issue.rule == "range"
    assert issue.message == f"Process on 'ab': {field} cannot advance binary64 time at {offset}"
    assert issue.elements == ("ab",)
    assert issue.places[0].key_path == ("network", "links", "ab", field)


def test_active_down_supersedes_drop_until_the_down_cause_ends() -> None:
    doc = time_document()
    doc["failures"] = {"drop": {"links": "ab", "effect": "drop"}, "cut": {"links": "ab"}}
    doc["questions"]["q"]["outages"] = [
        {"failures": "drop", "start": 0, "end": 10},
        {"failures": "cut", "start": 0, "end": 5},
    ]
    request = n.ask(n.build_model(doc), "q")
    assert request.time is not None
    drop, cut = request.time.outages
    resolve = n.TimeCaseResolver(request.model).resolve
    assert resolve((drop, cut)).failures == resolve((cut, drop)).failures == n.CaseRows(links=(0,))
    assert resolve((drop,)).failures == n.CaseRows(drop_links=(0,))
    assert resolve(()).failures == n.CaseRows()


def test_a_hard_drain_masks_a_soft_task_and_its_end_leaves_the_task() -> None:
    doc = time_document()
    doc["health"] = {
        "watch": {"links": "ab", "require": {"min_passing": "100%"}, "phases": [{"drain": "hard"}]}
    }
    doc["domains"]["net"]["drain"] = {"soft": {"metric": 10}, "hard": "exclude"}
    doc["maintenance"] = {"p": {"select": {"links": "ab"}, "phases": [{"drain": "soft"}], "duration": 30}}
    doc["failures"] = {"drop": {"links": "ab", "effect": "drop"}}
    doc["questions"]["q"].update(maintenance=["p"], outages=[{"failures": "drop", "start": 5, "end": 10}])
    request = n.ask(n.build_model(doc), "q")
    assert request.time is not None
    (drop,) = request.time.outages
    (task,) = request.time.maintenance[0].tasks
    resolver = n.TimeCaseResolver(request.model)
    (group,) = request.time.groups
    both = resolver.resolve((drop,), tasks=((task, 0),), drains=((group, 0),))
    assert both.failures == n.CaseRows(drop_links=(0,))
    assert both.drains.exclude == n.ActionTargets(links=(0,))
    assert both.drains.metric == () and both.drains.soft == n.ActionTargets()
    released = resolver.resolve((), tasks=((task, 0),))
    assert released.failures == n.CaseRows()
    assert released.drains.tasks == (task.identity,)
    assert released.drains.metric == ((0, 0, 11), (0, 1, 11))
    assert released.drains.exclude == n.ActionTargets()


def test_equal_effective_drops_retain_separate_initial_causes() -> None:
    doc = time_document()
    doc["failures"] = {
        "one": {"links": "ab", "effect": "drop"},
        "two": {"links": "ab", "effect": "drop"},
        "policy": {"modes": [{"weight": 3, "failures": ["one"]}, {"weight": 1, "failures": ["two"]}]},
    }
    doc["questions"]["q"]["failures"] = ["policy"]
    request = n.ask(n.build_model(doc), "q")
    (study,) = request.studies
    assert study.cases.chances == (0, Fraction(3, 4), Fraction(1, 4))
    assert case_labels(request.model, study.cases) == ((), (("one", "ab"),), (("two", "ab"),))
    control, one, two = study.time_runs
    assert control.control and control.chance == 0
    assert not one.control and not two.control
    assert one.initial.causes == (("drop", ("one", "links", 0)),)
    assert two.initial.causes == (("drop", ("two", "links", 0)),)


def test_expanded_wire_seed_includes_both_ends_in_typed_order() -> None:
    doc = time_document()
    doc["network"]["nodes"] = {"r": {"count": 10, "detection_time": 0}}
    doc["network"]["links"] = {
        "fan": {
            "ends": [["r[10]", "r[3]"], "r[2]"],
            "capacity": 10,
            "time_to_failure": {"mean": 100},
            "time_to_repair": {"mean": 10, "distribution": "constant"},
        },
    }
    doc["demands"]["d"].update(source="r[2]", destination="r[3]")
    doc["questions"]["q"].update(horizon=400, random_failures={"links": "fan"}, seed=3, iterations=2)
    request, histories = draw(doc)
    first: dict[str, float] = {}
    for fault in histories[0]:
        _, (_, kind, row) = fault.causes[0]
        assert isinstance(row, int) and kind == "links"
        first.setdefault(request.model.links.identity(row), round(float(fault.start), 6))
    # Seed JSON ends with ["links","fan","r[2]","r[3]","time_to_failure"], and with "r[10]" for the other.
    assert first == {"fan (r[2], r[3])": 55.268327, "fan (r[2], r[10])": 92.794101}


def test_group_expansion_of_initial_policy_does_not_spread_a_fixed_outage() -> None:
    doc = time_document()
    doc["network"]["nodes"].update({node: {"detection_time": 0} for node in ("C", "D", "E")})
    doc["network"]["links"].update(
        {
            "bc": {"ends": ["B", "C"], "capacity": 10},
            "cd": {"ends": ["C", "D"], "capacity": 10},
            "de": {"ends": ["D", "E"], "capacity": 10},
        }
    )
    doc["domains"].update(
        {
            "left": {"links": ["ab", "bc"], "failure": {}},
            "right": {"links": ["cd", "de"], "failure": {}},
        }
    )
    doc["failures"] = {
        "left-cut": {"links": "ab"},
        "right-cut": {"links": "cd"},
        "policy": {"expand_groups": True, "modes": [{"weight": 1, "failures": ["left-cut"]}]},
    }
    doc["questions"]["q"].update(failures=["policy"], outages=[{"failures": "right-cut", "start": 10}])
    request = n.ask(n.build_model(doc), "q")
    assert request.time is not None
    (outage,) = request.time.outages
    (study,) = request.studies
    _, picked = study.time_runs
    resolve = n.TimeCaseResolver(request.model).resolve
    assert request.model.links.address(resolve((picked.initial,)).failures.links) == ["ab", "bc"]
    assert request.model.links.address(resolve((outage,)).failures.links) == ["cd"]
    assert request.model.links.address(resolve((picked.initial, outage)).failures.links) == ["ab", "bc", "cd"]
