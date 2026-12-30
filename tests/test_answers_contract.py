"""Answers documents keep their types and are detached from the answers they came from."""

import re
from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from fractions import Fraction
from typing import Any, cast

import numpy as np
import pytest
from _netgraph import netgraph_replay
from numpy.typing import NDArray
from test_answers_document import (
    VERSIONS,
    _bare,  # pyright: ignore[reportPrivateUsage]
    _capacity_request,  # pyright: ignore[reportPrivateUsage]
    _time,  # pyright: ignore[reportPrivateUsage]
    placement_row,
    static,
    totals,
    units,
)
from test_time_attach import e1_model, e1_rows
from test_timed_capture import diamond, healthy_result, replay_time_capture, two_demand_capture

import netlab_model as n

SIM = {"netlab-sim": "sim"}


def project(request: n.Request, result: n.Result[n.ResultStudy]) -> dict[str, Any]:
    return n.project_answers(request.model, [n.attach(request.model, request, result)], versions=VERSIONS)


def time_document(
    request: n.Request,
    row: dict[str, Any],
    records: dict[str, Any] | None = None,
) -> dict[str, Any]:
    result = n.Result(request.token, Fraction(1), (n.TimeStudy((n.TimeRunResult(**row),), records or {}),))
    return n.project_answers(request.model, [n.attach(request.model, request, result)], versions=SIM)


def answer(doc: dict[str, Any]) -> dict[str, Any]:
    return cast(dict[str, Any], doc["answers"][0])


def case(doc: dict[str, Any], index: int = 0) -> dict[str, Any]:
    return cast(dict[str, Any], answer(doc)["result"]["studies"][0]["cases"][index])


def run(doc: dict[str, Any]) -> dict[str, Any]:
    return cast(dict[str, Any], answer(doc)["result"]["studies"][0]["runs"][0])


def capacity_row(delivered: int) -> n.RowEvidence:
    return n.RowEvidence(n.RowDelivery(None, None, None, None, delivered, delivered, 0, 0, "delivered"))


def capacity(*, diagonal: bool = False) -> tuple[n.Request, n.Result[n.ResultStudy]]:
    source = ["A", "B"] if diagonal else "A"
    request = _capacity_request(
        {"type": "max_flow", "source": source, "destination": "B", "mode": "pairwise"}
    )
    pairs = ((("A",), ("B",)),)
    rows = (capacity_row(12),)
    other = (capacity_row(10),)
    flows = [[12], [10]]
    if diagonal:
        pairs += ((("B",), ("B",)),)
        self_pair = n.RowEvidence(n.RowDelivery(None, None, None, None, 0, 0, 0, 0, "not_run"))
        rows += (self_pair,)
        other += (self_pair,)
        flows[0].append(0)
        flows[1].append(0)
    study = replace(
        _bare(request, n.CaseEvidence(rows), n.CaseEvidence(other)),
        pairs=pairs,
        flow=np.array(flows, dtype=np.int64),
    )
    q = Fraction(1, 2)
    return request, n.Result(request.token, q, (study,), evidence=units(request, q))


def with_first(
    result: n.Result[n.ResultStudy],
    **changes: Any,
) -> n.Result[n.ResultStudy]:
    (study,) = result.studies
    assert study.evidence is not None
    first, *rest = study.evidence
    assert first is not None
    return replace(result, studies=(replace(study, evidence=(replace(first, **changes), *rest)),))


def test_capacity_delivery_cannot_disagree_with_attached_pair_axis() -> None:
    request, result = capacity()
    assert n.attach(request.model, request, result).studies[0].value("flow", 0) == [6]
    assert case(project(request, result))["pairs"][0]["result"]["delivered_units"] == 12
    with pytest.raises(ValueError, match="disagrees with attached pair flow"):
        n.attach(request.model, request, with_first(result, rows=(capacity_row(18),)))
    with pytest.raises(ValueError, match="capacity pairs do not match"):
        n.attach(request.model, request, replace(result, studies=(replace(result.studies[0], pairs=()),)))


def fail_case(row: dict[str, Any]) -> None:
    for key in ("demands", "rows", "totals", "dead_caps", "scopes"):
        del row[key]
    row["failed"] = {"kind": "reaction", "message": "no placement", "in_source": True}


def test_detached_verdict_needs_an_eligible_measured_case() -> None:
    from _placement_rows import rows, with_rows

    _, request, result = static(8)
    valid = project(request, result)
    bad = deepcopy(valid)
    measured = rows(bad)
    fail_case(measured[0])
    with pytest.raises(ValueError, match="measured eligible case"):
        n.build_answers(with_rows(bad, measured))
    stale = deepcopy(valid)
    case(stale)["priorities"] = [{"priority": 0, "proven": True}]
    with pytest.raises(ValueError, match="priorities"):
        n.build_answers(stale)
    # A non-base case with no weight need not be measured.
    allowed = deepcopy(valid)
    case(allowed, 1)["chance"] = 0
    case(allowed, 1)["cause_weights"] = []
    case(allowed, 2)["chance"] = "1/2"
    case(allowed, 2)["cause_weights"][0]["weight"] = "1/2"
    measured = rows(allowed)
    fail_case(measured[1])
    allowed = with_rows(allowed, measured)
    assert n.build_answers(allowed) == allowed


def test_capacity_loads_export_per_pair_at_the_attached_quantum() -> None:
    request, result = capacity()
    left = np.array([[[10, 2]], [[10, 0]]], dtype=np.int64)
    study = replace(result.studies[0], from_a=left, from_b=np.zeros_like(left))
    supplied = replace(result, studies=(study,))
    attached = n.attach(request.model, request, supplied)
    assert attached.studies[0].loads(0, request.network.link_rows, pair=0) == [{0: 5, 1: 0}, {0: 1, 1: 0}]
    with_loads = project(request, supplied)
    assert answer(with_loads)["load_basis"] == "traffic"
    assert case(with_loads)["pairs"][0]["loads"] == {
        "large": {"A": 5, "B": 0},
        "small": {"A": 1, "B": 0},
    }
    without = project(request, result)
    assert "load_basis" not in answer(without) and "loads" not in case(without)["pairs"][0]
    with pytest.raises(ValueError, match="pair loads needs shape"):
        project(request, replace(result, studies=(replace(study, from_a=left.reshape(2, 2)),)))


def test_expanded_scope_loads_use_exact_traffic_amounts() -> None:
    doc: dict[str, Any] = {
        "network": {
            "nodes": {"A": {}, "B": {}, "C": {}},
            "links": {"fan": {"ends": ["A", ["B", "C"]], "capacity": 10}},
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "A", "destination": "B", "rate": 4}},
        "questions": {"q": {"type": "placement", "demands": "d"}},
    }
    request = n.ask(n.build_model(doc), "q")
    x = np.array([[8]], dtype=np.int64)
    z = np.zeros_like(x)
    left = np.array([[[8, 0]]], dtype=np.int64)
    study = n.ResultStudy(
        None,
        ("ok",),
        x,
        x,
        z,
        z,
        z,
        None,
        None,
        (4,),
        (4,),
        (0,),
        (None,),
        leaves=request.leaves,
        leaf_amounts=dict(offered=x, delivered=x, lost_path=z, lost_capacity=z, excused=z),
        state=0,
        scope_from_a=left,
        scope_from_b=np.zeros_like(left),
        load_scopes=(("domain", "net"),),
        evidence=(n.CaseEvidence((placement_row(8, 8),), totals(8, 8), ()),),
    )
    q = Fraction(1, 2)
    result = n.Result(request.token, q, (study,), evidence=units(request, q))
    assert case(project(request, result))["scopes"][0]["loads"] == {
        "fan": [
            {"from": "A", "to": "B", "value": 4},
            {"from": "B", "to": "A", "value": 0},
            {"from": "A", "to": "C", "value": 0},
            {"from": "C", "to": "A", "value": 0},
        ]
    }


def test_units_report_omits_optional_references_but_keeps_required_nulls() -> None:
    _, request, result = static()
    assert result.evidence is not None and isinstance(result.evidence.units_report, n.UnitsReport)
    report = replace(
        result.evidence.units_report,
        input_bound=n.InputBound("demands.gold.rate", 12, Fraction(1, 3), True, demand="gold"),
        split_bound=n.SplitBound(10, 4, 8, None, 1, 1, Fraction(3, 2), Fraction(2, 3), True),
        range_limit=n.RangeConstraint(
            "amount", "questions.survives", Fraction(1, 3), 36, 100, True, question="survives"
        ),
    )
    record = answer(
        project(request, replace(result, evidence=replace(result.evidence, units_report=report)))
    )["units_report"]
    assert record["input_bound"] == dict(
        label="demands.gold.rate", amount=12, q_upper_bound="1/3", met=True, demand="gold"
    )
    assert record["split_bound"] == dict(
        capacity=10,
        nodes=4,
        directed_links=8,
        group=None,
        demands=1,
        tunnels=1,
        count="3/2",
        q_upper_bound="2/3",
        met=True,
    )
    assert record["range_limit"] == dict(
        kind="amount",
        label="questions.survives",
        tested_q="1/3",
        units_value=36,
        exclusive_limit=100,
        met=True,
        question="survives",
    )
    assert record["achieved_precision"] is None


@pytest.mark.parametrize("name", [None, "cut"])
def test_refused_gate_exports_its_failed_case(name: str | None) -> None:
    doc, _, _ = diamond()
    question = {"type": "placement", "demands": "d", "max_loss": 0}
    if name:
        question["failures"] = name
    doc["questions"]["operating"] = {"questions": {"g": question}}
    doc["domains"]["net"]["drain"] = {"hard": "exclude"}
    doc["maintenance"] = {
        "u": {"select": {"nodes": "B"}, "phases": [{"drain": "hard"}], "duration": 1, "gate": ["operating"]}
    }
    doc["questions"]["q"]["maintenance"] = ["u"]
    model = n.build_model(doc)
    request = n.ask(model, "operating/g", base=n.TimeCaseResolver(model).resolve(()))
    size = 2 if name else 1
    x = np.full((size, 1), 10, dtype=np.int64)
    x[0, 0] = 0
    z = np.zeros_like(x)
    study = n.ResultStudy(
        name,
        ("failed",) + ("ok",) * (size - 1),
        x,
        x,
        z,
        z,
        z,
        None,
        None,
        (10,),
        (10,),
        (0,),
        (None,),
        leaves=request.leaves,
        leaf_amounts=dict(offered=x, delivered=x, lost_path=z, lost_capacity=z, excused=z),
        state=0,
        case_outputs=n.CaseOutputs(size, failures={0: n.ForwardingFailure("reaction", "no placement")}),
    )
    with pytest.raises(n.BoundRefused) as refused:
        n.attach(
            model,
            request,
            n.Result(request.token, Fraction(1), (study,), evidence=units(request, Fraction(1))),
        )
    assert refused.value.cases == ((0, 0),)
    reason = n.gate_reason(({**n.gate_refusal_reason(request.question, refused.value), "at": 0},))
    time = n.ask(model, "q")
    row = healthy_result(time)
    row.update(loss=[], downtime=[], peak=None, convergence={"reason": reason}, events=[])
    del row["delivery"]
    row["run"].update(status="gate_refused", covered=[0, 0], reason=reason)
    doc = time_document(time, row)
    (diagnostic,) = run(doc)["run"]["reason"]["checks"]
    assert diagnostic["message"] == refused.value.refusals[0].message
    (refused_case,) = diagnostic["cases"]
    assert refused_case == {"state": [], "study": name, "case": 0}
    assert run(doc)["convergence"]["reason"] == {"kind": "gate", "checks": [diagnostic]}
    refused_case["observed"] = {}
    with pytest.raises(ValueError, match="observed"):
        n.build_answers(doc)


def test_replayable_capture_with_list_selection_exports_its_bound_direction() -> None:
    request, row, snapshot = two_demand_capture(8, failure={"links": "ab", "from": "B"})
    snapshot["case"] = {"down": [{"links": ["ab"], "from": "B"}]}
    direction = {"link": "ab", "from": "B"}
    row["events"] = [
        {
            "instant": 0,
            "position": 1,
            "kind": "outage_start",
            "element": direction,
            "cause": {
                "cause": {"failure": "cut", "effect": "down", "element": direction},
                "interval": [0, 1],
            },
            "change": {"down": {"edges": [direction]}},
        }
    ]
    row["tables_at"] = [{"instant": 0, "table": "cap"}]
    row["run"]["requested_tables"] = [0]
    assert replay_time_capture(request, {"cap": snapshot}) == [[3, 5]]
    doc = time_document(request, row, {"cap": snapshot})
    records = answer(doc)["result"]["studies"][0]["records"]
    assert records["cap"]["case"]["down"] == [{"links": "ab", "from": "B"}]
    assert replay_time_capture(request, records) == [[3, 5]]

    expanded, row, snapshot = two_demand_capture(8, expanded=True, failure={"nodes": "C"})
    snapshot["case"] = {"down": [{"nodes": "C"}]}
    row["events"] = [
        {
            "instant": 0,
            "position": 1,
            "kind": "outage_start",
            "element": {"node": "C"},
            "cause": {
                "cause": {"failure": "cut", "effect": "down", "element": {"node": "C"}},
                "interval": [0, 1],
            },
            "change": {"down": {"nodes": ["C"], "links": [{"link": "ab", "ends": ["A", "C"]}]}},
        }
    ]
    row["tables_at"] = [{"instant": 0, "table": "cap"}]
    row["run"]["requested_tables"] = [0]
    assert replay_time_capture(expanded, {"cap": snapshot}) == [[3, 5]]
    records = answer(time_document(expanded, row, {"cap": snapshot}))["result"]["studies"][0]["records"]
    assert records["cap"]["case"]["down"] == [{"nodes": "C"}, {"links": "ab", "ends": ["A", "C"]}]
    assert replay_time_capture(expanded, records) == [[3, 5]]


def test_time_events_check_wire_members_and_normalize_authored_intervals() -> None:
    request, row, _ = two_demand_capture(8, expanded=True, outage=True)
    wire = {"link": "ab", "from": "A", "to": "B"}
    event = {
        "kind": "outage_start",
        "position": 1,
        "instant": 0,
        "element": {"links": wire},
        "cause": {
            "cause": {"failure": "cut", "effect": "down", "element": {"links": wire}},
            "interval": [Fraction(0), Fraction(1)],
        },
        "change": {},
    }
    good = run(time_document(request, {**row, "events": [event]}))["events"][0]
    assert good["element"] == {"link": "ab", "ends": ["A", "B"]}
    assert good["cause"] == {
        "cause": {"failure": "cut", "effect": "down", "element": {"link": "ab", "ends": ["A", "B"]}},
        "interval": [0, 1],
    }
    for element, message in (
        ({"links": {**wire, "extra": 7}}, "events/0/element/links/extra: unknown field"),
        ({"links": wire, "from": "D"}, "does not name one wire"),
    ):
        with pytest.raises(ValueError, match=message):
            time_document(request, {**row, "events": [{**event, "element": element}]})


def test_diagonal_delivery_distinguishes_inapplicable_from_empty() -> None:
    request, result = capacity(diagonal=True)
    missing = n.OutputUnavailable("inapplicable")
    options = n.CaseOutputs(
        2,
        by_source={0: (n.OutputRow(0, 0, ()), n.OutputRow(1, 0, missing))},
        by_tunnel={0: (n.OutputRow(1, 0, missing),)},
        drops_by_edge={0: (n.OutputRow(1, 0, missing),)},
    )
    supplied = replace(result, studies=(replace(result.studies[0], case_outputs=options),))
    valid = project(request, supplied)
    first, diagonal = case(valid)["pairs"]
    assert first["result"]["by_source"] == []
    for field in ("by_source", "by_tunnel", "edge_drops"):
        assert diagonal["result"][field] == {"unavailable": "inapplicable"}
        broken = deepcopy(valid)
        case(broken)["pairs"][1]["result"][field] = []
        with pytest.raises(ValueError, match=f"/result/{field}"):
            n.build_answers(broken)


def scale_result(failure: dict[str, str] | None = None) -> tuple[n.Request, n.Result[n.ResultStudy]]:
    # Rate 4 meets capacity 6 in the healthy case and 5 with `small` cut. At factor 1 its 4 units fit in
    # both; at 2 its 8 units do not, so 1 is the largest factor on the grid of 1.
    request = _capacity_request({"type": "max_scale", "demands": "d", "resolution": 1}, failure)

    def searched(capacity: int) -> n.CaseEvidence:
        probes = (
            n.ScaleProbe(0, 1, "feasible", totals(4, 4)),
            n.ScaleProbe(1, 2, "infeasible", totals(8, capacity)),
        )
        return n.CaseEvidence(
            (placement_row(4, 4),),
            totals(4, 4),
            # No factor above capacity / 4 fits.
            search=n.ScaleSearch("resolution", 0, probes, bound=Fraction(capacity, 4)),
        )

    supplied = replace(_bare(request, searched(6), searched(5)), scale=(1, 1))
    return request, n.Result(request.token, Fraction(1), (supplied,), evidence=units(request, Fraction(1)))


def test_a_failed_case_gives_no_scale_and_leaves_the_maximum_unknown() -> None:
    request, result = scale_result()
    (study,) = result.studies
    assert case(project(request, result))["best_probe"] == 0
    failed = replace(study, status=("reaction", "ok"))
    with pytest.raises(ValueError, match="case 0 failed without a forwarding failure"):
        project(request, replace(result, studies=(failed,)))
    options = n.CaseOutputs(2, failures={0: n.ForwardingFailure("reaction", "no route", True)})
    reported = replace(failed, case_outputs=options)
    with pytest.raises(ValueError, match="case 0 has no answer but gives scale 1$"):
        project(request, replace(result, studies=(reported,)))
    # Without a factor the case still leaves the question's largest scale unknown: no answer is published.
    assert study.evidence is not None
    unanswered = replace(reported, scale=(None, 1), evidence=(None, study.evidence[1]))
    with pytest.raises(n.BoundRefused) as refused:
        project(request, replace(result, studies=(unanswered,)))
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message) == (
        "engine-refused",
        "question 'q', state (), study 'cut', case 0: no route",
    )
    assert refused.value.cases == ((0, 0),)


UNLIMITED = n.CaseEvidence(search=n.ScaleSearch("unbounded", None, (), bound=None))


def test_a_case_in_which_every_multiple_fits_takes_no_part_in_the_minimum() -> None:
    # With source A failed, case 1 excuses the only demand: nothing is asked at any factor.
    request, result = scale_result({"nodes": "A"})
    (study,) = result.studies
    assert study.evidence is not None
    answered = replace(study, scale=(1, None), evidence=(study.evidence[0], UNLIMITED))
    attached = n.attach(request.model, request, replace(result, studies=(answered,)))
    assert attached.scalar == 1 and attached.studies[0].value("scale", 1) is None
    unlimited = case(project(request, replace(result, studies=(answered,))), 1)
    assert (unlimited["scale"], unlimited["stop_reason"], unlimited["bound"]) == (None, "unbounded", None)
    # With up_to, such a case answers up_to.
    bounded = _capacity_request(
        {"type": "max_scale", "demands": "d", "resolution": 1, "up_to": 4}, {"nodes": "A"}
    )
    supplied = replace(_bare(bounded, UNLIMITED, UNLIMITED), scale=(None, None))
    with pytest.raises(ValueError, match="stop 'unbounded' needs a grid without up_to"):
        n.attach(
            bounded.model,
            bounded,
            n.Result(bounded.token, Fraction(1), (supplied,), evidence=units(bounded, Fraction(1))),
        )


def test_a_scale_search_keeps_the_loads_of_the_scale_it_found() -> None:
    # The 4 units of scale 1 cross the first link. With A failed, case 1 has no scale and no placement.
    request, result = scale_result({"nodes": "A"})
    (study,) = result.studies
    assert study.evidence is not None
    links = request.network.link_rows
    from_a = np.zeros((2, 1, len(links)), dtype=np.int64)
    from_a[0, 0, 0] = 4
    kept = replace(
        study,
        scale=(1, None),
        evidence=(study.evidence[0], UNLIMITED),
        scope_from_a=from_a,
        scope_from_b=np.zeros_like(from_a),
        load_scopes=request.scope_keys,
    )
    supplied = replace(result, studies=(kept,))
    (attached,) = n.attach(request.model, request, supplied).studies
    a, b = int(request.network.a[0]), int(request.network.b[0])
    for scope in (None, *request.scope_keys):
        assert attached.loads(0, links[:1], scope=scope) == [{a: 4, b: 0}]
        with pytest.raises(ValueError, match="case 1 has no scale"):
            attached.loads(1, links[:1], scope=scope)
    (first, _) = attached.load_rows(0, links[:1])
    assert (first.link, first.value) == (request.model.links.addresses[int(links[0])], 4)
    found, none = attached.search(0), attached.search(1)
    assert found is not None and none is not None
    assert (found.stop_reason, found.best_probe, none.stop_reason) == ("resolution", 0, "unbounded")

    document = project(request, supplied)
    (scope,) = case(document)["scopes"]
    assert scope["scope"] == {"kind": "domain", "address": request.scope_keys[0][1]}
    assert sum(sum(ends.values()) for ends in scope["loads"].values()) == 4
    assert "scopes" not in case(document, 1)
    assert n.build_answers(document)["answers"] == document["answers"]
    case(document, 1)["scopes"] = [scope]
    with pytest.raises(ValueError, match="a case without a scale"):
        n.build_answers(document)

    stray = from_a.copy()
    stray[1, 0, 0] = 1
    with pytest.raises(ValueError, match="loads to a case that has no scale"):
        n.attach(request.model, request, replace(result, studies=(replace(kept, scope_from_a=stray),)))


def test_only_a_scale_search_has_a_search() -> None:
    request, result = capacity()
    with pytest.raises(ValueError, match="did not search"):
        n.attach(request.model, request, result).studies[0].search(0)


def test_an_unfinished_search_fails_with_kind_search_and_names_the_ways_out() -> None:
    request, result = scale_result()
    (study,) = result.studies
    assert study.evidence is not None
    failure = n.ForwardingFailure("search", "maximum scale was not established")
    unfinished = replace(
        study,
        status=("search", "ok"),
        scale=(None, 1),
        evidence=(None, study.evidence[1]),
        case_outputs=n.CaseOutputs(2, failures={0: failure}),
    )
    with pytest.raises(n.BoundRefused) as refused:
        project(request, replace(result, studies=(unfinished,)))
    (issue,) = refused.value.refusals
    assert issue.message == (
        "question 'q', state (), study 'cut', case 0: maximum scale was not established; "
        "write up_to or a coarser resolution"
    )


def test_search_keeps_measured_below_resolution_and_checks_the_best() -> None:
    # On the grid of 1/16 up to 1, factor 1 reaches up_to. At 1/16 rate 4 asks the one unit 1/4 rounds up
    # to; the probe below resolution has rows, and it is not a feasible scale.
    request = _capacity_request({"type": "max_scale", "demands": "d", "resolution": 0.0625, "up_to": 1})
    history = (
        n.ScaleProbe(0, 1, "feasible", totals(4, 4)),
        n.ScaleProbe(1, Fraction(1, 16), "below_resolution", totals(1, 1)),
    )
    search = n.ScaleSearch("up_to", 0, history, (n.ProbeRows(1, (placement_row(1, 1),)),), bound=None)
    evidence = n.CaseEvidence((placement_row(4, 4),), totals(4, 4), search=search)
    supplied = replace(_bare(request, evidence, evidence), scale=(1, 1))
    doc = project(
        request, n.Result(request.token, Fraction(1), (supplied,), evidence=units(request, Fraction(1)))
    )
    assert case(doc)["probe_rows"][0]["rows"][0]["reference_request_units"] == 1
    bad = deepcopy(doc)
    case(bad)["best_probe"] = 1
    with pytest.raises(
        ValueError,
        match=re.escape("best_probe: its best probe is no feasible probe at its scale 1"),
    ):
        n.build_answers(bad)
    bad = deepcopy(doc)
    case(bad)["history"][1].update(scale=2, outcome="feasible", totals=case(bad)["totals"])
    with pytest.raises(ValueError, match="probe scale 2 fits above its scale 1"):
        n.build_answers(bad)
    bad = deepcopy(doc)
    case(bad)["totals"]["delivered_units"] = 3
    with pytest.raises(ValueError, match="totals: its best placement totals differ from those of probe 0"):
        n.build_answers(bad)


def test_dense_readings_validate_counts_shape_and_model_rows() -> None:
    _, request, result = static()
    ok = n.DenseReading(np.array([[3], [0]], dtype=np.int64), (0,))
    document = project(request, with_first(result, edge_reservations=ok))
    assert n.unfold_case(answer(document), 0, 0)["edge_reservations"] == {"A-B": {"A": 3, "B": 0}}
    for rows, values, message in (
        ((0,), [[1.75], [0]], "whole counts"),
        ((0, 0), [[3, 8], [0, 0]], "distinct"),
        ((0,), [[3, 8], [0, 0]], "shape"),
        ((0,), [[-1], [0]], "nonnegative"),
        ((-1,), [[1], [0]], "nonnegative integer"),
        ((999,), [[1], [0]], "out of range"),
    ):
        with pytest.raises(ValueError, match=message):
            reading = n.DenseReading(cast(NDArray[np.int64], np.array(values)), rows)
            project(request, with_first(result, edge_reservations=reading))


def test_detached_ranges_preserve_zero_positive_fraction_and_signed_delta() -> None:
    _, request, result = static()
    valid = project(
        request,
        with_first(result, edge_reservations=n.DenseReading(np.array([[0], [3]], dtype=np.int64), (0,))),
    )
    case(valid)["readings"]["delivery.delivery_delta_units"] = {"values": [-2]}
    assert n.build_answers(valid) == valid
    assert answer(valid)["units_report"]["precision"] == "1/1000"
    changes: tuple[Callable[[dict[str, Any]], None], ...] = (
        lambda d: case(d)["readings"]["case.edge_reservations"]["values"][0]["A-B"].update(A=-1),
        lambda d: case(d)["scopes"][0].update(delivered_units=-1),
        lambda d: answer(d)["units_report"].update(precision="-1/1000"),
    )
    for change in changes:
        bad = deepcopy(valid)
        change(bad)
        with pytest.raises(ValueError):
            n.build_answers(bad)


def test_detached_local_rosters_weights_occurrences_and_digests_are_checked() -> None:
    _, request, result = static()
    valid = project(request, result)
    bad = deepcopy(valid)
    answer(bad)["result"]["studies"][0]["registry"]["leaves"][0]["demand"] = "absent"
    with pytest.raises(ValueError, match="missing from its roster"):
        n.build_answers(bad)
    bad = deepcopy(valid)
    leaves = answer(bad)["result"]["studies"][0]["registry"]["leaves"]
    leaves.append(leaves[0])
    for row in answer(bad)["result"]["studies"][0]["cases"]:
        for field, column in row["readings"].items():
            if field.startswith(("leaf.", "delivery.")) and isinstance(column, dict) and "values" in column:
                values = cast(list[Any], column["values"])
                values.append(values[0])
    with pytest.raises(ValueError, match="duplicate delivery leaf"):
        n.build_answers(bad)
    bad = deepcopy(valid)
    for row in answer(bad)["result"]["studies"][0]["cases"]:
        row["chance"] = 0
        row["cause_weights"] = []
    with pytest.raises(ValueError, match="case weights must total one|case weights must total 1"):
        n.build_answers(bad)

    model = e1_model(drawn=True, task=True)
    time = n.ask(model, "loss")
    result_time = n.Result(time.token, Fraction(1), (n.TimeStudy(e1_rows(time)),))
    measured = n.project_answers(model, [n.attach(model, time, result_time)], versions=SIM)
    answer(measured)["result"]["studies"][0]["runs"].reverse()
    with pytest.raises(ValueError, match="control must precede"):
        n.build_answers(measured)


def test_a_replay_digest_check_is_checked() -> None:
    model, attached = _time()
    exported = n.project_answers(model, [attached], versions=SIM)
    records = answer(exported)["result"]["studies"][0]["records"]
    replay = n.ask(model, "after", results=n.build_results({"results": records}))
    replayed = n.project_answers(model, [n.attach(model, replay, netgraph_replay(replay))], versions=VERSIONS)
    case(replayed)["digest_check"]["recorded_view"] = "sha256:" + "0" * 64
    with pytest.raises(ValueError, match="verification contradicts"):
        n.build_answers(replayed)


def test_distributed_tunnel_plan_keeps_undefined_and_measured_zero_distinct() -> None:
    doc: dict[str, Any] = {
        "network": {"nodes": {"A": {}, "B": {}}, "links": {"ab": {"ends": ["A", "B"], "capacity": 10}}},
        "domains": {
            "net": {
                "nodes": "**",
                "forwarding": {"routing": "shortest_paths"},
                "meshes": {"m": {"demands": "d", "routing": "distributed_te", "count": 1}},
            }
        },
        "demands": {"d": {"source": "A", "destination": "B", "rate": 5}},
        "questions": {"q": {"type": "placement", "demands": "d"}},
    }
    request = n.ask(n.build_model(doc), "q")
    x = np.array([[5]], dtype=np.int64)
    z = np.zeros_like(x)
    study = n.ResultStudy(
        None,
        ("ok",),
        x,
        x,
        z,
        z,
        z,
        None,
        None,
        (5,),
        (5,),
        (0,),
        (None,),
        leaves=request.leaves,
        leaf_amounts=dict(offered=x, delivered=x, lost_path=z, lost_capacity=z, excused=z),
        state=0,
        evidence=(n.CaseEvidence((placement_row(5, 5),), totals(5, 5), ()),),
    )
    result = n.Result(request.token, Fraction(1), (study,), evidence=units(request, Fraction(1)))
    head = n.TunnelHead(node=0)
    plan = n.TunnelPlan(5, (n.PairPlan(head, 1, 5, 2, 1, 3),), 3, None, None, None, None)
    for penalty in (None, 0):
        scoped = replace(plan, headroom_penalty=penalty)
        options = n.CaseOutputs(1, plan={0: (n.OutputRow(0, 0, scoped),)})
        document = project(request, replace(result, studies=(replace(study, case_outputs=options),)))
        record = case(document)["readings"]["delivery.plan"]["values"][0]
        assert record["headroom_penalty"] is penalty
        assert record["pairs"] == [
            {
                "head": {"node": "A"},
                "tail": "B",
                "design_demand_units": 5,
                "tunnel_count": 2,
                "tunnels_up": 1,
                "bandwidth_units": 3,
            }
        ]
        assert record["total_planned_bandwidth_units"] is None
        assert record["max_lossless_offer_units"] is None
        record["headroom_penalty"] = -1
        with pytest.raises(ValueError, match=r"delivery\.plan/values/0/headroom_penalty"):
            n.build_answers(document)


def test_nonempty_controller_preserves_sending_ends_weights_and_source_weights() -> None:
    model, request, result = static()
    a, b = map(int, model.nodes.rows(["A", "B"]))
    ab, ac, bd = map(int, model.links.rows(["A-B", "A-C", "B-D"]))
    controller = (
        n.ControllerTable(
            "D",
            (
                n.ProgrammedRouter(
                    "A",
                    (
                        n.MemberWeight(n.DirectedEdge(ab, a), 2),
                        n.MemberWeight(n.DirectedEdge(ac, a), 1),
                    ),
                ),
            ),
            None,
        ),
        n.ControllerTable(
            "D",
            (n.ProgrammedRouter("B", (n.MemberWeight(n.DirectedEdge(bd, b), 3),)),),
            (n.SourceWeight("B", Fraction(1, 2), 3),),
        ),
    )
    assert result.evidence is not None
    supplied = replace(result, evidence=replace(result.evidence, controller=controller))
    assert answer(project(request, supplied))["result"]["controller"] == [
        {
            "destination": "D",
            "programmed": [
                {
                    "router": "A",
                    "members": [
                        {"edge": {"link": "A-B", "from": "A"}, "weight": 2},
                        {"edge": {"link": "A-C", "from": "A"}, "weight": 1},
                    ],
                }
            ],
            "source_weights": None,
        },
        {
            "destination": "D",
            "programmed": [
                {
                    "router": "B",
                    "members": [
                        {"edge": {"link": "B-D", "from": "B"}, "weight": 3},
                    ],
                }
            ],
            "source_weights": [{"source": "B", "nominal_physical": "1/2", "weight": 3}],
        },
    ]
