"""The file and builder agree on records, picks, carriers, and exact equipment readings."""

from fractions import Fraction
from itertools import combinations
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from _model_yaml import model_yaml

import netlab_model as n
from netlab_model._failures import FailureSet
from netlab_model._placement import case_capacities
from netlab_model._records import KeyPath
from netlab_model._studies import StudyMode, StudyPlan, StudySet, check_ceiling


def both(doc: dict[str, Any], tmp_path: Path) -> tuple[n.Model, n.Model]:
    path = tmp_path / "model.yaml"
    path.write_text(model_yaml(doc, sort_keys=False))
    text = n.read_model(path)
    code = n.build_model(doc)
    assert text == code
    return text, code


def refused(
    doc: dict[str, Any], tmp_path: Path, rule: str, message: str, path: KeyPath, *, exact: bool = False
) -> None:
    source = tmp_path / "bad.yaml"
    source.write_text(model_yaml(doc, sort_keys=False))
    observed: list[tuple[str, str, tuple[KeyPath, ...], tuple[str, ...]]] = []
    for load in (lambda: n.read_model(source), lambda: n.build_model(doc)):
        with pytest.raises(n.Refused) as failure:
            load()
        for issue in failure.value.refusals:
            matches = issue.message == message if exact else message in issue.message
            if issue.rule == rule and matches and path in (p.key_path for p in issue.places):
                observed.append(
                    (issue.rule, issue.message, tuple(p.key_path for p in issue.places), issue.elements)
                )
                break
        else:
            pytest.fail(str(failure.value))
    assert observed[0] == observed[1]


def pool(weights: list[int], pick: dict[str, object]) -> dict[str, Any]:
    return {
        "network": {
            "nodes": {"a": {}, "b": {}},
            "links": {
                f"w{i:02}": {"ends": ["a", "b"], "capacity": 10, "attrs.risk": w}
                for i, w in enumerate(weights)
            },
        },
        "failures": {"cut": {"links": "**", **pick}},
        "questions": {"q": {"type": "max_flow", "source": "a", "destination": "b", "failures": "cut"}},
    }


def test_exact_pick_weights_count_subsets_in_both_doors(tmp_path: Path) -> None:
    for model in both(pool([1] * 13, {"any": 6, "weight_by": "attrs.risk"}), tmp_path):
        cases = n.ask(model, "q").studies[0].cases
        assert cases is not None
        assert cases.chances == (0,) + (Fraction(1, 1716),) * 1716
        assert [tuple(cases.links.targets_at(i)) for i in range(1717)] == [(), *combinations(range(13), 6)]


def test_zero_weights_are_not_counted_toward_the_exact_ceiling(tmp_path: Path) -> None:
    for model in both(pool([1] * 4 + [0] * 96, {"any": 4, "weight_by": "attrs.risk"}), tmp_path):
        cases = n.ask(model, "q").studies[0].cases
        assert cases is not None
        assert cases.chances == (0, 1)
        assert cases.links.targets_at(0).tolist() == []
        assert model.links.address(cases.links.targets_at(1)) == ["w00", "w01", "w02", "w03"]


def test_weighted_pick_sums_orders_of_nonuniform_subsets(tmp_path: Path) -> None:
    for model in both(pool([1, 2, 3, 0], {"any": 2, "weight_by": "attrs.risk"}), tmp_path):
        cases = n.ask(model, "q").studies[0].cases
        assert cases is not None
        # First 1 then 2, or first 2 then 1, contributes 1/15 + 1/12, and so on.
        assert cases.chances == (0, Fraction(3, 20), Fraction(4, 15), Fraction(7, 12))
        assert [tuple(cases.links.targets_at(i)) for i in range(4)] == [(), (0, 1), (0, 2), (1, 2)]


def test_exact_pick_still_refuses_a_million_outcomes(tmp_path: Path) -> None:
    for model in both(pool([1] * 23, {"any": 11, "weight_by": "attrs.risk"}), tmp_path):
        with pytest.raises(n.Refused, match="1352078.*iterations and seed") as error:
            n.ask(model, "q")
        assert error.value.refusals[0].rule == "not-implemented"


def test_exact_ceiling_accepts_one_million_but_not_one_more() -> None:
    choose_one = FailureSet("links", np.arange(1000, dtype=np.int64), "any", 1, None)
    million = StudyMode(1, (StudySet("first", choose_one), StudySet("second", choose_one)))
    check_ceiling((StudyPlan("boundary", (million,), False),))

    with pytest.raises(n.Refused, match="1000001 exact outcomes") as error:
        check_ceiling((StudyPlan("boundary", (million, StudyMode(1, ())), False),))
    (issue,) = error.value.refusals
    assert issue.rule == "not-implemented"
    assert issue.elements == ("boundary",)


def test_singleton_without_pick_is_preserved(tmp_path: Path) -> None:
    for model in both(pool([1], {}), tmp_path):
        cases = n.ask(model, "q").studies[0].cases
        assert cases is not None and cases.chances == (0, 1)
        assert cases.links.targets_at(1).tolist() == [0]


def test_missing_weight_refuses_instead_of_silently_excluding_it(tmp_path: Path) -> None:
    doc = pool([1, 1], {"any": 1, "weight_by": "attrs.risk"})
    del doc["network"]["links"]["w00"]["attrs.risk"]
    refused(doc, tmp_path, "missing-fact", "w00", ("failures", "cut", "weight_by"))


def test_count_copies_independent_pairs(tmp_path: Path) -> None:
    doc = {
        "network": {
            "nodes": {"a": {"count": 3}, "b": {"count": 3}},
            "links": {
                "w": {"count": 2, "ends": ["a[$i]", "b[$i]"], "capacity": 10},
            },
        }
    }
    for model in both(doc, tmp_path):
        assert [model.links.identity(i) for i in range(len(model.links))] == [
            f"w[{member}] (a[{i}], b[{i}])" for member in (1, 2) for i in (1, 2, 3)
        ]
        assert n.select(model, {"links": {"link": "w[2]", "from": "b[3]", "to": "a[3]"}}).rows.tolist() == [5]


def physical_document(end: str = "DC1/mmr") -> dict[str, Any]:
    return {
        "physical": {
            "DC1": {"physical": {"mmr": {}}},
            "DC2": {},
            "DC3": {},
            "span": {"ends": [end, "DC2"], "length": 12},
        },
        "network": {
            "nodes": {"a": {"location": "DC1"}, "b": {"location": "DC2"}},
            "links": {"wan": {"ends": ["a", "b"], "capacity": 100, "via": "span"}},
        },
        "failures": {"room": {"physical": "DC1/mmr"}},
        "questions": {"q": {"type": "max_flow", "source": "a", "destination": "b", "failures": "room"}},
    }


def test_carrier_placement_nesting_is_preserved(tmp_path: Path) -> None:
    for model in both(physical_document(), tmp_path):
        assert model.physical.address(model.links.relation("runs_over").targets_at(0)) == ["span"]
    refused(
        physical_document("DC3"),
        tmp_path,
        "end-outside-carrier",
        "outside",
        ("network", "links", "wan", "via"),
    )


def test_room_cut_takes_the_span_without_taking_either_router(tmp_path: Path) -> None:
    for model in both(physical_document(), tmp_path):
        cases = n.ask(model, "q").studies[0].cases
        assert cases is not None and cases.chances == (0, 1)
        assert cases.nodes.targets_at(1).tolist() == []
        assert model.links.address(cases.links.targets_at(1)) == ["wan"]


def test_a_wire_has_no_length_but_its_carrier_does(tmp_path: Path) -> None:
    for model in both(physical_document(), tmp_path):
        with pytest.raises(n.Refused, match="length"):
            model.links.column("length")
        assert n.select(model, {"links": "**", "match": {"via.length": {">": 5}}}).rows.tolist() == [0]


def test_a_carrier_without_ends_is_still_refused(tmp_path: Path) -> None:
    doc = physical_document()
    del doc["physical"]["span"]["ends"]
    refused(doc, tmp_path, "wrong-kind", "ends", ("network", "links", "wan", "via"))


def test_a_holder_cannot_stand_for_one_of_its_carriers(tmp_path: Path) -> None:
    doc = physical_document()
    doc["physical"]["span"]["physical"] = {"rail": {"count": 2}}
    refused(doc, tmp_path, "names-two", "span/rail[2]", ("network", "links", "wan", "via"))


def cost_document() -> dict[str, Any]:
    doc = physical_document()
    doc["components"] = {
        "Chassis": {"capex": 40000, "power": 500, "power_max": 650},
        "Optic100": {"capex": 800, "power": 4, "power_max": 5},
        "Fibre": {"capex_per_length": 1000, "power": 0, "power_max": 0},
    }
    nodes: dict[str, Any] = doc["network"]["nodes"]
    for node in nodes.values():
        node["hardware"] = {"component": "Chassis"}
    doc["network"]["links"]["wan"]["hardware"] = {"component": "Optic100"}
    doc["physical"]["span"]["hardware"] = {"component": "Fibre"}
    return doc


def test_cost_exact_totals_and_scaled_price_per_metre(tmp_path: Path) -> None:
    doc = cost_document()
    for model in both(doc, tmp_path):
        cost = n.model_cost(model)
        assert (cost.capex, cost.power, cost.power_max) == (93600, 1008, 1310)
        assert (cost.physical[0].length, cost.physical[0].capex) == (12, 12000)
    doc["units"] = {"length": "m"}
    doc["components"]["Fibre"]["capex_per_length"] = 1
    doc["physical"]["span"]["length"] = 12000
    for model in both(doc, tmp_path):
        cost = n.model_cost(model)
        assert (cost.capex, cost.power, cost.power_max) == (93600, 1008, 1310)
        assert (cost.physical[0].length, cost.physical[0].capex) == (12000, 12000)


@pytest.mark.parametrize("installed", [True, False])
def test_cost_refuses_missing_power_even_for_apart_optics(installed: bool, tmp_path: Path) -> None:
    doc = cost_document()
    if not installed:
        nodes: dict[str, Any] = doc["network"]["nodes"]
        for node in nodes.values():
            del node["hardware"]
    del doc["components"]["Optic100"]["power_max"]
    for model in both(doc, tmp_path):
        with pytest.raises(n.Refused, match="power_max.*Optic100") as error:
            n.model_cost(model)
        (issue,) = error.value.refusals
        assert issue.rule == "missing-fact" and issue.elements == ("Optic100",)
        assert issue.places[0].key_path == ("components", "Optic100")


def test_hardware_key_resolves_a_node_inside_end_roster(tmp_path: Path) -> None:
    doc = cost_document()
    nodes: dict[str, Any] = doc["network"]["nodes"]
    nodes["site"] = {"nodes": {"a": nodes.pop("a")}}
    nodes["outside"] = {}
    doc["questions"]["q"]["source"] = "site/a"
    link: dict[str, Any] = doc["network"]["links"]["wan"]
    link["ends"] = ["site/**", "b"]
    link["hardware"] = {"/site/a": {"component": "Optic100"}}
    for model in both(doc, tmp_path):
        cost = n.model_cost(model)
        (optic,) = (use for use in cost.installed if use.link is not None)
        assert model.nodes.address([optic.node]) == ["site/a"]
        assert (cost.capex, cost.power, cost.power_max) == (92800, 1004, 1305)
    link["hardware"] = {"outside": {"component": "Optic100"}}
    refused(doc, tmp_path, "not-its-end", "outside", ("network", "links", "wan", "hardware", "outside"))


def test_holder_demand_refusal_shows_a_leaf_selection(tmp_path: Path) -> None:
    doc: dict[str, Any] = {
        "network": {"nodes": {"X": {"nodes": {"leaf": {}}}, "Y": {}}},
        "demands": {"d": {"source": "X", "destination": "Y", "rate": 1}},
    }
    refused(doc, tmp_path, "names-holder", "X/**", ("demands", "d", "source"))


@pytest.mark.parametrize(
    ("doc", "path", "message"),
    [
        ({"network": {"nodes": {"x": {"disabled": True}}}}, ("network", "nodes", "x", "disabled"), None),
        ({"components": {"Fibre": {"capex_per_km": 1000}}}, ("components", "Fibre", "capex_per_km"), None),
        ({"plan": {}}, ("plan",), "undeclared section 'plan'"),
        ({"physical": {"p": {"power_kw": 2}}}, ("physical", "p", "power_kw"), None),
        ({"domains": {"d": {"te": {}}}}, ("domains", "d", "te"), None),
        ({"failures": {"f": {"nodes": "a", "choice": 1}}}, ("failures", "f", "choice"), None),
        (
            {"questions": {"q": {"type": "placement", "aggregation_level": 1}}},
            ("questions", "q", "aggregation_level"),
            None,
        ),
        (
            {"network": {"links": {"w": {"pattern": "one_to_one"}}}},
            ("network", "links", "w", "pattern"),
            None,
        ),
        (
            {"network": {"links": {"w": {"circuits": {"capacity": 10, "via": {"span": 2}}}}}},
            ("network", "links", "w", "circuits"),
            None,
        ),
        (
            {"rules": [{"nodes": "**", "active_only": True, "set": {"attrs.role": "leaf"}}]},
            ("rules", n.Index(0), "active_only"),
            "undeclared rule key 'active_only'",
        ),
        ({"network": {"nodes": {"x": {"detect_ms": 50}}}}, ("network", "nodes", "x", "detect_ms"), None),
        (
            {"domains": {"d": {"routing": {"spf_delay_ms": 50}}}},
            ("domains", "d", "routing"),
            "undeclared field 'routing'",
        ),
        ({"components": {"p": {"power_watts": 1}}}, ("components", "p", "power_watts"), None),
        ({"components": {"p": {"reach": 1}}}, ("components", "p", "reach"), None),
    ],
)
def test_an_unknown_field_is_an_ordinary_refusal(
    doc: dict[str, Any], path: KeyPath, message: str | None, tmp_path: Path
) -> None:
    # The refusal names the field at its place and says nothing about any other spelling.
    expected = message or f"undeclared field {path[-1]!r}"
    refused(doc, tmp_path, "unknown-key", expected, path)
    with pytest.raises(n.Refused) as failure:
        n.build_model(doc)
    assert all(issue.message.endswith(expected) for issue in failure.value.refusals)


def test_axis_order_is_written_and_the_old_map_refuses(tmp_path: Path) -> None:
    nodes: dict[str, Any] = {
        "sw": {
            "expand": {"vars": [{"plane": [1, 2]}, {"slot": [1, 2]}]},
            "attrs.plane": "$plane",
            "attrs.slot": "$slot",
        }
    }
    doc = {"network": {"nodes": nodes}}
    for model in both(doc, tmp_path):
        row = model.nodes.rows(["sw[1][2]"])
        assert model.nodes.column("attrs.plane").decode(row) == [1]
        assert model.nodes.column("attrs.slot").decode(row) == [2]
    nodes["sw"]["expand"]["vars"] = {"plane": [1, 2], "slot": [1, 2]}
    refused(doc, tmp_path, "type", "ordered list", ("network", "nodes", "sw", "expand", "vars"))


def test_cost_refuses_missing_price_power_and_length_together(tmp_path: Path) -> None:
    doc = cost_document()
    del doc["components"]["Chassis"]["capex"]
    del doc["components"]["Optic100"]["power"]
    del doc["physical"]["span"]["length"]
    for model in both(doc, tmp_path):
        with pytest.raises(n.Refused) as failure:
            n.model_cost(model)
        issues = failure.value.refusals
        assert [issue.rule for issue in issues] == ["missing-fact"] * 3
        assert [issue.elements for issue in issues] == [("Chassis",), ("Optic100",), ("span",)]
        assert all(
            field in issue.message for issue, field in zip(issues, ("capex", "power", "length"), strict=True)
        )


def test_weighted_pick_does_not_fill_empty_slots_with_zeros(tmp_path: Path) -> None:
    refused(
        pool([1, 0], {"any": 2, "weight_by": "attrs.risk"}),
        tmp_path,
        "rule-refused",
        "only 1",
        ("failures", "cut", "any"),
    )


def test_an_unknown_link_text_is_no_address(tmp_path: Path) -> None:
    for model in both(pool([1], {}), tmp_path):
        with pytest.raises(n.Refused, match=r"'a\|b\|0' names no record") as failure:
            n.select(model, {"links": "a|b|0"})
        assert [issue.rule for issue in failure.value.refusals] == ["name-does-not-resolve"]
        with pytest.raises(n.Refused, match=r"invalid address step 'w00 \(a, b\)'"):
            n.select(model, {"links": "w00 (a, b)"})


def test_columns_and_results_expose_no_retired_readings(tmp_path: Path) -> None:
    for model in both(physical_document(), tmp_path):
        row = model.physical.rows(["DC1"])
        effective = model.physical.effective("length")
        assert effective.value.decode(row) == [n.Absent()]
        assert not hasattr(effective, "known")
        assert not hasattr(model, "reports")
        assert not hasattr(n.select(model, {"nodes": "**"}), "reports")
        assert not any(hasattr(n, key) for key in ("Unknown", "Report", "NotSpecified", "NoPrice", "Amount"))


def test_chain_length_is_derived_or_measured_once(tmp_path: Path) -> None:
    physical: dict[str, Any] = {
        "a": {},
        "b": {},
        "mid": {},
        "left": {"ends": ["a", "mid"], "length": 10},
        "right": {"ends": ["mid", "b"], "length": 20},
        "line": {"segments": ["left", "right"]},
    }
    doc = {"physical": physical}
    for model in both(doc, tmp_path):
        row = model.physical.rows(["line"])
        assert model.physical.column("length").decode(row) == [n.Absent()]
        assert model.physical.effective("length").value.decode(row) == [30]
    physical["line"]["length"] = 30
    refused(doc, tmp_path, "rule-refused", "Leave out", ("physical", "line", "length"))
    del physical["right"]["length"]
    for model in both(doc, tmp_path):
        row = model.physical.rows(["line"])
        assert model.physical.effective("length").value.decode(row) == [30]
        with pytest.raises(n.Refused, match="length on right"):
            n.select(model, {"physical": ["left", "right"], "match": {"length": {">": 5}}})
        assert model.physical.address(
            n.select(
                model,
                {
                    "physical": {"physical": ["left", "right"], "match": {"length": {"exists": True}}},
                    "match": {"length": {">": 5}},
                },
            ).rows
        ) == ["left"]
    physical["line"]["length"] = 9
    refused(doc, tmp_path, "rule-refused", "at least as large", ("physical", "line", "length"))


def test_a_holder_has_a_sum_but_no_written_capacity(tmp_path: Path) -> None:
    holder: dict[str, Any] = {"ends": ["a", "b"], "links": {"one": {"capacity": 10}, "two": {"capacity": 15}}}
    doc: dict[str, Any] = {"network": {"nodes": {"a": {}, "b": {}}, "links": {"bundle": holder}}}
    for model in both(doc, tmp_path):
        row = model.links.rows(["bundle"])
        assert model.links.column("capacity").decode(row) == [n.Absent()]
        assert model.links.effective("capacity").value.decode(row) == [25]
    holder["capacity"] = 25
    refused(doc, tmp_path, "rule-refused", "writes no capacity", ("network", "links", "bundle", "capacity"))


def test_link_reference_reads_through_both_doors_and_survives_round_trip(tmp_path: Path) -> None:
    doc = pool([1, 1], {})
    doc["network"]["nodes"]["a"] = {"count": 2}
    doc["failures"]["cut"]["links"] = {"link": "w00", "from": "b", "to": "a[2]"}
    doc["questions"]["q"]["source"] = "a[2]"
    for model in both(doc, tmp_path):
        written = tmp_path / "roundtrip.yaml"
        written.write_text(n.write_model(model))
        for original in (model, n.read_model(written)):
            assert original == model
            cases = n.ask(original, "q").studies[0].cases
            assert cases is not None
            assert [original.links.identity(i) for i in cases.links.targets_at(1)] == ["w00 (a[2], b)"]


def test_a_chain_loses_its_carrier_when_all_its_rails_fail(tmp_path: Path) -> None:
    doc = physical_document()
    doc["physical"]["span"]["physical"] = {"rail": {"count": 2}}
    doc["physical"]["total"] = {"segments": ["span"]}
    doc["network"]["links"]["wan"]["via"] = "total"
    doc["failures"] = {
        "one": {"physical": "span/rail[1]"},
        "both": {"physical": "span/rail", "any": "all"},
    }
    doc["questions"]["q"]["failures"] = ["one", "both"]
    for model in both(doc, tmp_path):
        one, all_rails = n.ask(model, "q").studies
        assert one.cases is not None and all_rails.cases is not None
        assert one.cases.chances == (Fraction(1),)
        assert one.cases.links.targets_at(0).tolist() == []
        assert model.links.address(all_rails.cases.links.targets_at(1)) == ["wan"]


@pytest.mark.parametrize(("total", "live"), [(75, 25), (0.6, Fraction(1, 5))])
def test_total_capacity_yields_the_live_share_of_a_circuit_link(
    tmp_path: Path, total: int | float, live: int | Fraction
) -> None:
    doc = physical_document()
    doc["physical"]["other"] = dict(doc["physical"]["span"])
    wire: dict[str, Any] = doc["network"]["links"]["wan"]
    wire.update(capacity=total, via={"span": 2, "other": 1})
    doc["failures"]["room"] = {"physical": "span"}
    for model in both(doc, tmp_path):
        request = n.ask(model, "q")
        (study,) = request.studies
        assert study.cases is not None
        assert case_capacities(request.model, request.network, study.cases.circuits[1]) == {0: live}


def test_bound_hardware_addresses_and_carriers_survive_storage(tmp_path: Path) -> None:
    doc = cost_document()
    nodes: dict[str, Any] = doc["network"]["nodes"]
    nodes["b"]["count"] = 2
    doc["physical"]["span"]["count"] = 2
    doc["network"]["links"]["wan"] = {
        "expand": {"vars": [{"k": [1, 2]}]},
        "ends": ["a", "b[$k]"],
        "capacity": 100,
        "via": {"span[$k]": 2},
        "hardware": {"b[$k]": {"component": "Optic100"}},
    }
    doc["questions"]["q"]["destination"] = "b[1]"
    for model in both(doc, tmp_path):
        file = tmp_path / "saved.model"
        n.save_model(model, file)
        loaded = n.load_model(file)
        assert loaded == model
        assert n.view_digest(loaded) == n.view_digest(model)
        assert n.model_cost(loaded) == n.model_cost(model)
        assert [
            loaded.physical.address(loaded.links.relation("runs_over").targets_at(row)) for row in (0, 1)
        ] == [["span[1]"], ["span[2]"]]


@pytest.mark.parametrize("pick", [{"any": "all"}, {"any": 1}, {"probability": 0}])
def test_a_failure_pick_always_needs_a_nonempty_pool(pick: dict[str, object], tmp_path: Path) -> None:
    doc: dict[str, Any] = {"failures": {"none": {"nodes": "**", **pick}}}
    refused(doc, tmp_path, "selection-finds-nothing", "finds nothing", ("failures", "none", "nodes"))


def test_circuit_cache_does_not_share_bound_counts_between_members(tmp_path: Path) -> None:
    doc = physical_document()
    doc["physical"]["other"] = dict(doc["physical"]["span"])
    doc["network"]["links"]["wan"].update(
        expand={"vars": [{"n": [2, 4]}]},
        via={"span": "$n", "other": 1},
    )
    for model in both(doc, tmp_path):
        wire = model.links.rows(["wan"]).tolist()
        assert [
            [
                (model.physical.addresses[carrier.named], carrier.count)
                for carrier in model.links.circuit_carriers(row)
            ]
            for row in wire
        ] == [[("other", 1), ("span", 2)], [("other", 1), ("span", 4)]]


@pytest.mark.parametrize("depth", [-1, 1.5, True])
def test_a_cost_scope_option_is_no_question_field(depth: object, tmp_path: Path) -> None:
    refused(
        {"questions": {"cost": {"type": "placement", "aggregation_level": depth}}},
        tmp_path,
        "unknown-key",
        "question 'cost': undeclared field 'aggregation_level'",
        ("questions", "cost", "aggregation_level"),
        exact=True,
    )
