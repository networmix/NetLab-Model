"""Scalar column reads distinguish stated values from absent cells."""

import numpy as np
import pytest

from netlab_model import Absent, Column, FlagColumn, Model, State, build_model


@pytest.fixture
def model() -> Model:
    return build_model(
        {
            "network": {
                "nodes": {
                    "bare": {},
                    "marked": {"attrs": {"side": "right"}, "local_repair": False, "location": "A"},
                }
            },
            "physical": {"A": {}, "B": {}, "span": {"ends": ["A", "B"], "length": 0}},
        }
    )


def _check_scalar_read(column: Column, stated: int, absent: int, value: object) -> None:
    assert column.value_at(stated) == value
    with pytest.raises(ValueError) as error:
        column.value_at(absent)
    assert str(error.value) == f"row {absent} has no stored value (state ABSENT)"
    assert column.decode([absent, stated]) == [Absent(), value]


def test_number(model: Model) -> None:
    site, span = map(int, model.physical.rows(["B", "span"]))
    _check_scalar_read(model.physical.column("length"), span, site, 0)


def test_value(model: Model) -> None:
    bare, marked = map(int, model.nodes.rows(["bare", "marked"]))
    _check_scalar_read(model.nodes.column("local_repair"), marked, bare, False)


def test_physical_ends(model: Model) -> None:
    site, span = map(int, model.physical.rows(["B", "span"]))
    _check_scalar_read(model.physical.effective("ends").value, span, site, ("A", "B"))


def test_flag() -> None:
    column = FlagColumn(
        np.array([State.STATED, State.ABSENT], dtype=np.uint8),
        np.array([0, -1], dtype=np.int64),
        np.array([True, False], dtype=np.bool_),
    )
    _check_scalar_read(column, 0, 1, True)


def test_reference(model: Model) -> None:
    bare, marked = map(int, model.nodes.rows(["bare", "marked"]))
    _check_scalar_read(model.nodes.column("location"), marked, bare, "A")


def test_node_without_attrs_does_not_read_another_nodes_labels(model: Model) -> None:
    bare, marked = map(int, model.nodes.rows(["bare", "marked"]))
    _check_scalar_read(model.nodes.column("attrs"), marked, bare, {"side": "right"})


@pytest.mark.parametrize(("table", "name"), [("nodes", "hardware"), ("links", "pair_a"), ("links", "metric")])
def test_column_no_row_states(table: str, name: str) -> None:
    model = build_model(
        {"network": {"nodes": {"a": {}, "b": {}}, "links": {"l": {"ends": ["a", "b"], "capacity": 1}}}}
    )
    column = model.tables()[table].column(name)
    assert not column.state.any()
    with pytest.raises(ValueError) as error:
        column.value_at(0)
    assert str(error.value) == "row 0 has no stored value (state ABSENT)"


def test_set_without_priority_does_not_read_another_sets_priority() -> None:
    model = build_model(
        {
            "network": {"nodes": {"a": {}, "b": {}}, "links": {"l": {"ends": ["a", "b"], "capacity": 10}}},
            "demands": {
                "first": {"demands": {"t": {"source": "a", "destination": "b", "rate": 1}}},
                "second": {"demands": {"u": {"source": "b", "destination": "a", "rate": 1}}},
            },
            "rules": [{"demands": "first", "set": {"priority": 2}}],
        }
    )
    priority = model.demands.effective("priority").value
    first, second = map(int, model.demands.rows(["first/t", "second/u"]))
    _check_scalar_read(priority, first, second, 2)
