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


def test_one_reader_serves_many_cases() -> None:
    m = model()
    network, even = n.resolved_network(m), m.links.row("even")
    reader = n.OpenCapacities(m, network, 1)
    cut = n.CaseRows(links=(even,))
    drained = n.ActionTargets(nodes=(m.nodes.row("c"),))
    for case in (cut, n.CaseRows(), cut):
        assert reader.left(case, drained=drained) == n.open_capacities(m, network, case, 1, drained=drained)
    with pytest.raises(ValueError, match="one capacity"):
        reader.left(cut, capacities=[(even, 1), (even, 2)])
    with pytest.raises(ValueError, match="must be positive"):
        n.OpenCapacities(m, network, 0)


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


def test_a_cable_takes_all_the_circuits_it_carries() -> None:
    m = n.build_model(
        {
            "units": {"resolution": 1},
            "physical": {"A": {}, "B": {}, "one": {"ends": ["A", "B"]}, "two": {"ends": ["A", "B"]}},
            "network": {
                "nodes": {"a": {"location": "A"}, "b": {"location": "B"}},
                "links": {"ab": {"ends": ["a", "b"], "capacity": 41, "via": {"one": 2, "two": 1}}},
            },
        }
    )
    ab, one, two = m.links.row("ab"), m.physical.row("one"), m.physical.row("two")
    # Of three circuits `one` carries two: 41 / 3 is 13.67 and 82 / 3 is 27.33.
    assert opened(m, n.CaseRows(circuits=((ab, one, 2),))) == {"ab": (13, 13)}
    assert opened(m, n.CaseRows(circuits=((ab, two, 1),))) == {"ab": (27, 27)}
    assert opened(m, n.CaseRows(circuits=((ab, one, 2), (ab, two, 1)))) == {"ab": (0, 0)}


def test_a_new_capacity_takes_the_place_of_both_written_ones() -> None:
    m = model()
    sides, other = m.links.row("sides"), m.links.row("other")
    one_of_two = n.CaseRows(circuits=((sides, m.physical.row("d2"), 1),))
    # The link was written as 41 one way and 21.5 the other.
    new = [(sides, Fraction(25, 2))]
    assert opened(m, n.CaseRows(), capacities=new) == {"even": (41, 41), "sides": (12, 12), "other": (7, 7)}
    # Half of 12.5 is 6.25.
    assert opened(m, one_of_two, capacities=new)["sides"] == (6, 6)
    assert opened(m, one_of_two, Fraction(1, 4), capacities=new)["sides"] == (Fraction(25, 4),) * 2
    # A closed link stays closed, and a capacity of zero closes an open one.
    drained = n.ActionTargets(links=(sides,))
    assert opened(m, n.CaseRows(), drained=drained, capacities=new)["sides"] == (0, 0)
    assert opened(m, n.CaseRows(links=(sides,)), capacities=new)["sides"] == (0, 0)
    assert opened(m, n.CaseRows(), capacities=[(other, 0)]) == {
        "even": (41, 41),
        "sides": (41, 21),
        "other": (0, 0),
    }


def test_the_unit_is_checked_against_the_new_capacity() -> None:
    m = n.build_model(
        {
            "units": {"resolution": 1},
            "network": {"nodes": {"a": {}, "b": {}}, "links": {"ab": {"ends": ["a", "b"], "capacity": 20}}},
        }
    )
    ab = m.links.row("ab")
    with pytest.raises(n.Refused, match="capacity of 20 "):
        opened(m, n.CaseRows(), 32)
    assert opened(m, n.CaseRows(), 32, capacities=[(ab, 70)]) == {"ab": (64, 64)}
    with pytest.raises(n.Refused, match="capacity of 16 .*less than one unit of 32"):
        opened(m, n.CaseRows(), 32, capacities=[(ab, 16)])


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
        ([(False, 10)], "position 0"),
        ([(0, 10), (True, 10)], "position 1"),
        ([(0, 10), (0, 10)], "one capacity"),
        ([(0, 10), (0, 20)], "one capacity"),
        ([(0, -1)], "-1"),
        ([(0, 0.5)], "0.5"),
        ([(0, float("nan"))], "nan"),
        ([(0, float("inf"))], "inf"),
        ([(0, "10")], "'10'"),
    ],
)
def test_new_capacities_are_checked(capacities: list[tuple[Any, Any]], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        opened(model(), n.CaseRows(), capacities=capacities)


def test_a_quantum_is_positive() -> None:
    with pytest.raises(ValueError, match="quantum"):
        opened(model(), n.CaseRows(), 0)
