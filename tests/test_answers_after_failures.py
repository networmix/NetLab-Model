"""Publish and read answers of cases that release demand or lose traffic after admission."""

from copy import deepcopy
from typing import Any

import pytest
from _netgraph import netgraph_document
from _placement_rows import rows, with_rows

import netlab_model as n

COUNTS = ("reference_request_units", "delivered_units", "reference_shortfall_units")
LOSSES = ("unadmitted_units", "source_drop_units", "edge_drop_units")


def _model(rates: dict[str, int], failed: dict[str, Any], question: dict[str, Any]) -> n.Model:
    """Demands from a and from c to b. The link of a carries 4 and that of c carries 10."""
    links = {"ab": {"ends": ["a", "b"], "capacity": 4}, "cb": {"ends": ["c", "b"], "capacity": 10}}
    return n.build_model(
        {
            "units": {"resolution": 1},
            "network": {"nodes": {"a": {}, "b": {}, "c": {}}, "links": links},
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {name: {"source": name[0], "destination": "b", "rate": rates[name]} for name in rates},
            "failures": {"dead": failed},
            "questions": {
                "q": {**({} if "source" in question else {"demands": "**"}), "failures": "dead", **question}
            },
        }
    )


def _counts(row: dict[str, Any], fields: tuple[str, ...]) -> list[int]:
    return [row[field] for field in fields]


PLACED = {"type": "placement"}
SCALED = {"type": "max_scale", "resolution": 1, "up_to": 1}


def test_a_drop_after_admission_leaves_the_request_and_the_repeated_offer_apart() -> None:
    # The link admits 4 of the 10, and the drop loses these 4. Nothing of the 10 arrives.
    model = _model({"a": 10}, {"links": "ab", "effect": "drop"}, PLACED)
    document = netgraph_document(model, "q")
    _, case = rows(document)
    (row,) = case["rows"]
    assert _counts(case["totals"], COUNTS) == [10, 0, 10]
    assert _counts(case["totals"], LOSSES) == [0, 0, 4]
    assert row["reference_request_units"] == 10 and row["result"]["requested_units"] == 4
    assert n.build_answers(document)["answers"] == document["answers"]


def test_the_totals_leave_out_released_demand() -> None:
    # The 3 units of the dead source are excused. Its row still states them, and the totals count only c.
    model = _model({"a": 3, "c": 5}, {"nodes": "a"}, PLACED)
    document = netgraph_document(model, "q")
    _, case = rows(document)
    assert [_counts(row, ("reference_request_units", "offered_units")) for row in case["rows"]] == [
        [3, 0],
        [5, 5],
    ]
    assert [_counts(row, ("offered_units", "excused_units")) for row in case["demands"]] == [[0, 3], [5, 0]]
    assert _counts(case["totals"], COUNTS) == [5, 5, 0]
    assert case["totals"]["feasible"] is True
    for field in LOSSES:
        # What the released row lost is not a loss of the case.
        bad = deepcopy(document)
        bad["answers"][0]["result"]["studies"][0]["cases"][1]["totals"][field] += 3
        with pytest.raises(ValueError, match=rf"totals/{field}"):
            n.build_answers(bad)


@pytest.mark.parametrize("failed", [{"nodes": "a", "effect": effect} for effect in ("down", "drop")])
@pytest.mark.parametrize("question", [PLACED, SCALED])
@pytest.mark.parametrize("rate", [3, 7])
def test_a_failed_source_is_published(failed: dict[str, Any], question: dict[str, Any], rate: int) -> None:
    document = netgraph_document(_model({"a": rate, "c": 5}, failed, question), "q")
    assert n.build_answers(document)["answers"] == document["answers"]


@pytest.mark.parametrize("field", LOSSES)
@pytest.mark.parametrize("question", [PLACED, SCALED])
def test_the_totals_follow_the_rows_that_the_case_offers(question: dict[str, Any], field: str) -> None:
    # The source of 3 units is down, so its row offers none and is no part of the totals.
    document = netgraph_document(_model({"a": 3, "c": 5}, {"nodes": "a"}, question), "q")
    measured = rows(document)
    case = measured[1]
    assert [row["offered_units"] for row in case["rows"]] == [0, 5]
    offered = deepcopy(measured)
    offered[1]["rows"][0]["offered_units"] = 3
    with pytest.raises(ValueError, match=r"rows/0/offered_units"):
        n.build_answers(with_rows(document, offered))
    for totals in (case["totals"], *(probe["totals"] for probe in case.get("history", ()))):
        totals[field] += 1
    with pytest.raises(ValueError, match=r"/totals/"):
        n.build_answers(with_rows(document, measured))


@pytest.mark.parametrize("probes", [False, True])
def test_a_search_cannot_count_a_row_that_fell_short_as_delivered(probes: bool) -> None:
    # The link carries 4. At 7 units a placement refuses 3, and the scale 1 of 4 units delivers all.
    (short,), (whole,) = (
        rows(netgraph_document(_model({"a": rate}, {"links": "cb"}, PLACED), "q"))[0]["rows"]
        for rate in (7, 4)
    )
    document = netgraph_document(_model({"a": 4}, {"links": "cb"}, SCALED), "q")
    case = document["answers"][0]["result"]["studies"][0]["cases"][0]
    assert case["rows"] == [whole] and case["totals"]["feasible"] is True
    if probes:
        case["probe_rows"] = [{"index": case["best_probe"], "rows": [whole]}]
        assert n.build_answers(document)["answers"] == document["answers"]
        case["probe_rows"][0]["rows"] = [short]
    else:
        case["rows"] = [short]
    with pytest.raises(ValueError, match="disagree"):
        n.build_answers(document)


@pytest.mark.parametrize(
    "outputs", [{}, {"edge_flows": True}, {"loads": True}, {"edge_flows": True, "loads": True}]
)
@pytest.mark.parametrize(
    "fullest", [None, {"link": "ab", "from": "b", "load_units": 0, "capacity_units": 4, "ties": 0}]
)
def test_a_case_that_carries_traffic_has_a_loaded_fullest_direction(
    outputs: dict[str, bool], fullest: dict[str, Any] | None
) -> None:
    model = _model({"a": 3}, {"nodes": "c"}, {**PLACED, "max_utilization": 0.5})
    document = netgraph_document(model, "q", **outputs)
    (answer,) = document["answers"]
    assert answer["verdict"] == "violated"
    measured = rows(document)
    for case in measured:
        assert case["fullest"] == {"link": "ab", "from": "a", "load_units": 3, "capacity_units": 4, "ties": 0}
        case["fullest"] = fullest
    answer.update(verdict="held", violations=[])
    with pytest.raises(ValueError, match="fullest"):
        n.build_answers(with_rows(document, measured))


@pytest.mark.parametrize("effect", ["down", "drop"])
def test_a_load_on_a_direction_without_capacity_is_refused(effect: str) -> None:
    model = _model({"a": 3}, {"links": "cb", "effect": effect}, PLACED)
    document = netgraph_document(model, "q", loads=True)
    healthy, cut = document["answers"][0]["result"]["studies"][0]["cases"]
    healthy["scopes"][0]["loads"]["cb"]["c"] = 1
    n.build_answers(document, model=model)
    healthy["scopes"][0]["loads"]["cb"]["c"] = 0
    cut["scopes"][0]["loads"]["cb"]["c"] = 1
    with pytest.raises(
        ValueError, match=r"cases/1: .* load of 1 on link cb \(b, c\) from 'c', above its capacity of 0"
    ):
        n.build_answers(document, model=model)


def _keep(case: dict[str, Any], where: str, units: int) -> None:
    """Leave one reading of the loads in a case, with `units` from b to a."""
    (scope,) = case["scopes"]
    loads = scope.pop("loads")
    (row,) = case["rows"]
    row.pop("edge_flows", None)
    case.pop("edge_flows", None)
    loads["ab"]["b"] = units
    if where != "scopes" and "scale" in case:
        # Only a placement keeps its scopes without their loads.
        del case["scopes"]
    match where:
        case "scopes":
            scope["loads"] = loads
        case "selected_loads":
            selected = {"scope": scope["scope"], "loads": loads}
            if "scale" not in case:
                sparse = {
                    link: {sender: count for sender, count in directions.items() if count}
                    for link, directions in loads.items()
                }
                selected["loads"] = {link: directions for link, directions in sparse.items() if directions}
                selected["nonzero_directions"] = sum(len(directions) for directions in sparse.values())
            case["selected_loads"] = [selected]
        case "rows":
            row["edge_flows"] = {"links": loads}
        case _:
            case["edge_flows"] = loads


@pytest.mark.parametrize(
    ("where", "question"),
    [
        *((where, PLACED) for where in ("scopes", "selected_loads", "rows", "edge_flows")),
        *((where, SCALED) for where in ("scopes", "selected_loads", "rows")),
    ],
)
def test_every_kept_load_is_compared_with_the_capacity(where: str, question: dict[str, Any]) -> None:
    model = _model({"a": 3}, {"links": "cb"}, question)
    document = netgraph_document(model, "q", loads=True)

    def read(units: int, keep_fullest: bool) -> None:
        changed = deepcopy(document)
        measured = rows(changed)
        case = measured[0]
        _keep(case, where, units)
        if not keep_fullest:
            case.pop("fullest", None)
        n.build_answers(with_rows(changed, measured), model=model)

    for keep_fullest in (True, False):
        read(2, keep_fullest)
        with pytest.raises(
            ValueError, match=r"load of 5 on link ab \(a, b\) from 'b', above its capacity of 4"
        ):
            read(5, keep_fullest)
    # The link is as full from a to b with 3 units, and 4 units are more.
    read(4, False)
    if question is PLACED:
        with pytest.raises(ValueError, match="cases/0/fullest: .*another fullest direction"):
            read(4, True)


def test_the_loads_of_each_probe_are_compared_with_the_capacity() -> None:
    model = _model({"a": 3}, {"links": "cb"}, SCALED)
    document = netgraph_document(model, "q", edge_flows=True)
    case = document["answers"][0]["result"]["studies"][0]["cases"][0]
    case["probe_rows"] = [{"index": case["best_probe"], "rows": deepcopy(case["rows"])}]
    for row in case["rows"]:
        del row["edge_flows"]
    n.build_answers(document, model=model)
    case["probe_rows"][0]["rows"][0]["edge_flows"]["links"]["ab"]["b"] = 5
    with pytest.raises(ValueError, match=r"cases/0/probe_rows/0: .* load of 5 .* above its capacity of 4"):
        n.build_answers(document, model=model)


@pytest.mark.parametrize("field", ["edge_flows", "loads"])
def test_the_loads_of_each_maximum_flow_are_compared_with_the_capacity(field: str) -> None:
    question = {"type": "max_flow", "source": "a", "destination": "b"}
    model = _model({"a": 3}, {"links": "cb"}, question)
    document = netgraph_document(model, "q", edge_flows=True)
    (pair,) = document["answers"][0]["result"]["studies"][0]["cases"][0]["pairs"]
    flow = pair["edge_flows"]["links"]
    if field == "loads":
        pair["loads"] = flow
        del pair["edge_flows"]
    n.build_answers(document, model=model)
    assert flow["ab"]["a"] == 4
    flow["ab"]["a"] = 5
    with pytest.raises(ValueError, match=rf"pairs/0/{field}: .* load of 5 .* above its capacity of 4"):
        n.build_answers(document, model=model)


@pytest.mark.parametrize("question", [PLACED, SCALED])
@pytest.mark.parametrize("fullest", [True, False])
def test_the_flows_of_some_rows_are_a_lower_bound_of_the_loads(
    question: dict[str, Any], fullest: bool
) -> None:
    model = _model({"a": 3, "c": 5}, {"links": "cb"}, question)
    document = netgraph_document(model, "q", edge_flows=True)
    measured = rows(document)
    case = measured[0]
    placed = question is PLACED
    first, second = case["rows"]
    del second["edge_flows"]
    case.pop("edge_flows", None)
    case.pop("scopes", None) if not placed else [scope.pop("loads", None) for scope in case["scopes"]]
    if not fullest:
        case.pop("fullest", None)
    if not placed:
        # The same rule holds for each probe.
        case["probe_rows"] = [{"index": case["best_probe"], "rows": deepcopy(case["rows"])}]
        del first["edge_flows"]
        ((first, _),) = [probe["rows"] for probe in case["probe_rows"]]
    n.build_answers(with_rows(document, measured), model=model)
    loads = first["edge_flows"]["links"]
    # Less than the whole load is no contradiction, and a direction can be missing.
    loads["ab"]["a"] = 2
    n.build_answers(with_rows(document, measured), model=model)
    loads["ab"]["b"] = 4
    if placed and fullest:
        with pytest.raises(ValueError, match="cases/0/fullest: .* fuller direction"):
            n.build_answers(with_rows(document, measured), model=model)
    else:
        n.build_answers(with_rows(document, measured), model=model)
    loads["ab"]["b"] = 5
    with pytest.raises(ValueError, match=r"cases/0.* load of 5 .* above its capacity of 4"):
        n.build_answers(with_rows(document, measured), model=model)


def test_known_flows_above_the_loads_of_the_scopes_are_refused() -> None:
    model = _model({"a": 3, "c": 5}, {"links": "cb"}, PLACED)
    document = netgraph_document(model, "q", edge_flows=True, loads=True)
    measured = rows(document)
    case = measured[0]
    del case["edge_flows"], case["rows"][1]["edge_flows"]
    n.build_answers(with_rows(document, measured))
    case["rows"][0]["edge_flows"]["links"]["ab"]["a"] = 4
    with pytest.raises(ValueError, match="cases/0/scopes: the loads of the scopes must add up"):
        n.build_answers(with_rows(document, measured))
