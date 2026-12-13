"""Public summaries of a resolved model without questions."""

from fractions import Fraction

from netlab_model import Stated, build_model, model_cost, resolved_network


def test_resolved_network_and_exact_cost_without_questions():
    model = build_model(
        {
            "units": {"rate": "Mb/s", "resolution": 1},
            "components": {"box": {"capex": 7, "power": 2, "power_max": 3}},
            "network": {
                "nodes": {
                    "site": {"nodes": {"a": {"hardware": {"component": "box", "count": 0.5}}}},
                    "b": {},
                },
                "links": {"ab": {"ends": ["site/a", "b"], "capacity": 20, "metric": 3}},
            },
        }
    )
    network = resolved_network(model)
    assert model.nodes.address(network.leaves) == ["b", "site/a"]
    assert model.links.address(network.link_rows) == ["ab"]
    assert model.nodes.address(network.a) == ["b"]
    assert model.nodes.address(network.b) == ["site/a"]
    assert next(network.capacity.from_a.values()) == next(network.capacity.from_b.values()) == 20
    assert next(network.metric.from_a.values()) == next(network.metric.from_b.values()) == 3
    assert network.units.rate == "Mb/s" and network.units.resolution == 1
    assert isinstance(model.units.rate, Stated)
    cost = model_cost(model)
    assert cost.capex == Fraction(7, 2)
    assert cost.power == 1
    assert [(row.level, row.path) for row in cost.rows] == [(0, ""), (1, "b"), (1, "site"), (2, "site/a")]
    assert len(model.questions) == 0
