"""Demands in networks that no link joins, and a failure or work that takes out an end of one."""

from __future__ import annotations

from fractions import Fraction
from typing import Any

import pytest

import netlab_model as n

ROUTER = {"nodes": "plane[1]/A"}
FIBRES = {"links": "**", "any": 1}


def work(phase: dict[str, str], **select: str) -> dict[str, Any]:
    return {"w": {"select": select, "phases": [phase], "duration": 1}}


def planes(failure: Any = None, *, count: int = 2, joined: bool = False, **sections: Any) -> dict[str, Any]:
    """Planes with a direct link from A to B, a longer way over C, and a demand inside each of them."""
    question = {"type": "placement", "demands": "**", **sections.pop("question", {})}
    if failure is not None:
        sections["failures"] = {"f": failure}
        question["failures"] = "f"
    if "maintenance" in sections:
        question["maintenance"] = {"w": {"any": 1}}
    links = {
        f"{a}{b}": {"ends": [f"plane[$p]/{a}", f"plane[$p]/{b}"], "capacity": 100}
        for a, b in (("A", "B"), ("A", "C"), ("C", "B"))
    }
    if joined:
        links["cross"] = {"ends": ["plane[1]/C", "plane[2]/C"], "capacity": 1}
    return {
        "units": {"rate": "Gb/s", "time": "ms", "resolution": 1},
        "network": {
            "nodes": {"plane": {"count": count, "nodes": {"A": {}, "B": {}, "C": {}}}},
            "links": links,
        },
        "domains": {
            "net": {
                "nodes": "**",
                "forwarding": {"routing": "shortest_paths", "admission": "none"},
                "drain": {"soft": {"metric": 100}, "hard": "exclude"},
                "spf_delay": 1,
            },
            "first": {"nodes": "plane[1]", "failure": {}},
        },
        "demands": {
            "plane": {"count": count, "priority": 0},
            "plane[$p]": {
                "demands": {"ab": {"source": "plane[$p]/A", "destination": "plane[$p]/B", "rate": 80}}
            },
        },
        "questions": {"q": question},
        **sections,
    }


def refusal(document: dict[str, Any], name: str = "q") -> str:
    with pytest.raises(n.Refused) as caught:
        n.ask(n.build_model(document), name)
    (one,) = caught.value.refusals
    assert one.rule == "invalid-question"
    assert one.elements == (name, "plane[1]/ab", "plane[1]/A")
    return one.message


def answers(document: dict[str, Any]) -> bool:
    return n.ask(n.build_model(document), "q").question == "q"


@pytest.mark.parametrize(
    ("document", "cause"),
    [
        (planes({"domains": "first"}), "failures 'f' can take down"),
        (planes(ROUTER), "failures 'f' can take down"),
        (planes({"modes": [{"weight": 1, "failures": [FIBRES, ROUTER]}]}), "failures 'f' can take down"),
        (planes({"nodes": "**", "any": 1}), "failures 'f' can take down"),
        (planes(maintenance=work({"effect": "down"}, nodes="plane[1]/A")), "maintenance 'w' can take down"),
        (planes(maintenance=work({"drain": "soft"}, nodes="plane[1]/A")), "maintenance 'w' can drain"),
        (planes(maintenance=work({"drain": "hard"}, nodes="plane[1]/A")), "maintenance 'w' can drain"),
    ],
    ids=["plane", "router", "router and fibre", "any node", "work", "soft drain", "hard drain"],
)
def test_an_end_that_can_be_taken_out_is_refused(document: dict[str, Any], cause: str) -> None:
    message = refusal(document)
    assert "demands in 2 networks that no link joins" in message
    assert f"{cause} plane[1]/A, an end of demand 'plane[1]/ab'" in message
    assert message.endswith("ask about each in its own question, or write max_excused to judge them together")


@pytest.mark.parametrize(
    "document",
    [
        planes(),
        planes(FIBRES),
        planes({"links": "**", "any": 3}),
        planes({"nodes": "plane[1]/C"}),
        planes({**ROUTER, "effect": "drop"}),
        planes({"nodes": "**", "probability": 0}),
        planes({"modes": [{"weight": 0, "failures": [ROUTER]}, {"weight": 1, "failures": [FIBRES]}]}),
        planes(maintenance=work({"drain": "soft"}, nodes="plane[1]/C")),
        planes(maintenance=work({"drain": "hard"}, links="**")),
        planes(ROUTER, question={"max_excused": 80}),
        planes(ROUTER, question={"max_excused": [{"demands": "**", "limit": 80}]}),
        planes(ROUTER, question={"demands": "plane[1]"}),
        planes(ROUTER, count=1),
        planes(ROUTER, joined=True),
    ],
    ids=[
        "no failure",
        "a fibre",
        "every way cut",
        "transit router",
        "drop",
        "no chance",
        "a mode of no weight",
        "transit drain",
        "fibre drain",
        "a limit",
        "limits by class",
        "one plane asked",
        "one plane",
        "joined",
    ],
)
def test_other_questions_are_answered(document: dict[str, Any]) -> None:
    assert answers(document)


def test_a_demand_without_traffic_does_not_count() -> None:
    document = planes(ROUTER)
    document["demands"] = {
        f"d{p}": {"source": f"plane[{p}]/A", "destination": f"plane[{p}]/B", "rate": rate, "priority": 0}
        for p, rate in ((1, 80), (2, 0))
    }
    assert answers(document)
    document["demands"]["d2"]["rate"] = 1
    with pytest.raises(n.Refused, match="2 networks that no link joins"):
        n.ask(n.build_model(document), "q")


@pytest.mark.parametrize("silent", ["d1", "d2"])
@pytest.mark.parametrize("on_the_set", [False, True])
def test_the_scales_of_a_demand_and_its_sets_count(silent: str, on_the_set: bool) -> None:
    def scaled(scale: object) -> dict[str, Any]:
        document = planes(ROUTER)
        document["demands"] = {}
        for p in (1, 2):
            own = {"scale": scale} if silent == f"d{p}" else {}
            demand = {"source": f"plane[{p}]/A", "destination": f"plane[{p}]/B", "rate": 80, "priority": 0}
            document["demands"][f"d{p}"] = {**own, "demands": {"x": demand}} if on_the_set else demand | own
        return document

    assert answers(scaled(0))
    with pytest.raises(n.Refused, match="2 networks that no link joins"):
        n.ask(n.build_model(scaled(0.5)), "q")


def test_a_scale_that_changes_counts_if_it_can_be_above_zero() -> None:
    facts = {"detection_time": 1, "fib_update_time": 1, "local_repair": False, "switchover": False}
    rules = [{"nodes": "**", "set": facts}, {"links": "**", "set": {"delay": 1}}]

    def varied(*scales: object, **question: object) -> dict[str, Any]:
        document = planes(ROUTER, question=question, rules=rules)
        demand = {"source": "plane[2]/A", "destination": "plane[2]/B", "rate": 80, "priority": 0}
        for scale in scales:
            demand = {"scale": scale, "demands": {"x": demand}}
        document["demands"] = {
            "d1": {"source": "plane[1]/A", "destination": "plane[1]/B", "rate": 80, "priority": 0},
            "d2": demand,
        }
        return document

    def refused(document: dict[str, Any]) -> bool:
        try:
            return not answers(document)
        except n.Refused as error:
            assert "2 networks that no link joins" in str(error)
            return True

    late = {"values": [0, 0, 1], "every": 10}
    timed = {"type": "loss_over_time"}
    # A placement reads one moment, and a time question every moment before its horizon.
    assert not refused(varied(late, at=5))
    assert refused(varied(late, at=25))
    assert not refused(varied(late, **timed, horizon=20))
    assert refused(varied(late, **timed, horizon=21))
    # Two scales that are never above zero together leave no traffic.
    even, odd = ({"values": v, "every": 10, "period": 20} for v in ([1, 0], [0, 1]))
    assert not refused(varied(even, odd, **timed, horizon=100))
    assert refused(varied(even, even, **timed, horizon=100))
    # A drawn factor is always above zero, so its mean decides and no draw does.
    for seed in range(3):
        drawn = {"iterations": 1, "seed": seed}
        law = {"distribution": "lognormal", "sigma": 1}
        assert refused(varied({"mean": 1, **law}, **drawn))
        assert not refused(varied({"mean": 1, **law}, 0, **drawn))


@pytest.mark.parametrize("demand", ["plane[1]/ab", "plane[2]/ab"])
def test_a_limit_for_any_demand_lets_the_question_through(demand: str) -> None:
    limit = [{"demands": demand, "limit": 0}]
    assert answers(planes(ROUTER, question={"max_excused": limit}))


def test_a_demand_over_both_planes_can_move() -> None:
    document = planes(ROUTER)
    document["demands"] = {
        "d": {
            "source": ["plane[1]/A", "plane[2]/A"],
            "destination": ["plane[1]/B", "plane[2]/B"],
            "rate": 80,
            "mode": "combine",
            "priority": 0,
        }
    }
    assert answers(document)


@pytest.mark.parametrize("seed", range(4))
def test_draws_do_not_decide(seed: int) -> None:
    question = {"iterations": 3, "seed": seed}
    refusal(planes({"nodes": "**", "probability": 0.000001}, question=question))
    assert answers(planes({"links": "**", "any": 2}, question=question))


def test_the_largest_scale_and_time_have_no_limit_to_write() -> None:
    scale = {"type": "max_scale", "resolution": 0.01, "up_to": 4}
    assert refusal(planes(ROUTER, question=scale)).endswith("in its own question and take the smaller scale")
    over_time: dict[str, Any] = {"type": "loss_over_time", "horizon": 100}
    facts = {"detection_time": 1, "fib_update_time": 1, "local_repair": False, "switchover": False}
    law = {
        field: {"mean": 10, "distribution": "exponential"} for field in ("time_to_failure", "time_to_repair")
    }
    rules = [
        {"nodes": "**", "set": {**facts, **law}},
        {"links": "**", "set": {"delay": 1, **law}},
    ]
    drawn = {"iterations": 1, "seed": 1}
    outage = {"outages": [{"failures": "g", "start": 1, "end": 2}]}
    for document, cause in (
        (planes(ROUTER, question=over_time, rules=rules), "failures 'f' can take down"),
        (planes(question=over_time | outage, failures={"g": ROUTER}, rules=rules), "an outage can take down"),
        (
            planes(question=over_time | drawn | {"random_failures": {"nodes": "**"}}, rules=rules),
            "random_failures can take down",
        ),
    ):
        message = refusal(document)
        assert cause in message
        assert message.endswith("ask about each in its own question")
    assert answers(planes(FIBRES, question=over_time, rules=rules))
    assert answers(planes(question=over_time | drawn | {"random_failures": {"links": "**"}}, rules=rules))


def test_what_only_several_things_take_down_together_is_not_seen() -> None:
    document = planes({"physical": "feed", "any": 1})
    document["physical"] = {"x": {}, "y": {}, "feed": {"count": 2, "ends": ["x", "y"], "length": 1}}
    document["network"]["nodes"]["plane"]["nodes"]["A"] = {
        "requires": {"min_up": [{"physical": "feed", "limit": 1}]}
    }
    assert answers(document)
    document["failures"]["f"]["any"] = 2
    refusal(document)
    # A failure of one feed during work on the other is not seen either.
    document["failures"] = {"f": {"physical": "feed[1]"}}
    document["maintenance"] = work({"effect": "down"}, physical="feed[2]")
    document["questions"]["q"]["maintenance"] = {"w": {"any": 1}}
    assert answers(document)


def test_a_demand_that_is_zero_for_certain_does_not_read_the_whole_horizon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    facts = {"detection_time": 1, "fib_update_time": 1, "local_repair": False, "switchover": False}
    rules = [{"nodes": "**", "set": facts}, {"links": "**", "set": {"delay": 1}}]
    document = planes(ROUTER, question={"type": "loss_over_time", "horizon": 10**9}, rules=rules)
    fast = {"values": [1, 2], "every": 1, "period": 2}
    demand = {"source": "plane[2]/A", "destination": "plane[2]/B", "rate": 80, "priority": 0}
    document["demands"] = {
        "d1": {"source": "plane[1]/A", "destination": "plane[1]/B", "rate": 80, "priority": 0, "scale": fast},
        "d2": {**demand, "scale": 0},
        "d3": {**demand, "scale": {"values": [0, 0], "every": 1, "period": 2}},
        "d4": {**demand, "rate": 0},
    }
    read: list[object] = []
    amounts = n.DemandTimeline.amounts

    def counted(self: n.DemandTimeline, at: n.Number) -> tuple[int | Fraction, ...]:
        read.append(at)
        return amounts(self, at)

    monkeypatch.setattr(n.DemandTimeline, "amounts", counted)
    assert answers(document)
    assert read == [0]
