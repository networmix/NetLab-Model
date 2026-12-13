"""A time reading checks what it reads and where before it looks at the run's coverage."""

from typing import Any

import numpy as np
import pytest
from test_time_results import answer_document

import netlab_model as n


def _study(status: str) -> n.TimeStudy:
    doc = answer_document("ms")
    row = doc["time_runs"][0]
    if status == "incomplete_baseline":
        # The baseline never settled: nothing is covered, measured or reported.
        row["run"].update(status=status, covered=[0, 0])
        for key in ("loss", "downtime", "delivery", "events"):
            row[key] = []
        del row["peak"]
        row["convergence"] = {}
    return n.build_results(doc).time_studies[0]


@pytest.mark.parametrize("status", ["converged", "incomplete_baseline"])
def test_a_reading_names_a_known_quantity_and_whole_coordinates(status: str) -> None:
    study = _study(status)
    # The run is case 1; its covered loss is 250 when complete and absent for an unsettled baseline.
    assert study.value("lost", 1) == (250 if status == "converged" else None)
    assert study.value("lost", np.int64(1)) == study.value("lost", 1)
    wrong: list[tuple[str, Any, dict[str, Any], str]] = [
        ("not_a_value", 1, {}, "Unknown time quantity 'not_a_value'"),
        ("lost", False, {}, "no case False"),
        ("lost", True, {}, "no case True"),
        ("lost", 1.0, {}, "no case 1.0"),
        ("lost", "1", {}, "no case '1'"),
        ("lost", 1, {"occurrence": False}, "no occurrence False"),
        ("lost", 1, {"control": 1}, "control is True or False, not 1"),
    ]
    for quantity, case, options, message in wrong:
        with pytest.raises(ValueError) as refused:
            study.value(quantity, case, **options)  # pyright: ignore[reportArgumentType]
        assert str(refused.value) == message
