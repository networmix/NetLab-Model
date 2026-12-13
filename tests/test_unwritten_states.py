"""A field left unwritten shows the one state its registry position gives: refused, absent, or unknown."""

from __future__ import annotations

from typing import Any

import pytest

from netlab_model import Absent, Answer, Refused, build_model

_BASE: dict[str, Any] = {
    "network": {"nodes": {"a": {}, "b": {}}, "links": {"ab": {"ends": ["a", "b"], "capacity": 10}}},
    "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
    "demands": {"d": {"source": "a", "destination": "b", "rate": 1}},
    "questions": {"fit": {"type": "placement", "demands": "**"}},
}


def test_a_holder_derives_capacity_and_a_circuit_link_states_it() -> None:
    holder = build_model(
        {
            "network": {
                "nodes": {"a": {}, "b": {}},
                "links": {
                    "ab": {"ends": ["a", "b"], "links": {"p1": {"capacity": 10}, "p2": {"capacity": 15}}}
                },
            }
        }
    )
    assert holder.links.column("capacity").decode(range(3)) == [Absent(), 10, 15]
    assert holder.links.effective("capacity").value.decode(range(3)) == [25, 10, 15]
    circuits = build_model(
        {
            "network": {
                "nodes": {"A": {"location": "A"}, "B": {"location": "B"}},
                "links": {"l": {"ends": ["A", "B"], "capacity": 75, "via": {"f": 3}}},
            },
            "physical": {"A": {}, "B": {}, "f": {"ends": ["A", "B"]}},
        }
    )
    assert circuits.links.column("capacity").decode([0]) == [75]
    assert circuits.links.effective("capacity").value.decode([0]) == [75]


def test_missing_forwarding_capacity_does_not_make_a_holders_sum_disagree() -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "network": {
                    "nodes": {"a": {}, "b": {}},
                    "links": {
                        "ab": {
                            "ends": ["a", "b"],
                            "links": {"p1": {"capacity": 10}, "p2": {}},
                        }
                    },
                },
            }
        )
    (refusal,) = error.value.refusals
    assert refusal.rule == "presence"
    assert refusal.message == "Write capacity on this forwarding link"
    assert refusal.elements == ("ab/p2 (a, b)",)


@pytest.mark.parametrize("ruled", [False, True])
def test_an_unwritten_via_runs_over_nothing_whether_or_not_a_rule_sets_another_links(ruled: bool) -> None:
    document: dict[str, Any] = {
        "network": {
            "nodes": {"A": {"location": "A"}, "B": {"location": "B"}},
            "links": {"l1": {"ends": ["A", "B"], "capacity": 10}, "l2": {"ends": ["A", "B"], "capacity": 10}},
        },
        "physical": {"A": {}, "B": {}, "f": {"ends": ["A", "B"]}},
    }
    if ruled:
        document["rules"] = [{"links": "l1", "set": {"via": "f"}}]
    model = build_model(document)
    rows = model.links.rows(["l2"])
    assert model.links.column("via").decode(rows) == [Absent()]
    assert model.links.effective("via").value.decode(rows) == [Absent()]
    if ruled:
        assert model.links.relation("runs_over").targets_at(0).tolist() == model.physical.rows(["f"]).tolist()


def _box_model() -> dict[str, object]:
    return {
        "components": {"Box": {"capex": 10}},
        "network": {"nodes": {"s": {"nodes": {"a": {"hardware": {"component": "Box"}}}}}},
    }


def test_a_components_unstated_facts_are_absent() -> None:
    model = build_model(_box_model())
    for name in ("power", "power_max", "capex_per_length"):
        assert model.components.column(name).decode([0]) == [Absent()], name
    assert model.components.column("capex").decode([0]) == [10]


def test_unwritten_physical_length_has_a_cell_and_a_separate_effective_value() -> None:
    physical = build_model(
        {
            "physical": {
                "A": {},
                "B": {},
                "C": {},
                "first": {"ends": ["A", "B"], "length": 10},
                "second": {"ends": ["B", "C"], "length": 20},
                "chain": {"segments": ["first", "second"]},
                "bare": {"ends": ["A", "C"]},
            }
        }
    ).physical
    rows = physical.rows(["first", "second", "chain", "bare"])
    assert physical.column("length").decode(rows) == [10, 20, Absent(), Absent()]
    assert physical.effective("length").value.decode(rows) == [10, 20, 30, Absent()]

    site = build_model({"physical": {"A": {}}}).physical
    assert site.column("length").decode([0]) == [Absent()]
    assert site.effective("length").value.decode([0]) == [Absent()]


def test_answer_has_no_partial_projection() -> None:
    assert "partial" not in Answer.__dataclass_fields__
    assert "verdict" in Answer.__dataclass_fields__
