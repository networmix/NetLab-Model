"""Placement delay bounds read measurements, without reconstructing the paths."""

import json
from copy import deepcopy
from dataclasses import replace
from fractions import Fraction as F
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml
from test_answers_contract import run
from test_answers_document import VERSIONS, placement_row, totals, units
from test_ask_base import gated, result

import netlab_model as n

EXAMPLE = Path(__file__).parent / "data/delay-bound.yaml"


def snapshot(
    request: n.Request,
    offered: list[tuple[int, ...]],
    delivered: list[tuple[int, ...]],
    counts: tuple[tuple[int | tuple[int, int] | n.DelayRefusal, ...] | None, ...] | None,
    *,
    excused: list[tuple[int, ...]] | None = None,
    failed: dict[int, n.ForwardingFailure] | None = None,
    histogram: dict[int, tuple[n.OutputRow[n.DeliveredByPathDelay], ...]] | None = None,
) -> n.Result[n.ResultStudy]:
    plan = request.studies[0]
    o, d = (np.array(rows, dtype=object) for rows in (offered, delivered))
    e = np.array(excused, dtype=object) if excused is not None else np.zeros_like(o)
    zero = np.zeros_like(o)
    rates = tuple(int(rate) for rate in request.demands.rate.values())
    columns = [leaf.demand for leaf in request.leaves]
    assert len(set(columns)) == len(rates) == len(columns)

    def row(offer: int, delivered: int, excused: int) -> n.RowEvidence:
        reference = offer + excused
        return replace(
            placement_row(offer, delivered),
            reference_request_units=reference,
            reference_shortfall_units=reference - delivered,
        )

    evidence = tuple(
        None
        if failed and i in failed
        else n.CaseEvidence(
            tuple(row(offers[j], sent[j], int(e[i, j])) for j in columns),
            totals(sum(offers), sum(sent)),
            n.OutputUnavailable("scope"),
        )
        for i, (offers, sent) in enumerate(zip(offered, delivered, strict=True))
    )
    amounts = dict(offered=o, delivered=d, lost_capacity=o - d, lost_path=zero, excused=e)
    study = n.ResultStudy(
        plan.name,
        tuple("failed" if failed and i in failed else "ok" for i in range(len(o))),
        o,
        d,
        o - d,
        zero,
        e,
        None,
        None,
        rates,
        rates,
        (0,) * len(rates),
        (None,) * len(rates),
        state=plan.state,
        kind=plan.kind,
        leaves=request.leaves,
        evidence=evidence,
        leaf_amounts={name: grid[:, columns] for name, grid in amounts.items()},
        delay_within=counts,
        case_outputs=n.CaseOutputs(
            len(o),
            failures={i: failure for i, failure in (failed or {}).items()},
            delay_distribution={i: bins for i, bins in (histogram or {}).items()},
        ),
    )
    return n.Result(request.token, F(1), (study,), evidence=units(request, F(1)))


def histogram(*bins: tuple[int | F, int], position: int = 0) -> n.OutputRow[n.DeliveredByPathDelay]:
    return n.OutputRow(position, 0, n.DeliveredByPathDelay(tuple(n.PathDelayBin(*entry) for entry in bins)))


def verdict(answer: n.Answer[n.Study]) -> list[tuple[int, str, int | None, object, int | F]]:
    return [(v.case, v.bound, v.key, v.value, v.limit) for v in answer.violating]


def example(request: n.Request) -> n.Result[n.ResultStudy]:
    return snapshot(
        request,
        [(80,)] * 8,
        [(d,) for d in (80, 80, 80, 0, 80, 80, 80, 80)],
        tuple((w,) for w in (80, 80, 80, 0, 80, 40, 0, 80)),
        histogram={
            0: (histogram((F(13, 2), 80)),),
            1: (histogram((F(13, 2), 80)),),
            2: (histogram((F(34, 5), 80)),),
            3: (histogram(),),
            4: (histogram((F(13, 2), 80)),),
            5: (histogram((F(34, 5), 40), (F(25, 2), 40)),),
            6: (histogram((F(25, 2), 80)),),
            7: (histogram((F(13, 2), 80)),),
        },
    )


def test_ny_chi_summary_and_ordinary_document(tmp_path: Path) -> None:
    model = n.read_model(EXAMPLE)
    request = n.ask(model, "ny-chi-10ms")
    assert request.delay_bounds == (n.DemandBound(0, 10, (0,)),)
    assert request.delay_percentile == 95 and request.network.units.time == "ms"
    assert request.studies[0].cases.chances == tuple(
        F(w, 125000) for w in (117649, 2401, 49, 1, 49, 2401, 49, 2401)
    )
    answer = n.attach(model, request, example(request))
    assert answer.verdict == "violated"
    assert verdict(answer) == [
        (i, "max_delay", 0, value, F(1, 20)) for i, value in ((3, 1), (5, F(1, 2)), (6, 1))
    ]
    (study,) = answer.studies
    assert [study.delay_within(i) for i in range(8)] == [
        (n.DelayWithin(0, 10, w, d, 80),)
        for w, d in ((80, 80), (80, 80), (80, 80), (0, 0), (80, 80), (40, 80), (0, 80), (80, 80))
    ]
    doc = n.project_answers(model, [answer], versions=VERSIONS)
    row = doc["answers"][0]
    assert row["verdict"] == "violated"
    assert [(v["case"], v["value"], v["limit"]) for v in row["violations"]] == [
        (3, 1, "1/20"),
        (5, "1/2", "1/20"),
        (6, 1, "1/20"),
    ]
    view = row["result"]
    assert view["delay_bounds"] == [{"key": 0, "limit": 10, "demands": ["ny-chi"]}]
    assert view["time_unit"] == "ms" and view["delay_percentile"] == 95
    with pytest.raises(ValueError, match="time_unit: must be 'ms'"):
        other = {**row, "result": {**view, "time_unit": "s"}}
        n.build_answers({**doc, "answers": [other]}, model=model)
    case = n.unfold_case(row, 0, 5)
    assert case["delay_within"] == [{"key": 0, "within": 40, "delivered": 80, "offered": 80}]
    assert case["rows"][0]["delay_distribution"] == {
        "kind": "delivered_by_path_delay",
        "bins": [{"delay": "34/5", "delivered_units": 40}, {"delay": "25/2", "delivered_units": 40}],
    }
    path = tmp_path / "answer.json"
    path.write_text(json.dumps(doc))
    assert n.read_answers(path) == doc
    view["studies"][0]["cases"][5]["readings"]["case.delay_within"] = "control"
    with pytest.raises(ValueError, match="delay counts disagree with the bins"):
        n.build_answers(doc)


def simple(**fields: object) -> dict[str, Any]:
    return {
        "units": {"resolution": 1},
        "network": {
            "nodes": {"a": {}, "b": {}},
            "links": {"ab": {"ends": ["a", "b"], "delay": 10, "capacity": 100}},
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "a", "destination": "b", "rate": 100}},
        "questions": {"q": {"type": "placement", "demands": "d", **fields}},
    }


@pytest.mark.parametrize(
    ("offered", "delivered", "within", "percentile", "share", "break_value"),
    [
        (100, 94, 94, 95, F(47, 50), F(3, 50)),
        (100, 95, 95, 95, F(19, 20), None),
        (100, 99, 99, None, F(99, 100), F(1, 100)),
        (80, 80, 76, 95, F(19, 20), None),
        (0, 0, 0, 95, None, None),
        (100, 100, 95, 95.01, F(19, 20), F(1, 20)),
    ],
)
def test_offered_volume_includes_loss_and_excludes_excuse(
    offered: int,
    delivered: int,
    within: int,
    percentile: int | float | None,
    share: F | None,
    break_value: F | None,
) -> None:
    model = n.build_model(
        simple(max_delay=10, **({} if percentile is None else {"delay_percentile": percentile}))
    )
    request = n.ask(model, "q")
    supplied = snapshot(request, [(offered,)], [(delivered,)], ((within,),), excused=[(100 - offered,)])
    answer = n.attach(model, request, supplied)
    groups = answer.studies[0].delay_within(0)
    assert groups is not None
    (group,) = groups
    assert isinstance(group, n.DelayWithin)
    assert group == n.DelayWithin(None, 10, within, delivered, offered) and group.share == share
    limit = 1 - F(str(percentile if percentile is not None else 100)) / 100
    assert request.delay_percentile == 100 * (1 - limit)
    assert answer.verdict == ("held" if break_value is None else "violated")
    assert verdict(answer) == ([] if break_value is None else [(0, "max_delay", None, break_value, limit)])


@pytest.mark.parametrize(
    ("z_priority", "names", "a_position"),
    [(1, ("z", "a"), 1), (2, ("a", "z"), 0)],
    ids=["reordered", "unchanged"],
)
def test_named_bound_follows_final_demand_order(
    z_priority: int, names: tuple[str, str], a_position: int
) -> None:
    doc = simple(max_delay=[{"demands": "a", "limit": 2}], demands="**")
    doc["units"]["time"] = "ms"
    doc["network"] = {
        "nodes": {name: {} for name in ("S", "A", "Z")},
        "links": {
            "sa": {"ends": ["S", "A"], "capacity": 10, "delay": 9},
            "sz": {"ends": ["S", "Z"], "capacity": 10, "delay": 1},
        },
    }
    doc["demands"] = {
        "a": {"source": "S", "destination": "A", "rate": 7, "priority": 2},
        "z": {"source": "S", "destination": "Z", "rate": 3, "priority": z_priority},
    }
    model = n.build_model(doc)
    request = n.ask(model, "q")
    assert tuple(model.demands.address(request.demands.rows)) == names
    assert request.delay_bounds == (n.DemandBound(0, 2, (a_position,)),)

    deliveries = {"a": (9, 7), "z": (1, 3)}
    amounts = [tuple(deliveries[name][1] for name in names)]
    bins = {0: tuple(histogram(deliveries[name], position=i) for i, name in enumerate(names))}
    supplied = snapshot(request, amounts, amounts, ((0,),), histogram=bins)
    answer = n.attach(model, request, supplied)
    assert answer.studies[0].delay_within(0) == (n.DelayWithin(0, 2, 0, 7, 7),)
    assert answer.verdict == "violated"
    assert verdict(answer) == [(0, "max_delay", 0, 1, 0)]
    row = n.project_answers(model, [answer], versions=VERSIONS)["answers"][0]
    assert row["verdict"] == "violated"
    result_view = row["result"]
    assert result_view["delay_bounds"] == [{"key": 0, "limit": 2, "demands": ["a"]}]
    assert n.unfold_case(row, 0, 0)["delay_within"] == [{"key": 0, "within": 0, "delivered": 7, "offered": 7}]
    with pytest.raises(ValueError, match="delay_within disagrees with the delay bins for group 0"):
        n.attach(model, request, snapshot(request, amounts, amounts, ((3,),), histogram=bins))


def test_overlapping_groups_follow_address_order_through_request_and_document() -> None:
    doc = simple(
        max_delay=[{"demands": "gold", "limit": 10}, {"demands": "gold/ny-chi", "limit": 13}],
        delay_percentile=95,
    )
    doc["demands"] = {
        "gold": {
            "demands": {
                "ny-chi": {"source": "a", "destination": "b", "rate": 80, "priority": 2},
                "ny-cle": {"source": "a", "destination": "b", "rate": 10, "priority": 1},
            }
        }
    }
    doc["questions"]["q"]["demands"] = "gold"
    other = deepcopy(doc["questions"]["q"])
    other["max_delay"] = doc["questions"]["q"]["max_delay"][::-1]
    doc["questions"]["other"] = other
    model = n.build_model(doc)
    request = n.ask(model, "q")
    assert tuple(model.demands.address(request.demands.rows)) == ("gold/ny-cle", "gold/ny-chi")
    groups = (n.DemandBound(0, 10, (0, 1)), n.DemandBound(1, 13, (1,)))
    assert request.delay_bounds == groups
    assert n.ask(n.build_model(yaml.safe_load(n.write_model(model))), "q").delay_bounds == groups
    assert n.ask(model, "other").delay_bounds == (
        n.DemandBound(0, 13, (1,)),
        n.DemandBound(1, 10, (0, 1)),
    )
    bins = {
        0: (
            histogram((F(93, 10), 5), (15, 5)),
            histogram((F(34, 5), 40), (F(25, 2), 40), position=1),
        )
    }
    answer = n.attach(model, request, snapshot(request, [(10, 80)], [(10, 80)], ((45, 80),), histogram=bins))
    assert answer.studies[0].delay_within(0) == (
        n.DelayWithin(0, 10, 45, 90, 90),
        n.DelayWithin(1, 13, 80, 80, 80),
    )
    assert verdict(answer) == [(0, "max_delay", 0, F(1, 2), F(1, 20))]
    doc = n.project_answers(model, [answer], versions=VERSIONS)
    view = doc["answers"][0]["result"]
    assert view["delay_bounds"] == [
        {"key": 0, "limit": 10, "demands": ["gold/ny-cle", "gold/ny-chi"]},
        {"key": 1, "limit": 13, "demands": ["gold/ny-chi"]},
    ]
    case = n.unfold_case(doc["answers"][0], 0, 0)
    assert case["delay_within"] == [
        {"key": 0, "within": 45, "delivered": 90, "offered": 90},
        {"key": 1, "within": 80, "delivered": 80, "offered": 80},
    ]
    view["studies"][0]["cases"][0]["readings"]["case.delay_within"]["values"][0].reverse()
    with pytest.raises(ValueError, match="delay readings must be in bound group order"):
        n.build_answers(doc)


def test_a_wider_limit_has_no_fewer_units_in_time() -> None:
    limits = [{"demands": "d", "limit": 13}, {"demands": "/d", "limit": 10}]
    model = n.build_model(simple(max_delay=limits, delay_percentile=95))
    request = n.ask(model, "q")

    def attached(wider: int | tuple[int, int], tighter: int | tuple[int, int]) -> n.Answer[n.Study]:
        return n.attach(model, request, snapshot(request, [(100,)], [(100,)], ((wider, tighter),)))

    for wider, tighter in ((96, 96), ((96, 98), (95, 97)), ((95, 96), (96, 97))):
        answer = attached(wider, tighter)
        document = n.project_answers(model, [answer], versions=VERSIONS)
        assert n.build_answers(document, model=model) == document
    for wider in (90, (89, 90)):
        with pytest.raises(ValueError, match="fewer units are within 13 than within a tighter limit"):
            attached(wider, (96, 97))
    counts = document["answers"][0]["result"]["studies"][0]["cases"][0]["readings"]["case.delay_within"]
    counts["values"][0][0]["within"] = [89, 90]
    with pytest.raises(ValueError, match="fewer units are within 13 than within a tighter limit"):
        n.build_answers(document)


def test_refused_or_missing_case_has_no_verdict_only_when_judged(tmp_path: Path) -> None:
    doc = simple(max_delay=10, failures="cut")
    doc["failures"] = {"cut": {"links": "ab", "probability": 0.5}}
    path = tmp_path / "model.yaml"
    path.write_text(yaml.safe_dump(doc))
    model = n.read_model(path)
    request = n.ask(model, "q")
    refused = n.DelayRefusal("ambiguous", 0, "both 40 and 50 fit")
    amounts = [(100,)] * 2
    for supplies, failure, diagnostic in (
        (((100,), (refused,)), {}, ", demand 'd': ambiguous: both 40 and 50 fit"),
        (
            ((100,), (n.DelayRefusal("not-covered", 0, "no path records"),)),
            {},
            ", demand 'd': not-covered: no path records",
        ),
        (
            ((100,), None),
            {1: n.ForwardingFailure("reaction", "run did not converge")},
            ": run did not converge",
        ),
    ):
        with pytest.raises(n.BoundRefused) as exc:
            measured_counts = [(100,), (0,)] if failure else amounts
            n.attach(
                model, request, snapshot(request, measured_counts, measured_counts, supplies, failed=failure)
            )
        (issue,) = exc.value.refusals
        assert issue.rule == "engine-refused" and issue.places
        assert issue.message == "question 'q', state (), study 'cut', case 1" + diagnostic
        assert exc.value.cases == ((0, 1),)
        assert exc.value.studies[0].delay_within(1) == supplies[1]

    # The usual exact planner prunes zero-probability outcomes. Keep this cut
    # on the request axis with zero weight to exercise the attachment rule itself.
    (planned,) = request.studies
    cases = replace(planned.cases, chances=(F(1), F(0)), cause_weights=((((), F(1)),), ()))
    request = replace(request, studies=(replace(planned, cases=cases),))
    for entry in ((refused,), None, (0,)):
        answer = n.attach(model, request, snapshot(request, amounts, amounts, ((100,), entry)))
        assert answer.verdict == "held" and answer.violating == ()
        assert answer.studies[0].delay_within(1) == (
            (n.DelayWithin(None, 10, 0, 100, 100),) if entry == (0,) else entry
        )
        saved = n.project_answers(model, [answer], versions=VERSIONS)
        measured = n.unfold_case(saved["answers"][0], 0, 1)
        if entry == (refused,):
            assert measured["delay_within"] == [
                {"kind": "ambiguous", "demand": 0, "message": "both 40 and 50 fit"}
            ]
        elif entry is None:
            assert "delay_within" not in measured


@pytest.mark.parametrize(
    ("fields", "rule"),
    [
        ({"max_delay": -1}, "range"),
        ({"max_delay": [{"demands": "d", "limit": -0.5}]}, "range"),
        ({"max_delay": 1, "delay_percentile": 0}, "range"),
        ({"max_delay": 1, "delay_percentile": 100.01}, "range"),
        ({"delay_percentile": 95}, "presence"),
        ({"max_delay": [{"demands": "none", "limit": 1}]}, "name-does-not-resolve"),
        ({"type": "max_scale", "max_delay": 1}, "rule-refused"),
        ({"type": "loss_over_time", "max_delay": 1, "horizon": 1}, "rule-refused"),
    ],
)
def test_language_refusals(fields: dict[str, object], rule: str) -> None:
    with pytest.raises(n.Refused) as exc:
        n.build_model(simple(**fields))
    assert any(issue.rule == rule for issue in exc.value.refusals)


def test_rule_can_set_exact_bound_and_percentile() -> None:
    doc = simple()
    doc["rules"] = [
        {"questions": "q", "set": {"max_delay": [{"demands": "d", "limit": 0.3}], "delay_percentile": 0.01}}
    ]
    request = n.ask(n.build_model(doc), "q")
    assert request.delay_bounds == (n.DemandBound(0, F(3, 10), (0,)),)
    assert request.delay_percentile == F(1, 100)


@pytest.mark.parametrize("delay_limit", [0, 10])
def test_bounded_request_checks_every_forwarding_direction_before_engine(delay_limit: int) -> None:
    doc = simple(max_delay=delay_limit)
    doc["network"]["nodes"].update(c={}, d={})
    doc["network"]["links"]["unused"] = {"ends": ["c", "d"], "capacity": 100}
    doc["questions"]["unbounded"] = {"type": "placement", "demands": "d"}
    model = n.build_model(doc)
    assert n.ask(model, "unbounded").delay_bounds == ()
    with pytest.raises(n.Refused) as exc:
        n.ask(model, "q")
    assert [(issue.rule, issue.elements) for issue in exc.value.refusals] == [
        ("missing-fact", ("unused (c, d)", sender)) for sender in ("c", "d")
    ]


def test_delay_bins_give_an_exact_count_and_no_bounds() -> None:
    model = n.build_model(simple(max_delay=10, delay_percentile=50))
    request = n.ask(model, "q")
    supplied = snapshot(
        request, [(100,)], [(90,)], (((79, 80),),), histogram={0: (histogram((10, 80), (11, 10)),)}
    )
    with pytest.raises(ValueError, match="disagrees with the delay bins"):
        n.attach(model, request, supplied)


def test_attach_checks_counts_histograms_and_group_axes() -> None:
    model = n.build_model(simple(max_delay=10))
    request = n.ask(model, "q")
    good = snapshot(request, [(100,)], [(90,)], ((80,),), histogram={0: (histogram((10, 80), (11, 10)),)})
    (base,) = good.studies
    assert verdict(n.attach(model, request, good)) == [(0, "max_delay", None, F(1, 5), 0)]
    for counts, message in (
        (None, "requires delay_within"),
        ((), "case and bound axes"),
        (((80, 90),), "match the bound groups"),
        (((91,),), "0 <= within <= delivered <= offered"),
        (((-1,),), "nonnegative integer"),
        (((True,),), "nonnegative integer"),
        (((F(3, 2),),), "nonnegative integer"),
        (((79,),), "disagrees with the delay bins"),
        (((n.DelayRefusal("not-covered", 1, "no data"),),), "invalid delay refusal"),
        (((n.DelayRefusal("not-covered", 0, "no data"),),), "contradicts a bound refusal"),
    ):
        with pytest.raises(ValueError, match=message):
            n.attach(model, request, replace(good, studies=(replace(base, delay_within=counts),)))  # type: ignore[arg-type]
    for bins, message in (
        ((histogram((10, 79), (11, 10)),), "sum to the leaf"),
        ((histogram((10, 80), (10, 10)),), "distinct and ascending"),
        ((histogram((10, 80), (11, 0), (12, 10)),), "a delay bin must deliver units"),
        ((histogram((-1, 90)),), "nonnegative"),
        ((), "name each delivery leaf once"),
        ((histogram((10, 90), position=1),), "name each delivery leaf once"),
        ((histogram((10, 90)), histogram((10, 90))), "name each delivery leaf once"),
    ):
        bad = replace(base, case_outputs=n.CaseOutputs(1, delay_distribution={0: bins}))
        with pytest.raises(ValueError, match=message):
            n.attach(model, request, replace(good, studies=(bad,)))
    # An unsealed document checks arithmetic, not authenticity.
    supplied = replace(good, studies=(replace(base, case_outputs=None),))
    doc = n.project_answers(model, [n.attach(model, request, supplied)], versions=VERSIONS)
    case = doc["answers"][0]["result"]["studies"][0]["cases"][0]
    measure = case["readings"]["case.delay_within"]["values"][0][0]
    measure["within"] = 79
    with pytest.raises(ValueError, match="delay violations disagree with the measured delay counts"):
        n.build_answers(doc)
    measure["within"] = 80
    measure["delivered"] = 88
    with pytest.raises(ValueError, match="delivered units disagree with the demands"):
        n.build_answers(doc)


def test_recorded_table_answers_keep_counts_and_optional_bins() -> None:
    doc = simple(max_delay=10, delay_percentile=95, forwarding={"table": "recorded"})
    model = n.build_model(doc)
    recorded = n.build_results(
        {
            "results": {
                "recorded": {
                    "model": {"digest": n.view_digest(model)},
                    "case": {},
                    "forwarding": [
                        {"node": "a", "domain": "net", "destination": "b", "next_hops": [{"link": "ab"}]},
                        {"node": "b", "domain": "net", "destination": "b", "action": "receive"},
                    ],
                }
            }
        }
    )
    request = n.ask(model, "q", results=recorded)
    supplied = result(request, [100], rate=100)
    (raw,) = supplied.studies
    zero = np.zeros((1, 1), dtype=np.int64)
    outputs = n.CaseOutputs(1, delay_distribution={0: (histogram((10, 90), (12, 10)),)})
    study = replace(
        raw,
        delay_within=((90,),),
        case_outputs=outputs,
        from_a=np.full((1, 1), 100, dtype=np.int64),
        from_b=zero,
        scope_from_a=np.full((1, 1, 1), 100, dtype=np.int64),
        scope_from_b=zero[:, None, :],
        load_scopes=(("domain", "net"),),
    )
    answer = n.attach(model, request, replace(supplied, studies=(study,)))
    assert verdict(answer) == [(0, "max_delay", None, F(1, 10), F(1, 20))]
    saved = n.project_answers(model, [answer], versions=VERSIONS)
    projected = saved["answers"][0]["result"]
    assert projected["kind"] == "replay"
    case = projected["studies"][0]["cases"][0]
    assert case["delay_within"] == [{"key": None, "within": 90, "delivered": 100, "offered": 100}]
    assert case["pairs"][0]["delay_distribution"]["bins"] == [
        {"delay": 10, "delivered_units": 90},
        {"delay": 12, "delivered_units": 10},
    ]


def test_delay_gate_rejects_counts_inconsistent_with_its_share_key_and_percentile() -> None:
    from test_answers_accounting import scheduled_row
    from test_answers_contract import time_document

    def delays(doc: dict[str, Any]) -> None:
        del doc["questions"]["operating"]["questions"]["g"]["max_loss"]
        for link in doc["network"]["links"].values():
            link["delay"] = 5

    model, time = gated(
        {
            "max_delay": [{"demands": "d", "limit": 13}, {"demands": "/d", "limit": 10}],
            "delay_percentile": 95,
        },
        delays,
    )
    request = n.ask(model, "operating/g", base=n.TimeCaseResolver(model).resolve(()))
    supplied = result(request, [10], rate=10)
    answer = n.attach(
        model, request, replace(supplied, studies=(replace(supplied.studies[0], delay_within=((10, 9),)),))
    )
    check = n.gate_violations(answer)
    assert check["violations"] == [
        {
            "state": [],
            "study": None,
            "case": 0,
            "bound": "max_delay",
            "key": 1,
            "value": "1/10",
            "limit": "1/20",
            "within": 9,
            "delivered": 10,
            "offered": 10,
        }
    ]
    bounds = replace(supplied, studies=(replace(supplied.studies[0], delay_within=((10, (7, 9)),)),))
    (between,) = n.gate_violations(n.attach(model, request, bounds))["violations"]
    assert (between["value"], between.get("within")) == (["1/10", "3/10"], [7, 9])
    row = scheduled_row(time, 5)
    check["at"] = 0
    row["events"][-1]["reason"] = n.gate_reason((check,))
    saved = run(time_document(time, row))
    assert saved["events"][-1]["reason"]["checks"] == [check]
    for field, value, message in (
        ("within", 8, "violation contradicts the gate delay counts"),
        ("delivered", 8, "0 <= within <= delivered <= offered"),
        ("key", 2, "has no max_delay at this place"),
        ("limit", "1/40", "limit differs from the gate question's bound"),
    ):
        bad = deepcopy(row)
        bad["events"][-1]["reason"]["checks"][0]["violations"][0][field] = value
        with pytest.raises(ValueError, match=message):
            time_document(time, bad)


def between(percentile: int, within: Any = (96, 97)) -> tuple[n.Request, n.Result[n.ResultStudy]]:
    """98 offered units, of which the solver proves only that 96 or 97 arrive in time."""
    doc = simple(max_delay=10, delay_percentile=percentile)
    doc["demands"]["d"]["rate"] = 98
    model = n.build_model(doc)
    request = n.ask(model, "q")
    return request, snapshot(request, [(98,)], [(98,)], ((within,),))


@pytest.mark.parametrize(
    ("percentile", "value"), [(95, None), (97, None), (99, (F(1, 98), F(1, 49))), (100, (F(1, 98), F(1, 49)))]
)
def test_bounds_of_the_units_in_time_decide_a_limit_that_they_do_not_straddle(
    percentile: int, value: tuple[F, F] | None
) -> None:
    request, supplied = between(percentile)
    answer = n.attach(request.model, request, supplied)
    assert answer.studies[0].delay_within(0) == (n.DelayWithin(None, 10, (96, 97), 98, 98),)
    groups = answer.studies[0].delay_within(0)
    assert groups is not None
    (group,) = groups
    assert isinstance(group, n.DelayWithin) and group.share == (F(48, 49), F(97, 98))
    limit = 1 - F(percentile, 100)
    assert answer.verdict == ("held" if value is None else "violated")
    assert verdict(answer) == ([] if value is None else [(0, "max_delay", None, value, limit)])
    doc = n.project_answers(request.model, [answer], versions=VERSIONS)
    row = doc["answers"][0]
    case = n.unfold_case(row, 0, 0)
    assert case["delay_within"] == [{"key": None, "within": [96, 97], "delivered": 98, "offered": 98}]
    assert [entry["value"] for entry in row["violations"]] == ([] if value is None else [["1/98", "1/49"]])
    assert n.build_answers(doc) == n.build_answers(doc, model=request.model) == doc


def test_bounds_on_both_sides_of_the_limit_judge_no_case() -> None:
    request, supplied = between(98)
    with pytest.raises(
        ValueError, match="leave the limit undecided; give a DelayRefusal of kind 'ambiguous'"
    ):
        n.attach(request.model, request, supplied)
    refusal = n.DelayRefusal("ambiguous", 0, "96 or 97 of 98 units arrive in time")
    study = replace(supplied.studies[0], delay_within=((refusal,),))
    with pytest.raises(n.BoundRefused, match="96 or 97 of 98 units"):
        n.attach(request.model, request, replace(supplied, studies=(study,)))


@pytest.mark.parametrize(
    ("within", "message"),
    [
        ((96, 96), "two counts in ascending order"),
        ((97, 96), "two counts in ascending order"),
        ((96,), "two counts in ascending order"),
        ((95, 96, 97), "two counts in ascending order"),
        ((96, 99), "0 <= within <= delivered <= offered"),
        ((-1, 97), "nonnegative integer"),
        ((96, True), "nonnegative integer"),
    ],
)
def test_wrong_bounds_of_the_units_in_time_are_refused(within: Any, message: str) -> None:
    request, supplied = between(95, within)
    with pytest.raises(ValueError, match=message):
        n.attach(request.model, request, supplied)


def test_a_document_with_wrong_bounds_is_refused() -> None:
    request, supplied = between(99)
    doc = n.project_answers(request.model, [n.attach(request.model, request, supplied)], versions=VERSIONS)
    for within, value, message in (
        ([95, 97], ["1/98", "1/49"], "delay violations disagree with the measured delay counts"),
        ([96, 97], "1/49", "delay violations disagree with the measured delay counts"),
        ([97, 96], ["1/98", "1/49"], "two counts in ascending order"),
        ([96, 97], ["1/49", "1/98"], "the bounds of a value need ascending order"),
        ([96, 98], [0, "1/49"], "leave the limit of a judged case undecided"),
        ([96], ["1/98", "1/49"], "within"),
    ):
        bad = deepcopy(doc)
        row = bad["answers"][0]
        row["result"]["studies"][0]["cases"][0]["readings"]["case.delay_within"]["values"][0][0]["within"] = (
            within
        )
        row["violations"][0]["value"] = value
        with pytest.raises(ValueError, match=message):
            n.build_answers(bad)


def test_zero_weight_base_is_judged_in_exact_and_drawn_studies() -> None:
    for draw in (False, True):
        doc = simple(max_delay=10, failures="cut", **({"iterations": 4, "seed": 1} if draw else {}))
        doc["failures"] = {"cut": {"links": "ab", "probability": 1}}
        model = n.build_model(doc)
        request = n.ask(model, "q")
        cases = request.studies[0].cases
        assert (cases.occurrences if draw else cases.chances) == ((0, 4) if draw else (0, 1))
        answer = n.attach(
            model, request, snapshot(request, [(100,), (100,)], [(100,), (100,)], ((99,), (100,)))
        )
        assert verdict(answer) == [(0, "max_delay", None, F(1, 100), 0)]


def test_delay_bins_cover_expansions_and_keep_wide_counts_at_non_unit_quantum() -> None:
    from test_leaf_results import _solution  # pyright: ignore[reportPrivateUsage]

    amount = 2**62
    doc = simple(max_delay=10, delay_percentile=51)
    doc["network"]["nodes"]["c"] = {}
    doc["network"]["links"]["ac"] = {"ends": ["a", "c"], "delay": 12, "capacity": amount}
    doc["demands"]["d"].update(destination=["b", "c"], mode="pairwise", rate=amount)
    # An automatic resolution, so the solver may answer at q = 1/2.
    del doc["units"]
    model = n.build_model(doc)
    request = n.ask(model, "q")
    supplied = _solution(request.leaves, [amount, amount], [2 * amount])
    delivered = np.int64(amount)
    bins = [n.PathDelayBin(10, delivered)]  # type: ignore[arg-type]
    outputs = n.CaseOutputs(
        1,
        delay_distribution={
            0: (
                n.OutputRow(0, 0, n.DeliveredByPathDelay(bins)),  # type: ignore[arg-type]
                n.OutputRow(0, 1, n.DeliveredByPathDelay((n.PathDelayBin(12, amount),))),
            )
        },
    )
    counts = [[amount]]
    raw = replace(
        supplied,
        declared=(amount,),
        resolved=(amount,),
        delay_within=counts,
        case_outputs=outputs,  # type: ignore[arg-type]
    )
    answer = n.attach(model, request, n.Result(request.token, F(1, 2), (raw,)))
    counts[0][0] = 0
    bins.clear()
    (study,) = answer.studies
    assert study.delay_within(0) == (n.DelayWithin(None, 10, amount, 2 * amount, 2 * amount),)
    assert study.output("delay_distribution", 0) == (
        n.OutputRow(0, 0, n.DeliveredByPathDelay((n.PathDelayBin(10, amount),))),
        n.OutputRow(0, 1, n.DeliveredByPathDelay((n.PathDelayBin(12, amount),))),
    )
    assert verdict(answer) == [(0, "max_delay", None, F(1, 2), F(49, 100))]


def test_histogram_can_be_kept_without_a_bound() -> None:
    model = n.build_model(simple())
    request = n.ask(model, "q")
    supplied = snapshot(request, [(100,)], [(100,)], None, histogram={0: (histogram((10, 100)),)})
    (study,) = supplied.studies
    answer = n.attach(model, request, supplied)
    assert answer.verdict is None and answer.violating == () and answer.studies[0].delay_within(0) is None
    doc = n.project_answers(model, [answer], versions=VERSIONS)
    view = doc["answers"][0]["result"]
    assert view["time_unit"] == "s" and "delay_bounds" not in view and "delay_percentile" not in view
    assert "delay_within" not in view["studies"][0]["cases"][0]
    with pytest.raises(ValueError, match="case and bound axes"):
        n.attach(model, request, replace(supplied, studies=(replace(study, delay_within=((100,),)),)))


def test_delay_violation_after_loss_and_utilization_in_same_case() -> None:
    model = n.build_model(simple(max_delay=10, delay_percentile=90, max_loss=0, max_utilization=0.8))
    request = n.ask(model, "q")
    supplied = snapshot(request, [(100,)], [(85,)], ((75,),))
    (base,) = supplied.studies
    edge = (int(request.network.link_rows[0]), int(request.network.a[0]))
    study = replace(base, fullest=(n.Fullest(edge, 85, 100, 0),))
    measured = n.attach(model, request, replace(supplied, studies=(study,)))
    assert verdict(measured) == [
        (0, "max_loss", None, 15, 0),
        (0, "max_utilization", None, F(17, 20), F(4, 5)),
        (0, "max_delay", None, F(1, 4), F(1, 10)),
    ]


def test_delay_groups_and_answers_do_not_read_rule_order() -> None:
    doc = simple()
    doc["demands"] = {"voice": {"count": 10, "source": "a", "destination": "b", "rate": 100}}
    two, ten = "voice[2]", "voice[10]"
    doc["questions"]["q"]["demands"] = [two, ten]
    limits = [{"demands": two, "limit": 10}, {"demands": ten, "limit": 15}]
    rules: list[dict[str, object]] = [
        {"questions": "q", "set": {"max_delay": limits}},
        {"questions": "q", "set": {"delay_percentile": 95}},
    ]
    first = n.build_model(doc | {"rules": rules})
    second = n.build_model(doc | {"rules": rules[::-1]})
    assert first == second
    documents: list[dict[str, Any]] = []
    for model in (first, second):
        request = n.ask(model, "q")
        assert request.delay_bounds == (n.DemandBound(0, 10, (0,)), n.DemandBound(1, 15, (1,)))
        answer = n.attach(model, request, snapshot(request, [(100, 100)], [(100, 100)], ((80, 90),)))
        assert answer.verdict == "violated"
        assert answer.studies[0].delay_within(0) == (
            n.DelayWithin(0, 10, 80, 100, 100),
            n.DelayWithin(1, 15, 90, 100, 100),
        )
        assert verdict(answer) == [
            (0, "max_delay", 0, F(1, 5), F(1, 20)),
            (0, "max_delay", 1, F(1, 10), F(1, 20)),
        ]
        documents.append(n.project_answers(model, [answer], versions=VERSIONS))
    assert documents[0] == documents[1]


def test_held_delay_document_needs_judged_counts_and_the_whole_scalar_roster() -> None:
    doc = simple(max_delay=10, delay_percentile=95)
    doc["network"]["nodes"]["c"] = {}
    doc["network"]["links"]["ac"] = {"ends": ["a", "c"], "delay": 10, "capacity": 20}
    doc["demands"]["e"] = {"source": "a", "destination": "c", "rate": 20}
    doc["failures"] = {"drop-e": {"nodes": "c"}}
    doc["questions"]["q"].update(demands="**", failures=["drop-e"])
    model = n.build_model(doc)
    request = n.ask(model, "q")
    offered = [(100, 20), (100, 0)]
    result = snapshot(request, offered, offered, ((120,), (100,)), excused=[(0, 0), (0, 20)])
    saved = n.project_answers(model, [n.attach(model, request, result)], versions=VERSIONS)
    assert saved["answers"][0]["verdict"] == "held"
    assert n.build_answers(saved) == saved
    case = n.unfold_case(saved["answers"][0], 0, 1)
    assert case["demands"][1]["excused_units"] == 20

    missing = deepcopy(saved)
    case = missing["answers"][0]["result"]["studies"][0]["cases"][1]
    case["readings"]["case.delay_within"] = {"unavailable": "not_recorded"}
    with pytest.raises(ValueError, match="delay bound needs a reading for each judged case"):
        n.build_answers(missing)

    refused = deepcopy(saved)
    case = refused["answers"][0]["result"]["studies"][0]["cases"][1]
    case["readings"]["case.delay_within"] = {
        "values": [[{"kind": "ambiguous", "demand": 0, "message": "both counts fit"}]]
    }
    with pytest.raises(ValueError, match="invalid delay refusal for this case and group"):
        n.build_answers(refused)

    omitted = deepcopy(saved)
    # Dropping the excused demand does not change any count, but a scalar group still covers it.
    omitted["answers"][0]["result"]["delay_bounds"][0]["demands"] = ["d"]
    with pytest.raises(ValueError, match="single bound must cover the whole roster"):
        n.build_answers(omitted)


@pytest.mark.parametrize(
    "fields", [{"max_loss": []}, {"max_delay": []}, {"max_delay": [], "delay_percentile": 95}]
)
def test_an_empty_demand_bound_map_states_no_bound(fields: dict[str, object]) -> None:
    model = n.build_model(simple(**fields))
    request = n.ask(model, "q")
    assert not request.max_loss and not request.delay_bounds and request.delay_percentile is None
    answer = n.attach(model, request, snapshot(request, [(100,)], [(90,)], None))
    assert answer.verdict is None and answer.violating == () and answer.studies[0].delay_within(0) is None


@pytest.mark.parametrize("percentile", [0, 101])
def test_delay_percentile_range_names_both_ends(percentile: int) -> None:
    with pytest.raises(n.Refused) as refused:
        n.build_model(simple(max_delay=10, delay_percentile=percentile))
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message) == (
        "range",
        "question 'q' delay_percentile must be a number above 0 and at most 100",
    )
