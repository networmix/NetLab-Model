from collections.abc import Mapping
from pathlib import Path

import pytest

from netlab_model import (
    QuantityWarning,
    RecordValue,
    UnpairedLinkEnds,
    UnreadField,
    UnroutedLinkWarning,
    build_model,
    load_model,
    save_model,
)


def test_quantity_warnings_use_sending_capacity_and_constant_scale(tmp_path: Path) -> None:
    model = build_model(
        {
            "units": {"rate": "Mb/s"},
            "network": {
                "nodes": {"A": {}, "B": {}, "C": {}},
                "links": {"wire": {"ends": ["A", "B"], "capacity": {"A": 10, "B": 100}}},
            },
            "demands": {
                "from_A": {"source": "A", "destination": "B", "rate": 6, "scale": 2},
                "from_B": {"source": "B", "destination": "A", "rate": 90},
                "from_C": {"source": "C", "destination": "A", "rate": 1},
            },
            "components": {"R": {"power": 7, "power_max": 6}, "P": {"power": 3}},
        }
    )
    observed = {warning.record: warning for warning in model.warnings}
    assert {(warning.record, warning.code) for warning in observed.values()} == {
        ("A", "traffic-exceeds-links"),
        ("C", "traffic-exceeds-links"),
        ("R", "power-max-below-power"),
    }
    from_a, from_c = observed["A"], observed["C"]
    assert isinstance(from_a, QuantityWarning) and isinstance(from_c, QuantityWarning)
    assert (from_a.amount, from_a.limit, from_a.unit) == (12, 10, "Mb/s")
    assert from_c.limit == 0
    assert "all demands are sent together" in from_a.message
    assert observed["R"].place.key_path == ("components", "R", "power_max")
    path = tmp_path / "saved.model"
    save_model(model, path)
    assert load_model(path).warnings == model.warnings


def _traffic(
    demands: Mapping[str, RecordValue], questions: Mapping[str, RecordValue]
) -> tuple[QuantityWarning | UnpairedLinkEnds | UnreadField | UnroutedLinkWarning, ...]:
    return build_model(
        {
            "network": {
                "nodes": {"A": {}, "B": {}, "C": {}},
                "links": {
                    "ab": {"ends": ["A", "B"], "capacity": {"A": 10, "B": 100}},
                    "bc": {"ends": ["B", "C"], "capacity": 20},
                },
            },
            "demands": demands,
            "questions": questions,
        }
    ).warnings


def test_traffic_warnings_respect_question_demand_selection_and_scale() -> None:
    demand = {"source": "A", "destination": "B", "rate": 5, "scale": 2}
    demands = {"one": demand, "two": demand, "unused": demand | {"rate": 100}}
    questions: dict[str, RecordValue] = {
        "first": {"type": "placement", "demands": "one"},
        "second": {"type": "placement", "demands": "two"},
        "reduced": {"type": "placement", "demands": ["one", "two"], "scale": 0.5},
    }
    assert not _traffic(demands, questions)
    questions["together"] = {"type": "placement", "demands": ["one", "two"]}
    questions["growth"] = {"type": "max_scale", "demands": "unused", "resolution": 0.1}
    questions["derived"] = {"type": "placement", "demands": "unused", "scale": "growth"}
    (warning,) = _traffic(demands, questions)
    assert isinstance(warning, QuantityWarning)
    assert (warning.question, warning.amount, warning.limit) == ("together", 20, 10)
    assert "question 'together'" in warning.message


@pytest.mark.parametrize("mode", ["pairwise", "combine"])
def test_traffic_warns_for_one_sender_to_multiple_other_nodes(mode: str) -> None:
    question = {"fit": {"type": "placement", "demands": "traffic"}}
    demand = {"source": "A", "destination": ["B", "C"], "mode": mode, "rate": 12}
    (warning,) = _traffic({"traffic": demand}, question)
    assert isinstance(warning, QuantityWarning)
    assert (warning.question, warning.amount, warning.limit) == ("fit", 12, 10)
    if mode == "pairwise":
        assert not _traffic({"traffic": demand | {"destination": ["A", "B"]}}, question)
    ambiguous = demand | {"source": ["A", "B"], "destination": "C"}
    assert not _traffic({"traffic": ambiguous}, question)
