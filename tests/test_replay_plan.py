"""The replay plan that `ask` gives a recorded-table request, derived by hand, and the results it admits."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
from _netgraph import netgraph_replay

import netlab_model as n
from netlab_model import CaseRows, ReplayAmounts, TableReplay, TableVisit, TableWalks


def _row(node: str, *hops: str, domain: str = "one", action: str | None = None) -> dict[str, Any]:
    row: dict[str, Any] = {"node": node, "domain": domain, "destination": "t"}
    if action is not None:
        row["action"] = action
    else:
        row["next_hops"] = [{"link": hop} for hop in hops]
    return row


_INSTALLED = [_row("s", "sb"), _row("b", "bt"), _row("t", action="receive")]


def _document() -> dict[str, Any]:
    # `spare` is on no row of `installed`, so no walk of that table sends on it.
    return {
        "units": {"resolution": 1},
        "network": {
            "nodes": {"s": {}, "b": {}, "t": {}},
            "links": {
                "sb": {"ends": ["s", "b"], "capacity": 10},
                "bt": {"ends": ["b", "t"], "capacity": 10},
                "spare": {"ends": ["s", "t"], "capacity": 10},
            },
        },
        "domains": {"one": {"nodes": "**", "forwarding": {"routing": "shortest_paths", "admission": "none"}}},
        "demands": {
            "d": {"source": "s", "destination": "t", "rate": 4},
            "e": {"source": "b", "destination": "t", "rate": 2},
        },
        "failures": {"cut": {"links": "bt"}},
        "results": {
            "installed": {"forwarding": _INSTALLED},
            "cut-table": {
                "case": {"down": ["bt"]},
                "forwarding": [_row("s", "spare"), _row("b", "sb"), _row("t", action="receive")],
            },
            "s-down": {"case": {"down": ["s"]}, "forwarding": _INSTALLED},
            "with-offers": {
                "forwarding": _INSTALLED,
                "offers": {
                    "q": 1,
                    "rows": [
                        {"demand": "d", "expansion": 0, "sources": [{"node": "s", "units": 0}]},
                        {"demand": "e", "expansion": 0, "sources": [{"node": "b", "units": 2}]},
                    ],
                },
            },
        },
        "questions": {
            "direct": {
                "type": "placement",
                "demands": "**",
                "failures": "cut",
                "forwarding": {"table": "installed"},
            },
            "per-condition": {
                "type": "placement",
                "demands": "**",
                "failures": "cut",
                "forwarding": {"table": ["installed", "cut-table"]},
            },
            "producer": {"type": "placement", "demands": "**", "forwarding": {"table": "installed"}},
            "consumer": {
                "type": "placement",
                "demands": "**",
                "failures": "cut",
                "forwarding": {"from": "producer"},
            },
            "masked": {"type": "placement", "demands": "d", "forwarding": {"table": "s-down"}},
            "offered": {"type": "placement", "demands": "**", "forwarding": {"table": "with-offers"}},
            "computed": {"type": "placement", "demands": "**"},
        },
    }


def _sealed(document: dict[str, Any]) -> n.Model:
    view = {key: value for key, value in document.items() if key not in {"results", "questions"}}
    digest = n.view_digest(n.build_model(view))
    for record in document["results"].values():
        record["model"] = {"digest": digest, "producer": "fixture"}
    return n.build_model(document)


class _Plan:
    """Name the request's rows as the plan writes them."""

    def __init__(self, request: n.Request) -> None:
        model = request.model
        self.network = request.network
        self.links = list(map(int, self.network.link_rows))
        self.node = {
            name: int(row)
            for name, row in zip(("s", "b", "t"), model.nodes.rows(("s", "b", "t")), strict=True)
        }
        self.link = {name: int(model.links.rows((name,))[0]) for name in ("sb", "bt", "spare")}
        (domain,) = model.domains.rows(("one",))
        self.context = (int(domain), self.node["t"])

    def direction(self, link: str, sender: str) -> int:
        # The direction is 2 * i + side for link_rows[i]; side 1 sends from end b.
        i = self.links.index(self.link[link])
        ends = (int(self.network.a[i]), int(self.network.b[i]))
        return 2 * i + ends.index(self.node[sender])

    def hop(self, link: str, sender: str, to: int) -> TableVisit:
        return TableVisit("next_hops", ((to, self.direction(link, sender), 1),), self.context)

    def receive(self) -> TableVisit:
        return TableVisit("receive", (), self.context)


def _healthy_installed(plan: _Plan) -> TableWalks:
    d = (plan.hop("sb", "s", 1), plan.hop("bt", "b", 2), plan.receive())
    e = (plan.hop("bt", "b", 1), plan.receive())
    live = tuple(sorted((plan.direction("sb", "s"), plan.direction("bt", "b"))))
    return TableWalks((d, e), ("none", "none"), live, CaseRows())


def _cut_installed(plan: _Plan) -> TableWalks:
    # `bt` is down: b's hop leads nowhere, so traffic goes on only over `sb`.
    d = (plan.hop("sb", "s", 1), plan.hop("bt", "b", -1))
    e = (plan.hop("bt", "b", -1),)
    return TableWalks(
        (d, e), ("none", "none"), (plan.direction("sb", "s"),), CaseRows(links=(plan.link["bt"],))
    )


def test_a_direct_table_is_walked_in_its_capture_and_in_each_case() -> None:
    model = _sealed(_document())
    request = n.ask(model, "direct")
    plan = _Plan(request)
    pairs = request.pairs
    assert model.demands.address(pairs.demand) == ["d", "e"]
    assert [int(source) for source in pairs.source] == [plan.node["s"], plan.node["b"]]
    (study,) = request.replays
    assert len(study) == len(request.studies[0].cases.causes) == 2
    healthy, cut = study
    capture = _healthy_installed(plan)
    for replay in study:
        assert replay.table.name == "installed"
        assert replay.offers is None
        assert replay.capture == capture
    assert healthy.target == capture
    assert cut.target == _cut_installed(plan)
    assert plan.direction("spare", "s") not in healthy.target.live_directions


def test_a_table_list_replays_each_condition_with_its_own_capture() -> None:
    request = n.ask(_sealed(_document()), "per-condition")
    plan = _Plan(request)
    ((healthy, cut),) = request.replays
    assert (healthy.table.name, cut.table.name) == ("installed", "cut-table")
    assert healthy.capture == healthy.target == _healthy_installed(plan)
    # The cut table goes round over `spare`: from s directly, from b back over `sb` first.
    d = (plan.hop("spare", "s", 1), plan.receive())
    e = (plan.hop("sb", "b", 1), plan.hop("spare", "s", 2), plan.receive())
    live = tuple(sorted((plan.direction("spare", "s"), plan.direction("sb", "b"))))
    walked = TableWalks((d, e), ("none", "none"), live, CaseRows(links=(plan.link["bt"],)))
    assert cut.capture == cut.target == walked


def test_from_a_recorded_producer_walks_its_table_in_the_consumers_cases() -> None:
    model = _sealed(_document())
    consumer = n.ask(model, "consumer")
    assert isinstance(consumer.forwarding, n.InstalledBefore)
    plan = _Plan(consumer)
    ((healthy, cut),) = consumer.replays
    # The producer's capture case is healthy; the consumer's failure gives the second target.
    assert healthy.capture == cut.capture == healthy.target == _healthy_installed(plan)
    assert cut.target == _cut_installed(plan)
    assert (healthy.table.name, cut.table.name) == ("installed", "installed")
    assert consumer.replays == n.ask(model, "direct").replays


def test_a_down_source_leaves_every_walk_unsent() -> None:
    ((replay,),) = n.ask(_sealed(_document()), "masked").replays
    assert replay.capture is not None
    for walked in (replay.capture, replay.target):
        assert walked.walks == (None,)
        assert walked.live_directions == ()


def test_recorded_offers_follow_the_pairs_and_a_zero_offer_keeps_its_walk() -> None:
    request = n.ask(_sealed(_document()), "offered")
    plan = _Plan(request)
    ((replay,),) = request.replays
    assert replay.capture is None
    assert replay.offers is not None
    assert (replay.offers.q, replay.offers.units) == (Fraction(1), (0, 2))
    assert replay.offers.place.key_path == ("results", "with-offers", "offers", "q")
    assert replay.target == _healthy_installed(plan)
    assert isinstance(replay, TableReplay)


def test_a_question_without_a_recorded_table_has_no_plan() -> None:
    model = _sealed(_document())
    assert n.ask(model, "computed").replays == ()
    assert n.ask(model, "computed").solver == n.ask(model, "direct").solver == "netgraph"


def test_from_refuses_a_missing_row_at_ask_where_the_consumer_names_its_producer(tmp_path: Path) -> None:
    # The producer's table was recorded with `ac` down.
    # The consumer's healthy case reaches c, which has no row.
    doc: dict[str, Any] = {
        "units": {"resolution": 1},
        "network": {
            "nodes": {"a": {"local_repair": True}, "b": {}, "c": {}, "t": {}},
            "links": {link: {"ends": list(link), "capacity": 10} for link in ("ab", "bt", "ac", "ct")},
        },
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "a", "destination": "t", "rate": 4}},
        "results": {
            "detour": {
                "case": {"down": ["ac"]},
                "forwarding": [
                    _row("a", "ab", "ac", domain="net"),
                    _row("b", "bt", domain="net"),
                    _row("t", domain="net", action="receive"),
                ],
            }
        },
        "questions": {
            "producer": {"type": "placement", "demands": "d", "forwarding": {"table": "detour"}},
            "consumer": {"type": "placement", "demands": "d", "forwarding": {"from": "producer"}},
        },
    }
    path = tmp_path / "table.yaml"
    written = n.write_model(_sealed(doc))
    path.write_text(written)
    model = n.read_model(path)
    assert n.ask(model, "producer").replays
    with pytest.raises(n.Refused) as refused:
        n.ask(model, "consumer")
    (issue,) = refused.value.refusals
    (place,) = issue.places
    assert issue.rule == "closure"
    assert issue.message.startswith("Missing row at ('c', 'net', 't')")
    assert place.source == str(path)
    assert place.key_path == ("questions", "consumer", "forwarding", "from")
    assert written.splitlines()[place.line - 1].strip() == "from: producer"


def _ingress_document(selection: dict[str, str]) -> dict[str, Any]:
    # Domain `two` holds u and v only: it has no router at the source s.
    return {
        "units": {"resolution": 1},
        "network": {
            "nodes": {"s": {}, "t": {}, "u": {}, "v": {}},
            "links": {"st": {"ends": ["s", "t"], "capacity": 7}},
        },
        "domains": {
            "one": {"nodes": ["s", "t"], "forwarding": {"routing": "shortest_paths"}},
            "two": {"nodes": ["u", "v"], "forwarding": {"routing": "shortest_paths"}},
        },
        "demands": {"d": {"source": "s", "destination": "t", "rate": 4}},
        "results": {"installed": {"forwarding": [_row("s", "st"), _row("t", action="receive")]}},
        "questions": {
            "replay": {
                "type": "placement",
                "demands": "**",
                "forwarding": {"table": "installed", "domain": selection},
            },
            "consumer": {"type": "placement", "demands": "**", "forwarding": {"from": "replay"}},
        },
    }


@pytest.mark.parametrize(
    ("key", "domain", "rule", "message"),
    [
        ("s", "two", "no-router", "two has no router at s. Name an ingress domain with a router there"),
        ("t", "one", "rule-refused", "Write ingress keys that name the question's sources"),
    ],
)
def test_an_inherited_ingress_selection_is_refused_at_the_consumers_from(
    tmp_path: Path, key: str, domain: str, rule: str, message: str
) -> None:
    path = tmp_path / "ingress.yaml"
    written = n.write_model(_sealed(_ingress_document({key: domain})))
    path.write_text(written)
    model = n.read_model(path)
    lines = written.splitlines()
    # The question that writes the selection keeps its key; its consumer names only `from`.
    for question, key_path, text in (
        ("replay", ("questions", "replay", "forwarding", "domain", key), f"{key}: {domain}"),
        ("consumer", ("questions", "consumer", "forwarding", "from"), "from: replay"),
    ):
        with pytest.raises(n.Refused) as refused:
            n.ask(model, question)
        (issue,) = refused.value.refusals
        (place,) = issue.places
        assert (issue.rule, issue.message) == (rule, message)
        assert (place.source, place.key_path) == (str(path), key_path)
        assert lines[place.line - 1].strip() == text


def _pairwise_document() -> dict[str, Any]:
    # The pairwise sources s and a are both in `one`, and s alone is also in `other`.
    links = {"sa": ("s", "a"), "sb": ("s", "b"), "at": ("a", "t"), "bt": ("b", "t")}
    return {
        "units": {"resolution": 1},
        "network": {
            "nodes": {name: {} for name in ("s", "a", "b", "t", "u")},
            "links": {name: {"ends": list(ends), "capacity": 8} for name, ends in links.items()},
        },
        "domains": {
            "one": {
                "nodes": ["s", "a", "b", "t"],
                "links": list(links),
                "forwarding": {"routing": "shortest_paths", "admission": "none"},
            },
            "other": {"nodes": ["s", "u"], "transit": False},
        },
        "demands": {
            "r": {"source": ["s", "a"], "destination": "t", "rate": 8, "mode": "pairwise"},
        },
        "results": {
            "installed": {
                "forwarding": [
                    _row("s", "sa", "sb"),
                    _row("a", "at"),
                    _row("b", "bt"),
                    _row("t", action="receive"),
                ]
            }
        },
        "questions": {
            "replay": {"type": "placement", "demands": "**", "forwarding": {"table": "installed"}},
            "kept": {"type": "placement", "demands": "**", "forwarding": {"from": "replay"}},
        },
    }


def test_a_consumer_is_asked_for_an_ingress_its_producer_leaves_open() -> None:
    doc = _pairwise_document()
    model = _sealed(doc)
    with pytest.raises(n.Refused) as refused:
        n.ask(model, "kept")
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message) == (
        "presence",
        "Ingress at s has several domains (one, other). Write domain: {s: <one of them>}",
    )
    assert [place.key_path for place in issue.places] == [("questions", "kept", "forwarding", "from")]
    doc["questions"]["replay"]["forwarding"]["domain"] = {"s": "one"}
    model = _sealed(doc)
    assert n.ask(model, "kept").replays == n.ask(model, "replay").replays != ()


def test_two_inherited_selections_for_one_source_are_one_refusal_at_the_consumers_from() -> None:
    doc = _pairwise_document()
    # `s` and `*` both name s; `*` also names a, where `other` has no router.
    doc["questions"]["replay"]["forwarding"]["domain"] = {"s": "one", "*": "other"}
    model = _sealed(doc)
    domain = ("questions", "replay", "forwarding", "domain")
    named = {
        "replay": [
            ("no-router", (*domain, "*")),
            ("stated-twice", (*domain, "*")),
            ("stated-twice", (*domain, "s")),
        ],
        "kept": [
            ("no-router", ("questions", "kept", "forwarding", "from")),
            ("stated-twice", ("questions", "kept", "forwarding", "from")),
        ],
    }
    for question, expected in named.items():
        with pytest.raises(n.Refused) as refused:
            n.ask(model, question)
        found = [(issue.rule, place.key_path) for issue in refused.value.refusals for place in issue.places]
        assert found == expected


def test_a_refusal_while_answering_reads_as_a_refusal_of_ask() -> None:
    model = _sealed(_document())
    request = n.ask(model, "direct", base=n.TimeCaseResolver(model).resolve(()))
    ((replay, _),) = request.replays
    issue = n.Refusal("engine-refused", "No share settles", (replay.table.capture_place(),))
    with pytest.raises(n.Refused) as refused, request.answering():
        raise n.Refused((issue,))
    assert n.gate_refusal_reason("direct", refused.value) == {
        "kind": "gate_refused",
        "question": "direct",
        "message": "No share settles",
        "places": [["results", "installed", "forwarding"]],
    }
    # A refusal that already names its question keeps it.
    with pytest.raises(n.Refused) as asked, request.answering():
        n.ask(model, "producer")
        n.ask(model, "absent")
    with pytest.raises(ValueError, match="ask gate question 'absent' on the run's state with base="):
        n.gate_refusal_reason("direct", asked.value)


def _diamond() -> n.Model:
    # A–B–D and A–C–D, each link 11; 10 from A to D; `cut-bd` takes B–D down. `snap` sends A over A–B and
    # B over B–D, and no node repairs locally or switches over.
    flags = {"local_repair": False, "switchover": False}
    snap = [
        {"node": "A", "domain": "net", "destination": "D", "next_hops": [{"link": "ab"}]},
        {"node": "B", "domain": "net", "destination": "D", "next_hops": [{"link": "bd"}]},
        {"node": "D", "domain": "net", "destination": "D", "action": "receive"},
    ]
    return _sealed(
        {
            "units": {"resolution": 1},
            "network": {
                "nodes": {name: dict(flags) for name in "ABCD"},
                "links": {
                    link: {"ends": [link[0].upper(), link[1].upper()], "capacity": 11}
                    for link in ("ab", "bd", "ac", "cd")
                },
            },
            "domains": {
                "net": {"nodes": "**", "forwarding": {"routing": "shortest_paths", "admission": "none"}}
            },
            "demands": {"d": {"source": "A", "destination": "D", "rate": 10}},
            "failures": {"cut-bd": {"links": "bd"}},
            "results": {"snap": {"forwarding": snap}},
            "questions": {
                "snap": {
                    "type": "placement",
                    "demands": "d",
                    "failures": "cut-bd",
                    "forwarding": {"table": "snap"},
                }
            },
        }
    )


def test_netgraph_replays_the_plan_and_the_answer_attaches() -> None:
    # Case 0 sends 10 over A–B–D. In case 1, A still sends all 10 to B, whose only hop is down: 10 drop at B.
    request = n.ask(_diamond(), "snap")
    (study,) = n.attach(request.model, request, netgraph_replay(request)).studies
    assert [study.value("delivered", case) for case in (0, 1)] == [[10], [0]]
    assert [study.value("dropped", case) for case in (0, 1)] == [[0], [10]]
    assert [study.table(case) for case in (0, 1)] == ["snap", "snap"]


def test_a_result_that_ignores_the_replay_plan_is_refused() -> None:
    # A solver that ignores the plan routes afresh around the cut and delivers 10 over A–C–D in both cases.
    request = n.ask(_diamond(), "snap")
    (planned,) = request.studies
    ten = np.full((2, 1), 10, dtype=np.int64)
    zero = np.zeros((2, 1), dtype=np.int64)
    fresh = n.ResultStudy(
        planned.name,
        ("ok", "ok"),
        ten,
        ten,
        zero,
        zero,
        zero,
        None,
        None,
        (10,),
        (10,),
        (0,),
        (None,),
        leaves=request.leaves,
        leaf_amounts=dict(offered=ten, delivered=ten, lost_capacity=zero, lost_path=zero, excused=zero),
        state=0,
    )
    expected = (
        "Question 'snap' result study 0 ('cut-bd', state 0) case 0 gives no table; "
        "its replay plan replays 'snap'"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(expected)}$"):
        n.attach(request.model, request, n.Result(request.token, Fraction(1), (fresh,)))


def _amounts(study: n.ResultStudy) -> tuple[ReplayAmounts, ...]:
    assert study.replay is not None
    return study.replay


_OTHER_VIEW = "sha256:" + "0" * 64
# Each departure from the `per-condition` plan, which replays `installed` in case 0 and `cut-table` in case 1.
_DEPARTURES: dict[str, tuple[Callable[[n.ResultStudy], n.ResultStudy], str]] = {
    "missing table": (
        lambda study: replace(study, tables=study.tables[:1]),
        "case 1 gives no table; its replay plan replays 'cut-table'",
    ),
    "extra table": (
        lambda study: replace(study, tables=(*study.tables, study.tables[1])),
        "case 2 answers by table replay, but the replay plan has no such case",
    ),
    "tables swapped": (
        lambda study: replace(study, tables=study.tables[::-1]),
        "case 0 gives another table 'cut-table'; its replay plan replays 'installed'",
    ),
    "same name, another snapshot": (
        lambda study: replace(study, tables=(replace(study.tables[0], digest=_OTHER_VIEW), study.tables[1])),
        "case 0 gives another table 'installed'; its replay plan replays 'installed'",
    ),
    "no replay": (
        lambda study: replace(study, replay=None),
        "case 0 is answered without replaying 'installed'",
    ),
    "a case without replay": (
        lambda study: replace(study, replay=_amounts(study)[:1]),
        "case 1 is answered without replaying 'cut-table'",
    ),
    "extra replay": (
        lambda study: replace(study, replay=(*_amounts(study), _amounts(study)[1])),
        "case 2 answers by table replay, but the replay plan has no such case",
    ),
}


@pytest.mark.parametrize("departure", list(_DEPARTURES))
def test_a_result_that_departs_from_the_replay_plan_is_refused(departure: str) -> None:
    model = _sealed(_document())
    request = n.ask(model, "per-condition")
    result = netgraph_replay(request)
    (study,) = n.attach(model, request, result).studies
    assert [study.table(case) for case in (0, 1)] == ["installed", "cut-table"]
    change, tail = _DEPARTURES[departure]
    changed = replace(result, studies=(change(result.studies[0]),))
    expected = f"Question 'per-condition' result study 0 ('cut', state 0) {tail}"
    with pytest.raises(ValueError, match=f"^{re.escape(expected)}$"):
        n.attach(model, request, changed)


def test_replay_evidence_without_a_replay_plan_is_refused() -> None:
    model = _sealed(_document())
    computed = n.ask(model, "computed")
    result = netgraph_replay(computed)
    (placed,) = n.attach(model, computed, result).studies
    assert placed.value("delivered", 0) == [4, 2]
    # `producer` replays `installed` on the same single healthy case.
    replayed = netgraph_replay(n.ask(model, "producer"))
    (study,), (recorded,) = result.studies, replayed.studies
    expected = (
        "Question 'computed' result study 0 (None, state 0) case 0 answers by table replay, "
        "but the request has no replay plan"
    )
    for supplied in (
        replace(result, studies=(replace(study, tables=recorded.tables),)),
        replace(result, studies=(replace(study, replay=recorded.replay),)),
        replace(replayed, token=computed.token),
    ):
        with pytest.raises(ValueError, match=f"^{re.escape(expected)}$"):
            n.attach(model, computed, supplied)


def _replayed_cut(
    result: n.Result[n.ResultStudy], change: Callable[[ReplayAmounts], ReplayAmounts | None]
) -> n.Result[n.ResultStudy]:
    """The diamond answer with the cut case's replay amounts changed and nothing else."""
    (study,) = result.studies
    healthy, cut = _amounts(study)
    replay = cast(tuple[ReplayAmounts, ...], (healthy, change(cut)))
    return replace(result, studies=(replace(study, replay=replay),))


def _without(record: ReplayAmounts, name: str) -> ReplayAmounts:
    return replace(record, demand={key: value for key, value in record.demand.items() if key != name})


def _with(record: ReplayAmounts, name: str, value: object) -> ReplayAmounts:
    """The record with one quantity replaced by a value of any type."""
    return replace(record, demand=cast(dict[str, tuple[int, ...]], {**record.demand, name: value}))


# Each change to the cut case's replay amounts, which deliver 0 and drop 10 without admission control.
_RECORD_DEPARTURES: dict[str, tuple[Callable[[ReplayAmounts], ReplayAmounts | None], str]] = {
    "delivered contradicts the study": (
        lambda record: replace(record, demand={**record.demand, "delivered": (10,)}),
        "replay delivered [10] disagrees with the study's delivered [0]",
    ),
    "delivered missing": (
        lambda record: _without(record, "delivered"),
        "replay amounts lack delivered",
    ),
    "dropped missing": (
        lambda record: _without(record, "dropped"),
        "replay amounts lack dropped",
    ),
    "dropped for two demands": (
        lambda record: replace(record, demand={**record.demand, "dropped": (10, 0)}),
        "replay dropped gives 2 demand positions; the request has 1",
    ),
    "dropped negative": (
        lambda record: replace(record, demand={**record.demand, "dropped": (-10,)}),
        "replay dropped demand 0 needs a nonnegative integer",
    ),
    "delivered a half": (
        lambda record: _with(record, "delivered", (0.5,)),
        "replay delivered demand 0 needs a nonnegative integer",
    ),
    "delivered a fraction": (
        lambda record: _with(record, "delivered", (Fraction(1, 2),)),
        "replay delivered demand 0 needs a nonnegative integer",
    ),
    "delivered a negative half": (
        lambda record: _with(record, "delivered", (-0.5,)),
        "replay delivered demand 0 needs a nonnegative integer",
    ),
    "delivered false": (
        lambda record: _with(record, "delivered", (False,)),
        "replay delivered demand 0 needs a nonnegative integer",
    ),
    "delivered none": (
        lambda record: _with(record, "delivered", None),
        "replay delivered needs a tuple of counts by demand, not NoneType",
    ),
    "delivered a scalar": (
        lambda record: _with(record, "delivered", 0),
        "replay delivered needs a tuple of counts by demand, not int",
    ),
    "dropped disagrees with its leaves": (
        lambda record: replace(record, demand={**record.demand, "dropped": (9,)}),
        "replay dropped [9] disagrees with its leaves' dropped [10]",
    ),
    "admission controlled": (
        lambda record: replace(record, admission=("controlled",)),
        "replays with admission ('controlled',); its replay plan admits ('none',)",
    ),
    "admission empty": (
        lambda record: replace(record, admission=()),
        "replays with admission (); its replay plan admits ('none',)",
    ),
    "no record": (lambda _: None, "is answered without replaying 'snap'"),
}


@pytest.mark.parametrize("departure", list(_RECORD_DEPARTURES))
def test_replay_amounts_that_depart_from_the_plan_or_the_study_are_refused(departure: str) -> None:
    change, tail = _RECORD_DEPARTURES[departure]
    request = n.ask(_diamond(), "snap")
    result = netgraph_replay(request)
    unchanged = n.attach(request.model, request, _replayed_cut(result, lambda record: record))
    assert unchanged.studies[0].value("delivered", 1) == [0]
    expected = f"Question 'snap' result study 0 ('cut-bd', state 0) case 1 {tail}"
    with pytest.raises(ValueError, match=f"^{re.escape(expected)}$"):
        n.attach(request.model, request, _replayed_cut(result, change))


# The cut case's leaf and record agree on one changed quantity, so the leaf no longer partitions its offer.
_LEAF_DEPARTURES = {
    "unadmitted": "leaf 0 offers 10 units, but admits 10 and leaves 1 unadmitted",
    "dropped": "leaf 0 admits 10 units, but delivers 0 and drops 9",
}


@pytest.mark.parametrize("name", list(_LEAF_DEPARTURES))
def test_a_leaf_that_does_not_partition_its_offer_is_refused(name: str) -> None:
    request = n.ask(_diamond(), "snap")
    result = netgraph_replay(request)
    (study,) = result.studies
    leaf = study.leaf_amounts[name].copy()
    leaf[1, 0] = value = 1 if name == "unadmitted" else 9
    changed = replace(
        _replayed_cut(
            result, lambda record: replace(record, demand={**record.demand, name: (value,)})
        ).studies[0],
        leaf_amounts={**study.leaf_amounts, name: leaf},
    )
    expected = f"Question 'snap' result study 0 ('cut-bd', state 0) case 1 {_LEAF_DEPARTURES[name]}"
    with pytest.raises(ValueError, match=f"^{re.escape(expected)}$"):
        n.attach(request.model, request, replace(result, studies=(changed,)))


def test_the_first_case_that_departs_is_named() -> None:
    # Case 0 reports 0 delivered where its study delivers 10, and case 1 has no record.
    request = n.ask(_diamond(), "snap")
    result = netgraph_replay(request)
    (study,) = result.studies
    healthy, _ = _amounts(study)
    replay = cast(tuple[ReplayAmounts, ...], (_with(healthy, "delivered", (0,)), None))
    expected = (
        "Question 'snap' result study 0 ('cut-bd', state 0) case 0 replay delivered [0] disagrees with the "
        "study's delivered [10]"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(expected)}$"):
        n.attach(request.model, request, replace(result, studies=(replace(study, replay=replay),)))


def _offered_cut() -> n.Model:
    # `with-offers` records d at 0 from s and e at 2 from b; `b-down` leaves e's source down in case 1. Under
    # controlled admission the recorded offers are still sent as recorded.
    doc = _document()
    doc["domains"]["one"]["forwarding"]["admission"] = "controlled"
    doc["failures"]["b-down"] = {"nodes": "b"}
    doc["questions"]["offered-cut"] = {
        "type": "placement",
        "demands": "**",
        "failures": "b-down",
        "forwarding": {"table": "with-offers"},
    }
    return _sealed(doc)


def test_recorded_offers_are_offered_or_excused_as_recorded() -> None:
    model = _offered_cut()
    request = n.ask(model, "offered-cut")
    (study,) = n.attach(model, request, netgraph_replay(request)).studies
    # e's source is down in case 1, so its 2 recorded units are excused there.
    assert [study.leaf_value("offered", case) for case in (0, 1)] == [[0, 2], [0, 0]]
    assert [study.leaf_value("excused", case) for case in (0, 1)] == [[0, 0], [0, 2]]


def test_a_replay_names_the_table_whose_quantum_it_departs_from() -> None:
    # units.resolution is 1 and `with-offers` records its offers at q 1. An inexact q is refused first, then
    # a q of 2 is named against the table, before the fixed quantum or any study is read.
    model = _sealed(_document())
    request = n.ask(model, "offered")
    with pytest.raises(ValueError, match=r"^a result requires a positive exact q, not 2\.0$"):
        n.attach(model, request, n.Result(request.token, 2.0, ()))  # pyright: ignore[reportArgumentType]
    expected = (
        "Question 'offered' result study 0 (None, state 0) case 0 answers at q 2; "
        "table 'with-offers' records its offers at q 1"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(expected)}$"):
        n.attach(model, request, n.Result(request.token, Fraction(2), ()))
    with pytest.raises(ValueError, match=r"^missing result study 0 \(None, state 0\)$"):
        n.attach(model, request, n.Result(request.token, Fraction(1), ()))
    # A question that replays no table meets the fixed quantum.
    direct = n.ask(model, "producer")
    with pytest.raises(ValueError, match="^Result quantum 2 differs from units.resolution 1$"):
        n.attach(model, direct, n.Result(direct.token, Fraction(2), ()))


def test_injections_other_than_the_recorded_offers_are_refused() -> None:
    model = _sealed(_document())
    request = n.ask(model, "offered")
    # `producer` walks the same rows of `installed` but injects the declared 4 and 2, not the recorded
    # 0 and 2.
    fresh = netgraph_replay(n.ask(model, "producer"))
    ((planned,),) = request.replays
    studies = tuple(replace(study, tables=(planned.table,)) for study in fresh.studies)
    expected = (
        "Question 'offered' result study 0 (None, state 0) case 0 leaf 0 offers 4 and excuses 0 units; "
        "table 'with-offers' records 0 units, offered in this case"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(expected)}$"):
        n.attach(model, request, replace(fresh, token=request.token, studies=studies))
    result = netgraph_replay(request)
    expected = (
        "Question 'offered' result study 0 (None, state 0) case 0 answers at q 2; "
        "table 'with-offers' records its offers at q 1"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(expected)}$"):
        n.attach(model, request, replace(result, q=Fraction(2)))


def test_recorded_offers_are_sent_whole() -> None:
    # e's 2 recorded units are offered on a live walk, but the result admits and delivers only 1 of them and
    # calls the other unadmitted. Its loads and drops are NetGraph's own for a recorded offer of 1.
    model = _sealed(_document())
    request = n.ask(model, "offered")
    ((planned,),) = request.replays
    assert (planned.offers is not None, planned.target.walks[1] is not None) == (True, True)
    document = _document()
    document["results"]["with-offers"]["offers"]["rows"][1]["sources"][0]["units"] = 1
    one = n.ask(_sealed(document), "offered")
    assert one.replays[0][0].target == planned.target
    partial = netgraph_replay(one)
    (study,), (recorded,) = partial.studies, netgraph_replay(request).studies
    (record,) = _amounts(study)
    offered = recorded.leaf_amounts["offered"]
    changed = replace(
        study,
        tables=(planned.table,),
        offered=recorded.offered,
        leaf_amounts={
            **study.leaf_amounts,
            "offered": offered,
            "unadmitted": offered - study.leaf_amounts["offered"],
        },
        replay=(replace(record, demand={**record.demand, "offered": (0, 2), "unadmitted": (0, 1)}),),
    )
    assert dict(_amounts(changed)[0].demand) == dict(
        offered=(0, 2),
        admitted=(0, 1),
        delivered=(0, 1),
        unadmitted=(0, 1),
        dropped=(0, 0),
        excused=(0, 0),
        lost_capacity=(0, 0),
        lost_path=(0, 0),
    )
    expected = (
        "Question 'offered' result study 0 (None, state 0) case 0 leaf 1 leaves 1 of its 2 recorded units "
        "unadmitted; table 'with-offers' sends its recorded offers whole"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(expected)}$"):
        n.attach(model, request, replace(partial, token=request.token, studies=(changed,)))
