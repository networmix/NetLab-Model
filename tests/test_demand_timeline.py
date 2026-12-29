"""Time profiles through ask, including independent arithmetic and gate clocks."""

from math import ceil, exp, sqrt
from random import Random
from statistics import NormalDist
from typing import Any

import pytest
from test_ask_base import gated
from test_drawn_runs import result, timed
from test_tunnel_controller import model as tunnel_model

import netlab_model as n


def normal(seed: int, draw: int, address: str, step: int, rho: float, gate: bool = False) -> float:
    root = f'["gate",{seed}]' if gate else seed
    rng = Random(f'[{root},{draw},["demands","{address}"]]'.encode())
    normals = [NormalDist().inv_cdf(rng.random()) for _ in range(step + 1)]
    return rho**step * normals[0] + sqrt(1 - rho**2) * sum(
        rho ** (step - k) * normals[k] for k in range(1, step + 1)
    )


def document(rho: float, horizon: int = 100) -> dict[str, Any]:
    doc = timed(horizon=horizon)
    doc["vars"] = {
        "daily": {"values": [2, 1, 3], "every": 20, "period": 60, "start": 3500},
        "s": [0.2, 0.1],
        "t": 41,
        "rho": rho,
    }
    doc["demands"]["m"]["scale"] = {
        "mean": "$daily",
        "distribution": "lognormal",
        "sigma": {"values": "$s", "every": 23, "period": 46},
        "redraw": {"every": 7, "correlation": "$rho"},
    }
    doc["rules"].append({"demands": "m/ab", "set": {"scale": {"values": [1, 4], "every": 9, "period": 18}}})
    doc["questions"]["q"].update(at="$t", demands="**")
    return doc


@pytest.mark.parametrize("rho", [-1.0, 0.0, 0.37, 1.0])
def test_formula_and_replay(rho: float) -> None:
    model = n.build_model(document(rho))
    timed_request = n.ask(model, "t")
    static = n.ask(model, "q")
    timeline = timed_request.demand_timeline(0, 3)
    mean = timed_request.demand_timeline(0, 3, mean=True)
    for at in (0, 41, 90, 41, 7, 18, 60, 99):
        multiplier = [2, 1, 3][((at - 3500) // 20) % 3]
        mean_ab = 80 * multiplier * [1, 4][at // 9 % 2]
        mean_ac = 40 * multiplier
        sigma = [0.2, 0.1][at // 23 % 2]
        factor = exp(sigma * normal(11, 2, "m", at // 7, rho) - sigma**2 / 2)
        assert timeline.amounts(at) == pytest.approx((mean_ab * factor, mean_ac * factor, 10))
        assert mean.amounts(at) == (mean_ab, mean_ac, 10)
    assert timed_request.run_amounts(0, 3) == timeline.amounts(0)
    assert static.case_amounts(0, 3) == timeline.amounts(41)
    assert n.ask(n.build_model(document(rho, 800)), "t").demand_timeline(0, 3).amounts(90) == (
        timeline.amounts(90)
    )
    assert [timeline.next_change(t) for t in (0, 7, 9, 14, 20, 98)] == [7, 9, 14, 18, 21, 99]
    assert set(timeline.changed_at(63)) == {"m", "m/ab"}
    assert mean.next_change(20) == 27 and mean.changed_at(21) == ()


def test_same_seed_and_address_with_extra_demand_and_without_redraw() -> None:
    doc = document(0)
    del doc["demands"]["m"]["scale"]["redraw"]
    first = n.ask(n.build_model(doc), "t").demand_timeline(0, 3)
    doc["demands"]["extra"] = {
        "source": "a",
        "destination": "c",
        "rate": 12,
        "priority": -1,
        "scale": {"mean": 1, "distribution": "lognormal", "sigma": 0.42},
    }
    model = n.build_model(doc)
    request = n.ask(model, "t")
    second = request.demand_timeline(0, 3)
    names = model.demands.address(request.demands.rows)
    for at in (7, 18, 41, 60, 99):
        assert tuple(
            amount for name, amount in zip(names, second.amounts(at), strict=True) if name != "extra"
        ) == (first.amounts(at))
        sigma = [0.2, 0.1][at // 23 % 2]
        mean = request.demand_timeline(0, 3, mean=True).amounts(at)
        i = names.index("m/ab")
        assert second.amounts(at)[i] / mean[i] == pytest.approx(
            exp(sigma * normal(11, 2, "m", 0, 1) - sigma**2 / 2)
        )


@pytest.mark.parametrize(
    "profile",
    [
        {"values": [], "every": 1},
        {"values": [1, 2], "every": 1, "period": 3},
        {"values": [-1], "every": 1},
        {"values": [1], "every": 0},
    ],
)
def test_invalid_series_names_where(profile: dict[str, Any]) -> None:
    doc = document(0)
    doc["demands"]["m"]["scale"]["mean"] = profile
    with pytest.raises(n.Refused) as refused:
        n.build_model(doc)
    assert refused.value.refusals[0].places[0].key_path[:3] == ("demands", "m", "scale")


def test_finite_coverage_and_static_time() -> None:
    doc = timed(horizon=100)
    doc["demands"]["m"]["scale"] = {"values": [1, 2], "every": 50}
    for question in doc["questions"].values():
        question.pop("iterations", None)
        question.pop("seed", None)
    model = n.build_model(doc)
    assert n.ask(model, "t").demand_timeline(0, 0).amounts(50) == (160, 80, 10)
    with pytest.raises(n.Refused, match="Supply at"):
        n.ask(model, "q")
    doc["questions"]["q"]["at"] = 100
    doc["questions"]["t"]["horizon"] = 101
    model = n.build_model(doc)
    for question in ("q", "t"):
        with pytest.raises(n.Refused, match="Scale of demand 'm'"):
            n.ask(model, question)
    doc["questions"]["q"] = {"type": "max_scale", "demands": "m", "at": 50, "resolution": 1}
    request = n.ask(n.build_model(doc), "q")
    assert request.case_amounts(0, 0) == (160, 80)


@pytest.mark.parametrize("iterations", [None, 3])
def test_gate_reads_its_own_demand_clocks(iterations: int | None) -> None:
    def profiles(doc: dict[str, Any]) -> None:
        doc["questions"]["q"]["horizon"] = 50
        doc["demands"]["gate"] = {
            "source": "A",
            "destination": "D",
            "rate": 10,
            "scale": {
                "mean": {"values": [1, 2], "every": 25},
                "distribution": "lognormal",
                "sigma": 0.3,
                "redraw": {"every": 7, "correlation": 0.9},
            },
        }

    inputs = {} if iterations is None else {"iterations": iterations, "seed": 1}
    model, time = gated({"demands": "gate", **inputs}, profiles)
    name = "operating/g"
    assert time.demand_timeline(0, 0).next_change(0) is None
    assert time.next_gate_change((name,), 0) == (25 if iterations is None else 7)
    assert time.next_gate_change((name,), 120) is None
    base = n.TimeCaseResolver(model).resolve(())
    first = n.ask(model, name, base=base, at=25)
    end = n.ask(model, name, base=base, at=50, before=True)
    assert first.case_amounts(0, 0) == end.case_amounts(0, 0) == (20,)
    if iterations is not None:
        factor = exp(0.3 * normal(1, 0, "gate", 3, 0.9, gate=True) - 0.3**2 / 2)
        assert first.case_amounts(0, 1) == pytest.approx((20 * factor,))
        assert first.case_amounts(0, 1) == n.ask(model, name, base=base, at=25).case_amounts(0, 1)
    with pytest.raises(n.Refused, match="Remove at"):
        gated({"demands": "gate", "at": 0, **inputs}, profiles)


def test_timed_delivery_checks_changes_inside_an_interval() -> None:
    doc = timed()
    del doc["questions"]["q"]
    doc["demands"]["m"]["scale"] = {"values": [1, 2], "every": 50}
    model = n.build_model(doc)
    request = n.ask(model, "t")
    with pytest.raises(ValueError, match="at 50; its trajectory has 160"):
        n.attach(model, request, result(request))
    names = model.demands.address(request.demands.rows)
    delivery = [
        {
            "interval": [at, at + 50],
            "leaf": {"demand": name, "expansion": 0},
            "offered": ceil(amount),
            "delivered": ceil(amount) - lost,
            "excused": 0,
            "loss": {"down": lost} if lost else {},
        }
        for at, amounts in ((0, (80, 40, 10)), (50, (160, 80, 10)))
        for name, amount, lost in zip(names, amounts, (1, 0, 1), strict=True)
    ]
    with pytest.raises(ValueError, match="demand_change at 50 must name m"):
        n.attach(model, request, result(request, delivery=delivery))
    events = [{"instant": 50, "position": 0, "element": {"demand": "m"}, "kind": "demand_change"}]
    answer = n.attach(model, request, result(request, delivery=delivery, events=events))
    projected = n.project_answers(model, (answer,), versions={"netlab-sim": "1.0"})
    assert projected["answers"][0]["result"]["studies"][0]["runs"][0]["events"] == events


def test_shifted_day_keeps_its_last_value_at_midnight() -> None:
    doc = timed(horizon=172800)
    del doc["questions"]["q"]
    doc["demands"]["m"]["scale"] = {"values": [1, 2, 3], "every": 28800, "period": 86400, "start": 7200}
    timeline = n.ask(n.build_model(doc), "t").demand_timeline(0, 0)
    assert [timeline.amounts(at)[0] for at in (0, 7200, 36000, 86399, 86400, 93599, 93600)] == [
        240,
        80,
        160,
        240,
        240,
        240,
        80,
    ]
    assert timeline.next_change(86399) == timeline.next_change(86400) == 93600


def test_forwarding_from_requires_the_same_offer_at_both_instants() -> None:
    doc = timed()
    del doc["questions"]["t"]
    doc["demands"]["m"]["scale"] = {"values": [1, 2], "every": 43200, "period": 86400}
    doc["domains"]["net"]["forwarding"] = {"routing": "centralized_te"}
    doc["questions"] = {
        "morning": {"type": "placement", "demands": "m", "at": 0},
        "peak": {"type": "placement", "demands": "m", "at": 50000, "forwarding": {"from": "morning"}},
        "next_day": {"type": "placement", "demands": "m", "at": 86400, "forwarding": {"from": "morning"}},
    }
    model = n.build_model(doc)
    assert n.ask(model, "next_day").case_amounts(0, 0) == n.ask(model, "morning").case_amounts(0, 0)
    with pytest.raises(n.Refused, match="different demand offers") as caught:
        n.ask(model, "peak")
    assert caught.value.refusals[0].places[0].key_path == ("questions", "peak", "forwarding", "from")


@pytest.mark.parametrize("matrix", ["", ", traffic_matrix: forecast", ", traffic_matrix: measured"])
def test_a_time_mesh_with_a_demand_series_requires_measured(matrix: str) -> None:
    model = tunnel_model(
        ("routing: centralized_te, admission: none}", f"routing: centralized_te, admission: none{matrix}}}"),
        ("rate: 40, attrs:", "rate: 40, scale: {values: [1, 2], every: 30000}, attrs:"),
    )
    if matrix.endswith("measured"):
        assert n.ask(model, "tunnels").demand_timeline(0, 0).amounts(30000) == (80,)
    else:
        with pytest.raises(n.Refused, match="traffic_matrix: measured"):
            n.ask(model, "tunnels")


def test_max_scale_samples_failures_with_a_deterministic_profile() -> None:
    doc = timed()
    del doc["questions"]["t"]
    doc["demands"]["m"]["scale"] = {"values": [1, 2], "every": 50}
    doc["questions"]["q"] = {
        "type": "max_scale",
        "demands": "m",
        "at": 50,
        "resolution": 1,
        "failures": "cut",
        "iterations": 2,
        "seed": 1,
    }
    request = n.ask(n.build_model(doc), "q")
    assert request.case_amounts(0, 0) == (160, 80)
    assert request.studies[0].kind == "drawn"


def test_fixed_demand_run_refuses_demand_change() -> None:
    doc = timed()
    del doc["questions"]["q"]
    doc["demands"]["m"]["scale"] = 1
    model = n.build_model(doc)
    request = n.ask(model, "t")
    events = [{"instant": 50, "position": 0, "element": {"demand": "m"}, "kind": "demand_change"}]
    with pytest.raises(ValueError, match="unexpected demand_change at 50"):
        n.attach(model, request, result(request, events=events))


@pytest.mark.parametrize("rho", [-1.01, 1.01])
def test_invalid_correlation_names_both_bounds_and_the_field(rho: float) -> None:
    with pytest.raises(n.Refused, match="from -1 to 1") as caught:
        n.build_model(document(rho))
    assert caught.value.refusals[0].places[0].key_path[-2:] == ("redraw", "correlation")
