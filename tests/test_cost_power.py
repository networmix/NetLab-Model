"""Equipment cost through the public request and answer operations."""

from fractions import Fraction
from pathlib import Path

import pytest

from netlab_model import Index, Place, Refused, build_model, installed_equipment, model_cost, read_model


def test_equipment_rule_on_a_holder_says_how_to_select_leaves() -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "components": {"Box": {}},
                "network": {"nodes": {"rack": {"nodes": {"device": {}}}}},
                "rules": [{"nodes": "rack", "set": {"hardware": {"component": "Box"}}}],
            }
        )
    (issue,) = error.value.refusals
    assert issue.rule == "rule-refused"
    assert issue.message == (
        "Write hardware on leaf nodes. "
        "Select the leaves under it in the rule with `**` and `match: {forwards: true}`."
    )
    model = build_model(
        {
            "components": {"Box": {}},
            "network": {"nodes": {"rack": {"nodes": {"device": {}}}}},
            "rules": [
                {"nodes": "rack/**", "match": {"forwards": True}, "set": {"hardware": {"component": "Box"}}}
            ],
        }
    )
    assert model.nodes.column("hardware.component").decode(model.nodes.rows(["rack/device"])) == ["Box"]


@pytest.mark.parametrize("by_end", [False, True])
def test_conflicting_link_hardware_names_the_link_and_how_to_agree(by_end: bool) -> None:
    def hardware(name: str) -> dict[str, object]:
        return {"a": {"component": name}} if by_end else {"component": name}

    with pytest.raises(Refused) as error:
        build_model(
            {
                "components": {"O100": {}, "O400": {}},
                "network": {
                    "nodes": {"a": {}, "b": {}},
                    "links": {"ab": {"ends": ["a", "b"], "capacity": 1, "hardware": hardware("O100")}},
                },
                "rules": [{"links": "ab", "set": {"hardware": hardware("O400")}}],
            }
        )
    (issue,) = error.value.refusals
    path = "hardware.a.component" if by_end else "hardware.component"
    assert issue.rule == "stated-twice"
    assert issue.elements == ("ab (a, b)",)
    assert issue.message == (
        f"ab (a, b): conflicting statements for {path}: 'O100' and 'O400'. "
        "Name the same component in both statements."
    )


def test_conflicting_link_hardware_count_names_the_link_and_count() -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "components": {"O": {}},
                "network": {
                    "nodes": {"a": {}, "b": {}},
                    "links": {
                        "ab": {
                            "ends": ["a", "b"],
                            "capacity": 1,
                            "hardware": {"component": "O", "count": 1},
                        }
                    },
                },
                "rules": [{"links": "ab", "set": {"hardware": {"count": 2}}}],
            }
        )
    (issue,) = error.value.refusals
    assert issue.rule == "stated-twice"
    assert issue.elements == ("ab (a, b)",)
    assert issue.message == "ab (a, b): conflicting statements for hardware.count: 1 and 2"


@pytest.mark.parametrize(
    ("node_hardware", "link_hardware", "path"),
    [
        ({"count": 2}, {}, ("nodes", "a", "hardware", "count")),
        ({"component": "Box", "default_optic": "O"}, {"count": 4}, ("links", "l", "hardware", "count")),
        (
            {"component": "Box", "default_optic": "O"},
            {"a": {"count": 4}},
            ("links", "l", "hardware", "a", "count"),
        ),
        ({"component": "Box"}, {"a": {"exclusive": True}}, ("links", "l", "hardware", "a", "exclusive")),
    ],
)
def test_equipment_count_requires_a_component(
    node_hardware: dict[str, object], link_hardware: dict[str, object], path: tuple[str, ...]
) -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "components": {"Box": {"capex": 100}, "O": {"capex": 3}},
                "network": {
                    "nodes": {"a": {"hardware": node_hardware}, "b": {}},
                    "links": {"l": {"ends": ["a", "b"], "capacity": 1, "hardware": link_hardware}},
                },
            }
        )
    (refusal,) = error.value.refusals
    assert refusal.rule == "presence"
    assert refusal.message == f"Write component beside {path[-1]}."
    (place,) = refusal.places
    assert place.key_path == ("network", *path)


def test_written_end_range_applies_to_each_wire() -> None:
    model = build_model(
        {
            "components": {
                "Box": {"capex": 100, "power": 5, "power_max": 6},
                "O": {"capex": 3, "power": 1, "power_max": 2},
                "Default": {"capex": 10, "power": 2, "power_max": 3},
            },
            "network": {
                "nodes": {
                    "A": {"hardware": {"component": "Box", "default_optic": "Default"}},
                    "B": {"count": 2, "hardware": {"component": "Box", "default_optic": "Default"}},
                },
                "links": {
                    "l": {
                        "ends": ["A", "B[1..2]"],
                        "capacity": 1,
                        "hardware": {"B[1..2]": {"component": "O", "count": 0.5}},
                    }
                },
            },
        }
    )
    cost = model_cost(model)
    assert [
        (model.nodes.addresses[use.node], model.components.addresses[use.component], use.count, use.by)
        for use in cost.installed
        if use.link is not None
    ] == [
        ("A", "Default", 1, "default_optic"),
        ("B[1]", "O", Fraction(1, 2), "hardware"),
        ("A", "Default", 1, "default_optic"),
        ("B[2]", "O", Fraction(1, 2), "hardware"),
    ]
    assert cost.capex == 323
    assert {row.level for row in cost.rows} == {0, 1}


def test_installed_equipment_needs_no_cost_data_and_resolves_concrete_ends() -> None:
    model = build_model(
        {
            "components": {"Platform": {}, "Explicit": {}, "Default": {}},
            "network": {
                "nodes": {
                    "a": {"hardware": {"component": "Platform", "count": 2, "default_optic": "Default"}},
                    "b": {"count": 2},
                },
                "links": {
                    "l": {
                        "expand": {"vars": [{"k": [1, 2]}]},
                        "ends": ["a", "b[$k]"],
                        "capacity": 10,
                        "hardware": {"b[$k]": {"component": "Explicit", "count": 4}},
                    },
                },
            },
        }
    )
    equipment = installed_equipment(model)
    assert [
        (
            None if item.link is None else model.links.addresses[item.link],
            model.nodes.addresses[item.node],
            model.components.addresses[item.component],
            item.count,
            item.by,
        )
        for item in equipment
    ] == [
        (None, "a", "Platform", 2, "hardware"),
        ("l[1]", "a", "Default", 1, "default_optic"),
        ("l[1]", "b[1]", "Explicit", 4, "hardware"),
        ("l[2]", "a", "Default", 1, "default_optic"),
        ("l[2]", "b[2]", "Explicit", 4, "hardware"),
    ]
    with pytest.raises(Refused, match="Cost requires"):
        model_cost(model)


@pytest.mark.parametrize("field", ["capex", "capex_per_length", "power", "power_max"])
def test_negative_component_facts_are_refused_at_the_field(field: str) -> None:
    document = {"components": {"Chassis": {field: -0.5}}}
    with pytest.raises(Refused) as error:
        build_model(document)
    (issue,) = error.value.refusals
    assert issue.rule == "range"
    assert issue.message == f"components 'Chassis' {field} must be a nonnegative number"
    (place,) = issue.places
    assert place.key_path == ("components", "Chassis", field)


def test_zero_component_facts_are_priced(tmp_path: Path) -> None:
    source = tmp_path / "zero.yaml"
    source.write_text(
        "components:\n"
        "  Chassis: {capex: 0, power: 0, power_max: 0}\n"
        "  Fibre: {capex_per_length: 0, power: 0, power_max: 0}\n"
        "network: {nodes: {a: {hardware: {component: Chassis}}}}\n"
        "physical: {span: {length: 3, hardware: {component: Fibre}}}\n"
    )
    cost = model_cost(read_model(source))
    assert (cost.capex, cost.power, cost.power_max) == (0, 0, 0)
    assert len(cost.installed) == 1
    (span,) = cost.physical
    assert (span.length, span.capex) == (3, 0)


def test_bound_negative_price_names_the_concrete_component_and_field() -> None:
    components = {"Box": {"expand": {"vars": [{"price": [0, -1]}]}, "capex": "$price"}}
    with pytest.raises(Refused) as error:
        build_model({"components": components})
    (issue,) = error.value.refusals
    assert issue.rule == "range"
    assert issue.message == "bound value capex must be a nonnegative number"
    assert issue.elements == ("Box[-1]",)
    assert issue.places == (
        Place("<records#1>", key_path=("components", "Box", "expand", "vars", Index(0), "price", Index(1))),
    )


def test_nested_negative_power_names_the_written_field(tmp_path: Path) -> None:
    source = tmp_path / "components.yaml"
    source.write_text("components:\n  Parent:\n    components:\n      Fibre: {power: -0.5}\n")
    with pytest.raises(Refused) as error:
        read_model(source)
    (issue,) = error.value.refusals
    assert issue.rule == "range"
    assert issue.message == "components 'Fibre' power must be a nonnegative number"
    (place,) = issue.places
    assert (place.source, place.line, place.key_path) == (
        str(source),
        4,
        ("components", "Parent", "components", "Fibre", "power"),
    )


def test_positive_fractional_price_per_length_is_exact() -> None:
    model = build_model(
        {
            "components": {"Fibre": {"capex_per_length": 0.5, "power": 0, "power_max": 0}},
            "physical": {"span": {"length": 3, "hardware": {"component": "Fibre"}}},
        }
    )
    (price,) = model_cost(model).physical
    assert price.capex == Fraction(3, 2)


def test_library_negative_price_points_to_the_library_field(tmp_path: Path) -> None:
    source, library = tmp_path / "model.yaml", tmp_path / "equipment.yaml"
    source.write_text("network: {nodes: {a: {hardware: {component: Box}}}}\n")
    library.write_text("components:\n  Box: {capex: -4, power: 0, power_max: 0}\n")
    with pytest.raises(Refused) as error:
        read_model(source, libraries=[library])
    (issue,) = error.value.refusals
    assert (issue.rule, issue.message) == ("range", "components 'Box' capex must be a nonnegative number")
    assert issue.places == (Place(str(library), 2, 16, ("components", "Box", "capex")),)
    library.write_text("components:\n  Box: {capex: 0, power: 0, power_max: 0}\n")
    assert model_cost(read_model(source, libraries=[library])).capex == 0


def test_negative_named_price_points_to_the_receiving_field() -> None:
    components = {"Box": {"capex": "$price"}}
    with pytest.raises(Refused) as error:
        build_model({"vars": {"price": -4}, "components": components})
    (issue,) = error.value.refusals
    assert issue.rule == "range"
    assert issue.message == (
        "components 'Box' capex must be a nonnegative number. Read $price (-4 from vars)"
    )
    assert issue.places == (Place("<records#1>", key_path=("components", "Box", "capex")),)
    model = build_model({"vars": {"price": 0}, "components": components})
    assert model.components.column("capex").decode([0]) == [0]


def test_with_vars_refuses_negative_price_at_the_argument() -> None:
    model = build_model({"vars": {"price": 4}, "components": {"Box": {"capex": "$price"}}})
    with pytest.raises(Refused) as error:
        model.with_vars({"price": -4})
    (issue,) = error.value.refusals
    assert issue.rule == "range"
    assert issue.message == (
        "with_vars value for $price: components 'Box' capex must be a nonnegative number. "
        "Read $price (-4 from vars)"
    )
    assert issue.places == ()
    assert model.components.column("capex").decode([0]) == [4]
    changed = model.with_vars({"price": 0})
    assert changed.components.column("capex").decode([0]) == [0]


def test_rule_refuses_negative_price_at_set_field() -> None:
    def document(price: int) -> dict[str, object]:
        return {"components": {"Box": {}}, "rules": [{"components": "Box", "set": {"capex": price}}]}

    with pytest.raises(Refused) as error:
        build_model(document(-4))
    (issue,) = error.value.refusals
    assert (issue.rule, issue.message) == ("range", "rule set capex must be a nonnegative number")
    assert issue.places == (Place("<records#1>", key_path=("rules", Index(0), "set", "capex")),)
    assert issue.elements == ()
    assert build_model(document(0)).components.column("capex").decode([0]) == [0]
