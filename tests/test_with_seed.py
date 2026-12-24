"""`model.with_seed(name, seed)` writes another seed on a drawn question; its answer states that seed."""

import json
from copy import deepcopy
from fractions import Fraction
from math import log1p
from pathlib import Path
from random import Random
from typing import Any, cast

import numpy as np
import pytest
import yaml
from test_answers_document import VERSIONS
from test_ask_base import CUTS, GATE, cause_names, e10, result
from test_time_attach import e1_model, e1_rows
from test_time_questions import time_document

import netlab_model as n


def stream(*key: object) -> Random:
    return Random(json.dumps(list(key), ensure_ascii=False, separators=(",", ":")).encode())


def renewal(seed: int, occurrence: int, horizon: float = 250.0) -> list[tuple[float, float]]:
    """Link ab has exponential uptime with mean 100 and a constant repair time of 10."""
    rng = stream(seed, occurrence, ["links", "ab", "time_to_failure"])
    faults: list[tuple[float, float]] = []
    end = 0.0
    while True:
        uniform = rng.random()
        while not uniform:
            uniform = rng.random()
        start = end - log1p(-uniform) * 100
        if start >= horizon:
            return faults
        end = start + 10
        faults.append((start, end))


def drawn_cuts(seed: int, iterations: int) -> list[str]:
    """One mode, then one of six links in address order, from stream [seed, i]."""
    picks: list[str] = []
    for i in range(iterations):
        rng = stream(seed, i)
        rng.random()
        picks.append(CUTS[rng.sample(range(6), 1)[0]])
    return picks


def timed_link() -> n.Model:
    doc = time_document()
    doc["network"]["links"]["ab"].update(
        time_to_failure={"mean": 100}, time_to_repair={"mean": 10, "distribution": "constant"}
    )
    doc["questions"]["q"].update(random_failures={"links": "**"}, seed=3, iterations=2)
    return n.build_model(doc)


def histories(request: n.Request) -> list[list[tuple[float, float]]]:
    assert request.time is not None
    (study,) = request.studies
    return [
        [(float(fault.start), float(fault.end)) for fault in run.process_faults(request.model, request.time)]
        for run in study.time_runs
        if run.occurrence is not None
    ]


def test_with_seed_replaces_the_written_seed_before_the_processes_draw() -> None:
    model = timed_link()
    written = n.ask(model, "q")
    assert [[(round(a, 6), round(b, 6)) for a, b in run] for run in histories(written)] == [
        [(81.727835, 91.727835), (93.150683, 103.150683)],
        [],
    ]
    assert histories(written) == [renewal(3, 0), renewal(3, 1)]
    assert n.ask(model.with_seed("q", 3), "q") == written
    other = n.ask(model.with_seed("q", 4), "q")
    assert other != written and other.studies[0].seed == 4
    assert histories(other) == [renewal(4, 0), renewal(4, 1)]
    assert [[(round(a, 6), round(b, 6)) for a, b in run] for run in histories(other)] == [
        [(32.275561, 42.275561), (141.75316, 151.75316)],
        [(17.601866, 27.601866), (99.360564, 109.360564), (114.52971, 124.52971)],
    ]
    assert histories(n.ask(model.with_seed("q", 4), "q")) == histories(other)
    assert all(run.seed == 4 for run in other.studies[0].time_runs)


def test_with_seed_replaces_the_written_seed_before_the_initial_cases_draw() -> None:
    doc = e10()
    doc["questions"]["time"].update(failures=["cut"], seed=3, iterations=4)
    model = n.build_model(doc)
    for seed in (3, 4):
        (study,) = n.ask(model.with_seed("time", seed), "time").studies
        picks = drawn_cuts(seed, 4)
        order = list(dict.fromkeys(picks))
        assert cause_names(model, study) == ["", *order]
        assert [run.count for run in study.time_runs] == [0, *(picks.count(cut) for cut in order)]
    assert drawn_cuts(3, 4) != drawn_cuts(4, 4)


def drawn_gate() -> n.Model:
    doc = e10()
    doc["questions"]["operating"]["questions"]["one-more"].update(seed=1, iterations=4)
    return n.build_model(doc)


def test_static_answer_states_the_seed_it_drew_with() -> None:
    model = drawn_gate().with_seed(GATE, 4)
    documents: list[Any] = []
    for _ in range(2):
        request = n.ask(model, GATE)
        (study,) = request.studies
        assert cause_names(model, study)[1:] == list(dict.fromkeys(drawn_cuts(4, 4)))
        answer = n.attach(model, request, result(request, [8] * len(study.cases.causes)))
        documents.append(n.project_answers(model, [answer], versions=VERSIONS))
    assert documents[0] == documents[1]
    (projected,) = documents[0]["answers"][0]["result"]["studies"]
    assert (projected["seed"], projected["iterations"]) == (4, 4)


def time_answer(model: n.Model) -> dict[str, Any]:
    request = n.ask(model, "loss")
    supplied = n.Result(request.token, Fraction(1), (n.TimeStudy(e1_rows(request)),))
    document: Any = n.project_answers(
        model, [n.attach(model, request, supplied)], versions={"netlab-sim": "sim"}
    )
    return cast(dict[str, Any], document)


def time_study(document: dict[str, Any]) -> dict[str, Any]:
    return document["answers"][0]["result"]["studies"][0]


def test_time_answer_states_a_drawn_seed_and_nothing_for_an_exact_study() -> None:
    model = e1_model(drawn=True)
    written = time_study(time_answer(model))
    assert (written["seed"], written["iterations"]) == (3, 2)
    document = time_answer(model.with_seed("loss", 4))
    assert document == time_answer(model.with_seed("loss", 4))
    study = time_study(document)
    assert (study["seed"], study["iterations"]) == (4, 2)
    assert sum(run["case"]["count"] for run in study["runs"]) == 2
    n.build_answers(document)
    for edit, message in (
        ({"iterations": None}, "iterations: required field when 'seed' is present"),
        ({"seed": None}, "seed: required field when 'iterations' is present"),
        ({"iterations": 3}, "iterations differ from the runs' draw counts"),
    ):
        changed = deepcopy(document)
        target = time_study(changed)
        for key, value in edit.items():
            if value is None:
                del target[key]
            else:
                target[key] = value
        with pytest.raises(ValueError, match=message):
            n.build_answers(changed)
    exact = time_answer(e1_model())
    assert "seed" not in time_study(exact) and "iterations" not in time_study(exact)
    time_study(exact).update(seed=3, iterations=1)
    with pytest.raises(
        ValueError, match="a drawn time study states its seed and iterations; an exact one, neither"
    ):
        n.build_answers(exact)


def test_with_seed_takes_a_whole_number_for_a_drawn_question() -> None:
    model = drawn_gate()
    with pytest.raises(n.Refused) as exact:
        n.build_model(e10()).with_seed(GATE, 4)
    (issue,) = exact.value.refusals
    assert (issue.rule, issue.message, issue.elements) == (
        "invalid-question",
        "with_seed: question 'operating/one-more' writes no seed; only a drawn question has one",
        (GATE,),
    )
    assert [place.key_path for place in issue.places] == [("questions", "operating", "questions", "one-more")]
    with pytest.raises(n.Refused) as group:
        model.with_seed("operating", 4)
    assert [issue.rule for issue in group.value.refusals] == ["invalid-question"]
    for value, rule in ((True, "type"), (-1, "range"), (4.0, "type"), ("4", "type")):
        with pytest.raises(n.Refused) as refused:
            model.with_seed(GATE, value)  # pyright: ignore[reportArgumentType]
        assert [(issue.rule, issue.message) for issue in refused.value.refusals] == [
            (rule, "with_seed: write seed as a whole number of 0 or more")
        ]
    assert n.ask(model.with_seed(GATE, 0), GATE).studies[0].seed == 0
    assert model.with_seed(GATE, np.int64(4)) == model.with_seed(GATE, 4)  # pyright: ignore[reportArgumentType]
    assert model.with_seed(GATE, 1) == model
    with pytest.raises(n.Refused) as unknown:
        model.with_seed("absent", 1)
    assert [issue.rule for issue in unknown.value.refusals] == ["name-does-not-resolve"]


def _seeded(questions: dict[str, Any], rules: list[Any] | None = None) -> n.Model:
    doc: dict[str, Any] = {
        "vars": {"s": 7},
        "network": {"nodes": {"a": {}, "b": {}}, "links": {"ab": {"ends": ["a", "b"], "capacity": 10}}},
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "a", "destination": "b", "rate": 1}},
        "failures": {"any": {"links": "**", "any": 1}},
        "questions": {
            name: {"type": "placement", "demands": "d", "failures": "any", "iterations": 2} | fields
            for name, fields in questions.items()
        },
    }
    if rules is not None:
        doc["rules"] = rules
    return n.build_model(doc)


def _seeds(model: n.Model) -> dict[str, object]:
    table = model.questions
    return dict(zip(table.addresses, table.column("seed").decode(range(len(table.addresses))), strict=True))


def test_with_seed_writes_the_seed_where_the_question_reads_it() -> None:
    model = _seeded(
        {"lit": {"seed": 3}, "var": {"seed": "$s"}, "other": {"seed": "$s"}, "ruled": {}},
        [{"questions": "ruled", "set": {"seed": 6}}],
    )
    assert _seeds(model) == {"lit": 3, "var": 7, "other": 7, "ruled": 6}
    # A read of a named value is replaced at the question; the other reader keeps the value.
    assert _seeds(model.with_seed("var", 9)) == {"lit": 3, "var": 9, "other": 7, "ruled": 6}
    pinned = model.with_seed("var", 7).with_vars({"s": 9})
    assert _seeds(pinned) == {"lit": 3, "var": 7, "other": 9, "ruled": 6}
    assert _seeds(model.with_seed("lit", 9)) == {"lit": 9, "var": 7, "other": 7, "ruled": 6}
    # A rule that sets one question's seed is where that seed is written.
    ruled = model.with_seed("ruled", 9)
    assert _seeds(ruled) == {"lit": 3, "var": 7, "other": 7, "ruled": 9}
    assert "set:\n    seed: 9\n" in n.write_model(ruled)
    # The original is unchanged, and the effective document reads back as the same model.
    assert _seeds(model)["ruled"] == 6
    assert n.build_model(yaml.safe_load(n.write_model(ruled))) == ruled


def test_with_seed_keeps_the_files_and_their_places(tmp_path: Path) -> None:
    path = tmp_path / "seeded.yaml"
    path.write_text(n.write_model(_seeded({"lit": {"seed": 3}})), encoding="utf-8")
    model = n.read_model(path)
    seeded = model.with_seed("lit", 5)
    place = seeded.place(int(seeded.questions.column("seed").place[0]))
    assert place == model.place(int(model.questions.column("seed").place[0]))
    assert (place.source, place.key_path) == (str(path), ("questions", "lit", "seed"))
    saved = tmp_path / "seeded.netlab"
    n.save_model(seeded, saved)
    assert n.load_model(saved) == seeded
    assert _seeds(n.load_model(saved)) == {"lit": 5}


def test_with_seed_refuses_a_seed_written_once_for_several_questions() -> None:
    model = _seeded(
        {"x": {"seed": 5, "expand": {"vars": [{"k": [1, 2]}]}}, "pair": {}, "mate": {}},
        [{"questions": ["pair", "mate"], "set": {"seed": 6}}],
    )
    with pytest.raises(n.Refused) as expanded:
        model.with_seed("x[1]", 9)
    (issue,) = expanded.value.refusals
    assert (issue.rule, issue.message, issue.elements) == (
        "invalid-question",
        "with_seed: question 'x[1]' shares its written seed with 'x[2]'",
        ("x[1]", "x[2]"),
    )
    assert [place.key_path for place in issue.places] == [("questions", "x", "seed")]
    with pytest.raises(n.Refused) as ruled:
        model.with_seed("mate", 9)
    (issue,) = ruled.value.refusals
    assert issue.message == "with_seed: question 'mate' shares its written seed with 'pair'"
    assert [place.key_path for place in issue.places] == [("rules", n.Index(0), "set", "seed")]


def _without_x_seed(**changes: Any) -> dict[str, Any]:
    doc = cast(dict[str, Any], n.model_document(_seeded({"x": {"seed": 5}, "y": {"seed": 6}})))
    del doc["questions"]["x"]["seed"], doc["questions"]["x"]["iterations"]
    return doc | changes


def test_with_seed_changes_only_the_seed() -> None:
    # The rule's set reads $k for both fields: the seed's own field is replaced, iterations keeps 3.
    doc = _without_x_seed(rules=[{"questions": "x", "set": {"seed": "$k", "iterations": "$k"}}])
    doc["vars"]["k"] = 3
    changed = n.build_model(doc).with_seed("x", 9)
    assert _seeds(changed) == {"x": 9, "y": 6}
    assert changed.questions.column("iterations").decode([0, 1]) == [3, 2]
    study = n.ask(changed, "x").studies[0]
    assert (study.seed, study.iterations) == (9, 3)


@pytest.mark.parametrize(
    ("variant", "message", "at"),
    [
        (
            "expanded",
            "reads its seed from a value other fields can read; write seed on the question to replace it",
            ("rules", n.Index(0), "expand", "vars", n.Index(0), "k", n.Index(0)),
        ),
        (
            "question",
            "is written through '$body'; write seed on the question to replace it",
            ("questions", "x"),
        ),
        (
            "set",
            "is written through '$set'; write seed on the question to replace it",
            ("rules", n.Index(0), "set"),
        ),
    ],
)
def test_with_seed_refuses_a_seed_it_cannot_change_alone(
    variant: str, message: str, at: tuple[object, ...]
) -> None:
    if variant == "expanded":
        # One expansion value k gives both the seed and the iterations.
        rule = {"questions": "x", "expand": {"vars": [{"k": [3]}]}, "set": {"seed": "$k", "iterations": "$k"}}
        doc = _without_x_seed(rules=[rule])
    elif variant == "question":
        doc = cast(dict[str, Any], n.model_document(_seeded({"x": {"seed": 5}, "y": {"seed": 6}})))
        doc["vars"]["body"] = doc["questions"]["x"]
        doc["questions"]["x"] = "$body"
    else:
        doc = _without_x_seed(rules=[{"questions": "x", "set": "$set"}])
        doc["vars"]["set"] = {"seed": 5, "iterations": 2}
    model = n.build_model(doc)
    with pytest.raises(n.Refused) as refused:
        model.with_seed("x", 9)
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message, issue.elements) == (
        "invalid-question",
        f"with_seed: question 'x' {message}",
        ("x",),
    )
    assert [place.key_path for place in issue.places] == [at]


def test_ask_takes_no_seed() -> None:
    with pytest.raises(TypeError, match="seed"):
        n.ask(drawn_gate(), GATE, seed=4)  # pyright: ignore[reportCallIssue]
