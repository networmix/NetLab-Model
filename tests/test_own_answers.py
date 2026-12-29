"""A finished answer is checked once, and a mistake that a reader would not see is refused."""

from collections.abc import Callable
from copy import deepcopy
from random import Random
from typing import Any

import pytest
from _netgraph import netgraph_document

import netlab_model as n
from netlab_model import _answers, _model

Document = dict[str, Any]


@pytest.fixture(scope="module")
def model() -> n.Model:
    return n.build_model(
        {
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
    )


def planted(monkeypatch: pytest.MonkeyPatch, change: Callable[[Document], object]) -> None:
    """Make a mistake in the last step that writes an answer."""
    encode = _answers._encode  # pyright: ignore[reportPrivateUsage]

    def wrong(value: object) -> object:
        document = encode(value)
        if isinstance(value, dict) and "provenance" in value:
            change(document["answers"][0])  # type: ignore[index]
        return document

    monkeypatch.setattr(_answers, "_encode", wrong)


def _cases(answer: Document) -> list[Document]:
    return [case for study in answer["result"]["studies"] for case in study["cases"]]


def _column(answer: Document, name: str) -> list[Any]:
    return _cases(answer)[0]["readings"][name]["values"]


def _add(name: str, *amounts: int) -> Callable[[Document], object]:
    def change(answer: Document) -> None:
        column = _column(answer, name)
        for i, amount in enumerate(amounts):
            column[i] += amount

    return change


def _set(name: str, value: object) -> Callable[[Document], object]:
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


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(_add("delivery.delivered_units", 1), id="delivered"),
        pytest.param(_add("delivery.unadmitted_units", 1), id="not admitted"),
        pytest.param(_add("leaf.reference_shortfall_units", 1), id="lost by a pair"),
        pytest.param(_add("leaf.offered_units", 1), id="offered by a pair"),
        pytest.param(_add("demand.delivered_units", 1), id="delivered to a demand"),
        pytest.param(_add("demand.lost_capacity_units", 1), id="lost by a demand"),
        pytest.param(_add("demand.excused_units", 1), id="excused"),
        pytest.param(_add("demand.delivered_units", 1, -1), id="swapped demands"),
        pytest.param(_shift, id="negative"),
        pytest.param(_set("delivery.delivered_units", float("nan")), id="nan"),
        pytest.param(_set("delivery.requested_units", 8.0), id="float"),
        pytest.param(lambda a: _column(a, "leaf.offered_units").pop(), id="short column"),
        pytest.param(lambda a: _cases(a)[0]["totals"].update(delivered_units=11), id="case total"),
        pytest.param(lambda a: _cases(a)[0]["totals"].update(delivery_ratio="1/2"), id="ratio"),
        pytest.param(lambda a: _cases(a)[0]["scopes"][0].update(offered_units=11), id="total of a scope"),
        pytest.param(lambda a: _cases(a)[0]["scopes"][0]["loads"]["ab"].update(A=9), id="load of a link"),
        pytest.param(lambda a: _cases(a)[0]["fullest"].update(capacity_units=99), id="capacity of a link"),
        pytest.param(lambda a: _cases(a)[1].update(chance="1/7"), id="chance of a case"),
        pytest.param(lambda a: a["result"]["studies"][0]["cases"].pop(), id="last case"),
        pytest.param(lambda a: a["result"]["studies"].pop(), id="study"),
        pytest.param(_missing_demand, id="missing demand"),
        pytest.param(_twice, id="demand twice"),
        pytest.param(lambda a: a.update(verdict="satisfied", violations=[]), id="verdict"),
        pytest.param(lambda a: a["violations"].pop(), id="one of the breaks"),
        pytest.param(lambda a: a["result"]["loss_bounds"][0].update(limit=1), id="limit of the question"),
    ],
)
def test_a_mistake_in_a_placement_is_refused(
    model: n.Model, monkeypatch: pytest.MonkeyPatch, change: Callable[[Document], object]
) -> None:
    planted(monkeypatch, change)
    with pytest.raises((ValueError, KeyError)):
        netgraph_document(model, "fit", loads=True)


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda a: a["result"].update(scale="5/4"), id="scale"),
        pytest.param(lambda a: _cases(a)[1].update(scale="5/4"), id="scale of a case"),
        pytest.param(lambda a: _cases(a)[1]["history"].pop(), id="last probe"),
        pytest.param(lambda a: _cases(a)[0]["totals"].update(delivered_units=1), id="total"),
        pytest.param(lambda a: _cases(a)[0]["rows"].pop(), id="missing pair"),
        pytest.param(lambda a: _cases(a)[0]["scopes"][0]["loads"]["ab"].update(A=99), id="load of a link"),
    ],
)
def test_a_mistake_in_a_scale_is_refused(
    model: n.Model, monkeypatch: pytest.MonkeyPatch, change: Callable[[Document], object]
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
