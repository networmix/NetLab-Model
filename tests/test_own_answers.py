"""A finished answer is checked once, and a mistake that a reader would not see is refused."""

import re
from collections.abc import Callable
from copy import deepcopy
from fractions import Fraction
from random import Random
from typing import Any, cast

import pytest
from _netgraph import netgraph_document
from test_answers_boundary import _gated_request  # pyright: ignore[reportPrivateUsage]
from test_timed_capture import attach_time, healthy_result

import netlab_model as n
from netlab_model import (
    _answers,  # pyright: ignore[reportPrivateUsage]
    _model,  # pyright: ignore[reportPrivateUsage]
)

Document = dict[str, Any]
Change = Callable[[Document], object]


@pytest.fixture(scope="module")
def model() -> n.Model:
    document: Document = {
        "units": {"resolution": 1},
        "network": {
            "nodes": {node: {} for node in "ABCDE"},
            "links": {
                "ab": {"ends": ["A", "B"], "capacity": 11},
                "bd": {"ends": ["B", "D"], "capacity": 11},
                "ac": {"ends": ["A", "C"], "capacity": 6, "metric": 3},
                "cd": {"ends": ["C", "D"], "capacity": 6, "metric": 3},
                "de": {"ends": ["D", "E"], "capacity": 20},
            },
        },
        "domains": {
            "net": {
                "nodes": "**",
                "forwarding": {"routing": "shortest_paths", "admission": "none"},
            }
        },
        "demands": {
            "gold": {"source": "A", "destination": "D", "rate": 8},
            "silver": {"source": "D", "destination": "E", "rate": 4},
        },
        "failures": {"cut": {"links": "bd"}, "site": {"nodes": "E"}},
        "questions": {
            "fit": {
                "type": "placement",
                "demands": "**",
                "failures": ["cut", "site"],
                "max_loss": 0,
            },
            "most": {
                "type": "max_scale",
                "demands": "**",
                "failures": ["cut", "site"],
                "resolution": 0.25,
            },
        },
    }
    return n.build_model(document)


def planted(monkeypatch: pytest.MonkeyPatch, change: Change) -> None:
    """Make a mistake in the last step that writes an answer."""
    encode = _answers._encode  # pyright: ignore[reportPrivateUsage]

    def wrong(value: object) -> object:
        document = encode(value)
        if isinstance(value, dict) and "provenance" in value:
            change(cast(Document, document)["answers"][0])
        return document

    monkeypatch.setattr(_answers, "_encode", wrong)


def _cases(answer: Document) -> list[Document]:
    return [case for study in answer["result"]["studies"] for case in study["cases"]]


def _column(answer: Document, name: str) -> list[Any]:
    return _cases(answer)[0]["readings"][name]["values"]


def _add(name: str, *amounts: int) -> Change:
    def change(answer: Document) -> None:
        column = _column(answer, name)
        for i, amount in enumerate(amounts):
            column[i] += amount

    return change


def _set(name: str, value: object) -> Change:
    return lambda answer: _column(answer, name).__setitem__(0, value)


def _shift(answer: Document) -> None:
    """Move units between two losses of a demand, below zero."""
    _column(answer, "demand.lost_path_units")[0] -= 1
    _column(answer, "demand.lost_capacity_units")[0] += 1


def _twice(answer: Document) -> None:
    for study in answer["result"]["studies"]:
        study["registry"]["demands"][1] = study["registry"]["demands"][0]


def _missing_demand(answer: Document) -> None:
    result = answer["result"]
    result["accounting"].pop()
    for study in result["studies"]:
        registry = study["registry"]
        for field in ("demands", "leaves", "scope_of"):
            registry[field].pop()


def test_an_answer_without_a_mistake_is_written_as_it_is_read(model: n.Model) -> None:
    for question in ("fit", "most"):
        document = netgraph_document(model, question, loads=True)
        assert n.build_answers(document, model=model) == document


def test_only_the_cases_that_limit_a_scale_keep_their_loads(model: n.Model) -> None:
    document = netgraph_document(model, "most", loads=True)
    (full,) = document["answers"]
    (kept,) = netgraph_document(model, "most", worst_loads=True, loads=True)["answers"]
    # The first failure halves the way of `gold`. The second one excuses `silver` and leaves the scale.
    assert [case["scale"] for case in _cases(full)] == ["5/4", "3/4", "5/4", "5/4"]
    assert ["scopes" in case for case in _cases(kept)] == [True, True, True, False]
    del _cases(full)[3]["scopes"]
    assert kept == full


PLACEMENT_MISTAKES: dict[str, Change] = {
    "delivered": _add("delivery.delivered_units", 1),
    "not admitted": _add("delivery.unadmitted_units", 1),
    "lost by a pair": _add("leaf.reference_shortfall_units", 1),
    "offered by a pair": _add("leaf.offered_units", 1),
    "delivered to a demand": _add("demand.delivered_units", 1),
    "lost by a demand": _add("demand.lost_capacity_units", 1),
    "excused": _add("demand.excused_units", 1),
    "swapped demands": _add("demand.delivered_units", 1, -1),
    "negative": _shift,
    "nan": _set("delivery.delivered_units", float("nan")),
    "float": _set("delivery.requested_units", 8.0),
    "short column": lambda a: _column(a, "leaf.offered_units").pop(),
    "case total": lambda a: _cases(a)[0]["totals"].update(delivered_units=11),
    "ratio": lambda a: _cases(a)[0]["totals"].update(delivery_ratio="1/2"),
    "total of a scope": lambda a: _cases(a)[0]["scopes"][0].update(offered_units=11),
    "load of a link": lambda a: _cases(a)[0]["scopes"][0]["loads"]["ab"].update(A=9),
    "capacity of a link": lambda a: _cases(a)[0]["fullest"].update(capacity_units=99),
    "chance of a case": lambda a: _cases(a)[1].update(chance="1/7"),
    "last case": lambda a: a["result"]["studies"][0]["cases"].pop(),
    "study": lambda a: a["result"]["studies"].pop(),
    "missing demand": _missing_demand,
    "demand twice": _twice,
    "verdict": lambda a: a.update(verdict="satisfied", violations=[]),
    "one of the breaks": lambda a: a["violations"].pop(),
    "limit of the question": lambda a: a["result"]["loss_bounds"][0].update(limit=1),
}


@pytest.mark.parametrize("change", PLACEMENT_MISTAKES.values(), ids=PLACEMENT_MISTAKES)
def test_a_mistake_in_a_placement_is_refused(
    model: n.Model, monkeypatch: pytest.MonkeyPatch, change: Change
) -> None:
    planted(monkeypatch, change)
    with pytest.raises((ValueError, KeyError)):
        netgraph_document(model, "fit", loads=True)


SCALE_MISTAKES: dict[str, Change] = {
    "scale": lambda a: a["result"].update(scale="5/4"),
    "scale of a case": lambda a: _cases(a)[1].update(scale="5/4"),
    "last probe": lambda a: _cases(a)[1]["history"].pop(),
    "total": lambda a: _cases(a)[0]["totals"].update(delivered_units=1),
    "missing pair": lambda a: _cases(a)[0]["rows"].pop(),
    "load of a link": lambda a: _cases(a)[0]["scopes"][0]["loads"]["ab"].update(A=99),
}


@pytest.mark.parametrize("change", SCALE_MISTAKES.values(), ids=SCALE_MISTAKES)
def test_a_mistake_in_a_scale_is_refused(
    model: n.Model, monkeypatch: pytest.MonkeyPatch, change: Change
) -> None:
    planted(monkeypatch, change)
    with pytest.raises((ValueError, KeyError)):
        netgraph_document(model, "most", loads=True)


def _random_model(random: Random) -> Document:
    nodes = [f"n{i}" for i in range(random.randint(2, 9))]
    ends = [(a, b) for i, a in enumerate(nodes) for b in nodes[i + 1 :]]
    links = {f"{a}-{b}": (a, b) for a, b in random.sample(ends, random.randint(1, len(ends)))}

    def number() -> int | float:
        return random.choice([random.randint(1, 900), round(random.uniform(0.1, 9), 3)])

    return {
        "vars": {"spread": [number() for _ in range(3)], "unicode": "\u00e9\u4e2d\U0001f642", "flag": True},
        "units": {"rate": random.choice(["Gb/s", "Mb/s"]), "resolution": random.choice([1, "auto"])},
        "network": {
            "nodes": {node: {"attrs": {"role": random.choice("abc"), "size": number()}} for node in nodes},
            "links": {
                name: {"ends": list(pair), "capacity": number(), "metric": random.randint(1, 9)}
                for name, pair in links.items()
            },
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths", "admission": "none"}}},
        "demands": {
            f"d{i}": {"source": a, "destination": b, "rate": number()}
            for i, (a, b) in enumerate(random.sample(ends, min(len(ends), 4)))
        },
        "failures": {f"cut{i}": {"links": name} for i, name in enumerate(sorted(links)[:3])},
        "questions": {
            "fit": {"type": "placement", "demands": "**", "failures": "cut0"},
            "most": {"type": "max_scale", "demands": "d0", "resolution": 0.5},
        },
    }


@pytest.mark.parametrize("seed", range(40))
def test_the_text_of_a_random_model_gives_the_same_model(seed: int) -> None:
    document = _random_model(Random(seed))
    model = n.build_model(deepcopy(document))
    text = n.write_model(model, compact=True)
    again = n.build_model(n.read_document(text.encode(), name="record"))
    assert again == model and n.view_digest(again) == n.view_digest(model)
    assert n.write_model(again, compact=True) == text


def test_a_mistake_in_the_choice_of_loads_is_refused(model: n.Model, monkeypatch: pytest.MonkeyPatch) -> None:
    keep = _answers._keep_worst_loads  # pyright: ignore[reportPrivateUsage]

    def wrong(answer: Document) -> None:
        keep(answer)
        _cases(answer)[0]["scopes"][0]["loads"]["ab"]["A"] = 99

    monkeypatch.setattr(_answers, "_keep_worst_loads", wrong)
    with pytest.raises(ValueError):
        netgraph_document(model, "most", worst_loads=True, loads=True)


def test_a_static_answer_is_written_without_the_text_of_its_model(
    model: n.Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_: n.Model) -> str:
        raise AssertionError("the model is written")

    monkeypatch.setattr(_model, "write_model", refuse)
    assert netgraph_document(model, "fit")["answers"]


@pytest.fixture(scope="module")
def asked() -> n.Model:
    """Several links with one name, drawn failures, and questions of each static type."""
    document: Document = {
        "units": {"resolution": 1},
        "network": {
            "nodes": {"A": {}, "D": {}, "S": {"count": 2}},
            "links": {
                "in": {"ends": ["A", "S"], "capacity": 10},
                "out": {"ends": ["S", "D"], "capacity": 10},
            },
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths", "admission": "none"}}},
        "demands": {
            "gold": {"source": "A", "destination": "D", "rate": 8},
            "silver": {"source": "D", "destination": "A", "rate": 4},
        },
        "failures": {
            "cut": {"links": "in", "any": 1},
            "often": {"links": "out", "probability": 0.5},
        },
        "questions": {
            "fit": {"type": "placement", "demands": "**", "failures": "cut"},
            "drawn": {"type": "placement", "demands": "**", "failures": "often", "iterations": 8, "seed": 7},
            "most": {"type": "max_scale", "demands": "**", "failures": "cut", "resolution": 0.25},
            "at_most": {"type": "placement", "demands": "**", "scale": "most"},
            "flow": {
                "type": "max_flow",
                "source": ["A", "S[1]"],
                "destination": "D",
                "mode": "pairwise",
                "failures": "cut",
            },
        },
    }
    return n.build_model(document)


def _other_end(answer: Document) -> None:
    for case in _cases(answer):
        case["pairs"][0]["sources"] = ["S[2]"]


def _swapped_pairs(answer: Document) -> None:
    for case in _cases(answer):
        case["pairs"].reverse()


def _report(field: str, value: object, part: str | None = None) -> Change:
    def change(answer: Document) -> None:
        report = answer["units_report"]
        (report if part is None else report[part])[field] = value

    return change


def _free(answer: Document) -> None:
    _cases(answer)[0]["readings"]["case.residual"]["values"][0]["ab"]["A"] += 1


def _free_after_a_row(answer: Document) -> None:
    _cases(answer)[1]["readings"]["leaf.residual"]["values"][0]["ab"]["A"] = 12


def _free_after_a_row_of_a_scale(answer: Document) -> None:
    _cases(answer)[1]["rows"][0]["residual"]["bd"]["B"] = 1


def _free_after_a_flow(answer: Document) -> None:
    for units in _cases(answer)[0]["pairs"][0]["residual"]["out"]:
        units["units"] = 5


NETWORK_MISTAKES: dict[str, tuple[str, str, Change, str]] = {
    "nodes": ("model", "fit", _report("nodes", 6, "split_bound"), "has 5 nodes and 10 directed links"),
    "links": ("model", "fit", _report("directed_links", 5, "split_bound"), "10 directed links"),
    "capacities": ("model", "fit", _report("augmented_capacity_sum_units", 109), "have 108 units"),
    "way of the quantum": ("model", "fit", _report("mode", "auto"), "mode: must be 'manual'"),
    "bound that is met": ("model", "fit", _report("met", True, "input_bound"), "input_bound/met"),
    "both bounds": ("model", "fit", _report("target_met", True), "whether both bounds are met"),
    "capacity left": ("model", "fit", _free, "cases/0/residual: disagrees with the capacity and the load"),
    "capacity left by a row": ("model", "fit", _free_after_a_row, "cases/1/rows/0/residual: is above"),
    "capacity left by a row of a scale": (
        "model",
        "most",
        _free_after_a_row_of_a_scale,
        "cases/1/rows/0/residual: is above the capacity",
    ),
    "capacity left by a flow": ("asked", "flow", _free_after_a_flow, "pairs/0/residual: disagrees"),
}


@pytest.mark.parametrize(
    ("network", "question", "change", "message"), NETWORK_MISTAKES.values(), ids=NETWORK_MISTAKES
)
def test_an_answer_about_another_network_is_refused(
    request: pytest.FixtureRequest, network: str, question: str, change: Change, message: str
) -> None:
    model = cast(n.Model, request.getfixturevalue(network))
    outputs = {"residual": True, "edge_flows" if question == "flow" else "loads": True}
    document = netgraph_document(model, question, **outputs)
    assert n.build_answers(document, model=model) == document
    change(document["answers"][0])
    with pytest.raises(ValueError, match=re.escape(message)):
        n.build_answers(document, model=model)


@pytest.mark.parametrize(("mode", "capacity"), [("combine", 122), ("pairwise", 100)])
def test_sources_that_share_tunnels_add_capacity_of_their_own(mode: str, capacity: int) -> None:
    ends = {"am": (["A", "M"], 10), "bm": (["B", "M"], 10), "md": (["M", "D"], 30)}
    model = n.build_model(
        {
            "units": {"resolution": 1},
            "network": {
                "nodes": {node: dict[str, object]() for node in "ABMD"},
                "links": {name: {"ends": pair, "capacity": size} for name, (pair, size) in ends.items()},
            },
            "domains": {
                "net": {
                    "nodes": "**",
                    "forwarding": {"routing": "shortest_paths"},
                    "meshes": {"te": {"demands": "d", "count": 2, "routing": "centralized_te"}},
                }
            },
            "demands": {"d": {"source": ["A", "B"], "destination": "D", "rate": 12, "mode": mode}},
            "questions": {"fit": {"type": "placement", "demands": "d"}},
        }
    )
    document = netgraph_document(model, "fit", loads=True, residual=True)
    assert document["answers"][0]["units_report"]["augmented_capacity_sum_units"] == capacity
    assert n.build_answers(document, model=model) == document
    document["answers"][0]["units_report"]["augmented_capacity_sum_units"] = 99
    with pytest.raises(ValueError, match="have 100 units of capacity"):
        n.build_answers(document, model=model)


def _other_direction(answer: Document) -> None:
    for row in _cases(answer)[0]["scopes"][0]["loads"]["in"]:
        row["to"] = "S[1]"


QUESTION_MISTAKES: dict[str, tuple[str, Change, str]] = {
    "no source": ("flow", lambda a: _cases(a)[0]["pairs"][0].update(sources=[]), "pairs"),
    "another source": ("flow", _other_end, "pairs/0: question 'flow' asks for another pair"),
    "pairs in another order": ("flow", _swapped_pairs, "pairs/0: question 'flow' asks for another pair"),
    "name of a study": ("most", lambda a: a["result"]["studies"][-1].update(name="cux"), "/name"),
    "failure of a cause": (
        "fit",
        lambda a: _cases(a)[1]["causes"][0].update(failure="cux"),
        "cases/1/causes",
    ),
    "seed": ("drawn", lambda a: a["result"]["studies"][-1].update(seed=8), "seed: must be 7"),
    "scale": ("fit", lambda a: a["result"].update(scale=2), "scale: must be 1"),
    "rate unit": ("fit", lambda a: a.update(rate_unit="Mb/s"), "rate_unit: must be 'Gb/s'"),
    "end of a direction": ("fit", _other_direction, "loads/in: the directions are not those of the model"),
}


@pytest.mark.parametrize(("question", "change", "message"), QUESTION_MISTAKES.values(), ids=QUESTION_MISTAKES)
def test_an_answer_to_another_question_is_refused(
    asked: n.Model, monkeypatch: pytest.MonkeyPatch, question: str, change: Change, message: str
) -> None:
    outputs = {"edge_flows" if question == "flow" else "loads": True}
    document = netgraph_document(asked, question, **outputs)
    change(document["answers"][0])
    with pytest.raises(ValueError, match=re.escape(message)):
        n.build_answers(document, model=asked)
    planted(monkeypatch, change)
    with pytest.raises(ValueError, match=re.escape(message)):
        netgraph_document(asked, question, **outputs)


@pytest.mark.parametrize("question", ["fit", "drawn", "most"])
def test_an_answer_for_another_rate_is_refused(asked: n.Model, question: str) -> None:
    document = netgraph_document(asked, question)
    text = n.write_model(asked).replace("rate: 8", "rate: 7")
    other = n.build_model(n.read_document(text.encode(), name="other"))
    assert n.view_digest(other) == n.view_digest(asked)
    with pytest.raises(ValueError, match=f"question {question!r}"):
        n.build_answers(document, model=other)


@pytest.mark.parametrize("question", ["fit", "drawn", "most", "flow"])
def test_an_answer_that_lists_links_of_one_name_is_read_with_its_model(asked: n.Model, question: str) -> None:
    document = netgraph_document(asked, question, edge_flows=True)
    assert n.build_answers(document, model=asked) == document


def test_a_scale_from_an_answer_that_is_not_at_hand_is_the_stated_one(asked: n.Model) -> None:
    pytest.importorskip("ngraph")
    run = cast(Callable[..., n.Result[Any]], pytest.importorskip("ngraph.frontend").run)
    question = n.ask(asked, "most")
    most = n.attach(asked, question, run(question, workers=1, evidence=True))
    request = n.ask(asked, "at_most", answers={"most": most})
    versions = {"ngraph": "fixture", "netgraph-core": "fixture"}
    document = n.project_answers(
        asked, [n.attach(asked, request, run(request, workers=1, evidence=True))], versions=versions
    )
    assert document["answers"][0]["result"]["scale"] != 1
    assert n.build_answers(document, model=asked) == document
    document["answers"][0]["result"]["studies"][0]["name"] = "cut"
    with pytest.raises(ValueError, match="name"):
        n.build_answers(document, model=asked)


TIME_MISTAKES: dict[str, tuple[Change, str]] = {
    "task": (lambda run: run["context"].update(task=["upgrade", "nodes", "B"]), "context/task"),
    "quiet time": (lambda run: run["run"].update(quiet_time="1/100"), "quiet_time"),
    "link of a change": (
        lambda run: run["events"][0]["change"]["down"].update(links=[{"link": "B-X"}]),
        "events/0/change",
    ),
    "failure of a cause": (
        lambda run: run["events"][0]["cause"]["cause"].update(failure="cux"),
        "events/0",
    ),
}


@pytest.mark.parametrize(("change", "field"), TIME_MISTAKES.values(), ids=TIME_MISTAKES)
def test_a_time_run_of_another_question_is_refused(change: Change, field: str) -> None:
    request = _gated_request()
    study = attach_time(request, healthy_result(request))
    answer = n.attach(request.model, request, n.Result(request.token, Fraction(1), (study,)))
    document = n.project_answers(request.model, [answer], versions={"netlab-sim": "fixture"})
    assert n.build_answers(document, model=request.model) == document
    change(document["answers"][0]["result"]["studies"][0]["runs"][0])
    with pytest.raises(ValueError, match=field):
        n.build_answers(document, model=request.model)
