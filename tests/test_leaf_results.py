"""Placement leaves and the engine result boundary."""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml

import netlab_model as n


def _doors(doc: dict[str, Any], path: Path) -> tuple[n.Model, n.Model]:
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    return n.build_model(doc), n.read_model(path)


def _document(demands: dict[str, object]) -> dict[str, Any]:
    return {
        "units": {"resolution": 1},
        "network": {"nodes": {"s": {}, "t": {}, "u": {}}},
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": demands,
        "questions": {"fit": {"type": "placement", "demands": "**"}},
    }


def _solution(leaves: tuple[n.Leaf, ...], leaf: list[int], totals: list[int]) -> n.ResultStudy:
    columns = np.array([leaf], dtype=np.int64)
    aggregate = np.array([totals], dtype=object)
    zero = np.zeros_like(aggregate)
    leaf_zero = np.zeros_like(columns)
    return n.ResultStudy(
        None,
        ("ok",),
        aggregate,
        aggregate,
        zero,
        zero,
        zero,
        None,
        None,
        tuple(totals),
        tuple(totals),
        (0,) * len(totals),
        (None,) * len(totals),
        leaves=leaves,
        leaf_amounts=dict(
            offered=columns,
            delivered=columns,
            lost_capacity=leaf_zero,
            lost_path=leaf_zero,
            excused=leaf_zero,
        ),
        state=0,
    )


def test_pool_zero_and_discard_have_distinct_leaf_identities(tmp_path: Path) -> None:
    doc = _document(
        {
            "discard": {"source": "s", "destination": "s", "rate": 2},
            "pool": {"source": ["u", "s"], "destination": "t", "mode": "combine", "rate": 0.375},
            "zero": {"source": "s", "destination": "u", "rate": 0},
        }
    )
    doc["units"]["resolution"] = 0.125
    doc["network"]["links"] = {
        "st": {"ends": ["s", "t"], "capacity": 1},
        "ut": {"ends": ["u", "t"], "capacity": 1},
    }
    doc["domains"]["net"]["meshes"] = {
        "m": {"demands": "pool", "count": 1, "routing": "centralized_te", "source_allocation": "optimized"}
    }
    for model in _doors(doc, tmp_path / "pool.yaml"):
        request = n.ask(model, "fit")
        leaves = (n.Leaf(1, 0, (0, 2), (1,)), n.Leaf(2, 0, (0,), (2,)))
        assert request.leaves == leaves
        result = replace(
            _solution(leaves, [3, 0], [0, 3, 0]),
            declared=(2, Fraction(3, 8), 0),
            resolved=(0, Fraction(3, 8), 0),
            discarded=(2, 0, 0),
            discard_reason=("self_pair", None, None),
        )
        study = n.attach(model, request, n.Result(request.token, Fraction(1, 8), (result,))).studies[0]
        assert study.leaves == leaves
        assert study.leaf_value("delivered", np.int64(0)) == [Fraction(3, 8), 0]
        assert study.account("declared") == [2, Fraction(3, 8), 0]
        assert study.account("resolved") == [0, Fraction(3, 8), 0]
        assert study.account("discarded") == [2, 0, 0]
        assert study.discard_reasons == ("self_pair", None, None)


def test_empty_leaf_axis_is_not_missing() -> None:
    model = n.build_model(_document({"self": {"source": "t", "destination": "t", "rate": 1}}))
    request = n.ask(model, "fit")
    assert request.leaves == ()
    result = _solution((), [], [0])
    study = n.attach(model, request, n.Result(request.token, Fraction(1), (result,))).studies[0]
    assert study.leaf_value("delivered", 0) == []
    with pytest.raises(ValueError, match="must keep each placement leaf quantity"):
        n.attach(model, request, n.Result(request.token, Fraction(1), (replace(result, leaf_amounts={}),)))


def test_leaf_counts_sum_to_a_wide_demand_amount_without_overflow() -> None:
    amount = 2**62
    model = n.build_model(
        _document({"d": {"source": "s", "destination": ["t", "u"], "mode": "pairwise", "rate": 2 * amount}})
    )
    request = n.ask(model, "fit")
    leaves = (n.Leaf(0, 0, (0,), (1,)), n.Leaf(0, 1, (0,), (2,)))
    assert request.leaves == leaves
    result = _solution(leaves, [amount, amount], [2 * amount])
    study = n.attach(model, request, n.Result(request.token, Fraction(1), (result,))).studies[0]
    assert study.leaf_value("delivered", 0) == [amount, amount]
    assert study.value("delivered", 0) == [2 * amount]


def test_attach_refuses_shifted_identities_counts_and_failed_cells() -> None:
    model = n.build_model(
        _document(
            {
                "a": {"source": "s", "destination": "t", "rate": 3},
                "b": {"source": "s", "destination": "u", "rate": 10},
            }
        )
    )
    request = n.ask(model, "fit")
    leaves = (n.Leaf(0, 0, (0,), (1,)), n.Leaf(1, 0, (0,), (2,)))
    good = _solution(leaves, [3, 10], [3, 10])

    def study(result: n.ResultStudy) -> n.Study:
        return n.attach(model, request, n.Result(request.token, Fraction(1), (result,))).studies[0]

    assert study(good).leaf_value("delivered", 0) == [3, 10]
    for wrong, message in (
        (replace(good, leaves=leaves[::-1]), "delivery leaves do not match request-tree identities"),
        (
            replace(
                good,
                leaf_amounts=dict(
                    good.leaf_amounts, offered=np.array([[10, 3]]), delivered=np.array([[10, 3]])
                ),
            ),
            "sum to demand",
        ),
        (replace(good, leaf_amounts=dict(good.leaf_amounts, delivered=np.array([[3]]))), "wrong leaf axes"),
        (
            replace(good, leaf_amounts=dict(good.leaf_amounts, delivered=np.array([[3, -10]]))),
            "negative or failed-case counts",
        ),
        (
            replace(
                good,
                status=("failed",),
                case_outputs=n.CaseOutputs(1, failures={0: n.ForwardingFailure("reaction", "no result")}),
            ),
            "failed-case counts for leaf offered",
        ),
        (replace(good, status=("failed",)), "case 0 failed without a forwarding failure"),
        (
            replace(
                good,
                case_outputs=n.CaseOutputs(1, failures={0: n.ForwardingFailure("reaction", "no result")}),
            ),
            "case 0 is ok but carries a forwarding failure",
        ),
        (
            replace(
                good,
                status=("failed",),
                case_outputs=n.CaseOutputs(1, failures={0: n.ForwardingFailure("fault", "no result")}),
            ),
            "case 0: unknown forwarding failure kind 'fault'",
        ),
        (
            replace(
                good,
                status=("reaction",),
                case_outputs=n.CaseOutputs(
                    1, failures={0: n.ForwardingFailure("loss_iteration", "no result")}
                ),
            ),
            "case 0 has status 'reaction' and a loss_iteration failure",
        ),
        (
            replace(
                good,
                status=("failed",),
                case_outputs=n.CaseOutputs(1, failures={0: n.ForwardingFailure("reaction", " ")}),
            ),
            "case 0 needs a forwarding failure message",
        ),
    ):
        with pytest.raises(ValueError, match=message):
            study(wrong)
    failed = replace(
        _solution(leaves, [0, 0], [0, 0]),
        status=("failed",),
        case_outputs=n.CaseOutputs(1, failures={0: n.ForwardingFailure("reaction", "no answer")}),
    )
    with pytest.raises(ValueError, match="no answer"):
        study(failed).leaf_value("delivered", 0)
    with pytest.raises(ValueError, match="leaf counts must use int64"):
        replace(good, leaf_amounts=dict(good.leaf_amounts, delivered=np.array([[3.0, 10.0]])))
    with pytest.raises(ValueError, match="or exact Python integers"):
        replace(good, leaf_amounts=dict(good.leaf_amounts, delivered=np.array([[True, 10]], dtype=object)))

    # Demand totals agree, but a successful leaf cannot deliver above its offer.
    more = np.array([[4, 10]], dtype=np.int64)
    with pytest.raises(ValueError, match=r"case 0 leaf 0 loses -1 but its causes count 0"):
        study(replace(good, delivered=more, leaf_amounts=dict(good.leaf_amounts, delivered=more)))

    doc = _document(
        {
            "d": {"source": "s", "destination": ["t", "u"], "mode": "pairwise", "rate": 12},
            "e": {"source": "t", "destination": "u", "rate": 4},
        }
    )
    doc["network"]["links"] = {
        "st": {"ends": ["s", "t"], "capacity": 5},
        "su": {"ends": ["s", "u"], "capacity": 5},
        "tu": {"ends": ["t", "u"], "capacity": 4},
    }
    doc["failures"] = {"cut": {"links": ["st", "tu"], "any": 2}}
    doc["questions"]["fit"]["failures"] = "cut"
    model = n.build_model(doc)
    request = n.ask(model, "fit")
    leaves = (n.Leaf(0, 0, (0,), (1,)), n.Leaf(0, 1, (0,), (2,)), n.Leaf(1, 0, (1,), (2,)))
    no_excused = np.zeros((2, 2), dtype=np.int64)
    leaf_counts = {
        "offered": np.array([[6, 6, 4], [6, 6, 4]]),
        "delivered": np.array([[5, 5, 4], [0, 5, 0]]),
        "lost_capacity": np.array([[1, 1, 0], [0, 1, 0]]),
        "lost_path": np.array([[0, 0, 0], [6, 0, 4]]),
        "excused": np.zeros((2, 3), dtype=np.int64),
    }
    good = replace(
        _solution(leaves, [6, 6, 4], [12, 4]),
        name="cut",
        status=("ok", "ok"),
        offered=np.array([[12, 4], [12, 4]]),
        delivered=np.array([[10, 4], [5, 0]]),
        lost_capacity=np.array([[2, 0], [1, 0]]),
        lost_path=np.array([[0, 0], [6, 4]]),
        excused=no_excused,
        leaf_amounts=leaf_counts,
    )
    assert study(good).leaf_value("delivered", 1) == [0, 5, 0]

    # Shift offer and delivery together, keeping each leaf balanced in case 1.
    shifted = dict(
        leaf_counts, offered=np.array([[6, 6, 4], [6, 5, 5]]), delivered=np.array([[5, 5, 4], [0, 4, 1]])
    )
    with pytest.raises(ValueError, match="sum to demand"):
        study(replace(good, leaf_amounts=shifted))

    # Swap the loss cells of d's leaves without changing d's total loss.
    swapped = dict(
        leaf_counts,
        lost_capacity=np.array([[1, 1, 0], [1, 0, 0]]),
        lost_path=np.array([[0, 0, 0], [0, 6, 4]]),
    )
    with pytest.raises(ValueError, match=r"case 1 leaf 0 loses 6 but its causes count 1"):
        study(replace(good, leaf_amounts=swapped))


@pytest.mark.parametrize("dtype", [np.int64, object], ids=["int64", "exact"])
def test_leaf_count_records_own_their_values(dtype: type[object]) -> None:
    model = n.build_model(_document({"d": {"source": "s", "destination": "t", "rate": 3}}))
    request = n.ask(model, "fit")
    leaves = (n.Leaf(0, 0, (0,), (1,)),)
    result = _solution(leaves, [3], [3])
    original = np.array([[3]], dtype=dtype)
    view = original.view()
    view.setflags(write=False)
    frozen = replace(result, leaf_amounts=dict(result.leaf_amounts, delivered=view))
    original[0, 0] = 99
    study = n.attach(model, request, n.Result(request.token, Fraction(1), (frozen,))).studies[0]
    assert study.leaf_value("delivered", 0) == [3]
