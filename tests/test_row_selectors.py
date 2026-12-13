"""Row reads take whole row numbers within the table, and address reads take one text as one address."""

from fractions import Fraction
from typing import Any, cast

import numpy as np
import pytest
from test_questions import _solution  # pyright: ignore[reportPrivateUsage]

import netlab_model as n

DOC: dict[str, Any] = {
    "network": {
        "nodes": {"A": {"detection_time": 2}, "B": {}, "AB": {}},
        "links": {"ab": {"ends": ["A", "B"], "capacity": 3}},
    },
    "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
    "demands": {"d": {"source": "A", "destination": "B", "rate": 3}},
    "questions": {"fit": {"type": "placement", "demands": "d"}},
}

# Three domains of uneven size, in address order: net holds A, AB and B; pair holds A and B; solo holds B.
UNEVEN: dict[str, Any] = {
    **DOC,
    "domains": {**DOC["domains"], "solo": {"nodes": ["B"]}, "pair": {"nodes": ["A", "B"]}},
}

BAD = [
    ([0.7], "position 0 holds 0.7, not a row number"),
    ([0, "0"], "position 1 holds '0', not a row number"),
    ([False], "position 0 holds False, not a row number"),
    ([np.True_], "position 0 holds np.True_, not a row number"),
    (np.array([0.0]), "position 0 holds np.float64(0.0), not a row number"),
    ([0, -1], "position 1 holds row -1; the table has {count} rows"),
    ([3], "position 0 holds row 3; the table has {count} rows"),
    (np.array([0, -1]), "position 1 holds row -1; the table has {count} rows"),
    (np.array([3], dtype=np.uint8), "position 0 holds row 3; the table has {count} rows"),
    (np.array([True]), "position 0 holds np.True_, not a row number"),
    ("0", "give row numbers as an ordered sequence, not '0'"),
    ({0, 2}, "give row numbers as an ordered sequence, not {0, 2}"),
    (frozenset([0]), "give row numbers as an ordered sequence, not frozenset({0})"),
    ({1: 3}, "give row numbers as an ordered sequence, not {1: 3}"),
    (np.array([[1]]), "give row numbers in one dimension, not an array of shape (1, 1)"),
    (np.array(2), "give row numbers in one dimension, not an array of shape ()"),
    ([np.array([1])], "position 0 holds array([1]), not a row number"),
    ([np.array(1.0)], "position 0 holds array(1.), not a row number"),
]


def _study(model: n.Model) -> n.Study:
    request = n.ask(model, "fit")
    (spec,) = request.studies
    # The healthy case carries all 3 units of d over ab.
    return n.attach(
        model, request, n.Result(request.token, Fraction(1), (_solution(request, spec, [[3]], [[3]]),))
    ).studies[0]


def test_whole_row_numbers_read_in_order() -> None:
    # Node rows follow address order: A, AB, B.
    model = n.build_model(DOC)
    nodes = model.nodes
    assert nodes.address([np.int64(2), 0, np.int32(1)]) == ["B", "A", "AB"]
    assert nodes.address(np.array([1, 0], dtype=np.int64)) == ["AB", "A"]
    assert nodes.address(np.array([], dtype=np.int64)) == []
    detection = nodes.column("detection_time").decode([np.int64(0)])
    assert detection == [2]


@pytest.mark.parametrize(("rows", "message"), BAD)
def test_table_and_column_reads_refuse_other_selectors(rows: Any, message: str) -> None:
    model = n.build_model(UNEVEN)
    nodes = model.nodes
    for label, read in (
        ("address", nodes.address),
        ("decode", nodes.column("detection_time").decode),
        ("take", model.domains.relation("nodes").take),
        ("take", cast(n.NumericColumn, nodes.column("subtree_end")).take),
        ("take", cast(n.ValueColumn, nodes.column("detection_time")).take),
        ("take", cast(n.FlagColumn, nodes.column("forwards")).take),
    ):
        with pytest.raises(ValueError) as refused:
            read(rows)
        assert str(refused.value) == f"{label}: {message.replace('{count}', '3')}"


@pytest.mark.parametrize(("rows", "message"), BAD)
def test_study_load_reads_refuse_other_selectors(rows: Any, message: str) -> None:
    model = n.build_model(DOC)
    study = _study(model)
    # The model has one link, so the link table has 1 row.
    if "row 3" in message:
        rows = [1]
        message = "position 0 holds row 1; the table has {count} rows"
    for label, read in (("loads", study.loads), ("load_rows", study.load_rows)):
        with pytest.raises(ValueError) as refused:
            read(0, rows)
        assert str(refused.value) == f"{label}: {message.replace('{count}', '1')}"


def test_take_keeps_the_requested_order_of_uneven_rows() -> None:
    model = n.build_model(UNEVEN)
    nodes = model.nodes
    members = model.domains.relation("nodes")
    assert model.domains.address([0, 1, 2]) == ["net", "pair", "solo"]
    assert [nodes.address(members.targets_at(row)) for row in (0, 1, 2)] == [
        ["A", "AB", "B"],
        ["A", "B"],
        ["B"],
    ]
    taken = members.take([2, 0, 1])
    assert taken.offsets.tolist() == [0, 1, 4, 6]
    assert [nodes.address(taken.targets_at(row)) for row in (0, 1, 2)] == [
        ["B"],
        ["A", "AB", "B"],
        ["A", "B"],
    ]
    assert members.take(np.array([1], dtype=np.int64)).targets.tolist() == members.targets_at(1).tolist()


@pytest.mark.parametrize(
    ("size", "chosen", "dtype"), [(256, 127, np.int8), (256, 255, np.uint8), (128, 127, np.int8)]
)
def test_take_reads_narrow_integer_rows_without_wrapping(
    size: int, chosen: int, dtype: type[np.integer[Any]]
) -> None:
    # One domain per row; only the chosen one holds b. Adding 1 to 127 in int8 or 255 in uint8 wraps.
    doc: dict[str, Any] = {
        "network": {"nodes": {"a": {}, "b": {}}},
        "domains": {f"d{i:03d}": {"nodes": "b" if i == chosen else "a"} for i in range(size)},
    }
    model = n.build_model(doc)
    taken = model.domains.relation("nodes").take(np.array([chosen], dtype=dtype))
    assert taken.offsets.tolist() == [0, 1]
    assert model.nodes.address(taken.targets_at(0)) == ["b"]


def test_a_column_take_keeps_the_requested_order() -> None:
    # Node rows A, AB, B: only A states a detection time, 2; B's subtree ends at row 3.
    nodes = n.build_model(DOC).nodes
    detection = cast(n.ValueColumn, nodes.column("detection_time"))
    assert detection.take([2, 0]).state.tolist() == [0, 1] and detection.take([2, 0]).value_at(1) == 2
    subtree = cast(n.NumericColumn, nodes.column("subtree_end"))
    assert subtree.take(np.array([2, 2], dtype=np.int64)).ints.tolist() == [3, 3]
    assert cast(n.FlagColumn, nodes.column("forwards")).take([]).values.tolist() == []


def test_one_text_is_one_address() -> None:
    nodes = n.build_model(DOC).nodes
    assert nodes.rows("AB").tolist() == [1]
    assert nodes.rows(["A", "B"]).tolist() == [0, 2]
    assert nodes.rows(("AB",)).tolist() == [1]
    assert nodes.rows(iter(["B", "A"])).tolist() == [2, 0]


@pytest.mark.parametrize("addresses", [{"A", "AB"}, frozenset(["A"]), {"A": 1}, b"AB", 1])
def test_addresses_are_read_in_a_stated_order(addresses: Any) -> None:
    nodes = n.build_model(DOC).nodes
    with pytest.raises(n.Refused) as refused:
        nodes.rows(addresses)
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message) == (
        "type",
        f"nodes addresses: give one address or an ordered sequence, not {addresses!r}",
    )
