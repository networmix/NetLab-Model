"""Check time results, exact readings and captured forwarding tables."""

import json
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import replace
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest
import yaml
from _case_labels import case_labels
from _netgraph import netgraph_replay
from test_time_questions import time_document
from test_time_results import answer_document, not_started

import netlab_model as n


def diamond() -> tuple[dict[str, Any], n.Request, dict[str, Any]]:
    doc = time_document()
    doc["units"] = {"rate": "Gb/s", "time": "s", "resolution": 1, "precision": 0.001}
    doc["network"] = {
        "nodes": {name: {"detection_time": 0} for name in "ABCD"},
        "links": {wire: {"ends": wire.split("-"), "capacity": 11} for wire in ("A-B", "A-C", "B-D", "C-D")},
    }
    doc["demands"]["d"].update(destination="D", rate=10)
    doc["failures"] = {"cut": {"links": "B-D"}}
    doc["questions"]["q"].update(horizon=0.1, outages=[{"failures": "cut", "start": 0}])
    request = n.ask(n.build_model(doc), "q")
    return doc, request, healthy_result(request)


def healthy_result(request: n.Request) -> dict[str, Any]:
    row = answer_document("s", written_horizon="1/10", written_precision="1/1000")["time_runs"][0]
    row["context"] = {
        "model": {
            "digest": n.view_digest(request.model),
            "document_digest": "sha256:" + sha256(n.write_model(request.model).encode()).hexdigest(),
        },
        "question": request.question,
        "case": 0,
    }
    if request.time is not None and request.time.outages:
        row["events"][0].update(
            kind="outage_start", cause=outage_cause(Fraction(request.time.outages[0].end))
        )
    row["tasks"] = not_started(request)
    return row


def outage_cause(end: Fraction) -> dict[str, Any]:
    """The diamond's outage `cut` of B-D from zero to `end`, as an outage event names it."""
    return {
        "cause": {"failure": "cut", "effect": "down", "element": {"link": "B-D"}},
        "interval": [0, int(end) if end.denominator == 1 else str(end)],
    }


def attach_time(
    request: n.Request,
    row: dict[str, Any],
    records: Mapping[str, n.RecordValue] | None = None,
    q: int = 1,
) -> n.TimeStudy:
    study = n.TimeStudy((n.TimeRunResult(**row),), records=records or {})
    return n.attach(request.model, request, n.Result(request.token, Fraction(q), (study,))).studies[0]


def test_attachment_binds_the_fixed_quantum_and_the_module_writes_the_initial_case() -> None:
    doc, request, control = diamond()
    assert attach_time(request, control).value("lost", 0) == Fraction(1, 4)
    with pytest.raises(ValueError, match=r"Result quantum 2 differs from units.resolution 1"):
        attach_time(request, control, q=2)

    units = replace(request.network.units, _scale_answer="most")
    inherited = replace(request, network=replace(request.network, units=units))
    assert attach_time(inherited, control).value("lost", 0) == Fraction(1, 4)
    with pytest.raises(
        ValueError, match="Result quantum 2 differs from the quantum 1 of scale answer 'most'"
    ):
        attach_time(inherited, control, q=2)

    # Move the fixed outage into the initial study: the module names its authored cause in that case.
    question = doc["questions"]["q"]
    del question["outages"]
    question["failures"] = ["cut"]
    explicit = n.ask(n.build_model(doc), "q")
    expected = healthy_result(explicit)
    expected["context"].update(study="cut", case=1)
    expected["events"][0]["cause"] = {"kind": "case", "failure": "cut"}
    baseline = healthy_result(explicit)
    baseline["context"].update(study="cut", control=True)
    baseline["events"] = []
    rows = (n.TimeRunResult(**baseline), n.TimeRunResult(**expected))
    answer = n.attach(explicit.model, explicit, n.Result(explicit.token, Fraction(1), (n.TimeStudy(rows),)))
    document = n.project_answers(explicit.model, [answer], versions={"netlab-sim": "test-sim"})
    runs = document["answers"][0]["result"]["studies"][0]["runs"]
    assert [run["case"]["causes"] for run in runs] == [
        [],
        [{"failure": "cut", "effect": "down", "element": {"link": "B-D"}}],
    ]
    assert [run["case"]["chance"] for run in runs] == [0, 1]


def test_a_detached_shortage_without_delivery_still_requires_loss_evidence() -> None:
    doc = answer_document("s")
    row = doc["time_runs"][0]
    del row["delivery"]
    assert n.build_results(doc).time_studies[0].value("lost", 1) == 5 * Fraction(0.05)
    row["loss"].clear()
    with pytest.raises(n.Refused, match="positive downtime needs covered-period loss evidence"):
        n.build_results(doc)
    row["downtime"][0]["duration"] = 0
    assert n.build_results(doc).time_studies[0].value("lost", 1) is None
    row["loss"] = [{"leaf": {"demand": "d", "expansion": 0}, "period": [0, 0.1], "volume": 0}]
    assert n.build_results(doc).time_studies[0].value("lost", 1) == 0


def test_timed_capture_offers_must_pass_the_same_keys_as_replay() -> None:
    doc, request, raw = diamond()
    raw["run"]["requested_tables"] = [0.06]
    raw["tables_at"] = [{"instant": 0.06, "table": "after"}]
    capture: dict[str, Any] = {
        "model": {"digest": n.view_digest(request.model), "producer": "fixture", "captured_at": 0.06},
        "case": {"down": [{"links": "B-D"}]},
        "forwarding": [
            {"node": "A", "domain": "net", "destination": "D", "next_hops": [{"link": "A-C"}]},
            {"node": "C", "domain": "net", "destination": "D", "next_hops": [{"link": "C-D"}]},
            {"node": "D", "domain": "net", "destination": "D", "action": "receive"},
        ],
        "offers": {"q": 1, "rows": []},
    }
    doc["questions"]["replay"] = {"type": "placement", "demands": "d", "forwarding": {"table": "after"}}
    model = n.build_model(doc)

    def replay(records: Mapping[str, n.RecordValue]) -> list[list[int]]:
        replay_request = n.ask(model, "replay", results=n.build_results({"results": records}))
        return netgraph_replay(replay_request).studies[0].delivered.tolist()

    invalid_offers: tuple[tuple[list[dict[str, Any]], str], ...] = (
        ([], "Write offers for d expansion 0"),
        ([{"demand": "d", "expansion": 3, "sources": [{"node": "A", "units": 10}]}], "No placement row"),
        ([{"demand": "d", "expansion": 0, "sources": [{"node": "B", "units": 10}]}], "not a source"),
        ([{"demand": "d", "expansion": 0, "sources": []}], "even if zero"),
    )
    for offers, hint in invalid_offers:
        capture["offers"]["rows"] = offers
        records = {"after": capture}
        with pytest.raises(n.Refused, match=hint):
            attach_time(request, raw, records=records)
        with pytest.raises(n.Refused, match=hint):
            replay(records)
    capture["offers"]["rows"] = [{"demand": "d", "expansion": 0, "sources": [{"node": "A", "units": 0}]}]
    with pytest.raises(ValueError, match="differs from units.resolution"):
        attach_time(
            request, raw, records={"after": {**capture, "offers": {**capture["offers"], "q": 2}}}, q=2
        )
    with pytest.raises(ValueError, match="offered units by source differ from the request"):
        attach_time(request, raw, records={"after": capture})
    capture["offers"]["rows"][0]["sources"][0]["units"] = 10
    attached = attach_time(request, raw, records={"after": capture})
    assert replay(dict(attached.records)) == [[10]]


def test_same_instant_change_does_not_depend_on_the_display_position() -> None:
    doc = answer_document("s")
    result = doc["time_runs"][0]
    single = result["events"][0]
    reference = {key: value for key, value in single.items() if key != "change"}
    reference.update(element={"links": "A-B"}, batch=2)
    anchor = {**single, "position": 2}
    result["events"] = [reference, anchor]
    forward = n.build_results(doc).time_runs[0].events
    assert forward[0]["batch"] == 2 and forward[1]["change"] == {
        "down": {"links": ("B-D",)},
    }
    result["events"] = [{**anchor, "position": 1}, {**reference, "position": 2, "batch": 1}]
    backward = n.build_results(doc).time_runs[0].events
    assert backward[1]["batch"] == 1 and forward[1]["change"] == backward[0]["change"]
    result["events"][1]["batch"] = 2
    with pytest.raises(n.Refused, match="referenced position in this instant"):
        n.build_results(doc)
    result["events"] = [reference, anchor, {**anchor, "element": {"links": "A-C"}}]
    with pytest.raises(n.Refused, match="Ambiguous effective case changes"):
        n.build_results(doc)
    result["events"] = [{**reference, "change": single["change"]}, anchor]
    with pytest.raises(n.Refused, match="not both"):
        n.build_results(doc)


def test_domain_drop_remedy_covers_expanded_links_and_ignores_unreachable_drops() -> None:
    doc = time_document()
    doc["network"]["nodes"]["C"] = {"detection_time": 0}
    doc["network"]["links"] = {
        "fan": {"ends": ["A", ["B", "C"]], "capacity": 10},
    }
    doc["domains"]["rack"] = {"links": "fan", "failure": {}}
    failures: dict[str, dict[str, Any]] = {"dark": {"domains": "rack", "effect": "drop"}}
    doc["failures"] = failures
    doc["questions"]["q"]["failures"] = ["dark"]
    with pytest.raises(n.Refused, match="cannot drop domain") as error:
        n.ask(n.build_model(doc), "q")
    example = error.value.refusals[0].message.split("for example ", 1)[1]
    doc["failures"]["dark"] = {**yaml.safe_load(example), "effect": "drop"}
    request = n.ask(n.build_model(doc), "q")
    assert request.model.links.address(request.studies[0].cases.drop_links.targets_at(1)) == ["fan", "fan"]

    doc["failures"]["dark"] = {"domains": "rack", "effect": "drop"}
    doc["failures"]["cut"] = {"links": "fan", "any": "all"}
    reachable: dict[str, Any] = {"weight": 1, "failures": ["cut"]}
    doc["failures"]["mix"] = {"modes": [reachable, {"weight": 0, "failures": ["dark"]}]}
    doc["questions"]["q"]["failures"] = ["mix"]
    unreachable = n.ask(n.build_model(doc), "q").studies[0]
    doc["failures"]["mix"]["modes"] = [reachable]
    without = n.ask(n.build_model(doc), "q").studies[0]
    assert case_labels(request.model, unreachable.cases) == case_labels(request.model, without.cases)
    assert unreachable.cases.chances == without.cases.chances == (0, 1)
    doc["failures"]["dark"]["probability"] = 0
    doc["questions"]["q"]["failures"] = ["dark"]
    assert n.ask(n.build_model(doc), "q").studies[0].cases.chances == (1,)
    del doc["questions"]["q"]["failures"]
    doc["questions"]["q"]["outages"] = [{"failures": "dark", "start": 0}]
    time = n.ask(n.build_model(doc), "q").time
    assert time is not None and time.outages[0].causes == ()


def test_exact_time_amounts_through_attach_and_fraction_text(tmp_path: Path) -> None:
    doc, _, _ = diamond()
    doc["demands"]["d"]["rate"] = 13
    doc["questions"]["q"]["horizon"] = 1
    doc["questions"]["q"]["outages"][0]["end"] = 0.1234567890123456
    # The written decimal 0.8765432109876544 is exactly 1 - 0.1234567890123456.
    doc["questions"]["q"]["quiet_time"] = 0.8765432109876544
    request = n.ask(n.build_model(doc), "q")
    assert request.time is not None and request.time.quiet_time == Fraction("0.8765432109876544")
    row = healthy_result(request)
    time = Fraction("0.1234567890123456")
    volume = Fraction("1.6049382571604928")
    assert 13 * time == volume
    leaf = {"demand": "d", "expansion": 0}
    row["run"].update(covered=[0, 1], horizon=1, quiet_time=1 - time)
    row["loss"] = [{"leaf": leaf, "period": [0, 1], "volume": volume}]
    row["downtime"] = [{"demand": "d", "period": [0, 1], "duration": time}]
    row["delivery"] = [
        {
            "leaf": leaf,
            "interval": [0, time],
            "offered": 13,
            "delivered": 0,
            "excused": 0,
            "loss": {"down": 13},
        },
        {"leaf": leaf, "interval": [time, 1], "offered": 13, "delivered": 13, "excused": 0, "loss": {}},
    ]
    row["peak"].update(start=time, utilization=Fraction(13, 17))
    row["convergence"].update(stable_from=time, last_fib_update=time)
    row["events"].append(
        {
            "instant": time,
            "position": 1,
            "kind": "outage_end",
            "element": {"links": "B-D"},
            "cause": outage_cause(time),
            "change": {},
        }
    )
    row["run"]["requested_tables"] = [time]
    row["tables_at"] = [{"instant": time, "reason": "not replayable"}]
    attached = attach_time(request, row)
    assert attached.value("lost", 0) == volume
    assert attached.value("downtime", 0) == (time,)
    assert attached.value("stable_from", 0) == time
    assert attached.value("peak", 0) == Fraction(13, 17)
    assert type(attached.runs[0].loss[0]["volume"]) is Fraction
    written = attached.runs[0].record()
    assert written["loss"] == ({"leaf": leaf, "period": (0, 1), "volume": str(volume)},)
    path = tmp_path / "answer.yaml"
    path.write_text(yaml.safe_dump({"time_runs": [written]}))
    assert n.read_results(path).time_studies == (attached,)

    # Deliveries name the same causes of loss as load series.
    delivery: dict[str, Any] = row["delivery"][0]
    delivery["loss"] = {"sid_unknown": 13}
    with pytest.raises(ValueError, match="delivery/0/loss/sid_unknown"):
        attach_time(request, row)

    # A float states its binary value, not the decimal printed by repr().
    del row["delivery"]
    row["loss"] = [{"leaf": leaf, "period": [0, 1], "volume": 0.1}]
    assert attach_time(request, row).value("lost", 0) == Fraction.from_float(0.1)
    assert attach_time(request, row).value("lost", 0) != Fraction(1, 10)


def two_demand_capture(
    capacity: int,
    circuit_cut: bool = False,
    *,
    expanded: bool = False,
    outage: bool = False,
    failure: Mapping[str, Any] | None = None,
) -> tuple[n.Request, dict[str, Any], dict[str, Any]]:
    doc = time_document()
    doc["units"] = {"rate": "Gb/s", "time": "s", "resolution": 1}
    doc["demands"] = {
        name: {"source": "A", "destination": "B", "rate": offered, "priority": 0}
        for name, offered in (("a", 3), ("b", 5))
    }
    doc["questions"]["q"].update(demands="**", horizon=1)
    doc["questions"]["replay"] = {"type": "placement", "demands": "**", "forwarding": {"table": "cap"}}
    link = doc["network"]["links"]["ab"]
    link["capacity"] = capacity
    direction = {"link": "ab", "from": "A"}
    hop = {"link": "ab"}
    if expanded:
        doc["network"]["nodes"].update({"C": {}, "D": {}})
        link["ends"] = ["A", ["B", "C"]]
        direction["to"] = "B"
        hop = direction
    capture_case: dict[str, Any] = {}
    if circuit_cut:
        doc["physical"] = {"pa": {}, "pb": {}, "P": {"ends": ["pa", "pb"]}, "Q": {"ends": ["pa", "pb"]}}
        doc["network"]["nodes"]["A"]["location"] = "pa"
        doc["network"]["nodes"]["B"]["location"] = "pb"
        link.update(capacity=2 * capacity, via={"P": 1, "Q": 1})
        capture_case = {"circuits": [{"link": "ab", "carriers": {"P": 1}}]}
        failure = failure or {"physical": "P"}
    if outage or failure:
        for node in doc["network"]["nodes"].values():
            node["detection_time"] = 0
        doc["failures"] = {"cut": {"links": "ab", "any": "all"} if outage else failure}
        doc["questions"]["q"]["outages"] = [{"failures": "cut", "start": 0, "end": 1}]

    model = n.build_model(doc)
    request = n.ask(model, "q")
    row = healthy_result(request)
    row["run"].update(covered=[0, 1], horizon=1)
    loss = 8 - capacity
    row.update(
        events=[],
        loss=[
            {"leaf": {"demand": name, "expansion": 0}, "period": [0, 1], "volume": volume}
            for name, volume in (("a", 0), ("b", loss))
        ],
        downtime=[
            {"demand": name, "period": [0, 1], "duration": duration}
            for name, duration in (("a", 0), ("b", loss))
        ],
        peak={"utilization": 1, "start": 0, "directions": [direction]},
        convergence={"stable_from": 0},
        delivery=[
            {
                "leaf": {"demand": name, "expansion": 0},
                "interval": [0, 1],
                "offered": offered,
                "delivered": offered - lost,
                "excused": 0,
                "loss": {"capacity": lost} if lost else {},
            }
            for name, offered, lost in (("a", 3, 0), ("b", 5, loss))
        ],
    )
    if circuit_cut:
        row["events"] = [
            {
                "instant": 0,
                "position": 1,
                "kind": "outage_start",
                "element": {"physical": "P"},
                "cause": {
                    "cause": {"failure": "cut", "effect": "down", "element": {"physical": "P"}},
                    "interval": [0, 1],
                },
                "change": {"circuits": [{"link": "ab", "carrier": "P", "down": 1}]},
            }
        ]
    capture = {
        "model": {"digest": n.view_digest(model), "producer": "fixture", "captured_at": 0},
        "case": capture_case,
        "forwarding": [
            {"node": "A", "domain": "net", "destination": "B", "next_hops": [hop]},
            {"node": "B", "domain": "net", "destination": "B", "action": "receive"},
        ],
        "offers": {
            "q": 1,
            "rows": [
                {"demand": name, "expansion": 0, "sources": [{"node": "A", "units": offered}]}
                for name, offered in (("a", 3), ("b", 5))
            ],
        },
    }
    return request, row, capture


def replay_time_capture(request: n.Request, records: Mapping[str, n.RecordValue]) -> list[list[int]]:
    replay_request = n.ask(request.model, "replay", results=n.build_results({"results": records}))
    return netgraph_replay(replay_request, 1).studies[0].delivered.tolist()


@pytest.mark.parametrize("capacity", [7, 8])
@pytest.mark.parametrize("circuit_cut", [False, True])
def test_timed_capture_replays_its_offers_in_its_capture_case(capacity: int, circuit_cut: bool) -> None:
    request, row, capture = two_demand_capture(capacity, circuit_cut)
    plain = attach_time(request, row)
    assert plain.records == {} and plain.runs[0].tables_at is None
    assert plain.value("lost", 0) == (1 if capacity == 7 else 0)
    assert tuple(line["volume"] for line in plain.runs[0].loss) == (0, 1 if capacity == 7 else 0)
    assert tuple(line["delivered"] for line in plain.runs[0].delivery or ()) == (3, 4 if capacity == 7 else 5)

    row["run"]["requested_tables"] = [0]
    row["tables_at"] = [{"instant": 0, "table": "cap"}]
    attached = attach_time(request, row, records={"cap": capture})
    (run,) = attached.runs
    assert replace(run, run=plain.runs[0].run, tables_at=None) == plain.runs[0]
    assert run.run == {**plain.runs[0].run, "requested_tables": (0,)}
    assert tuple(attached.records) == ("cap",)
    assert run.tables_at == ({"instant": 0, "table": "cap"},)
    # Offers of 3 and 5 share seven units by highest averages: b, a, b, b, a, b, then a on the tie at 1.
    assert replay_time_capture(request, attached.records) == ([[3, 4]] if capacity == 7 else [[3, 5]])


@pytest.mark.parametrize("capture_requested", [False, True])
def test_public_time_answers_bound_loss_even_without_delivery(
    tmp_path: Path, capture_requested: bool
) -> None:
    request, row, capture = two_demand_capture(7)
    del row["delivery"]
    records: dict[str, Any] = {}
    if capture_requested:
        row["run"]["requested_tables"] = [0]
        row["tables_at"] = [{"instant": 0, "table": "cap"}]
        records["cap"] = capture

    def result(run: dict[str, Any]) -> n.Result[n.TimeStudy]:
        study = n.TimeStudy((n.TimeRunResult(**run),), records=records)
        return n.Result(request.token, Fraction(1), (study,))

    answer = n.attach(request.model, request, result(row))
    versions = {"netlab-sim": "test"}
    document = n.project_answers(request.model, (answer,), versions=versions, check=True)
    path = tmp_path / "answer.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    assert n.read_answers(path, model=request.model) == document

    wrong = deepcopy(row)
    wrong["loss"][1]["volume"] = 999
    with pytest.raises(ValueError, match="loss exceeds the integral"):
        n.attach(request.model, request, result(wrong))
    altered = replace(answer, studies=result(wrong).studies)
    with pytest.raises(ValueError, match="loss exceeds the integral"):
        n.project_answers(request.model, (altered,), versions=versions, check=True)


def test_public_time_answers_check_captured_source_units(tmp_path: Path) -> None:
    request, row, capture = two_demand_capture(7)
    row["run"]["requested_tables"] = [0]
    row["tables_at"] = [{"instant": 0, "table": "cap"}]
    run = n.TimeRunResult(**row)
    source = n.TimeStudy((run,), records={"cap": capture})
    answer = n.attach(request.model, request, n.Result(request.token, Fraction(1), (source,)))
    versions = {"netlab-sim": "test"}
    document = n.project_answers(request.model, (answer,), versions=versions, check=True)
    path = tmp_path / "answer.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    assert n.read_answers(path, model=request.model) == document

    wrong = deepcopy(capture)
    wrong["offers"]["rows"][0]["sources"][0]["units"] = 4
    study = replace(source, records={"cap": wrong})
    with pytest.raises(ValueError, match="offered units by source differ from the request"):
        n.attach(request.model, request, n.Result(request.token, Fraction(1), (study,)))
    altered = replace(answer, studies=(replace(answer.studies[0], records=study.records),))
    with pytest.raises(ValueError, match="offered units by source differ from the request"):
        n.project_answers(request.model, (altered,), versions=versions, check=True)


def test_timed_capture_refusal_keeps_other_instants_and_reads_back() -> None:
    request, row, capture = two_demand_capture(8)
    row["run"]["requested_tables"] = [0, "1/4", "1/2", "3/4"]
    row["tables_at"] = [
        {"instant": 0, "table": "cap"},
        {"instant": "1/4", "table": "/incomplete"},
        {"instant": "1/2", "reason": "budget_exceeded"},
        {"instant": "3/4", "table": "incomplete-later"},
    ]
    incomplete = {**capture, "forwarding": capture["forwarding"][:1]}
    with pytest.raises(n.Refused) as refused:
        replay_time_capture(request, {"cap": incomplete})
    (issue,) = refused.value.refusals
    assert issue.rule == "closure"
    reason = "Missing row at ('B', 'net', 'B'), reached by a A → B, b A → B. Write a row for this key"
    assert issue.message == reason

    attached = attach_time(
        request,
        row,
        records={
            "cap": capture,
            "incomplete": {**incomplete, "model": {**capture["model"], "captured_at": "1/4"}},
            "incomplete-later": {**incomplete, "model": {**capture["model"], "captured_at": "3/4"}},
        },
    )
    (run,) = attached.runs
    assert run.tables_at == (
        {"instant": 0, "table": "cap"},
        {"instant": Fraction(1, 4), "reason": reason},
        {"instant": Fraction(1, 2), "reason": "budget_exceeded"},
        {"instant": Fraction(3, 4), "reason": reason},
    )
    assert tuple(attached.records) == ("cap",)
    assert n.build_results({"time_runs": [run.record()], "results": attached.records}).time_studies == (
        attached,
    )
    assert replay_time_capture(request, attached.records) == [[3, 5]]


def test_timed_capture_with_wrong_model_or_source_still_refuses_attachment() -> None:
    request, row, capture = two_demand_capture(7)
    row["run"]["requested_tables"] = [0]
    row["tables_at"] = [{"instant": 0, "table": "cap"}]
    wrong_model = {**capture, "model": {"digest": "sha256:" + "0" * 64}}
    with pytest.raises(n.Refused, match="belongs to a different model"):
        attach_time(request, row, records={"cap": wrong_model})

    capture["offers"]["rows"][1]["sources"][0]["node"] = "B"
    with pytest.raises(n.Refused, match="'B' is not a source of b expansion 0. Write 'A'"):
        attach_time(request, row, records={"cap": capture})


def test_pooled_offer_replay_refusal_keeps_time_measurements_after_identity_checks() -> None:
    doc = time_document()
    doc["units"] = {"resolution": 1}
    doc["network"]["nodes"]["C"] = {}
    doc["network"]["links"] = {
        "ab": {"ends": ["A", "B"], "capacity": 8},
        "cb": {"ends": ["C", "B"], "capacity": 8},
    }
    doc["demands"]["d"].update(mode="combine", source=["A", "C"], rate=4)
    doc["questions"]["q"]["horizon"] = 1
    doc["questions"]["replay"] = {"type": "placement", "demands": "d", "forwarding": {"table": "cap"}}
    model = n.build_model(doc)
    request = n.ask(model, "q")
    row = healthy_result(request)
    row["run"].update(covered=[0, 1], horizon=1)
    leaf = {"demand": "d", "expansion": 0}
    row.update(
        loss=[{"leaf": leaf, "period": [0, 1], "volume": 0}],
        downtime=[{"demand": "d", "period": [0, 1], "duration": 0}],
        delivery=[{"leaf": leaf, "interval": [0, 1], "offered": 4, "delivered": 4, "excused": 0, "loss": {}}],
        peak={
            "utilization": "1/4",
            "start": 0,
            "directions": [{"link": "ab", "from": "A"}, {"link": "cb", "from": "C"}],
        },
        convergence={"stable_from": 0},
        events=[],
    )
    plain = attach_time(request, row)
    assert plain.value("lost", 0) == 0
    assert tuple(delivery["delivered"] for delivery in plain.runs[0].delivery or ()) == (4,)

    row["run"]["requested_tables"] = [0]
    row["tables_at"] = [{"instant": 0, "table": "cap"}]
    offers = {
        "q": 1,
        "rows": [{**leaf, "sources": [{"node": "A", "units": 2}, {"node": "C", "units": 2}]}],
    }
    capture = {
        "model": {"digest": n.view_digest(model), "producer": "fixture", "captured_at": 0},
        "forwarding": [
            {"node": "A", "domain": "net", "destination": "B", "next_hops": [{"link": "ab"}]},
            {"node": "B", "domain": "net", "destination": "B", "action": "receive"},
            {"node": "C", "domain": "net", "destination": "B", "next_hops": [{"link": "cb"}]},
        ],
        "offers": offers,
    }
    records: dict[str, n.RecordValue] = {"cap": capture}
    with pytest.raises(n.Refused) as refused:
        replay_time_capture(request, records)
    (issue,) = refused.value.refusals
    reason = "write mode: pairwise to replay a demand with several leaves on one end"
    assert (issue.rule, issue.message) == ("missing-rule", reason)

    attached = attach_time(request, row, records=records)
    (run,) = attached.runs
    assert replace(run, run=plain.runs[0].run, tables_at=None) == plain.runs[0]
    assert run.tables_at == ({"instant": 0, "reason": reason},)
    assert attached.records == {}

    wrong_source = {**capture, "offers": {"q": 1, "rows": [{**leaf, "sources": [{"node": "B", "units": 4}]}]}}
    with pytest.raises(n.Refused, match="'B' is not a source of d expansion 0"):
        attach_time(request, row, records={"cap": wrong_source})
    wrong_q = {**capture, "offers": {**offers, "q": "1/2"}}
    with pytest.raises(ValueError, match="Capture quantum 1/2 differs from units.resolution 1"):
        attach_time(request, row, records={"cap": wrong_q})


def test_peak_direction_must_resolve_to_one_request_wire_with_or_without_captures() -> None:
    request, row, capture = two_demand_capture(7, expanded=True)
    for with_capture in (False, True):
        if with_capture:
            row["run"]["requested_tables"] = [0]
            row["tables_at"] = [{"instant": 0, "table": "cap"}]
        records = {"cap": capture} if with_capture else {}
        good = attach_time(request, row, records=records)
        assert good.runs[0].peak == {
            "start": 0,
            "utilization": 1,
            "directions": ({"link": "ab", "from": "A", "to": "B"},),
        }
        assert good.value("lost", 0) == 1
        assert tuple(good.records) == (("cap",) if with_capture else ())
        for direction, message in (
            ({"link": "no-such-wire", "from": "A"}, "no request wire"),
            ({"link": "ab", "from": "D"}, "sending end"),
            ({"link": "ab", "from": "A", "to": "D"}, "requested endpoints"),
            ({"link": "ab", "from": "A"}, "several request wires"),
        ):
            bad = {**row, "peak": {**row["peak"], "directions": [direction]}}
            with pytest.raises(ValueError, match=message):
                attach_time(request, bad, records=records)


def test_peak_directions_are_unique_by_resolved_wire_and_sender() -> None:
    request, row, capture = two_demand_capture(7)
    short = {"link": "ab", "from": "A"}
    explicit = {**short, "to": "B"}
    reverse = {"link": "ab", "from": "B"}
    for with_capture in (False, True):
        if with_capture:
            row["run"]["requested_tables"] = [0]
            row["tables_at"] = [{"instant": 0, "table": "cap"}]
        records = {"cap": capture} if with_capture else {}
        for directions in ((short,), (explicit,), (short, reverse)):
            row["peak"]["directions"] = directions
            (run,) = attach_time(request, row, records=records).runs
            assert run.peak == {"utilization": 1, "start": 0, "directions": directions}

        row["peak"]["directions"] = (short, explicit)
        with pytest.raises(n.Refused) as refused:
            attach_time(request, row, records=records)
        (issue,) = refused.value.refusals
        assert (issue.rule, issue.message) == ("invalid-result", "Record each tied peak direction once")

    expanded, row, _ = two_demand_capture(7, expanded=True)
    directions = (explicit, {**short, "to": "C"})
    row["peak"]["directions"] = directions
    (run,) = attach_time(expanded, row).runs
    assert run.peak == {"utilization": 1, "start": 0, "directions": directions}


def test_fixed_decimal_resolution_agrees_through_time_attachment_and_replay(tmp_path: Path) -> None:
    resolution = 2.0**-24
    quantum = Fraction(1, 16_777_216)
    doc = time_document()
    doc["units"] = {"rate": "Gb/s", "time": "s", "resolution": resolution}
    doc["questions"]["q"]["horizon"] = 1
    doc["questions"]["replay"] = {"type": "placement", "demands": "d", "forwarding": {"table": "cap"}}
    path = tmp_path / "resolution.yaml"
    path.write_text(
        yaml.safe_dump(doc).replace(repr(resolution), "0.000000059604644775390625"), encoding="utf-8"
    )
    model = n.read_model(path)
    request = n.ask(model, "q")
    raw = healthy_result(request)
    raw["run"].update(covered=[0, 1], horizon=1)
    del raw["delivery"]
    raw["peak"] = None
    raw.update(
        loss=[{"leaf": {"demand": "d", "expansion": 0}, "period": [0, 1], "volume": 0}],
        downtime=[{"demand": "d", "period": [0, 1], "duration": 0}],
        convergence={"stable_from": 0},
        events=[],
    )
    bare = n.Result(request.token, quantum, (n.TimeStudy((n.TimeRunResult(**raw),)),))
    assert n.attach(model, request, bare).q == quantum

    raw["run"]["requested_tables"] = [0]
    raw["tables_at"] = [{"instant": 0, "table": "cap"}]
    captures: dict[str, n.RecordValue] = {
        "cap": {
            "model": {"digest": n.view_digest(model), "producer": "fixture", "captured_at": 0},
            "forwarding": [
                {"node": "A", "domain": "net", "destination": "B", "next_hops": [{"link": "ab"}]},
                {"node": "B", "domain": "net", "destination": "B", "action": "receive"},
            ],
            "offers": {
                "q": resolution,
                "rows": [
                    {"demand": "d", "expansion": 0, "sources": [{"node": "A", "units": 5 * 16_777_216}]}
                ],
            },
        }
    }
    payload = n.TimeStudy((n.TimeRunResult(**raw),), records=captures)
    (attached,) = n.attach(model, request, n.Result(request.token, quantum, (payload,))).studies
    replay_request = n.ask(model, "replay", results=n.build_results({"results": attached.records}))
    replayed = netgraph_replay(replay_request)
    assert replayed.q == quantum
    assert n.attach(model, replay_request, replayed).studies[0].value("delivered", 0) == [5]
