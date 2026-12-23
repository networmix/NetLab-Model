"""The next hops of a written support need weights before a solver runs."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from netlab_model import Refused, ask, build_model
from netlab_model._model import Model

BRANCHES = {"sa": "S", "sb": "S", "at": "A", "bt": "B"}


def model(
    weights: Mapping[tuple[str, str], int],
    *,
    support: Mapping[str, str] = BRANCHES,
    routing: str = "pinned",
    question: Mapping[str, object] | None = None,
) -> Model:
    forwarding: dict[str, object] = {
        "routing": routing,
        "allocation": "weighted",
        "edge_weights": "w",
        "weights": {
            "w": {
                "entries": [
                    {"router": router, "link": link, "value": value}
                    for (router, link), value in weights.items()
                ]
            }
        },
    }
    if routing == "pinned":
        forwarding["routes"] = {"r": {"head": "S", "support": "p"}}
        forwarding["supports"] = {
            "p": {"edges": [{"link": link, "from": sender} for link, sender in support.items()]}
        }
    return build_model(
        {
            "network": {
                "nodes": {"S": {}, "A": {}, "B": {}, "T": {}},
                "links": {
                    "sa": {"ends": ["S", "A"], "capacity": 10},
                    "sb": {"ends": ["S", "B"], "capacity": 10},
                    "at": {"ends": ["A", "T"], "capacity": 10},
                    "bt": {"ends": ["B", "T"], "capacity": 10},
                },
            },
            "domains": {"net": {"nodes": "**", "forwarding": forwarding}},
            "demands": {"d": {"source": "S", "destination": "T", "rate": 8}},
            "questions": {"q": {"type": "placement", "demands": "d", **(question or {})}},
        }
    )


@pytest.mark.parametrize("question", [{}, {"type": "max_scale", "resolution": 1}])
def test_a_support_edge_without_an_entry_is_refused_when_its_router_has_one(
    question: dict[str, object],
) -> None:
    with pytest.raises(Refused) as error:
        ask(model({("S", "sa"): 3}, question=question), "q")
    (item,) = error.value.refusals
    assert item.rule == "rule-refused"
    assert item.elements == ("S", "sb (B, S)")
    assert item.message == "router 'S' has weights but none for its next hop 'sb'. Write one, or 0"
    assert item.places[0].key_path[-2:] == ("weights", "w")


@pytest.mark.parametrize(
    ("weights", "support"),
    [
        ({("S", "sa"): 3, ("S", "sb"): 0}, BRANCHES),
        # Only the routers without entries split here.
        ({("A", "at"): 1}, BRANCHES),
        # The branch through B ends before the destination.
        ({("S", "sa"): 3}, {"sa": "S", "sb": "S", "at": "A"}),
    ],
)
def test_a_support_is_accepted_when_every_next_hop_has_a_meaning(
    weights: dict[tuple[str, str], int], support: dict[str, str]
) -> None:
    ask(model(weights, support=support), "q")


def test_a_router_behind_a_zero_needs_no_entry() -> None:
    # Traffic never reaches B, whose support edge to T has no entry.
    weights = {("S", "sa"): 3, ("S", "sb"): 0, ("B", "sb"): 1}
    ask(model(weights), "q")
    with pytest.raises(Refused, match="'B' has weights but none for its next hop 'bt'"):
        ask(model({**weights, ("S", "sb"): 1}), "q")


def test_shortest_paths_are_left_to_the_solver() -> None:
    ask(model({("S", "sa"): 3}, routing="shortest_paths"), "q")
