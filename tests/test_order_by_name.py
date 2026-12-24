"""`order` of plans, health policies and stages: a field of the elements, or `name` for the address."""

from __future__ import annotations

import random
from typing import Any

import pytest

import netlab_model as n
from netlab_model._grammar import address_order
from netlab_model._values import name_rank


def works(order: list[str]) -> dict[str, Any]:
    """Twelve nodes in a row that a plan drains one at a time, and that a policy and a campaign select too."""
    everyone = {"nodes": "row"}
    return {
        "network": {
            "nodes": {"row": {"count": 12, "detection_time": 0}, "end": {"detection_time": 0}},
            "links": {"x": {"ends": ["row", "end"], "capacity": 10}},
        },
        "domains": {
            "net": {
                "nodes": "**",
                "forwarding": {"routing": "shortest_paths", "admission": "none"},
                "drain": {"soft": {"metric": 100}},
            }
        },
        "demands": {"d": {"source": "row[1]", "destination": "end", "rate": 1}},
        "maintenance": {
            "drain-nodes": {"select": everyone, "duration": 1, "phases": [{"drain": "soft"}], "order": order},
            "drain-links": {
                "select": {"links": "x"},
                "duration": 1,
                "phases": [{"drain": "soft"}],
                "order": order,
            },
            "load": {"duration": 1, "phases": []},
        },
        "health": {
            "ill": {**everyone, "require": {"min_up": "100%"}, "phases": [{"drain": "soft"}], "order": order}
        },
        "campaigns": {
            "sw": {
                "select": everyone,
                "set": {"attrs.version": 2},
                "start": 0,
                "stages": [{"first": "100%", "order": ["name"]}],
                "via": ["load"],
            }
        },
        "questions": {
            "q": {
                "type": "loss_over_time",
                "demands": "d",
                "horizon": 100,
                "maintenance": ["drain-nodes", "drain-links"],
                "campaigns": ["sw"],
            }
        },
    }


def test_name_orders_work_by_address_everywhere() -> None:
    time = n.ask(n.build_model(works(["name"])), "q").time
    assert time is not None
    expected = [f"row[{i}]" for i in range(1, 13)]

    def ranked(items: tuple[Any, ...]) -> list[str]:
        assert len({item.rank for item in items}) == len(items)
        return [item.identity[-1] for item in sorted(items, key=lambda item: item.rank)]

    tasks = {plan.name: plan.tasks for plan in time.maintenance}
    # `row[2]` comes before `row[10]`, as in the stage of a campaign.
    assert ranked(tasks["drain-nodes"]) == ranked(time.groups) == expected
    assert [str(time.targets[target].name) for target in time.campaigns[0].picks[0].order or ()] == expected
    # The twelve wires of one link have one address, and their ends tell them apart.
    assert len({task.rank for task in tasks["drain-links"]}) == 12


def test_the_rank_of_a_name_has_the_order_of_addresses() -> None:
    draw = random.Random(3)
    steps = ["a", "a-b", "ab", "a[1]", "a[2]", "a[10]", "a[x]", "a[1][2]", "a[1][10]", "b", "é", "a.b"]
    addresses = ["/".join(draw.choices(steps, k=draw.randint(1, 3))) for _ in range(300)]
    assert sorted(addresses, key=lambda name: name_rank(name, name)) == sorted(
        addresses, key=lambda name: (address_order(name), name)
    )


@pytest.mark.parametrize("owner", [("maintenance", "drain-nodes"), ("health", "ill")])
def test_a_refused_order_names_itself_and_its_place(owner: tuple[str, str]) -> None:
    doc = works(["name"])
    doc[owner[0]][owner[1]]["order"] = ["name", "colour"]
    with pytest.raises(n.Refused) as error:
        n.ask(n.build_model(doc), "q")
    (issue,) = error.value.refusals
    assert issue.message == "order reads a field of nodes, and 'colour' is none"
    assert issue.places[0].key_path == (*owner, "order", n.Index(1))
