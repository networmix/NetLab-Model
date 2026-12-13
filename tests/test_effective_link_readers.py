"""The same link selection reads the same effective values in each receiver."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

import pytest

from netlab_model import Model, Refused, ask, build_model, select


def _model_input(groups: int) -> dict[str, object]:
    links: dict[str, object] = {
        "spare": {"ends": ["a", "b"], "capacity": 0, "attrs.tag": "spare"},
        "circuit": {
            "ends": ["a", "b"],
            "capacity": 21,
            "via": {"short": 3},
            "attrs.tag": "circuit",
        },
        "lit": {"ends": ["a", "b"], "capacity": 1, "via": "long", "attrs.tag": "lit"},
    }
    for i in range(groups):
        links[f"big-{i}"] = {
            "ends": ["a", "b"],
            "links": {
                "p": {"capacity": 100 + i, "attrs.tag": f"known-{i}"},
                "q": {"capacity": 0, "attrs.tag": f"zero-{i}"},
            },
        }
    return {
        "network": {"nodes": {"a": {"location": "p"}, "b": {"location": "q"}}, "links": links},
        "physical": {
            "p": {},
            "q": {},
            "long": {"ends": ["p", "q"], "length": 500},
            "short": {"ends": ["p", "q"], "length": 4},
        },
    }


def _links(model: Model, rows: list[int]) -> set[str]:
    return {model.links.identity(row) for row in rows}


@pytest.mark.parametrize("groups", [1, 2, 4])
@pytest.mark.parametrize(
    ("operand", "condition"),
    [
        ("**", {"capacity": 0}),
        ("*", {"capacity": 21}),
        (["big-0/*", "circuit"], {"capacity": {"exists": True}}),
        (None, {"via.length": {">": 100}}),
        (None, {"capacity": 0}),
        ("**", {"via.length": {"exists": False}, "capacity": 0}),
    ],
)
def test_effective_link_selection_agrees_across_readers(
    groups: int, operand: object | None, condition: dict[str, object]
) -> None:
    selection: dict[str, object] = {"match": condition}
    if operand is not None:
        selection["links"] = operand
    data = _model_input(groups)
    base = build_model(data)
    rows = select(base, {"links": selection}).rows.tolist()
    expected = _links(base, rows)
    assert expected
    tags = base.links.column("attrs.tag").decode(rows)
    domains = {"membership": {"links": selection}}
    failures = {"membership": {"links": selection, "any": "all"}}
    grouped = (
        {**selection, "group_by": "attrs.tag"}
        if operand is not None
        else {
            "links": selection,
            "group_by": "attrs.tag",
        }
    )
    for model in (
        build_model({**data, "domains": domains, "failures": failures}),
        build_model(
            {
                **data,
                "domains": {
                    **domains,
                    "bucket": {"expand": {"vars": [{"part": grouped}]}},
                },
                "failures": failures,
                "rules": [{"links": selection, "set": {"attrs.chosen": True}}],
            }
        ),
    ):
        for table in (model.domains, model.failures):
            (record,) = table.rows(["membership"]).tolist()
            assert _links(model, table.relation("links").targets_at(record).tolist()) == expected
        if len(model.domains) > 1:
            assert (
                _links(model, select(model, {"links": "**", "match": {"attrs.chosen": True}}).rows.tolist())
                == expected
            )
            assert set(model.domains.addresses) == {"membership", *(f"bucket[{tag}]" for tag in tags)}


@pytest.mark.parametrize("groups", [1, 2, 4])
def test_placement_uses_the_capacities_seen_by_selection(groups: int) -> None:
    data = _model_input(groups)
    data["domains"] = {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}}
    data["demands"] = {"flow": {"source": "a", "destination": "b", "rate": 1}}
    data["questions"] = {"q": {"type": "placement", "demands": "flow"}}
    network = cast(dict[str, object], data["network"])
    links = cast(dict[str, object], network["links"])
    links["circuit-twin"] = {"ends": ["a", "b"], "capacity": 21, "via": {"short": 7}}
    model = build_model(data)
    request = ask(model, "q").network
    assert tuple(request.capacity.from_a.values()) == tuple(request.capacity.from_b.values())
    capacity_by_wire = dict(
        zip(
            (model.links.identity(int(row)) for row in request.link_rows),
            request.capacity.from_a.values(),
            strict=True,
        )
    )
    assert len(capacity_by_wire) == 4 + 2 * groups
    for known in (0, 1, 21, *range(100, 100 + groups)):
        chosen = select(model, {"links": "**", "match": {"capacity": known}}).rows.tolist()
        selected = _links(model, chosen) & capacity_by_wire.keys()
        assert selected == {wire for wire, capacity in capacity_by_wire.items() if capacity == known}
    assert capacity_by_wire["circuit (a, b)"] == 21
    assert capacity_by_wire["big-0/q (a, b)"] == 0


def test_parallel_links_keep_the_suppliers_of_effective_capacity() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {"a": {"location": "p"}, "b": {"location": "q"}},
                "links": {
                    "stated": {"ends": ["a", "b"], "capacity": 0.3},
                    "circuit": {"ends": ["a", "b"], "capacity": 0.3, "via": {"f": 3}},
                    "spare": {"ends": ["a", "b"], "capacity": 0},
                    "bundle": {
                        "ends": ["a", "b"],
                        "links": {"paid": {"capacity": 10}, "remaining": {"capacity": 0}},
                    },
                },
            },
            "physical": {"p": {}, "q": {}, "f": {"ends": ["p", "q"]}},
        }
    )
    capacity = model.links.effective("capacity")
    for names, expected in (
        (
            ("circuit", "stated"),
            (
                ("circuit", "capacity"),
                ("stated", "capacity"),
            ),
        ),
        (
            ("bundle/remaining", "spare"),
            (("bundle", "links", "remaining", "capacity"), ("spare", "capacity")),
        ),
    ):
        rows = model.links.rows(names)
        assert (capacity.value.state[rows] == 1).tolist() == [True, True]
        assert {
            model.place(int(mark)).key_path for row in rows for mark in capacity.places.targets_at(int(row))
        } == {("network", "links", *path) for path in expected}
    assert capacity.value.decode(model.links.rows(["circuit", "stated"])) == [0.3, 0.3]
    assert capacity.value.decode(model.links.rows(["bundle/remaining", "spare"])) == [0, 0]


@pytest.mark.parametrize("integer", [1_000_000_000_000_000_128, 1_000_000_000_000_000_100])
def test_parallel_links_keep_exact_wide_capacities(integer: int) -> None:
    model = build_model(
        {
            "network": {
                "nodes": {"a": {}, "b": {}},
                "links": {
                    "binary": {"ends": ["a", "b"], "capacity": 1.0000000000000001e18},
                    "integer": {"ends": ["a", "b"], "capacity": integer},
                },
            }
        }
    )
    capacity = model.links.effective("capacity").value
    assert capacity.decode(model.links.rows(["binary", "integer"])) == [int(1.0000000000000001e18), integer]


def test_total_circuit_capacity_compares_as_a_stated_integer() -> None:
    model = build_model(
        {
            "physical": {"p": {}, "q": {}, "f": {"ends": ["p", "q"]}},
            "network": {
                "nodes": {"a": {"location": "p"}, "b": {"location": "q"}},
                "links": {
                    "circuit": {
                        "ends": ["a", "b"],
                        "capacity": 1_000_000_000_000_000_101,
                        "via": {"f": 10_000_000_000_000_001_001},
                    },
                },
            },
        }
    )
    limit = 1_000_000_000_000_000_100
    assert model.links.address(select(model, {"links": "*", "match": {"capacity": {"<": limit}}}).rows) == []
    assert model.links.address(select(model, {"links": "*", "match": {"capacity": {">": limit}}}).rows) == [
        "circuit"
    ]


def test_recursive_grouping_has_a_bucket_for_a_written_zero() -> None:
    data = _model_input(1)
    network = cast(dict[str, object], data["network"])
    del cast(dict[str, object], network["links"])["spare"]
    data["domains"] = {"bucket": {"expand": {"vars": [{"value": {"links": "**", "group_by": "capacity"}}]}}}
    model = build_model(data)
    assert list(model.domains.addresses) == ["bucket[0]", "bucket[1]", "bucket[21]", "bucket[100]"]


def test_recursive_rule_matches_only_the_written_zero() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {"a": {}, "z": {}},
                "links": {"big": {"ends": ["a", "z"], "links": {"p": {}, "q": {"capacity": 0}}}},
            },
            "rules": [
                {"links": "big/p", "set": {"capacity": 100}},
                {"links": "**", "match": {"capacity": 0}, "set": {"attrs.empty": True}},
            ],
        }
    )
    rows = select(model, {"links": "**", "match": {"attrs.empty": True}}).rows
    assert model.links.address(rows) == ["big/q"]


def test_rule_refusing_circuits_on_a_holder_names_its_held_links() -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "network": {
                    "nodes": {"a": {}, "z": {}},
                    "links": {"big": {"ends": ["a", "z"], "links": {"p": {}, "q": {}}}},
                },
                "physical": {"fibre": {}},
                "rules": [{"links": "big", "set": {"via": {"fibre": 1}}}],
            }
        )
    (issue,) = error.value.refusals
    assert issue.rule == "rule-refused"
    assert issue.elements == ("big/p", "big/q")
    assert issue.places[0].key_path[-2:] == ("set", "via")


@pytest.mark.parametrize("reverse", [False, True])
def test_holder_capacity_selection_waits_for_a_rule_writing_a_held_link(reverse: bool) -> None:
    data = _model_input(1)
    network = cast(dict[str, object], data["network"])
    links = cast(dict[str, object], network["links"])
    holder = cast(dict[str, object], links["big-0"])
    p = cast(dict[str, object], cast(dict[str, object], holder["links"])["p"])
    del p["capacity"]
    rules = [
        {"links": "big-0", "match": {"capacity": 100}, "set": {"attrs.chosen": True}},
        {"links": "big-0/p", "set": {"capacity": 100}},
    ]
    select_zero = {"links": "**", "match": {"capacity": 0}}
    model = build_model(
        {
            **data,
            "rules": rules[::-1] if reverse else rules,
            "domains": {"members": {"links": select_zero}},
            "failures": {"members": {**select_zero, "any": "all"}},
        }
    )
    expected = {"big-0/q (a, b)", "spare (a, b)"}
    assert model.links.address(select(model, {"links": "**", "match": {"attrs.chosen": True}}).rows) == [
        "big-0"
    ]
    for table in (model.domains, model.failures):
        assert _links(model, table.relation("links").targets_at(0).tolist()) == expected


@pytest.mark.parametrize("writer", ["sibling", "circuits"])
def test_holder_sum_reads_its_stated_inputs(writer: str) -> None:
    data = _model_input(1)
    network = cast(dict[str, object], data["network"])
    links = cast(dict[str, object], network["links"])
    holder = cast(dict[str, object], links["big-0"])
    siblings = cast(dict[str, object], holder["links"])
    p = cast(dict[str, object], siblings["p"])
    del p["capacity"]
    effect = {
        "links": "big-0/p",
        "set": ({"capacity": 100} if writer == "sibling" else {"capacity": 100, "via": {"short": 10}}),
    }
    selector = {"links": "big-0/q", "match": {"capacity": 0}}
    model = build_model(
        {
            **data,
            "rules": [{**selector, "set": {"attrs.selected": True}}, effect],
            "domains": {"zero": {"links": selector}},
        }
    )
    assert model.links.address(model.domains.relation("links").targets_at(0)) == ["big-0/q"]
    assert model.links.column("attrs.selected").decode(model.links.rows(["big-0/q"])) == [True]


def test_link_length_match_waits_for_the_carriers_rule_written_length() -> None:
    data: dict[str, object] = {
        "network": {
            "nodes": {"a": {"location": "A"}, "b": {"location": "B"}},
            "links": {
                "l": {"ends": ["a", "b"], "via": "f", "capacity": 10},
                "k": {"ends": ["a", "b"], "capacity": 10},
            },
        },
        "physical": {"A": {}, "B": {}, "f": {"ends": ["A", "B"]}},
        "rules": [
            {"links": "**", "match": {"via.length": {">": 5}}, "set": {"attrs.long": True}},
            {
                "expand": {"vars": [{"v": {"links": "k", "group_by": "attrs.km"}}]},
                "physical": "f",
                "set": {"length": "$v"},
            },
            {"links": "k", "set": {"attrs.km": 30}},
        ],
    }
    model = build_model(data)
    assert model.links.address(select(model, {"links": "**", "match": {"attrs.long": True}}).rows) == ["l"]
    selection = {"links": "**", "match": {"via.length": {">": 5}}}
    model = build_model(
        {
            **data,
            "domains": {"long": {"links": selection}},
            "failures": {"long": {**selection, "any": "all"}},
        }
    )
    for table in (model.domains, model.failures):
        assert model.links.address(table.relation("links").targets_at(0)) == ["l"]


def test_a_held_wire_and_a_parallel_wire_read_without_reports() -> None:
    links: dict[str, object] = {"holder": {"ends": ["a", "b"], "links": {"m": {"capacity": 100}}}}
    data: dict[str, object] = {
        "network": {
            "nodes": {"a": {}, "b": {}},
            "links": links,
        },
    }
    links["other"] = {"ends": ["a", "b"], "capacity": 100}
    model = build_model(data)
    rows = model.links.rows(["holder", "holder/m", "other"])
    assert model.links.effective("capacity").value.decode(rows) == [100, 100, 100]


def test_failed_holder_match_names_children_matching_effective_capacity() -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "network": {
                    "nodes": {"a": {}, "b": {}},
                    "links": {
                        "box": {
                            "ends": ["a", "b"],
                            "capacity": 10,
                            "links": {"free": {"capacity": 0}, "paid": {"capacity": 10}},
                        },
                    },
                },
                "rules": [{"links": "box", "match": {"capacity": 0}, "set": {"attrs.hit": True}}],
            }
        )
    (issue,) = error.value.refusals
    assert issue.rule == "selection-finds-nothing"
    assert issue.elements == ("box/free (a, b)",)
    assert "only held links match: box/free (a, b)" in issue.message


@pytest.mark.parametrize(
    ("records", "missing", "advice"),
    [
        (
            {"physical": {"s": {}, "r": {"segments": [{"physical": "s"}]}}},
            "a selection as a segments entry",
            "name each entry by its address",
        ),
        (
            {"network": {"nodes": {"n": {"params": {"rack[$k].attrs.role": "spine"}}}}},
            "a variable in a parameter's path",
            "give each member's value in its own keyed record",
        ),
    ],
)
def test_open_rule_refusal_suggests_a_supported_form(
    records: Mapping[str, object], missing: str, advice: str
) -> None:
    with pytest.raises(Refused) as error:
        build_model(records)
    assert any(
        issue.rule == "missing-rule" and issue.missing_rule == missing and advice in issue.message
        for issue in error.value.refusals
    )
