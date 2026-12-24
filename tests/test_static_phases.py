"""Static questions over plans whose phases differ: a state for each effect a task can have."""

from __future__ import annotations

import json
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from _case_labels import case_labels
from test_delay_bounds import snapshot

import netlab_model as n

THREE = [{"drain": "soft"}, {"after": 600, "effect": "down"}, {"after": 1800, "drain": "soft"}]


def pair(**question: Any) -> dict[str, Any]:
    """A–B over R1 and R2, which are upgraded one at a time, and a spare link that may fail."""
    return {
        "units": {"time": "s"},
        "network": {
            "nodes": {"A": {}, "B": {}, "R1": {}, "R2": {}},
            "links": {
                "a1": {"ends": ["A", "R1"], "capacity": 10},
                "b1": {"ends": ["R1", "B"], "capacity": 10},
                "a2": {"ends": ["A", "R2"], "capacity": 10},
                "b2": {"ends": ["R2", "B"], "capacity": 10},
            },
        },
        "domains": {
            "net": {
                "nodes": "**",
                "forwarding": {"routing": "shortest_paths"},
                "drain": {"soft": {"metric": 100}, "hard": "exclude"},
            },
            "routers": {"nodes": ["R1", "R2"], "max_unavailable": {"nodes": 1}},
        },
        "maintenance": {"os": {"select": {"nodes": ["R1", "R2"]}, "duration": 2100, "phases": THREE}},
        "failures": {"cut": {"links": ["a1", "a2"], "any": 1}},
        "demands": {"d": {"source": "A", "destination": "B", "rate": 8}},
        "questions": {"q": {"type": "placement", "demands": "d", "maintenance": ["os"], **question}},
    }


def test_each_effect_of_a_task_is_a_state_of_its_own() -> None:
    model = n.build_model(pair())
    request = n.ask(model, "q")
    # The two soft drains are one state. The limit of the domain keeps the routers apart.
    assert [state.tasks for state in request.states] == [
        (),
        (("os", "nodes", "R1", "soft"),),
        (("os", "nodes", "R1", "down"),),
        (("os", "nodes", "R2", "soft"),),
        (("os", "nodes", "R2", "down"),),
    ]
    rows = [
        (
            model.nodes.address(state.soft.nodes),
            model.nodes.address(study.cases.nodes.targets_at(0)),
            model.links.address(study.cases.links.targets_at(0)),
        )
        for state, study in zip(request.states, request.studies, strict=True)
    ]
    assert rows == [
        ([], [], []),
        (["R1"], [], []),
        ([], ["R1"], ["a1", "b1"]),
        (["R2"], [], []),
        ([], ["R2"], ["a2", "b2"]),
    ]


def test_failures_come_on_top_of_a_router_that_is_down() -> None:
    model = n.build_model(pair(failures="cut"))
    request = n.ask(model, "q")
    study = request.studies[2]
    assert request.states[study.state].tasks == (("os", "nodes", "R1", "down"),)
    # a1 is down with its router already. Its case still counts apart from case 0, with its own chance.
    assert case_labels(request.model, study.cases) == ((), (("cut", "a1"),), (("cut", "a2"),))
    assert study.cases.chances == (0, Fraction(1, 2), Fraction(1, 2))
    assert [model.links.address(study.cases.links.targets_at(case)) for case in range(3)] == [
        ["a1", "b1"],
        ["a1", "b1"],
        ["a1", "a2", "b1"],
    ]
    # The same draws meet every state.
    drawn = n.ask(n.build_model(pair(failures="cut", iterations=20, seed=3)), "q")
    counts = [
        dict(zip(case_labels(request.model, study.cases), study.cases.occurrences or (), strict=True))
        for study in drawn.studies
    ]
    assert all(count == counts[0] for count in counts) and sum(counts[0].values()) == 20


def test_tasks_alone_and_plans_of_one_effect() -> None:
    doc = pair(maintenance={"os": {"any": 1}})
    assert [state.tasks[0][2:] for state in n.ask(n.build_model(doc), "q").states] == [
        ("R1", "soft"),
        ("R1", "down"),
        ("R2", "soft"),
        ("R2", "down"),
    ]
    # One effect needs no name in the state.
    for phases, down in (
        ([{"effect": "down"}], ["R1"]),
        ([{"drain": "soft"}, {"after": 5, "drain": "soft"}], []),
    ):
        doc["maintenance"]["os"]["phases"] = phases
        model = n.build_model(doc)
        request = n.ask(model, "q")
        assert request.states[0].tasks == (("os", "nodes", "R1"),)
        assert model.nodes.address(request.studies[0].cases.nodes.targets_at(0)) == down


def test_two_tasks_give_every_combination_of_their_effects() -> None:
    doc = pair()
    doc["domains"]["routers"]["max_unavailable"]["nodes"] = 2
    states = [state.tasks for state in n.ask(n.build_model(doc), "q").states]
    # 1 + 2 routers with 2 effects each + 2 × 2 for both.
    assert len(states) == len(set(states)) == 1 + 2 * 2 + 2 * 2
    assert [tuple(task[-1] for task in state) for state in states[-4:]] == [
        ("soft", "soft"),
        ("soft", "down"),
        ("down", "soft"),
        ("down", "down"),
    ]


def test_the_effects_count_toward_the_million_states() -> None:
    doc = pair()
    doc["network"]["nodes"]["x"] = {"count": 13}
    doc["maintenance"]["os"]["select"] = {"nodes": "x"}
    # 2 ** 13 sets would fit. Each task off, soft or down gives 3 ** 13 = 1,594,323 states.
    with pytest.raises(n.Refused, match="more than one million maintenance states"):
        n.ask(n.build_model(doc), "q")


@pytest.mark.parametrize("drawn", [{}, {"iterations": 9, "seed": 1}])
def test_an_answer_names_the_effect_of_each_task(tmp_path: Path, drawn: dict[str, int]) -> None:
    model = n.build_model(pair(failures="cut", max_loss=2, **drawn))
    request = n.ask(model, "q")
    one = None
    studies: list[n.ResultStudy] = []
    for study in request.studies:
        # Everything arrives, except with R1 down and a2 cut: then the path over R2 is lost too.
        sent = [
            0 if state == (("os", "nodes", "R1", "down"),) and causes == (("cut", "a2"),) else 8
            for state, causes in (
                (request.states[study.state].tasks, c) for c in case_labels(request.model, study.cases)
            )
        ]
        one = snapshot(replace(request, studies=(study,)), [(8,)] * len(sent), [(s,) for s in sent], None)
        studies.extend(one.studies)
    assert one is not None
    answer = n.attach(model, request, replace(one, studies=tuple(studies)))
    assert answer.verdict == "violated"
    (broken,) = answer.violating
    assert broken.state == (("os", "nodes", "R1", "down"),)
    assert case_labels(request.model, request.studies[2].cases)[broken.case] == (("cut", "a2"),)
    document = n.project_answers(model, [answer], versions={"ngraph": "0", "netgraph-core": "0"})
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    assert n.read_answers(path) == document
    assert document["answers"][0]["violations"][0]["state"] == [["os", "nodes", "R1", "down"]]
    states = [study["state"] for study in document["answers"][0]["result"]["studies"]]
    assert states[:3] == [[], [["os", "nodes", "R1", "soft"]], [["os", "nodes", "R1", "down"]]]
    document["answers"][0]["result"]["studies"][1]["state"][0][3] = "off"
    with pytest.raises(ValueError):
        n.build_answers(document)
