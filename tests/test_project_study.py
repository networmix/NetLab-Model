"""A static study's published facts: its plan state and cases as an answers document writes them."""

from collections.abc import Callable
from fractions import Fraction
from typing import Any, cast
from unittest.mock import Mock

import numpy as np
import pytest
from _netgraph import netgraph_replay
from test_answers_causes import diamond, healthy_runs
from test_answers_contract import capacity, scale_result
from test_answers_document import VERSIONS
from test_timed_capture import two_demand_capture

import netlab_model as n
from netlab_model._studies import _DrawRule  # pyright: ignore[reportPrivateUsage]

EMPTY: dict[str, list[Any]] = {"nodes": [], "links": [], "edges": []}
FACTS = {
    "index",
    "down",
    "drop",
    "circuits",
    "causes",
    "cause_weights",
    "chance",
    "occurrences",
    "trace",
}
QUANTITIES = ("offered", "delivered", "lost_capacity", "lost_path", "excused")

# `main` runs over two red circuits and one blue; the record `fan` makes the wires B-C and B-X.
NETWORK: dict[str, Any] = {
    "physical": {
        "west": {},
        "east": {},
        "red": {"ends": ["west", "east"]},
        "blue": {"ends": ["west", "east"]},
    },
    "network": {
        "nodes": {"A": {"location": "west"}, "B": {}, "C": {"location": "east"}, "D": {}, "X": {}},
        "links": {
            "A-B": {"ends": ["A", "B"], "capacity": 10},
            "B-D": {"ends": ["B", "D"], "capacity": 10},
            "C-D": {"ends": ["C", "D"], "capacity": 10},
            "D-X": {"ends": ["D", "X"], "capacity": 10},
            "main": {"ends": ["A", "C"], "capacity": 9, "via": {"red": 2, "blue": 1}},
            "fan": {"ends": ["B", ["C", "X"]], "capacity": 10},
        },
    },
    "domains": {
        "net": {
            "nodes": "**",
            "forwarding": {"routing": "shortest_paths"},
            "drain": {"hard": "exclude", "soft": {"metric": 1000}},
        },
        "zone": {"links": ["D-X"], "failure": {}},
    },
    "demands": {"d": {"source": "A", "destination": "D", "rate": 0}},
}
FAILURES: dict[str, Any] = {
    "node-down": {"nodes": "B"},
    "node-drop": {"nodes": "B", "effect": "drop"},
    "link-down": {"links": "A-B"},
    "link-drop": {"links": "A-B", "effect": "drop"},
    "wire-down": {"links": "fan", "any": 1},
    "edge-down": {"links": "C-D", "from": "C"},
    "edge-drop": {"links": "C-D", "from": "C", "effect": "drop"},
    "wire-edge-drop": {"links": "fan", "from": "B", "any": 1, "effect": "drop"},
    "circuit-loss": {"physical": "blue"},
    "carriers-down": {"physical": ["red", "blue"], "any": "all"},
    "carriers-drop": {"physical": ["red", "blue"], "any": "all", "effect": "drop"},
    "zone-down": {"domains": "zone"},
    "zone-drop": {"domains": "zone", "effect": "drop"},
    "third": {"links": ["A-B", "B-D", "C-D"], "any": 1},
}
PLANS: dict[str, Any] = {
    "upgrade": {"select": {"nodes": "B"}, "phases": [{"drain": "hard"}]},
    "rest": {"select": {"nodes": "D"}, "phases": [{"drain": "soft"}]},
    "cable": {"select": {"links": "A-B"}, "phases": [{"drain": "hard"}]},
    "tilt": {"select": {"links": "C-D", "from": "C"}, "phases": [{"drain": "soft"}]},
    "fanout": {"select": {"links": "fan"}, "phases": [{"drain": "soft"}]},
    "fanback": {"select": {"links": "fan", "from": "B"}, "phases": [{"drain": "hard"}]},
}


def lab() -> n.Model:
    questions: dict[str, Any] = {
        "cases": {"type": "placement", "demands": "d", "failures": list(FAILURES)},
        "drawn": {"type": "placement", "demands": "d", "failures": "fan-cut", "iterations": 3, "seed": 0},
    }
    for plan in PLANS:
        questions[f"in-{plan}"] = {"type": "placement", "demands": "d", "maintenance": {plan: {"any": 1}}}
    failures = {**FAILURES, "fan-cut": {"links": "fan", "from": "B", "any": 1}}
    return n.build_model({**NETWORK, "failures": failures, "maintenance": PLANS, "questions": questions})


def attached(
    model: n.Model,
    question: str,
    *,
    evidence: bool = False,
    failed: tuple[int, ...] = (),
    base: n.EffectiveTimeCase | None = None,
) -> n.Answer[n.Study]:
    """Attach a placement that delivers nothing. With `evidence` the solver also gives each case's rows.

    The `failed` cases that a study has fail with a forwarding diagnostic.
    """
    request = n.ask(model, question, base=base)
    row = n.RowEvidence(
        n.RowDelivery(0, None, 0, 0, 0, 0, 0, 0, "delivered"),
        reference_request_units=0,
        reference_shortfall_units=0,
    )
    rows = (row,) * len(request.leaves)
    totals = n.PlacementTotals(0, 0, 0, 0, 0, 0, 1, True)
    studies: list[n.ResultStudy] = []
    for planned in request.studies:
        size = len(planned.cases.causes)
        zero = np.zeros((size, len(request.demands.rows)), dtype=np.int64)
        leaf = np.zeros((size, len(request.leaves)), dtype=np.int64)
        roster = (0,) * len(request.demands.rows)
        broken = {case for case in failed if case < size}
        studies.append(
            n.ResultStudy(
                planned.name,
                tuple("failed" if case in broken else "ok" for case in range(size)),
                zero,
                zero,
                zero,
                zero,
                zero,
                None,
                None,
                roster,
                roster,
                roster,
                (None,) * len(roster),
                kind=planned.kind,
                leaves=request.leaves,
                leaf_amounts=dict.fromkeys(QUANTITIES, leaf),
                state=planned.state,
                case_outputs=n.CaseOutputs(
                    size, failures={case: n.ForwardingFailure("reaction", "no placement") for case in broken}
                )
                if broken
                else None,
                evidence=tuple(
                    None if case in broken else n.CaseEvidence(rows, totals, ()) for case in range(size)
                )
                if evidence
                else None,
            )
        )
    units = n.UnitsReport(
        Fraction(1), "manual", Fraction(1, 1000), True, "declared", None, None, None, None, 240, 0, ()
    )
    result = n.Result(request.token, Fraction(1), tuple(studies), evidence=n.StaticEvidence(units))
    return n.attach(model, request, result)


def cause(failure: str, effect: str, **element: Any) -> dict[str, Any]:
    return {"failure": failure, "effect": effect, "element": element}


def targets(**parts: list[Any]) -> dict[str, list[Any]]:
    return {**EMPTY, **parts}


def case(
    index: int,
    causes: list[dict[str, Any]],
    *,
    chance: int | str = 1,
    down: dict[str, list[Any]] = EMPTY,
    drop: dict[str, list[Any]] = EMPTY,
    circuits: tuple[dict[str, Any], ...] = (),
) -> dict[str, Any]:
    weight = Fraction(chance)
    return {
        "index": index,
        "down": down,
        "drop": drop,
        "circuits": list(circuits),
        "causes": causes,
        "cause_weights": [
            {"causes": list(range(len(causes))), "weight": f"{weight.numerator}/{weight.denominator}"}
        ]
        if weight
        else [],
        "chance": chance,
    }


AB, BD, CD, DX, MAIN = ({"link": name} for name in ("A-B", "B-D", "C-D", "D-X", "main"))
BC, BX = ({"link": "fan", "ends": ["B", end]} for end in "CX")
TO_C, TO_X = ({"link": "fan", "from": "B", "to": end} for end in "CX")
C_OUT = {"link": "C-D", "from": "C"}
HEALTHY = case(0, [], chance=0)
NO_DRAINS = {"soft": EMPTY, "hard": EMPTY}

# Each failure set's cases after the healthy case 0, which none of them can give (its chance is 0).
# A node down takes its wires with it; a node drop drops only the node. Physical whole losses take the
# link down or drop it, a partial loss lists its circuits, and causes go in failure, kind, effect,
# element order, so blue (the first physical address) comes before red.
KINDS: dict[str, list[dict[str, Any]]] = {
    "node-down": [
        case(1, [cause("node-down", "down", node="B")], down=targets(nodes=["B"], links=[AB, BD, BC, BX]))
    ],
    "node-drop": [case(1, [cause("node-drop", "drop", node="B")], drop=targets(nodes=["B"]))],
    "link-down": [case(1, [cause("link-down", "down", **AB)], down=targets(links=[AB]))],
    "link-drop": [case(1, [cause("link-drop", "drop", **AB)], drop=targets(links=[AB]))],
    "wire-down": [
        case(1, [cause("wire-down", "down", **BC)], chance="1/2", down=targets(links=[BC])),
        case(2, [cause("wire-down", "down", **BX)], chance="1/2", down=targets(links=[BX])),
    ],
    "edge-down": [case(1, [cause("edge-down", "down", **C_OUT)], down=targets(edges=[C_OUT]))],
    "edge-drop": [case(1, [cause("edge-drop", "drop", **C_OUT)], drop=targets(edges=[C_OUT]))],
    "wire-edge-drop": [
        case(1, [cause("wire-edge-drop", "drop", **TO_C)], chance="1/2", drop=targets(edges=[TO_C])),
        case(2, [cause("wire-edge-drop", "drop", **TO_X)], chance="1/2", drop=targets(edges=[TO_X])),
    ],
    "circuit-loss": [
        case(
            1,
            [cause("circuit-loss", "down", physical="blue")],
            circuits=({"link": MAIN, "carrier": "blue", "down": 1},),
        )
    ],
    "carriers-down": [
        case(
            1,
            [cause("carriers-down", "down", physical="blue"), cause("carriers-down", "down", physical="red")],
            down=targets(links=[MAIN]),
        )
    ],
    "carriers-drop": [
        case(
            1,
            [cause("carriers-drop", "drop", physical="blue"), cause("carriers-drop", "drop", physical="red")],
            drop=targets(links=[MAIN]),
        )
    ],
    "zone-down": [case(1, [cause("zone-down", "down", domain="zone")], down=targets(links=[DX]))],
    "zone-drop": [case(1, [cause("zone-drop", "drop", domain="zone")], drop=targets(links=[DX]))],
    "third": [
        case(i, [cause("third", "down", **wire)], chance="1/3", down=targets(links=[wire]))
        for i, wire in enumerate((AB, BD, CD), 1)
    ],
}

# Each plan's states, one task each: the state's task identity and its drains.
DRAINS: dict[str, list[tuple[list[Any], dict[str, Any]]]] = {
    "upgrade": [([["upgrade", "nodes", "B"]], {"soft": EMPTY, "hard": targets(nodes=["B"])})],
    "rest": [([["rest", "nodes", "D"]], {"soft": targets(nodes=["D"]), "hard": EMPTY})],
    "cable": [([["cable", "links", "A-B"]], {"soft": EMPTY, "hard": targets(links=[AB])})],
    "tilt": [([["tilt", "links", C_OUT]], {"soft": targets(edges=[C_OUT]), "hard": EMPTY})],
    "fanout": [
        ([["fanout", "links", wire]], {"soft": targets(links=[wire]), "hard": EMPTY}) for wire in (BC, BX)
    ],
    "fanback": [
        ([["fanback", "links", wire]], {"soft": EMPTY, "hard": targets(edges=[wire])})
        for wire in (TO_C, TO_X)
    ],
}


@pytest.fixture(scope="module")
def model() -> n.Model:
    return lab()


@pytest.fixture(scope="module")
def bare(model: n.Model) -> dict[str | None, n.Study]:
    """The studies of a run that asked for no case evidence."""
    return {study.name: study for study in attached(model, "cases").studies}


def test_a_run_without_case_evidence_publishes_its_cases(
    model: n.Model, bare: dict[str | None, n.Study]
) -> None:
    with pytest.raises(ValueError, match="missing placement evidence for case 0"):
        n.project_answers(model, [attached(model, "cases")], versions={"ngraph": "t", "netgraph-core": "t"})
    assert n.project_study(bare["link-down"])["cases"][1]["down"] == targets(links=[AB])


@pytest.mark.parametrize("name", KINDS)
def test_every_target_kind_is_written_by_address(bare: dict[str | None, n.Study], name: str) -> None:
    assert n.project_study(bare[name]) == {
        "name": name,
        "kind": "exact",
        "state": [],
        "drained": NO_DRAINS,
        "cases": [HEALTHY, *KINDS[name]],
    }


@pytest.mark.parametrize("plan", PLANS)
def test_drains_and_tasks_are_written_by_address(model: n.Model, plan: str) -> None:
    studies = attached(model, f"in-{plan}").studies
    assert [n.project_study(study) for study in studies] == [
        {"name": None, "kind": "exact", "state": state, "drained": drained, "cases": [case(0, [])]}
        for state, drained in DRAINS[plan]
    ]


@pytest.mark.parametrize("count, expected", [(1, (11,)), (2, (5, 11)), (5, (2, 5, 8, 11, 17))])
def test_weighted_draw_breaks_score_ties_by_candidate_index(count: int, expected: tuple[int, ...]) -> None:
    # Equal nonzero draws tie at indices 5 and 8. Zero draws tie for last at 2 and 14.
    positive = (2, 5, 8, 11, 14, 17)
    rule = _DrawRule(
        range(18), count, positive=positive, log_weights=np.zeros(len(positive)), weights=(1,) * 18
    )
    units = [int(value * 2**53) for value in (0.0, 0.5, 0.5, 0.875, 0.0, 0.25)]
    # random() takes its upper 27 bits from one 32-bit word and its lower 26 from the next.
    words = [word for unit in units for word in (unit >> 26 << 5, unit % 2**26 << 6)]
    rng = Mock()
    rng.randbytes.return_value = b"".join(word.to_bytes(4, "little") for word in words)

    assert rule.select(rng) == expected
    rng.randbytes.assert_called_once_with(8 * len(positive))


def test_a_drawn_study_states_its_draws(model: n.Model) -> None:
    # With one mode and one rule, the streams [0, 0], [0, 1] and [0, 2] sample pool positions 0, 0 and 1:
    # the cut from B to C twice, then to X.
    (study,) = attached(model, "drawn").studies
    to_c, to_x = (cause("fan-cut", "down", **wire) for wire in (TO_C, TO_X))
    base: dict[str, Any] = {
        "index": 0,
        "down": EMPTY,
        "drop": EMPTY,
        "circuits": [],
        "causes": [],
        "cause_weights": [],
        "occurrences": 0,
    }
    assert n.project_study(study) == {
        "name": "fan-cut",
        "kind": "drawn",
        "state": [],
        "drained": NO_DRAINS,
        "cases": [
            base,
            {
                **base,
                "index": 1,
                "down": targets(edges=[TO_C]),
                "causes": [to_c],
                "cause_weights": [{"causes": [0], "weight": "2/1"}],
                "occurrences": 2,
                "trace": {"draw": 0, "mode": 0, "causes": [to_c]},
            },
            {
                **base,
                "index": 2,
                "down": targets(edges=[TO_X]),
                "causes": [to_x],
                "cause_weights": [{"causes": [0], "weight": "1/1"}],
                "occurrences": 1,
                "trace": {"draw": 2, "mode": 0, "causes": [to_x]},
            },
        ],
        "seed": 0,
        "iterations": 3,
    }


def without_readings(entry: dict[str, Any]) -> dict[str, Any]:
    """A document study with only the facts of each case."""
    return {
        **{key: value for key, value in entry.items() if key != "registry"},
        "cases": [{k: v for k, v in item.items() if k in FACTS} for item in entry["cases"]],
    }


@pytest.mark.parametrize("question", ["cases", "drawn", "in-fanback"])
def test_the_answers_document_writes_the_same_study(model: n.Model, question: str) -> None:
    answer = attached(model, question, evidence=True, failed=(1,))
    document = n.project_answers(model, [answer], versions={"ngraph": "t", "netgraph-core": "t"})
    written = document["answers"][0]["result"]["studies"]
    assert len(written) == len(answer.studies)
    for study, entry in zip(answer.studies, written, strict=True):
        assert n.project_study(study) == without_readings(entry)
        # Only readings are left out: a failure diagnostic, or the placement's readings.
        assert [item.keys() - FACTS for item in entry["cases"]] == [
            {"failed", "readings"} if item["index"] == 1 else {"readings", "totals", "scopes"}
            for item in entry["cases"]
        ]


def recorded_replay() -> tuple[n.Request, n.Result[n.ResultStudy], dict[str, str]]:
    """A one-table replay whose capture starts with one circuit of P down on ab; NetGraph replays it."""
    timed, _, capture = two_demand_capture(8, circuit_cut=True)
    request = n.ask(timed.model, "replay", results=n.build_results({"results": {"cap": capture}}))
    return request, netgraph_replay(request, 1), VERSIONS


OTHER_TYPES: dict[str, Callable[[], tuple[n.Request, n.Result[n.ResultStudy], dict[str, str]]]] = {
    "max_flow": lambda: (*capacity(), VERSIONS),
    "max_scale": lambda: (*scale_result(), VERSIONS),
    "replay": recorded_replay,
}


@pytest.mark.parametrize("kind", OTHER_TYPES)
def test_every_static_type_writes_the_same_study(kind: str) -> None:
    request, result, versions = OTHER_TYPES[kind]()
    answer = n.attach(request.model, request, result)
    section = n.project_answers(request.model, [answer], versions=versions)["answers"][0]["result"]
    assert section["kind"] == kind
    for study, entry in zip(answer.studies, section["studies"], strict=True):
        assert n.project_study(study) == without_readings(entry)


def test_a_recorded_table_without_failures_gives_its_case_the_whole_weight() -> None:
    request, result, _ = recorded_replay()
    (study,) = n.attach(request.model, request, result).studies
    (only,) = cast(list[dict[str, Any]], n.project_study(study)["cases"])
    # The capture starts with a circuit down, and the question picks no failure of its own.
    assert only["circuits"] and only["causes"] == [] and only["chance"] == 1
    assert only["cause_weights"] == [{"causes": [], "weight": "1/1"}]


def test_gate_evidence_and_time_studies_have_no_study_facts(model: n.Model) -> None:
    based = attached(model, "cases", base=n.TimeCaseResolver(model).resolve(()))
    with pytest.raises(ValueError, match="'cases' was asked on a base; it is gate evidence, not a document"):
        n.project_study(based.studies[0])
    timed = diamond({"cut": {"links": "B-D"}}, ["cut"])
    request = n.ask(timed, "time")
    answer = n.attach(timed, request, n.Result(request.token, Fraction(1), healthy_runs(request)))
    with pytest.raises(ValueError, match="takes a static study; a time study's cases are in its runs"):
        n.project_study(cast(Any, answer.studies[0]))
