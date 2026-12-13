"""Holding has the same forwarding links as writing its leaves out."""

from collections import Counter
from collections.abc import Mapping
from fractions import Fraction
from statistics import median
from time import perf_counter
from typing import cast

import pytest

from netlab_model import (
    Absent,
    Index,
    Model,
    Refused,
    Table,
    _dependencies,
    _holding,
    _selection,
    build_model,
)
from netlab_model._columns import FlagColumn, Ints, NumericColumn
from netlab_model._patterns import Pattern
from netlab_model._records import Entry
from netlab_model._selection import Mask
from workloads.holding import order_document, verify_order


def _fabric(sites: int, *, written_out: bool = False) -> dict[str, object]:
    nodes = {"core": {"count": 2}, "site": {"count": sites, "nodes": {"edge": {"count": 2}}}}
    links: dict[str, object] = {}
    if written_out:
        for site in range(1, sites + 1):
            for edge in (1, 2):
                for name, capacity in (("left", 30), ("right", 70)):
                    links[f"{name}-{site}-{edge}"] = {
                        "ends": [f"core[{edge}]", f"site[{site}]/edge[{edge}]"],
                        "capacity": capacity,
                        "metric": 7,
                    }
    else:
        links["bundle"] = {
            "expand": {"vars": [{"site": list(range(1, (sites) + 1))}]},
            "ends": ["site[$site]", "core"],
            "metric": 7,
            "links": {
                name: {"ends": ["core[$pair]", "site[$site]/edge[$pair]"], "capacity": capacity}
                for name, capacity in (("left", 30), ("right", 70))
            },
        }
    return {"network": {"nodes": nodes, "links": links}}


def _forwarding(model: Model) -> Counter[tuple[object, ...]]:
    links = model.links
    forwards = cast(FlagColumn, links.column("forwards")).values
    rows = forwards.nonzero()[0]
    return Counter(
        zip(
            links.column("end_a").decode(rows),
            links.column("end_b").decode(rows),
            links.effective("capacity").value.decode(rows),
            links.effective("metric").value.decode(rows),
            strict=True,
        )
    )


@pytest.mark.parametrize("sites", [3, 6, 12])
def test_holding_matches_the_written_out_fabric(sites: int, monkeypatch: pytest.MonkeyPatch) -> None:
    original = _holding.holder_sum
    work: list[int] = []

    def counted(capacity: NumericColumn, held: Ints, sums: Mapping[int, int | Fraction]) -> int | Fraction:
        work.append(len(held))
        return original(capacity, held, sums)

    monkeypatch.setattr(_holding, "holder_sum", counted)
    model = build_model(_fabric(sites))
    assert _forwarding(model) == _forwarding(build_model(_fabric(sites, written_out=True)))
    assert work == [2] * (2 * sites)


@pytest.mark.parametrize("held_ends", [{}, {"ends": ["a", "z"]}])
def test_rule_waits_for_holder_wires(
    held_ends: Mapping[str, object],
) -> None:
    document: dict[str, object] = {
        "network": {
            "nodes": {"a": {}, "z": {}},
            "links": {
                "bundle": {
                    "ends": [{"nodes": "a", "match": {"attrs.ready": True}}, "z"],
                    "links": {"wire": held_ends},
                }
            },
        },
        "rules": [
            {"links": "bundle/wire", "set": {"capacity": 6}},
            {"nodes": "a", "set": {"attrs.ready": True}},
        ],
    }
    model = build_model(document)
    assert model.links.column("held_by").decode([1]) == [0]
    assert model.links.column("capacity").decode([1]) == [6]


def test_holding_sums_decimal_capacities_exactly() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {"a": {}, "z": {}},
                "links": {
                    "bundle": {
                        "ends": ["a", "z"],
                        "links": {"first": {"capacity": 0.2}, "second": {"capacity": 0.4}},
                    }
                },
            }
        }
    )
    effect = model.links.effective("capacity")
    assert effect.value.decode(model.links.rows(["bundle"])) == [Fraction(3, 5)]
    assert model.links.column("capacity").decode(range(3)) == [Absent(), 0.2, 0.4]


@pytest.mark.parametrize("mixed", [False, True])
def test_every_end_operand_uses_the_shared_free_variable(mixed: bool) -> None:
    document = {
        "network": {
            "nodes": {"a": {"count": 2}, "b": {"count": 2}, "c": {}},
            "links": {"l": {"capacity": 10, "ends": [["a[$k]", "c"] if mixed else "a[$k]", "b[$k]"]}},
        }
    }
    if not mixed:
        links = build_model(document).links
        assert [links.identity(i) for i in range(len(links))] == ["l (a[1], b[1])", "l (a[2], b[2])"]
        return

    with pytest.raises(Refused) as error:
        build_model(document)
    (issue,) = error.value.refusals
    assert issue.rule == "missing-rule"
    assert issue.missing_rule == "an end operand without the variable its ends share"
    assert issue.message == (
        "link 'l': its ends share $k, but 'c' does not write it: "
        "write $k in every operand of both ends, or give 'c' its own link record"
    )
    assert issue.elements == ("l",)
    assert [site.key_path for site in issue.places] == [("network", "links", "l", "ends", Index(0), Index(1))]


@pytest.mark.parametrize("keys", [("x/lane[1]", "z"), ("z", "x/lane[1]")])
def test_circuits_name_a_carrier_that_holds_both_ends(keys: tuple[str, str]) -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "network": {
                    "nodes": {"a": {"location": "pa"}, "b": {"location": "pb"}},
                    "links": {
                        "l": {
                            "ends": ["a", "b"],
                            "capacity": 20,
                            "via": dict.fromkeys(keys, 1),
                        }
                    },
                },
                "physical": {
                    "pa": {},
                    "pb": {},
                    "pc": {},
                    "x": {"ends": ["pa", "pb"], "physical": {"lane": {"count": 2}}},
                    "z": {"ends": ["pa", "pc"]},
                },
            }
        )
    (issue,) = error.value.refusals
    assert issue.rule == "end-outside-carrier"
    assert "outside carrier z" in issue.message
    assert issue.elements == ("l (a, b)",)
    assert [p.key_path for p in issue.places] == [("network", "links", "l", "via", "z")]


def test_holder_sum_uses_the_decimal_integer_of_a_whole_float() -> None:
    unit = 1.0000000000000001e18
    total = 1_000_000_000_000_000_100
    model = build_model(
        {
            "network": {
                "nodes": {"a": {}, "b": {}},
                "links": {
                    "holder": {
                        "ends": ["a", "b"],
                        "links": {"paid": {"capacity": unit}, "free": {"capacity": 0}},
                    },
                },
            }
        }
    )
    capacity = model.links.effective("capacity")
    assert capacity.value.decode(model.links.rows(["holder/free"])) == [0]
    assert capacity.value.decode(model.links.rows(["holder"])) == [total]


def _ruled_holders(sites: int, *, keyed: bool) -> tuple[dict[str, object], list[str]]:
    links: dict[str, object] = {}
    rules: list[dict[str, object]] = []
    leaves: list[str] = []
    if keyed:
        links["p"] = {"count": sites, "ends": ["a", "z"]}
    for index in range(1, sites + 1):
        name = f"p[{index}]" if keyed else f"p{index}"
        body: dict[str, object] = {
            "links": {"lit": {"capacity": index}, "free": {"capacity": 0}},
        }
        if not keyed:
            body["ends"] = ["a", "z"]
        links[name] = body
        leaf = f"{name}/free"
        rules.append({"links": leaf, "match": {"capacity": 0}, "set": {"attrs.checked": True}})
        leaves.append(leaf)
    return {"network": {"nodes": {"a": {}, "z": {}}, "links": links}, "rules": rules}, leaves


@pytest.mark.parametrize("keyed", [False, True], ids=("distinct-names", "keyed"))
@pytest.mark.parametrize("sites", [250, 500, 1000])
def test_held_link_rule_planning_grows_with_the_number_of_holders(
    sites: int, keyed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = _dependencies.overlaps
    full_match = _selection._match  # pyright: ignore[reportPrivateUsage]
    visits = 0
    scanned = 0

    def count_comparisons(left: Pattern, right: Pattern) -> bool:
        nonlocal visits
        visits += 1
        return original(left, right)

    def count_full_match(
        tables: Mapping[str, Table], table: Table, match: Entry, holder: str, candidates: Mask
    ) -> Mask:
        nonlocal scanned
        if table.kind == "links":
            scanned += len(table)
        return full_match(tables, table, match, holder, candidates)

    monkeypatch.setattr(_dependencies, "overlaps", count_comparisons)
    monkeypatch.setattr(_selection, "_match", count_full_match)
    document, leaves = _ruled_holders(sites, keyed=keyed)
    links = build_model(document).links
    assert links.column("attrs.checked").decode(links.rows(leaves)) == [True] * sites
    assert visits <= 16 * sites
    assert scanned <= sites


@pytest.mark.parametrize("expanded", [False, True])
def test_holder_selection_checks_each_rule_row_before_capture(expanded: bool) -> None:
    rule: dict[str, object] = {
        "links": "trunk",
        "match": {"ends": ["p[$i]", "q[$i]"]},
        "set": {"metric": 9},
    }
    if expanded:
        rule["expand"] = {"vars": [{"i": [1, 2]}]}
    document: dict[str, object] = {
        "network": {
            "nodes": {
                "p": {"count": 2, "attrs.live": True},
                "q": {"count": 2, "attrs.live": True},
            },
            "links": {
                "trunk": {
                    "ends": ["p[$i]", "q[$i]"],
                    "links": {"fibre": {"capacity": 10}},
                },
            },
        },
        "rules": [rule],
    }
    if expanded:
        with pytest.raises(Refused) as error:
            build_model(document)
        assert {item.rule for item in error.value.refusals} == {"rule-refused"}
        assert {item.places[0].key_path[-1] for item in error.value.refusals} == {"links"}
    else:
        links = build_model(document).links
        assert links.column("metric").decode(links.rows(["trunk"])) == [9, 9]


def test_whole_read_of_the_held_capacity_rule_grows_linearly() -> None:
    medians: list[float] = []
    for pods in (750, 1500, 3000):
        records = order_document(pods)
        samples: list[float] = []
        for _ in range(3):
            start = perf_counter()
            model = build_model(records)
            samples.append(perf_counter() - start)
            verify_order(model, pods)
        medians.append(median(samples))
    assert medians[-1] <= 3.25 * medians[-2] and medians[-1] <= 7.5 * medians[0], medians
