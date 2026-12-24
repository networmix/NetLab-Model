"""The capacity that a case leaves in each direction, and the direction that a limit judges."""

from fractions import Fraction
from typing import Any

import pytest

import netlab_model as n


def model(resolution: object = 1) -> n.Model:
    circuits = {"d1": 1, "d2": 1}
    return n.build_model(
        {
            "units": {"resolution": resolution, "rate": "Gb/s"},
            "physical": {
                "A": {},
                "B": {},
                "d1": {"ends": ["A", "B"], "length": 10},
                "d2": {"ends": ["A", "B"], "length": 10},
            },
            "network": {
                "nodes": {"a": {"location": "A"}, "b": {"location": "B"}, "c": {}},
                "links": {
                    "even": {"ends": ["a", "b"], "capacity": 41, "via": circuits},
                    "sides": {"ends": ["a", "b"], "capacity": {"a": 41, "b": 21.5}, "via": circuits},
                    "other": {"ends": ["b", "c"], "capacity": 7.9},
                },
            },
        }
    )


def opened(model: n.Model, case: n.CaseRows, q: Any = 1, **options: Any) -> dict[str, tuple[object, object]]:
    network = n.resolved_network(model)
    names = model.links.address(network.link_rows)
    return dict(zip(names, n.open_capacities(model, network, case, q, **options), strict=True))


def test_live_circuits_keep_their_share_in_whole_units() -> None:
    m = model()
    even, sides = m.links.row("even"), m.links.row("sides")
    cut = m.physical.row("d2")
    one_of_two = n.CaseRows(circuits=((even, cut, 1), (sides, cut, 1)))
    assert opened(m, n.CaseRows()) == {"even": (41, 41), "sides": (41, 21), "other": (7, 7)}
    # 41 / 2 and 21.5 / 2 round down to 20 and 10, or in halves to 20.5 and 10.5.
    assert opened(m, one_of_two) == {"even": (20, 20), "sides": (20, 10), "other": (7, 7)}
    assert opened(m, one_of_two, Fraction(1, 2)) == {
        "even": (Fraction(41, 2), Fraction(41, 2)),
        "sides": (Fraction(41, 2), Fraction(21, 2)),
        "other": (Fraction(15, 2), Fraction(15, 2)),
    }
    # Work gave the link 100, of which one circuit of two carries 50.
    assert opened(m, one_of_two, capacities=iter([(even, 100)]))["even"] == (50, 50)


def test_what_is_down_dropped_or_drained_hard_is_closed() -> None:
    m = model()
    healthy = {"even": (41, 41), "sides": (41, 21), "other": (7, 7)}
    even, b, c = m.links.row("even"), m.nodes.row("b"), m.nodes.row("c")
    from_b = {**healthy, "even": (41, 0)}
    for case, expected in (
        (n.CaseRows(nodes=(c,)), {**healthy, "other": (0, 0)}),
        (n.CaseRows(drop_nodes=(c,)), {**healthy, "other": (0, 0)}),
        (n.CaseRows(links=(even,)), {**healthy, "even": (0, 0)}),
        (n.CaseRows(drop_links=(even,)), {**healthy, "even": (0, 0)}),
        (n.CaseRows(edges=((even, b),)), from_b),
        (n.CaseRows(drop_edges=((even, b),)), from_b),
    ):
        assert opened(m, case) == expected
    drained = n.ActionTargets(nodes=(c,), edges=((even, b),))
    assert opened(m, n.CaseRows(), drained=drained) == {**from_b, "other": (0, 0)}


def test_an_open_direction_needs_one_unit() -> None:
    m = model(8)
    with pytest.raises(n.Refused) as refused:
        opened(m, n.CaseRows(), 8)
    (refusal,) = refused.value.refusals
    assert refusal.rule == "range" and refusal.elements == ("other",)
    assert refusal.message == "link other (b, c) has a capacity of 7.9 from 'b', less than one unit of 8"
    # A closed one carries nothing whatever its capacity.
    closed = n.CaseRows(links=(m.links.row("other"),))
    assert opened(m, closed, 8) == {"even": (40, 40), "sides": (40, 16), "other": (0, 0)}


@pytest.mark.parametrize(
    ("capacities", "message"),
    [
        ([(9, 10)], "position 0"),
        ([(True, 10)], "position 0"),
        ([(0, 10), (0, 10)], "one capacity"),
        ([(0, -1)], "-1"),
        ([(0, 0.5)], "0.5"),
    ],
)
def test_new_capacities_are_checked(capacities: list[tuple[Any, Any]], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        opened(model(), n.CaseRows(), capacities=capacities)


def test_a_quantum_is_positive() -> None:
    with pytest.raises(ValueError, match="quantum"):
        opened(model(), n.CaseRows(), 0)
