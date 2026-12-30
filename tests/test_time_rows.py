"""Rows of a time result: their keys, their coverage and the demand they belong to."""

import json
from collections import UserList
from copy import deepcopy
from enum import StrEnum
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from test_time_attach import e1_model, e1_rows
from test_time_results import answer_document

import netlab_model as n
from netlab_model._records import Entry, Index, Place


def test_downtime_preserves_priority_order_at_read_and_checks_it_at_attach() -> None:
    doc: dict[str, Any] = {
        "units": {"time": "ms"},
        "network": {
            "nodes": {"A": {}, "B": {}},
            "links": {"ab": {"ends": ["A", "B"], "capacity": 10}},
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths", "admission": "none"}}},
        "demands": {
            name: {"source": "A", "destination": "B", "rate": 1, "priority": priority}
            for name, priority in (("a", 1), ("z", 0))
        },
        "questions": {"q": {"type": "loss_over_time", "demands": "**", "horizon": 100}},
    }
    model = n.build_model(doc)
    request = n.ask(model, "q")
    assert model.demands.address(request.demands.rows) == ["z", "a"]
    assert request.demand_names == ("z", "a")
    raw = answer_document("ms", written_precision="1/1000")["time_runs"][0]
    raw["context"] = {
        "model": {
            "digest": n.view_digest(model),
            "document_digest": "sha256:" + sha256(n.write_model(model).encode()).hexdigest(),
        },
        "question": "q",
        "case": 0,
    }
    for field in ("delivery", "peak"):
        del raw[field]
    raw["events"] = []
    raw["loss"] = [
        {"leaf": {"demand": name, "expansion": 0}, "period": [0, 100], "volume": duration}
        for name, duration in (("z", 1), ("a", 2))
    ]
    raw["downtime"] = [
        {"demand": name, "period": [0, 100], "duration": duration} for name, duration in (("z", 1), ("a", 2))
    ]
    (detached,) = n.build_results({"time_runs": [raw]}).time_studies
    assert detached.value("downtime", 0) == (1, 2)
    assert n.attach(model, request, n.Result(request.token, Fraction(1), (detached,))).studies[0].value(
        "downtime",
        0,
    ) == (1, 2)
    raw["downtime"].reverse()
    (reversed_rows,) = n.build_results({"time_runs": [raw]}).time_studies
    assert reversed_rows.value("downtime", 0) == (2, 1)
    with pytest.raises(ValueError, match="request demand order"):
        n.attach(model, request, n.Result(request.token, Fraction(1), (reversed_rows,)))
    raw["downtime"].clear()
    raw["loss"].clear()
    (empty,) = n.build_results({"time_runs": [raw]}).time_studies
    with pytest.raises(ValueError, match="request demand order"):
        n.attach(model, request, n.Result(request.token, Fraction(1), (empty,)))


def test_time_rows_require_covered_totals_and_nonconflicting_bounds() -> None:
    valid = answer_document("ms")
    assert n.build_results(valid).time_studies[0].value("lost", 1) == 250
    for defect, message in (
        ("loss", "covered-period loss"),
        ("downtime", "Downtime exceeds"),
        ("delivery", "Overlapping delivery"),
    ):
        doc = deepcopy(valid)
        run = doc["time_runs"][0]
        if defect == "loss":
            run["loss"][0]["period"] = [0, 50]
            run["loss"].append({**run["loss"][0], "period": [50, 100], "volume": 0})
        elif defect == "downtime":
            run["downtime"][0]["duration"] = 101
        else:
            run["delivery"][1]["interval"] = [25, 100]
        with pytest.raises(n.Refused, match=message):
            n.build_results(doc)


def test_recovery_checks_event_link_and_installation_time() -> None:
    doc = answer_document("ms")
    (run,) = doc["time_runs"]
    run["events"][0]["element"] = {"link": "B-D"}
    run["events"].append(
        {
            "instant": 0,
            "position": 2,
            "element": {"link": "Y-Z"},
            "kind": "failed",
            "cause": {"kind": "process"},
            "batch": 1,
        }
    )
    detection = {"kind": "detection", "node": "B", "link": "B-D", "start": 0, "end": 10, "event": 0}
    install = {"kind": "fib_update", "node": "A", "start": 10, "end": 50, "event": 0, "after": 0}
    change: dict[str, Any] = {
        "instant": 50,
        "node": "A",
        "event": 0,
        "step": 1,
        "routes": [{"destination": "D", "next_hops": []}],
    }
    run["recovery"] = {"initial": [], "steps": [detection, install], "changes": [change]}
    n.build_results(doc)
    run["events"][0]["element"] = {"link": {"link": "B-D", "from": "B", "to": "D"}}
    n.build_results(doc)
    run["events"][0]["element"] = {"link": "B-D"}
    for row in (detection, install, change):
        row["event"] = 1
    with pytest.raises(n.Refused, match="different link"):
        n.build_results(doc)
    for row in (detection, install, change):
        row["event"] = 0
    change["instant"] = 51
    with pytest.raises(n.Refused, match="ending at its instant"):
        n.build_results(doc)
    change["instant"] = 50
    for row in (detection, install, change):
        del row["event"]
        row["cause"] = "unknown"
    n.build_results(doc)


def test_recovery_checks_tunnel_continuation_positions_and_local_routes() -> None:
    doc = answer_document("ms")
    (run,) = doc["time_runs"]
    tunnel: dict[str, Any] = {
        "mesh": "wan/gold",
        "head": "A",
        "tail": "D",
        "links": [{"link": "ab"}, {"link": "bc"}, {"link": "cd"}],
        "lsps": [0],
        "continuations": [{"after_links": 1, "id": 65}, {"after_links": 2, "id": 66}],
    }
    middle = {"destination": "B", "next_hops": [], "tunnel_continuations": [65]}
    run["recovery"] = {
        "initial": [
            {
                "node": "A",
                "routes": [{"destination": "D", "mesh": "wan/gold", "next_hops": [], "tunnels": [tunnel]}],
            },
            {"node": "B", "routes": [middle]},
        ],
        "steps": [],
        "changes": [],
    }
    # The second continuation is absent. A path can still refer to it.
    n.build_results(doc)
    for bad_position in (1, 3):
        tunnel["continuations"][1]["after_links"] = bad_position
        with pytest.raises(n.Refused, match="positions must increase strictly inside"):
            n.build_results(doc)
    tunnel["continuations"][1]["after_links"] = 2
    middle["tunnel_continuations"] = [65, 65]
    with pytest.raises(n.Refused, match="must be positive and distinct"):
        n.build_results(doc)
    middle["tunnel_continuations"] = [65]
    middle["mesh"] = "wan/gold"
    with pytest.raises(n.Refused, match="belong to the router's own route"):
        n.build_results(doc)


def test_recovery_checks_the_cycle_of_a_controller_installation() -> None:
    doc = answer_document("ms")
    (run,) = doc["time_runs"]
    run["run"]["controller"] = {"period": 10, "phase": 10, "delay": 12, "mode": "worst"}
    observed = {"first": 0, "last": 0}
    controller = {"cycle": 2, "read": 20, "ready": 32, "events": observed}
    change: dict[str, Any] = {
        "instant": 38,
        "node": "A",
        "controller": controller,
        "routes": [{"mesh": "wan/gold", "destination": "D", "next_hops": []}],
    }
    run["recovery"] = {"initial": [], "steps": [], "changes": [change]}
    n.build_results(doc)

    change["event"] = 0
    with pytest.raises(n.Refused, match="names its own cause"):
        n.build_results(doc)
    del change["event"]
    controller["read"] = 21
    with pytest.raises(n.Refused, match="named cycle of the clock"):
        n.build_results(doc)
    controller["read"] = 20
    observed["last"] = 21
    with pytest.raises(n.Refused, match="at or before the read"):
        n.build_results(doc)
    observed["last"] = 1
    with pytest.raises(n.Refused, match="name a network change"):
        n.build_results(doc)
    controller["events"] = {}
    n.build_results(doc)
    change["instant"] = 31
    with pytest.raises(n.Refused, match="answer must be ready"):
        n.build_results(doc)
    change["instant"] = 38
    run["events"].append(
        {"instant": 38, "position": 1, "kind": "tunnels_installed", **event_payloads()["tunnels_installed"]}
    )
    n.build_results(doc)
    del change["controller"]
    change["event"] = len(run["events"]) - 1
    with pytest.raises(n.Refused, match="The named recovery event must change the network"):
        n.build_results(doc)


@pytest.mark.parametrize("instant", [[0], {"value": 0}])
def test_recovery_refuses_a_non_numeric_event_instant(instant: object, tmp_path: Path) -> None:
    doc = answer_document("ms")
    (run,) = doc["time_runs"]
    run["run"]["controller"] = {"period": 10, "phase": 10, "delay": 12, "mode": "worst"}
    run["recovery"] = {"initial": [], "steps": [], "changes": []}
    n.build_results(doc)
    run["events"][0]["instant"] = instant
    field = ("time_runs", Index(0), "events", Index(0), "instant")
    message = "Write an exact amount as a number or fraction text"

    with pytest.raises(n.Refused, match=message) as built:
        n.build_results(doc)
    (place,) = built.value.refusals[0].places
    assert place == Place("<results#1>", key_path=field)

    path = tmp_path / "answer.yaml"
    path.write_text(json.dumps(doc, indent=2))
    with pytest.raises(n.Refused, match=message) as read:
        n.read_results(path)
    (place,) = read.value.refusals[0].places
    assert place.key_path == field
    assert place.source == str(path)
    assert place.line > 0 and place.column > 0


def event_payloads() -> dict[str, dict[str, Any]]:
    return {
        "failed": {
            "element": {"link": "B-D", "ends": ["B", "D"]},
            "cause": {"kind": "case", "failure": "cut"},
            "change": {"down": {"links": [{"links": "B-D"}]}},
        },
        "task_start": {
            "element": {"task": ["plan", "links", "B-D"]},
            "set": {"capacity": 5},
            "campaigns": ["sw"],
            "change": {},
            "work_effect": "network",
        },
        "task_end": {
            "element": {"task": ["plan", "links", "B-D"]},
            "set": {"capacity": 5},
            "change": {},
            "work_effect": "network",
        },
        "outage_start": {
            "element": {"links": "B-D"},
            "cause": {
                "cause": {"failure": "cut", "effect": "down", "element": {"link": "B-D"}},
                "interval": ["0.0", 10.5],
            },
            "change": {"down": {"links": ["B-D"]}},
        },
        "tunnels_installed": {
            "element": {"domain": "wan"},
            "cycle": 1,
            "read": 0,
            "added": [
                {"head": "A", "mesh": "wan/gold", "tail": "D", "lsps": [0], "links": [{"link": "A-C"}]}
            ],
            "removed": [],
        },
    }


@pytest.mark.parametrize(
    ("kind", "field", "replacement", "reason"),
    [
        ("task_start", ("campaigns",), None, "required field when 'set' is present"),
        ("task_start", ("set",), None, "required field when 'campaigns' is present"),
        ("task_start", ("campaigns",), [], "wrong array length"),
        ("task_end", ("campaigns",), ["sw"], "unknown field"),
        ("task_end", ("set",), 5, "expected object"),
        ("task_end", ("element", "task", 2), 5, "expected string"),
        ("task_end", ("work_effect",), None, "required field is missing"),
        ("failed", ("element",), [], "expected object"),
        ("failed", ("element", "link"), 5, "expected string"),
        ("failed", ("element", "ends"), 5, "expected array"),
        ("failed", ("element", "ends", 0), 5, "expected string"),
        ("failed", ("cause",), "cut", "expected object"),
        ("failed", ("cause",), None, "required field is missing"),
        ("failed", ("cause", "failure"), None, "required field is missing"),
        ("failed", ("cause", "kind"), "cut", "case"),
        ("failed", ("change",), 5, "expected object"),
        ("failed", ("change", "down", "links"), 5, "expected array"),
        ("outage_start", ("cause",), 5, "expected object"),
        ("outage_start", ("cause", "cause"), 5, "expected object"),
        ("outage_start", ("cause", "cause"), None, "required field is missing"),
        ("tunnels_installed", ("added",), 5, "expected array"),
        ("tunnels_installed", ("added", 0), 5, "expected object"),
        ("tunnels_installed", ("added", 0, "head"), 5, "expected string"),
        ("tunnels_installed", ("removed",), 5, "expected array"),
        ("tunnels_installed", ("removed",), None, "required field is missing"),
    ],
)
def test_time_result_refuses_a_malformed_event_field(
    kind: str,
    field: tuple[str | int, ...],
    replacement: int | list[object] | None,
    reason: str,
    tmp_path: Path,
) -> None:
    doc = answer_document("ms")
    (run,) = doc["time_runs"]
    event = {"instant": 0, "position": 1, "kind": kind, **event_payloads()[kind]}
    run["events"] = [event]
    assert "recovery" not in run
    n.build_results(doc)
    parent: Any = event
    for step in field[:-1]:
        parent = parent[step]
    if replacement is None:
        del parent[field[-1]]
    else:
        parent[field[-1]] = replacement
    key_path = (
        "time_runs",
        Index(0),
        "events",
        Index(0),
        *(Index(step) if isinstance(step, int) else step for step in field),
    )
    with pytest.raises(n.Refused, match=reason) as built:
        n.build_results(doc)
    assert built.value.refusals[0].places == (Place("<results#1>", key_path=key_path),)

    path = tmp_path / "answer.yaml"
    path.write_text(json.dumps(doc, indent=2))
    with pytest.raises(n.Refused, match=reason) as read:
        n.read_results(path)
    (place,) = read.value.refusals[0].places
    assert place.key_path == key_path
    assert place.source == str(path)
    assert place.line > 0 and place.column > 0


def test_convergence_range_uses_quiet_time_and_reports_unestablished_reason() -> None:
    doc = answer_document("ms")
    row = doc["time_runs"][0]
    row["run"]["quiet_time"] = 50
    assert n.build_results(doc).time_studies[0].value("stable_from", 1) == 50
    row["run"]["quiet_time"] = 51
    with pytest.raises(n.Refused, match="quiet time"):
        n.build_results(doc)
    row["run"]["status"] = "deadline_exceeded"
    row["convergence"] = {}
    (study,) = n.build_results(doc).time_studies
    assert study.value("stable_from", 1) is None
    assert study.runs[0].convergence["reason"] == "deadline_exceeded"


def test_occurrence_is_unique_across_cases_and_is_never_a_control() -> None:
    doc = answer_document("ms")
    first = doc["time_runs"][0]
    first["context"]["occurrence"] = 0
    for edits in ({"control": False}, {"case": 2}):
        twin = deepcopy(first)
        twin["context"].update(edits)
        with pytest.raises(n.Refused, match="Duplicate.*occurrence"):
            n.build_results({"time_runs": [first, twin]})
    sampled_control = deepcopy(first)
    sampled_control["context"]["control"] = True
    with pytest.raises(n.Refused, match="occurrence cannot be an undrawn control"):
        n.build_results({"time_runs": [sampled_control]})
    second = {**first["context"], "case": 2, "occurrence": 1}
    control: dict[str, Any] = {"context": {**first["context"], "control": True}}
    del control["context"]["occurrence"]
    runs: list[dict[str, Any]] = [first, {**first, "context": second}, {**first, **control}]
    (study,) = n.build_results({"time_runs": runs}).time_studies
    assert study.value("lost", 1, occurrence=0) == 250
    assert study.value("lost", 2, occurrence=1) == 250
    assert study.value("lost", 1, control=True) == 250


def test_samples_and_counted_cases_do_not_mix() -> None:
    first = answer_document("ms")["time_runs"][0]
    sampled = {**first, "context": {**first["context"], "case": 2, "occurrence": 0}}
    with pytest.raises(n.Refused, match="Do not mix sampled occurrences") as refused:
        n.build_results({"time_runs": [first, sampled]})
    assert refused.value.refusals[0].places[0].key_path == ("time_runs", n.Index(1), "context")


@pytest.mark.parametrize("at", [0, 2])
@pytest.mark.parametrize(
    ("path", "written", "message"),
    [
        (("delivery", 1, "offered"), -1, "Write a nonnegative exact amount"),
        (("loss", 0, "volume"), "1/0", "Write an exact amount as a number or fraction text"),
        (("run", "horizon"), 0, "Write a positive exact amount"),
        (("delivery", 0, "leaf", "demand"), "a$b", "a variable cannot be part of a value"),
    ],
)
def test_a_wrong_value_of_any_run_is_refused_at_its_place(
    at: int, path: tuple[str | int, ...], written: object, message: str, tmp_path: Path
) -> None:
    doc = answer_document("ms")
    doc["time_runs"] = [json.loads(json.dumps(doc["time_runs"][0])) for _ in range(3)]
    for i, run in enumerate(doc["time_runs"]):
        run["context"]["case"] = i
    holder: Any = doc["time_runs"][at]
    for key in path[:-1]:
        holder = holder[key]
    holder[path[-1]] = written
    steps = ("time_runs", *(n.Index(key) if isinstance(key, int) else key for key in (at, *path)))
    with pytest.raises(n.Refused, match=message) as refused:
        n.build_results(doc)
    assert [place.key_path for place in refused.value.refusals[0].places] == [steps]
    file = tmp_path / "answer.json"
    file.write_text(json.dumps(doc, indent=1))
    with pytest.raises(n.Refused, match=message) as refused:
        n.read_results(file)
    (place,) = refused.value.refusals[0].places
    assert place.key_path == steps
    assert json.dumps(written) in file.read_text().splitlines()[place.line - 1]


def test_refusals_of_time_rows_keep_their_order() -> None:
    """First what no document can hold, all together; then a wrong form; then amounts and rows, run by run."""

    def places(document: dict[str, Any]) -> list[tuple[object, ...]]:
        with pytest.raises(n.Refused) as refused:
            n.build_results(document)
        return [place.key_path for one in refused.value.refusals for place in one.places]

    doc = answer_document("ms")
    first = doc["time_runs"][0]
    second = deepcopy(first)
    second["context"]["case"] = 2
    doc["time_runs"].append(second)
    second["loss"][0]["volume"] = -1
    volume = ("time_runs", n.Index(1), "loss", n.Index(0), "volume")
    assert places(doc) == [volume]
    first["downtime"] = []
    assert places(doc) == [("time_runs", n.Index(0), "downtime")]
    second["peak"]["directions"] = {}
    assert places(doc) == [("time_runs", n.Index(1), "peak", "directions")]
    second["peak"]["start"] = first["run"]["horizon"] = None
    assert places(doc) == [
        ("time_runs", n.Index(0), "run", "horizon"),
        ("time_runs", n.Index(1), "peak", "start"),
    ]


def test_capture_checks_model_offers_and_stop_reason() -> None:
    doc = answer_document("ms")
    row = doc["time_runs"][0]
    row["run"]["requested_tables"] = [0]
    row["tables_at"] = [{"instant": 0, "table": "recorded"}]
    recorded: dict[str, Any] = {
        "model": {"digest": row["context"]["model"]["digest"], "captured_at": 0},
        "forwarding": [{"node": "A", "domain": "net", "destination": "D", "next_hops": [{"link": "A-C"}]}],
    }
    doc["results"] = {"recorded": recorded}
    with pytest.raises(n.Refused, match="capture quantum and source offers"):
        n.build_results(doc)
    recorded["offers"] = {
        "q": 0,
        "rows": [{"demand": "d", "expansion": 0, "sources": [{"node": "A", "units": 10}]}],
    }
    with pytest.raises(n.Refused, match="positive capture quantum"):
        n.build_results(doc)
    recorded["offers"] = {**recorded["offers"], "q": "1"}
    assert n.build_results(doc).time_runs[0].tables_at == ({"instant": 0, "table": "recorded"},)
    recorded["model"]["digest"] = "sha256:" + "f" * 64
    with pytest.raises(n.Refused, match="different model"):
        n.build_results(doc)
    row["run"].update(status="budget_exceeded", covered=[0, 0], requested_tables=[50])
    for key in ("peak", "delivery"):
        del row[key]
    row.update(convergence={}, loss=[], downtime=[], events=[], tables_at=[{"instant": 50, "reason": "loop"}])
    with pytest.raises(n.Refused, match="stop reason"):
        n.build_results(doc)
    row["tables_at"][0]["reason"] = "budget_exceeded"
    assert n.build_results(doc).time_runs[0].tables_at == ({"instant": 50, "reason": "budget_exceeded"},)


def test_events_require_a_change_inside_coverage_and_allow_terminal_reports() -> None:
    doc = answer_document("ms")
    row = doc["time_runs"][0]
    event = row["events"][0]
    event["instant"] = 100
    with pytest.raises(n.Refused, match="Only terminal"):
        n.build_results(doc)
    event["instant"] = 0
    change = event.pop("change")
    with pytest.raises(n.Refused, match="effective case change"):
        n.build_results(doc)
    event["change"] = change
    row["events"].extend(
        [
            {
                "instant": 0,
                "position": 2,
                "kind": "failed",
                "cause": {"kind": "process"},
                "element": {"links": "C-D"},
                "batch": 1,
            },
            {"instant": 100, "position": 1, "kind": "task_still_running", "element": "upgrade/B"},
        ]
    )
    result = n.build_results(doc).time_runs[0]
    assert result.events[1]["batch"] == 1
    assert result.events[-1]["instant"] == 100
    assert "change" not in result.events[-1]


def test_documented_time_handoff_accepts_a_typed_solver_result() -> None:
    model = e1_model()
    request = n.ask(model, "loss")
    result = n.Result(request.token, Fraction(1), (n.TimeStudy(e1_rows(request)),))
    assert n.attach(model, request, result).studies[0].value("lost", 1) == Fraction(1, 4)


class Text(str):
    pass


class Key(StrEnum):
    STATUS = "status"


class Repeated(dict[str, Any]):
    """A mapping that gives its first member twice."""

    def items(self) -> Any:
        yield next(iter(super().items()))
        yield from super().items()


def renamed(record: dict[str, Any], key: object) -> dict[Any, Any]:
    return {key if name == key else name: value for name, value in record.items()}


@pytest.mark.parametrize("where", ["document", "run", "loss"])
def test_a_producer_mapping_that_repeats_a_key_is_refused(where: str) -> None:
    doc = answer_document("ms")
    run = doc["time_runs"][0]
    path: tuple[object, ...] = ("time_runs",)
    if where == "document":
        doc = Repeated(time_runs=doc["time_runs"])
    elif where == "run":
        run["run"] = Repeated(run["run"])
        path = (*path, n.Index(0), "run", next(iter(run["run"])))
    else:
        at, row = next((i, row) for i, row in enumerate(run["delivery"]) if row["loss"])
        row["loss"] = Repeated(row["loss"])
        path = (*path, n.Index(0), "delivery", n.Index(at), "loss", next(iter(row["loss"])))
    with pytest.raises(n.Refused) as refused:
        n.build_results(doc)
    (one,) = refused.value.refusals
    assert (one.rule, one.places[0].key_path) == ("duplicate-key", path)


def test_only_exact_text_is_a_key_and_an_enum_becomes_its_text() -> None:
    doc = answer_document("ms")
    run = doc["time_runs"][0]
    right = n.build_results(doc).time_runs[0].run
    record = run["run"]
    run["run"] = renamed(record, Text("status"))
    with pytest.raises(n.Refused) as refused:
        n.build_results(doc)
    (one,) = refused.value.refusals
    assert (one.rule, one.places[0].key_path) == ("missing-rule", ("time_runs", n.Index(0), "run"))
    run["run"] = renamed(record, Key.STATUS)
    read = n.build_results(doc).time_runs[0].run
    assert read == right and {type(key) for key in read} == {str}


class Alike(type):
    """The type of a class that claims to equal `str`."""

    def __eq__(cls, other: object) -> bool:
        return other is cls or other is str

    def __hash__(cls) -> int:
        return hash(str)


class Unhashable(type):
    __hash__ = None  # type: ignore[assignment]


@pytest.mark.parametrize("kind", [Alike, Unhashable])
@pytest.mark.parametrize("where", ["key", "value"])
def test_a_class_is_text_only_if_it_is_str(kind: type, where: str) -> None:
    label = cast(Any, kind)("Label", (str,), {})
    doc = answer_document("ms")
    run = doc["time_runs"][0]
    path: tuple[object, ...] = ("time_runs", n.Index(0), "run")
    if where == "key":
        run["run"] = renamed(run["run"], label("status"))
    else:
        run["run"]["status"] = label("converged")
        path = (*path, "status")
    with pytest.raises(n.Refused) as refused:
        n.build_results(doc)
    (one,) = refused.value.refusals
    assert (one.rule, one.places[0].key_path) == ("missing-rule", path)


def test_a_number_is_no_name_of_a_loss(tmp_path: Path) -> None:
    doc = json.loads(json.dumps(answer_document("ms")))
    at, row = next((i, row) for i, row in enumerate(doc["time_runs"][0]["delivery"]) if row["loss"])
    row["loss"] = {3: 5}
    file = tmp_path / "answer.yaml"
    file.write_text(yaml.safe_dump(doc))
    path = ("time_runs", n.Index(0), "delivery", n.Index(at), "loss", 3)
    for read, source in ((n.build_results, doc), (n.read_results, file)):
        with pytest.raises(n.Refused) as refused:
            read(source)  # type: ignore[arg-type]
        (one,) = refused.value.refusals
        assert (one.rule, one.places[0].key_path) == ("invalid-name", path)


def test_an_answer_with_a_key_of_another_type_is_refused() -> None:
    model = e1_model()
    request = n.ask(model, "loss")
    result = n.Result(request.token, Fraction(1), (n.TimeStudy(e1_rows(request)),))
    doc = n.project_answers(model, [n.attach(model, request, result)], versions={"netlab-sim": "sim"})
    run = doc["answers"][0]["result"]["studies"][0]["runs"][0]
    n.build_answers(doc)
    run["context"] = renamed(run["context"], Text("case"))
    with pytest.raises(n.Refused) as refused:
        n.build_answers(doc)
    assert refused.value.refusals[0].rule == "missing-rule"


def test_an_entry_inside_a_producer_document_is_not_taken_as_read() -> None:
    doc = answer_document("ms")
    run = doc["time_runs"][0]
    run["run"]["quiet_time"] = Entry(0, Place("elsewhere"))
    with pytest.raises(n.Refused) as refused:
        n.build_results(doc)
    (one,) = refused.value.refusals
    assert one.places[0].key_path == ("time_runs", n.Index(0), "run", "quiet_time")


@pytest.mark.parametrize("sequence", [list, tuple, UserList])
@pytest.mark.parametrize("later", [None, "1/0"])
def test_any_sequence_of_runs_is_judged_run_by_run(sequence: Any, later: object) -> None:
    doc = answer_document("ms")
    first, second = doc["time_runs"][0], deepcopy(doc["time_runs"][0])
    second["context"]["case"] = 2
    first["run"]["covered"] = [0, 10**9]
    if later is not None:
        second["run"]["quiet_time"] = later
    doc["time_runs"] = sequence([first, second])
    with pytest.raises(n.Refused) as refused:
        n.build_results(doc)
    (one,) = refused.value.refusals
    assert (one.rule, one.places[0].key_path) == (
        "invalid-result",
        ("time_runs", n.Index(0), "run", "covered"),
    )
