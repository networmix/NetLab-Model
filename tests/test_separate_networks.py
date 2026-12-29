"""Demands in networks that no link joins, and a failure or work that takes out an end of one."""

from __future__ import annotations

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


def test_what_only_several_picks_take_down_is_not_seen() -> None:
    document = planes({"physical": "feed", "any": 1})
    document["physical"] = {"x": {}, "y": {}, "feed": {"count": 2, "ends": ["x", "y"], "length": 1}}
    document["network"]["nodes"]["plane"]["nodes"]["A"] = {
        "requires": {"min_up": [{"physical": "feed", "limit": 1}]}
    }
    assert answers(document)
    document["failures"]["f"]["any"] = 2
    refusal(document)
