"""Read time results with independently derived values, without a simulator."""

import json
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

import netlab_model as n


def not_started(request: n.Request) -> list[dict[str, Any]]:
    """The plan totals of a run whose events start no task."""
    assert request.time is not None
    return [
        {"plan": plan.name, "done": 0, "not_started": len(plan.tasks), "not_finished": 0, "end": None}
        for plan in request.time.maintenance
    ]


def answer_document(
    time_unit: str, *, written_horizon: str | None = None, written_precision: str | None = None
) -> dict[str, Any]:
    # The cut interrupts one of two equal routes of a demand of 10 until FIB installation.
    s = time_unit == "s"
    horizon, install = (0.1, 0.05) if s else (100, 50)
    if s and written_horizon is not None:
        install = "1/20"
    lost = n.fraction_text(5 * Fraction(install)) if s else 250
    horizon = horizon if written_horizon is None else written_horizon
    leaf = {"demand": "d", "expansion": 0}
    period = [0, horizon]
    return {
        "time_runs": [
            {
                "context": {
                    "model": {"digest": "sha256:" + "1" * 64, "document_digest": "sha256:" + "2" * 64},
                    "question": "loss",
                    "study": "cut-bd",
                    "case": 1,
                },
                "run": {
                    "status": "converged",
                    "horizon": horizon,
                    "covered": period,
                    "time_unit": time_unit,
                    "rate_unit": "Gb/s",
                    "precision": 0.001 if written_precision is None else written_precision,
                    "quiet_time": 0,
                },
                "loss": [{"period": period, "leaf": leaf, "volume": lost}],
                "downtime": [{"period": period, "demand": "d", "duration": install}],
                "delivery": [
                    {
                        "interval": [0, install],
                        "leaf": leaf,
                        "offered": 10,
                        "delivered": 5,
                        "excused": 0,
                        "loss": {"down": 5},
                    },
                    {
                        "interval": [install, horizon],
                        "leaf": leaf,
                        "offered": 10,
                        "delivered": 10,
                        "excused": 0,
                        "loss": {},
                    },
                ],
                "peak": {
                    "utilization": "10/11",
                    "start": install,
                    "directions": [
                        {"link": "A-C", "from": "A"},
                        {"link": "C-D", "from": "C"},
                    ],
                },
                "convergence": {"stable_from": install, "last_fib_update": install},
                "events": [
                    {
                        "instant": 0,
                        "position": 1,
                        "element": {"links": "B-D"},
                        "kind": "failed",
                        "cause": {"kind": "process"},
                        "change": {"down": {"links": ["B-D"]}},
                    }
                ],
            }
        ]
    }


@pytest.mark.parametrize(
    ("unit", "horizon", "install", "lost"), [("s", 0.1, 0.05, 5 * Fraction(0.05)), ("ms", 100, 50, 250)]
)
def test_diamond_time_tables_read_back(
    unit: str, horizon: float, install: float, lost: Fraction | int, tmp_path: Path
) -> None:
    document = answer_document(unit)
    path = tmp_path / "answer.yaml"
    path.write_text(json.dumps(document, indent=2))
    from_file = n.read_results(path)
    from_code = n.build_results(document)
    assert from_file.time_runs == from_code.time_runs
    (run,) = from_file.time_runs
    (study,) = from_file.time_studies
    assert run.context == {
        "model": {"digest": "sha256:" + "1" * 64, "document_digest": "sha256:" + "2" * 64},
        "question": "loss",
        "study": "cut-bd",
        "case": 1,
    }
    assert run.run == {
        "status": "converged",
        "horizon": horizon,
        "covered": (0, horizon),
        "time_unit": unit,
        "rate_unit": "Gb/s",
        "precision": 0.001,
        "quiet_time": 0,
    }
    assert run.lost_volume_unit == ("Gb/s", unit)
    assert run.loss == ({"period": (0, horizon), "leaf": {"demand": "d", "expansion": 0}, "volume": lost},)
    assert run.downtime == ({"period": (0, horizon), "demand": "d", "duration": install},)
    assert run.delivery == (
        {
            "interval": (0, install),
            "leaf": {"demand": "d", "expansion": 0},
            "offered": 10,
            "delivered": 5,
            "excused": 0,
            "loss": {"down": 5},
        },
        {
            "interval": (install, horizon),
            "leaf": {"demand": "d", "expansion": 0},
            "offered": 10,
            "delivered": 10,
            "excused": 0,
            "loss": {},
        },
    )
    assert run.peak == {
        "utilization": Fraction(10, 11),
        "start": install,
        "directions": ({"link": "A-C", "from": "A"}, {"link": "C-D", "from": "C"}),
    }
    assert run.convergence == {"stable_from": install, "last_fib_update": install}
    assert run.events == (
        {
            "instant": 0,
            "position": 1,
            "element": {"links": "B-D"},
            "kind": "failed",
            "cause": {"kind": "process"},
            "change": {"down": {"links": ("B-D",)}},
        },
    )
    assert run.tables_at is None
    assert study.value("lost", 1) == lost
    assert study.value("downtime", 1) == (install,)
    assert study.value("peak", 1) == Fraction(10, 11)
    assert study.value("stable_from", 1) == install


def fullest_rows() -> list[dict[str, Any]]:
    """The fullest directions of the cut in `answer_document`, as a file gives them."""
    first = {"direction": {"link": "A-B", "from": "A"}, "load": 5, "capacity": 11, "ties": 2}
    second = {"direction": {"link": "A-C", "from": "A"}, "load": 10, "capacity": 11, "ties": 1}
    return [{"interval": [0, 0.05], **first}, {"interval": [0.05, 0.1], **second}]


def test_the_fullest_directions_of_a_run_read_back() -> None:
    doc = answer_document("s")
    assert n.build_results(doc).time_runs[0].fullest is None
    doc["time_runs"][0]["fullest"] = fullest_rows()
    (run,) = n.build_results(doc).time_runs
    assert run.fullest == tuple({**row, "interval": tuple(row["interval"])} for row in fullest_rows())
    written = json.loads(json.dumps(run.record(), default=dict))
    assert n.build_results({"time_runs": [written]}).time_runs[0].fullest == run.fullest

    # Without any capacity in the whole run there is no peak either.
    closed = doc["time_runs"][0]
    closed["fullest"] = [{"interval": [0, 0.1]}]
    del closed["peak"]
    assert n.build_results(doc).time_runs[0].fullest == ({"interval": (0, 0.1)},)


_WRONG_FULLEST_DIRECTIONS: list[tuple[list[dict[str, object]], str]] = [
    ([{}, {"interval": [0.06, 0.1]}], "without a gap"),
    ([{}, {"interval": [0.05, 0.09]}], "cover the run exactly"),
    ([{}], "cover the run exactly"),
    ([{}, {"load": 12}], "must not exceed its capacity"),
    ([{}, {"load": 0, "capacity": 0}], "must not exceed its capacity"),
    ([{}, {"load": 9}], "peak must be the greatest share"),
    ([{"load": 10}, {}], "peak must be the greatest share"),
    ([{}, {"ties": 0}], "peak must be the greatest share"),
    ([{}, {"direction": {"link": "C-D", "from": "C"}}], "peak must be the greatest share"),
]


@pytest.mark.parametrize(("changes", "message"), _WRONG_FULLEST_DIRECTIONS)
def test_wrong_fullest_directions_are_refused(changes: list[dict[str, object]], message: str) -> None:
    doc = answer_document("s")
    rows = fullest_rows()[: len(changes)]
    doc["time_runs"][0]["fullest"] = [{**row, **change} for row, change in zip(rows, changes, strict=True)]
    with pytest.raises(n.Refused, match=message):
        n.build_results(doc)


@pytest.mark.parametrize("name", ["direction", "load", "capacity", "ties"])
def test_a_fullest_direction_is_stated_whole(name: str) -> None:
    doc = answer_document("s")
    doc["time_runs"][0]["fullest"] = fullest_rows()
    del doc["time_runs"][0]["fullest"][0][name]
    with pytest.raises(n.Refused, match="Give direction, load, capacity and ties"):
        n.build_results(doc)


def test_equal_leaf_losses_do_not_determine_demand_downtime() -> None:
    doc = answer_document("s")
    first = doc["time_runs"][0]
    first["context"]["occurrence"] = 0
    first["run"].update(horizon=3, covered=[0, 3])
    first["loss"] = [
        {"period": [0, 3], "leaf": {"demand": "d", "expansion": leaf}, "volume": 5} for leaf in (0, 1)
    ]
    first["downtime"] = [{"period": [0, 3], "demand": "d", "duration": 2}]
    second = {
        **first,
        "context": {**first["context"], "occurrence": 1},
        "downtime": [{"period": [0, 3], "demand": "d", "duration": 1}],
    }
    del first["delivery"], second["delivery"]
    doc["time_runs"].append(second)
    (study,) = n.build_results(doc).time_studies
    assert study.runs[0].loss == study.runs[1].loss
    assert study.value("lost", 1, occurrence=0) == study.value("lost", 1, occurrence=1) == 10
    assert study.value("downtime", 1, occurrence=0) == (2,)
    assert study.value("downtime", 1, occurrence=1) == (1,)
    with pytest.raises(n.Refused, match="give its occurrence"):
        study.value("downtime", 1)


def test_empty_coverage_and_requested_table_record_the_reason() -> None:
    doc = answer_document("s")
    run = doc["time_runs"][0]
    run["run"].update(status="budget_exceeded", covered=[0, 0], requested_tables=[0])
    run["convergence"] = {"reason": "budget_exceeded"}
    run["loss"], run["downtime"], run["events"] = [], [], []
    del run["peak"], run["delivery"]
    run["tables_at"] = [{"instant": 0, "reason": "budget_exceeded"}]
    (study,) = n.build_results(doc).time_studies
    (answer,) = study.runs
    assert answer.run["horizon"] == 0.1 and answer.covered == (0, 0)
    assert answer.tables_at == ({"instant": 0, "reason": "budget_exceeded"},)
    assert answer.convergence == {"reason": "budget_exceeded"}
    assert study.value("peak", 1) is None
    assert study.value("stable_from", 1) is None
    run["tables_at"][0] = {"instant": 0, "table": "baseline"}
    with pytest.raises(n.Refused, match="within coverage"):
        n.build_results(doc)


def test_capture_names_an_existing_recorded_forwarding_table() -> None:
    doc = answer_document("s")
    run = doc["time_runs"][0]
    run["run"]["requested_tables"] = [0]
    run["tables_at"] = [{"instant": 0, "table": "start"}]
    with pytest.raises(n.Refused, match="No recorded forwarding table 'start'"):
        n.build_results(doc)
    table: dict[str, Any] = {"digest": "sha256:" + "1" * 64}
    doc["results"] = {
        "start": {
            "model": table,
            "offers": {
                "q": 1,
                "rows": [{"demand": "d", "expansion": 0, "sources": [{"node": "A", "units": 10}]}],
            },
            "forwarding": [
                {"node": "A", "domain": "net", "destination": "D", "next_hops": [{"link": "A-C"}]},
            ],
        },
    }
    with pytest.raises(n.Refused, match="lacks its capture offset"):
        n.build_results(doc)
    table["captured_at"] = 0
    result = n.build_results(doc)
    assert result.time_runs[0].tables_at == ({"instant": 0, "table": "start"},)
    assert tuple(result.results.addresses) == ("start",)
