"""Questions, failure and plan-state bounds, and the solver handoff."""

from __future__ import annotations

import multiprocessing
import pickle
import re
from collections.abc import Callable, Iterator
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
import yaml
from _answer_inputs import one_leaf_per_demand
from _model_yaml import model_yaml
from _netgraph import netgraph_replay

import netlab_model as n

_LANGUAGE = Path(__file__).parents[1] / "docs" / "language.md"
_SQUARE_MESH = Path(__file__).with_name("data") / "square_mesh.yaml"


def _example(name: str) -> str:
    match = re.search(rf"```yaml\n# {re.escape(name)}\n(.*?)\n```", _LANGUAGE.read_text(), re.S)
    assert match is not None
    return match[1]


def _doors(doc: dict[str, Any], path: Path) -> Iterator[n.Model]:
    path.write_text(model_yaml(doc, sort_keys=False), encoding="utf-8")
    built = n.build_model(doc)
    read = n.read_model(path)
    assert built == read
    yield built
    yield read


def _refused(
    doc: dict[str, Any],
    path: Path,
    rule: str,
    hint: str,
    at: tuple[str | n.Index, ...],
    *,
    exact: bool = False,
) -> None:
    path.write_text(model_yaml(doc, sort_keys=False), encoding="utf-8")
    observed: list[n.Refusal] = []
    for load in (lambda: n.build_model(doc), lambda: n.read_model(path)):
        with pytest.raises(n.Refused) as exc:
            load()
        (issue,) = exc.value.refusals
        assert issue.rule == rule
        assert issue.message == hint if exact else hint in issue.message
        assert tuple(mark.key_path for mark in issue.places) == (at,)
        observed.append(issue)
    assert (observed[0].message, observed[0].elements) == (observed[1].message, observed[1].elements)


def _solution(
    request: n.Request,
    spec: n.RequestStudy,
    offered: list[list[int]],
    delivered: list[list[int]],
    *,
    fullest: tuple[n.Fullest | None, ...] | None = None,
    lost_path: list[list[int]] | None = None,
    lost_capacity: list[list[int]] | None = None,
    excused: list[list[int]] | None = None,
) -> n.ResultStudy:
    a = np.array(offered, dtype=np.int64)
    b = np.array(delivered, dtype=np.int64)
    zero = np.zeros_like(a)
    path = zero if lost_path is None else np.array(lost_path, dtype=np.int64)
    capacity = a - b - path if lost_capacity is None else np.array(lost_capacity, dtype=np.int64)
    excused_counts = zero if excused is None else np.array(excused, dtype=np.int64)
    return n.ResultStudy(
        spec.name,
        ("ok",) * len(a),
        a,
        b,
        capacity,
        path,
        excused_counts,
        None,
        None,
        (),
        (),
        (),
        (),
        kind=spec.kind,
        state=spec.state,
        fullest=fullest,
        leaves=request.leaves,
        leaf_amounts=one_leaf_per_demand(
            request, offered=a, delivered=b, lost_capacity=capacity, lost_path=path, excused=excused_counts
        ),
    )


def _asked(request: n.Request, planned: n.RequestStudy, case: int, scale: Fraction | int, q: Fraction) -> int:
    """The units a case's flows ask at `scale`, worked out apart from the module.

    Each demand's offer is rounded up to whole units of q and split over its flows, remainders first; a flow
    whose sources or destinations all failed, and a share with no flow, ask nothing.
    """
    down = set(map(int, planned.cases.nodes.targets_at(case)))

    def units(tree: n.DemandTree, offer: int) -> int:
        if isinstance(tree, n.DemandUnplaced):
            return 0
        if isinstance(tree, n.DemandFlow):
            return 0 if set(tree.sources) <= down or set(tree.targets) <= down else offer
        each, extra = divmod(offer, len(tree.children))
        return sum(units(child, each + (i < extra)) for i, child in enumerate(tree.children))

    demands = request.demands
    total = 0
    for i, tree in enumerate(request.demand_trees):
        rate = Fraction(str(demands.rate.value_at(i))) * Fraction(demands.scale[i]) * request.scale
        offer = rate * Fraction(scale) / q
        total += units(tree, offer.numerator // offer.denominator + (offer.denominator != 1))
    return total


def _probe(
    request: n.Request,
    planned: n.RequestStudy,
    case: int,
    q: Fraction,
    index: int,
    scale: Fraction | int,
    fits: bool,
) -> n.ScaleProbe:
    """A measured probe whose totals ask what the case asks and deliver all of it exactly when it fits."""
    asked = _asked(request, planned, case, scale, q)
    delivered = asked if fits else 0
    totals = n.PlacementTotals(
        asked,
        delivered,
        0,
        0,
        0,
        asked - delivered,
        Fraction(delivered, asked) if asked else Fraction(1),
        fits,
    )
    return n.ScaleProbe(index, scale, "feasible" if fits else "infeasible", totals)


def _proof(
    request: n.Request,
    factor: object,
    *,
    q: Fraction = Fraction(1),
    planned: n.RequestStudy | None = None,
    case: int = 0,
) -> n.CaseEvidence:
    """The least search that proves `factor` the largest multiple on the request's grid."""
    planned = request.studies[0] if planned is None else planned
    step, up_to = cast(Fraction | int, request.scale_resolution), request.scale_up_to

    def probe(index: int, scale: Fraction | int, fits: bool) -> n.ScaleProbe:
        return _probe(request, planned, case, q, index, scale, fits)

    if factor is None:
        return n.CaseEvidence(search=n.ScaleSearch("resolution", None, (probe(0, step, False),), bound=step))
    exact = cast(Fraction | int, factor)  # Off-grid factors too: attach refuses them before their search.
    if exact == up_to:
        return n.CaseEvidence(search=n.ScaleSearch("up_to", 0, (probe(0, exact, True),), bound=None))
    following = exact + step
    history = (probe(0, exact, True), probe(1, following, False))
    return n.CaseEvidence(search=n.ScaleSearch("resolution", 0, history, bound=following))


def _proved(
    request: n.Request, study: n.ResultStudy, scale: tuple[object, ...], q: Fraction = Fraction(1)
) -> n.ResultStudy:
    """`study` answering a max_scale question with `scale`, each case carrying the search that proves it."""
    if request.type != "max_scale":
        return replace(study, scale=scale)
    (planned,) = (plan for plan in request.studies if (plan.name, plan.state) == (study.name, study.state))
    evidence = tuple(_proof(request, factor, q=q, planned=planned, case=i) for i, factor in enumerate(scale))
    return replace(study, scale=scale, evidence=evidence)


def _scale_answer(model: n.Model, name: str, scale: int) -> n.Answer[n.Study]:
    request = n.ask(model, name)
    (spec,) = request.studies
    resolution = request.network.units.resolution
    q = Fraction(1 if resolution == "auto" else resolution)
    result = _proved(request, _solution(request, spec, [[]], [[]]), (scale,), q)
    return n.attach(model, request, n.Result(request.token, q, (result,)))


def test_square_mesh_hands_the_matrix_and_outages_to_netgraph(tmp_path: Path) -> None:
    built = n.build_model(yaml.safe_load(_SQUARE_MESH.read_text()))
    original = n.read_model(_SQUARE_MESH)
    written = tmp_path / "written.yaml"
    written.write_text(n.write_model(original), encoding="utf-8")
    reopened = n.read_model(written)
    assert built == original == reopened
    nodes = ("N1", "N2", "N3", "N4")
    pairs = [(source, target) for source in nodes for target in nodes if source != target]
    links = ["N1-N2", "N1-N3", "N1-N4", "N2-N3", "N2-N4", "N3-N4"]
    for model in (built, original, reopened):
        assert n.question_order(model) == ("msd_baseline", "node_to_node_capacity_matrix", "tm_placement")
        assert model.demands.column("priority").decode([0]) == [n.Absent()]
        search = n.ask(model, "msd_baseline")
        assert search.network.units.resolution == Fraction(1, 131_072)
        assert search.demands.priority.decode([0]) == [0]
        assert search.demands.rate.decode([0]) == [12]
        answer = _scale_answer(model, "msd_baseline", 2)
        place = n.ask(model, "tm_placement", answers={"msd_baseline": answer})
        assert (place.solver, place.scale_from, place.scale) == ("netgraph", ("msd_baseline",), 2)
        assert place.demands.priority.decode([0]) == [0]
        assert model.demands.address(place.demands.rows) == ["baseline_traffic_matrix"]
        (forwarding,) = place.forwarding_models
        assert (forwarding.domain, forwarding.mesh, forwarding.count) == (0, None, None)
        assert (forwarding.routing, forwarding.admission, place.demands.forwarding) == (
            "shortest_paths",
            "controlled",
            (0,),
        )
        assert [
            (model.nodes.address(leaf.source)[0], model.nodes.address(leaf.destination)[0])
            for leaf in place.leaves
        ] == pairs
        assert place.pairs.demand_units(1) == (24,)
        assert place.pairs.units(1).tolist() == [2] * 12
        assert model.links.address(place.network.link_rows) == links
        for column in (place.network.capacity.from_a, place.network.capacity.from_b):
            assert column.decode(range(6)) == [2, 1, 2, 2, 1, 2]
        (study,) = place.studies
        assert (study.kind, study.iterations, study.seed) == ("drawn", 1000, 42)
        assert {tuple(model.links.address(study.cases.links.targets_at(i))) for i in range(7)} == {
            (),
            *((link,) for link in links),
        }
        assert study.cases.occurrences is not None
        assert study.cases.occurrences[0] == 0 and sum(study.cases.occurrences) == 1000
        capacity = n.ask(model, "node_to_node_capacity_matrix")
        capacity_cases = capacity.studies[0].cases
        assert capacity_cases.causes == study.cases.causes
        assert capacity_cases.occurrences == study.cases.occurrences
        assert capacity_cases.traces == study.cases.traces
        assert capacity.flows is not None and capacity.flows.mode == "pairwise"
        assert capacity.flows.pairs is None
        assert (
            model.nodes.address(capacity.flows.source)
            == model.nodes.address(capacity.flows.destination)
            == list(nodes)
        )


def test_square_mesh_fair_amounts_on_n2_n3_outage() -> None:
    frontend = pytest.importorskip("ngraph.frontend")
    run = cast(Callable[[n.Request], n.Result[n.ResultStudy]], frontend.run)
    model = n.read_model(_SQUARE_MESH)
    search = n.ask(model, "msd_baseline")
    scale = n.attach(model, search, run(search))
    request = n.ask(model, "tm_placement", answers={"msd_baseline": scale})
    result = run(request)
    assert result.q == Fraction(1, 131_072)
    (study,) = n.attach(model, request, result).studies
    (case,) = [
        i
        for i in range(len(study.cases.causes))
        if model.links.address(study.cases.links.targets_at(i)) == ["N2-N3"]
    ]
    delivered = {
        (model.nodes.address(row.leaf.source)[0], model.nodes.address(row.leaf.destination)[0]): row.units[
            "delivered"
        ]
        for row in study.delivery(case)
    }
    # Address order gives N3→N2 the extra unit.
    assert (delivered["N3", "N2"], delivered["N4", "N2"]) == (87_382, 87_381)


def test_part_nine_hands_off_labelled_gold_and_bulk(tmp_path: Path) -> None:
    for model in _doors(yaml.safe_load(_example("demands.yaml")), tmp_path / "demands.yaml"):
        request = n.ask(model, "fit")
        assert request.demands.priority.decode([0, 1]) == [0, 1]
        assert model.demands.address(request.demands.rows) == ["gold/pairs", "bulk/b"]
        assert [
            (leaf.demand, model.nodes.address(leaf.source)[0], model.nodes.address(leaf.destination)[0])
            for leaf in request.leaves
        ] == [(0, "s1", "t"), (0, "s2", "t"), (1, "s1", "t")]
        assert request.pairs.units(1).tolist() == [5, 5, 8]
        assert request.network.capacity.from_a.decode(range(2)) == [10, 2]


def test_part_nine_gold_and_bulk_delivery() -> None:
    frontend = pytest.importorskip("ngraph.frontend")
    run = cast(Callable[[n.Request], n.Result[n.ResultStudy]], frontend.run)
    model = n.build_model(yaml.safe_load(_example("demands.yaml")))
    request = n.ask(model, "fit")
    (study,) = n.attach(model, request, run(request)).studies
    # Gold takes 5 from s1 and 2 from s2, leaving 5 on s1 for bulk.
    assert study.leaf_value("delivered", 0) == [5, 2, 5]
    assert study.value("delivered", 0) == [7, 5]


@pytest.mark.parametrize("stated", [False, True])
def test_zero_priority_round_trips_as_written(tmp_path: Path, stated: bool) -> None:
    doc = yaml.safe_load(_example("replay.yaml"))
    doc["demands"] = {
        "a": {"source": "s", "destination": "t", "rate": 2},
        "b": {"source": "s", "destination": "t", "rate": 2},
    }
    doc["domains"]["amber"].pop("meshes")
    doc["questions"] = {"fit": {"type": "placement", "demands": "**", "forwarding": {"table": "cut"}}}
    if stated:
        for demand in doc["demands"].values():
            demand["priority"] = 0
    expected = 0 if stated else n.Absent()
    doc["results"]["cut"]["model"]["digest"] = n.view_digest(
        n.build_model({key: value for key, value in doc.items() if key != "results"})
    )
    for model in _doors(doc, tmp_path / "priorities.yaml"):
        written = tmp_path / "written.yaml"
        written.write_text(n.write_model(model), encoding="utf-8")
        store = tmp_path / "stored"
        n.save_model(model, store)
        for restored in (model, n.read_model(written), n.load_model(store)):
            assert restored == model
            assert restored.demands.column("priority").decode([0, 1]) == [expected] * 2
            request = n.ask(restored, "fit")
            (study,) = n.attach(restored, request, netgraph_replay(request)).studies
            assert study.leaf_value("delivered", 0) == [2, 2]


def test_priority_inheritance_is_checked_before_normalizing_zero(tmp_path: Path) -> None:
    doc = yaml.safe_load(_example("demands.yaml"))
    del doc["demands"]["bulk"]["priority"]
    doc["questions"]["gold-only"] = {"type": "placement", "demands": "gold"}
    for model in _doors(doc, tmp_path / "mixed-priorities.yaml"):
        request = n.ask(model, "gold-only")
        assert request.demands.priority.decode([0]) == [0]
        with pytest.raises(n.Refused) as exc:
            n.ask(model, "fit")
        (issue,) = exc.value.refusals
        assert (issue.rule, issue.message, issue.elements) == (
            "rule-refused",
            "demand 'bulk/b': write priority on this demand or its set when another demand states it",
            ("bulk/b",),
        )
        assert issue.places[0].key_path == ("demands", "bulk", "demands", "b")


def test_referenced_scale_for_pooled_traffic_without_admission_is_refused(tmp_path: Path) -> None:
    doc = yaml.safe_load(_example("demands.yaml"))
    doc["demands"] = {
        "pooled": {"source": ["s1", "s2"], "destination": "t", "mode": "combine", "rate": 3},
        "single": {"source": "s1", "destination": "t", "rate": 3},
    }
    doc["domains"]["net"]["forwarding"]["admission"] = "none"
    doc["questions"] = {
        "most": {"type": "max_scale", "demands": "pooled", "resolution": 1},
        "scaled": {"type": "placement", "demands": "pooled", "scale": "most"},
        "literal": {"type": "placement", "demands": "pooled", "scale": 2},
        "single": {"type": "placement", "demands": "single", "scale": "most"},
    }
    for model in _doors(doc, tmp_path / "pooled.yaml"):
        answers = {"most": _scale_answer(model, "most", 2)}
        with pytest.raises(n.Refused) as exc:
            n.ask(model, "scaled", answers=answers)
        (issue,) = exc.value.refusals
        assert (issue.rule, issue.message, issue.elements) == (
            "not-implemented",
            "Pooled demand 'pooled' uses admission: none on 'net' and scale from 'most'. "
            "Write a literal scale or use controlled admission",
            ("pooled", "net", "most"),
        )
        assert issue.places[0].key_path == ("questions", "scaled", "scale")
        assert n.ask(model, "literal").scale == n.ask(model, "single", answers=answers).scale == 2
    doc["domains"]["net"]["forwarding"]["admission"] = "controlled"
    for model in _doors(doc, tmp_path / "controlled.yaml"):
        assert n.ask(model, "scaled", answers={"most": _scale_answer(model, "most", 2)}).scale == 2
    doc["demands"]["pooled"]["priority"] = 0
    doc["demands"]["single"]["priority"] = 1
    doc["domains"]["net"].update(
        forwarding={"routing": "shortest_paths", "admission": "none"},
        meshes={"gold": {"demands": "pooled", "count": 1, "routing": "centralized_te"}},
    )
    doc["questions"]["scaled"]["demands"] = "**"
    for model in _doors(doc, tmp_path / "mixed-scopes.yaml"):
        request = n.ask(model, "scaled", answers={"most": _scale_answer(model, "most", 2)})
        assert [(scope.mesh, scope.admission) for scope in request.forwarding_models] == [
            ("gold", "controlled"),
            (None, "none"),
        ]
        assert request.demands.forwarding == (0, 1)
        assert [(leaf.source, leaf.destination) for leaf in request.leaves] == [
            ((0, 1), (2,)),
            ((0,), (2,)),
        ]


@pytest.mark.parametrize("interaction", ["simultaneous", "ordered", "other"])
def test_interaction_is_no_question_field(tmp_path: Path, interaction: str) -> None:
    doc = yaml.safe_load(_example("demands.yaml"))
    doc["questions"]["fit"]["interaction"] = interaction
    _refused(
        doc,
        tmp_path / "interaction.yaml",
        "unknown-key",
        "question 'fit': undeclared field 'interaction'. Did you mean 'iterations'?",
        ("questions", "fit", "interaction"),
        exact=True,
    )


def test_documented_capacity_scale_and_cases(tmp_path: Path) -> None:
    doc = yaml.safe_load(_example("questions.yaml"))
    for model in _doors(doc, tmp_path / "questions.yaml"):
        flow = n.ask(model, "flow").flows
        assert flow is not None
        assert (flow.mode, model.nodes.address(flow.source), model.nodes.address(flow.destination)) == (
            "combine",
            ["a"],
            ["d"],
        )
        each = n.ask(model, "each").flows
        assert each is not None
        assert (each.mode, model.nodes.address(each.source), model.nodes.address(each.destination)) == (
            "pairwise",
            ["a", "b"],
            ["d"],
        )
        assert n.question_dependencies(model)["scaled"] == ("most",)
        worst = n.ask(model, "worst")
        (planned,) = worst.studies
        assert planned.name == "any-link"
        assert planned.cases.chances == (0, Fraction(1, 4), Fraction(1, 4), Fraction(1, 4), Fraction(1, 4))
        names = [model.links.address(planned.cases.links.targets_at(i)) for i in range(5)]
        assert names == [[], ["ab"], ["ac"], ["bd"], ["cd"]]
        values = (3, Fraction(3, 2), 2, Fraction(3, 2), 2)
        result = _proved(worst, _solution(worst, planned, [[]] * 5, [[]] * 5), values)
        answer = n.attach(model, worst, n.Result(worst.token, Fraction(1), (result,)))
        assert (answer.scalar, answer.verdict, answer.violating) == (Fraction(3, 2), None, ())
        (worst_study,) = answer.studies
        assert tuple(worst_study.value("scale", i) for i in range(5)) == values
        assert worst_study.value("scale", 1, as_float=True) == 1.5
        assert not hasattr(answer, "scale") and not hasattr(worst_study, "scale")
        most = n.ask(model, "most")
        study = _proved(most, _solution(most, most.studies[0], [[]], [[]]), (3,))
        answer = n.attach(model, most, n.Result(most.token, Fraction(1), (study,)))
        assert n.ask(model, "scaled", answers={"most": answer}).pairs.demand_units(1) == (6,)
        missing = n.attach(model, most, n.Result(most.token, Fraction(1), (_proved(most, study, (None,)),)))
        with pytest.raises(n.Refused, match="feasible scale for 'most'"):
            n.ask(model, "scaled", answers={"most": missing})


def test_documented_bounds_have_each_case_and_every_plan_state(tmp_path: Path) -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    expected = {
        "survive-one-cut": ([()], [[1, 5, 3, 9]], (((), "any-link", 3),)),
        "each-swap": ([("ab-large",), ("ab-small",)], [[5], [3]], ()),
        "whole-swap": (
            [(), ("ab-large",), ("ab-small",), ("ab-large", "ab-small")],
            [[1], [5], [3], [9]],
            ((("ab-large", "ab-small"), None, 0),),
        ),
    }
    for model in _doors(doc, tmp_path / "bounds.yaml"):
        for question, (states, losses, violations) in expected.items():
            request = n.ask(model, question)
            assert request.max_loss == (n.DemandBound(None, 5, (0,)),)
            assert [tuple(task[2] for task in state.tasks) for state in request.states] == states
            assert [len(study.cases.causes) for study in request.studies] == list(map(len, losses))
            assert [study.state for study in request.studies] == list(range(len(states)))
            result = tuple(
                _solution(request, spec, [[9]] * len(row), [[9 - loss] for loss in row])
                for spec, row in zip(request.studies, losses, strict=True)
            )
            answer = n.attach(model, request, n.Result(request.token, Fraction(1), result))
            assert answer.verdict == ("violated" if violations else "held")
            assert [
                (
                    tuple(task[2] for task in v.state),
                    v.study,
                    v.case,
                    v.bound,
                    v.key,
                    v.edge,
                    v.value,
                    v.limit,
                )
                for v in answer.violating
            ] == [(state, study, case, "max_loss", None, None, 9, 5) for state, study, case in violations]


def test_from_evaluates_on_the_target_base_and_uses_its_failures(tmp_path: Path) -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    doc["questions"].update(
        healthy={"type": "placement", "demands": "ac"},
        kept={
            "type": "placement",
            "demands": "ac",
            "maintenance": {"swap": {"any": 1}},
            "failures": ["any-link"],
            "forwarding": {"from": "healthy"},
        },
    )
    for model in _doors(doc, tmp_path / "kept.yaml"):
        assert not n.ask(model, "healthy").states[0].tasks
        request = n.ask(model, "kept")
        assert n.question_dependencies(model)["kept"] == ("healthy",)
        assert isinstance(recipe := request.forwarding, n.InstalledBefore)
        assert (recipe.question, recipe.table) == ("healthy", None)
        assert [f.routing for f in recipe.forwarding_models] == ["shortest_paths"]
        assert [tuple(task[2] for task in base.tasks) for base in request.states] == [
            ("ab-large",),
            ("ab-small",),
        ]
        for state, study in zip(request.states, request.studies, strict=True):
            assert len(state.exclude.links) == 1
            assert not study.cases.links.targets_at(0).size
            assert len(study.cases.causes) == 4


@pytest.mark.parametrize(
    ("change", "hint"),
    [
        ({"reference": "absent"}, "name one placement question"),
        ({"reference": "source"}, "dependency cycle"),
        ({"producer": {"demands": "other"}}, "selects different demands"),
        ({"producer": {"scale": 2}}, "uses a different scale"),
        ({"producer": {"failures": ["any-link"]}}, "names failures"),
        (
            {"producer": {"maintenance": ["swap"]}},
            "'healthy' names maintenance; the target's plan states supply the drains",
        ),
        ({"producer": {"forwarding": {"from": "third"}}}, "already reads forwarding.from"),
    ],
)
def test_incompatible_forwarding_producer_is_refused_at_from(
    tmp_path: Path, change: dict[str, Any], hint: str
) -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    doc["demands"]["other"] = {"source": "A", "destination": "C", "rate": 1}
    base = {"type": "placement", "demands": "ac"}
    doc["questions"] = {
        "source": base | {"forwarding": {"from": change.get("reference", "healthy")}},
        "healthy": base | change.get("producer", {}),
        "third": base,
    }
    _refused(
        doc,
        tmp_path / "refused.yaml",
        "invalid-question",
        hint,
        ("questions", "source", "forwarding", "from"),
    )


def test_from_checks_the_answered_scale(tmp_path: Path) -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    placement = {"type": "placement", "demands": "ac"}
    doc["questions"] = {
        "most": {"type": "max_scale", "demands": "ac", "resolution": 0.5},
        "healthy": placement,
        "kept": placement | {"scale": "most", "forwarding": {"from": "healthy"}},
    }

    def answers(model: n.Model) -> dict[str, n.Answer[n.Study]]:
        most = n.ask(model, "most")
        study = _proved(most, _solution(most, most.studies[0], [[]], [[]]), (Fraction(5, 2),))
        return {"most": n.attach(model, most, n.Result(most.token, Fraction(1), (study,)))}

    path = tmp_path / "answered-scale.yaml"
    for model in _doors(doc, path):
        scale_answers = answers(model)
        with pytest.raises(n.Refused) as exc:
            n.ask(model, "kept", answers=scale_answers)
        (issue,) = exc.value.refusals
        assert issue.rule == "invalid-question"
        assert issue.message == (
            "forwarding.from on 'kept': 'healthy' uses a different scale; use the same effective scale"
        )
        assert tuple(mark.key_path for mark in issue.places) == (("questions", "kept", "forwarding", "from"),)
    doc["questions"]["healthy"] = placement | {"scale": "most"}
    for model in _doors(doc, path):
        request = n.ask(model, "kept", answers=answers(model))
        assert request.scale == Fraction(5, 2)
        assert isinstance(recipe := request.forwarding, n.InstalledBefore)
        assert recipe.question == "healthy"


def test_question_order_resolves_typed_addresses_and_producer_scale(tmp_path: Path) -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    fit = {"type": "placement", "demands": "ac"}
    dependencies = {
        "scaled": fit | {"scale": "most"},
        "most": {"type": "max_scale", "demands": "ac", "resolution": 1},
        "flow": {"type": "max_flow", "source": "A", "destination": "C"},
    }
    doc["questions"] = dependencies | {"kept": fit | {"forwarding": {"from": "scaled"}, "scale": 2}}
    for model in _doors(doc, tmp_path / "order.yaml"):
        assert n.question_order(model, ("scaled",)) == ("most", "scaled")
        assert n.question_order(model, ("kept",)) == ("most", "kept")
        assert n.question_order(model) == ("flow", "most", "kept", "scaled")

    doc["questions"] = {
        "x": fit | {"expand": {"vars": [{"i": [10, 2]}]}},
        "g": {
            "questions": {
                "a-kept": fit | {"forwarding": {"from": "scaled"}, "scale": 2},
                "b-kept": fit | {"forwarding": {"from": "scaled"}, "scale": "/g/another"},
                "another": dependencies["most"],
                **dependencies,
            }
        },
    }
    expected = ("g/another", "g/flow", "g/most", "g/a-kept", "g/b-kept", "g/scaled", "x[2]", "x[10]")
    for questions in (doc["questions"], dict(reversed(doc["questions"].items()))):
        doc["questions"] = questions
        for model in _doors(doc, tmp_path / "order.yaml"):
            assert n.question_order(model) == expected
            assert n.question_order(model, ("/g/a-kept", "g/a-kept")) == ("g/most", "g/a-kept")
            assert n.question_order(model, ("g/b-kept",)) == ("g/another", "g/most", "g/b-kept")
            assert n.question_dependencies(model)["g/a-kept"] == ("g/scaled",)
            with pytest.raises(n.Refused, match=r"^question names are addresses \(text\)$"):
                n.question_order(model, cast(Any, [1]))
            for name in ("absent", "g"):
                with pytest.raises(n.Refused) as asking:
                    n.ask(model, name)
                with pytest.raises(n.Refused) as ordering:
                    n.question_order(model, [name])
                assert ordering.value.refusals == asking.value.refusals
            search = n.ask(model, "g/most")
            spec = _proved(search, _solution(search, search.studies[0], [[]], [[]]), (2,))
            answer = n.attach(model, search, n.Result(search.token, Fraction(1), (spec,)))
            with pytest.raises(n.MissingInput) as missing:
                n.ask(model, "g/a-kept")
            assert missing.value.names == ("g/most",)
            request = n.ask(model, "g/a-kept", answers={"g/most": answer})
            assert request.scale == 2 and request.scale_from == ("g/most",)
            assert isinstance(request.forwarding, n.InstalledBefore)
            assert request.forwarding.question == "g/scaled"


def test_cycle_of_scale_names_is_refused_at_the_wrong_question_type(tmp_path: Path) -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    fit = {"type": "placement", "demands": "ac"}
    doc["questions"] = {"a": fit | {"scale": "b"}, "b": fit | {"scale": "a"}}
    path = tmp_path / "cycle.yaml"
    path.write_text(model_yaml(doc), encoding="utf-8")
    for load in (lambda: n.build_model(doc), lambda: n.read_model(path)):
        with pytest.raises(n.Refused) as refused:
            load()
        assert [(r.rule, r.message, r.elements, r.places[0].key_path) for r in refused.value.refusals] == [
            (
                "invalid-question",
                f"scale on {a!r}: must name a max_scale question; {b!r} is a placement question",
                (a, b),
                ("questions", a, "scale"),
            )
            for a, b in (("a", "b"), ("b", "a"))
        ]


@pytest.mark.parametrize(("field", "value"), [("scale", "fit"), ("forwarding", {"from": "fit"})])
def test_preservation_search_cannot_read_other_questions(tmp_path: Path, field: str, value: object) -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    doc["questions"] = {
        "fit": {"type": "placement", "demands": "ac"},
        "most": {"type": "max_scale", "demands": "ac", field: value},
    }
    _refused(
        doc,
        tmp_path / "search.yaml",
        "rule-refused",
        f"max_scale does not take {field}",
        ("questions", "most", field),
    )


def test_preservation_mutual_producers_are_refused_at_their_references(tmp_path: Path) -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    fit = {"type": "placement", "demands": "ac"}
    doc["questions"] = {
        "a": fit | {"forwarding": {"from": "b"}},
        "b": fit | {"forwarding": {"from": "a"}},
    }
    path = tmp_path / "producer-cycle.yaml"
    path.write_text(model_yaml(doc), encoding="utf-8")
    for load in (lambda: n.build_model(doc), lambda: n.read_model(path)):
        with pytest.raises(n.Refused) as refused:
            load()
        assert [(r.rule, r.message, r.elements, r.places[0].key_path) for r in refused.value.refusals] == [
            (
                "invalid-question",
                f"forwarding.from on {a!r}: {b!r} already reads forwarding.from",
                (a, b),
                ("questions", a, "forwarding", "from"),
            )
            for a, b in (("a", "b"), ("b", "a"))
        ]


@pytest.mark.parametrize(("delivery", "verdict"), [(120, "violated"), (144, "held")])
def test_successful_placement_decides_its_loss_bound(tmp_path: Path, delivery: int, verdict: str) -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    doc["demands"]["ac"].update(rate=192, priority=3)
    doc["questions"] = {"spindle": {"type": "placement", "demands": "ac", "max_loss": 60}}
    for model in _doors(doc, tmp_path / "spindle.yaml"):
        request = n.ask(model, "spindle")
        (spec,) = request.studies
        result = _solution(request, spec, [[192]], [[delivery]])
        answer = n.attach(model, request, n.Result(request.token, Fraction(1), (result,)))
        assert answer.verdict == verdict
        assert answer.studies[0].value("delivered", 0) == [delivery]
        assert [(v.value, v.limit) for v in answer.violating] == ([(72, 60)] if delivery == 120 else [])


def test_drawn_verdict_reads_the_base_and_cases_drawn(tmp_path: Path) -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    doc["failures"] = {"cut": {"links": "ab-large"}}
    doc["questions"] = {
        "draw": {
            "type": "placement",
            "demands": "ac",
            "failures": "cut",
            "iterations": 3,
            "seed": 42,
            "max_loss": 5,
        },
    }
    for model in _doors(doc, tmp_path / "draw.yaml"):
        request = n.ask(model, "draw")
        (spec,) = request.studies
        assert spec.cases.occurrences == (0, 3)
        solved = _solution(request, spec, [[9], [9]], [[8], [4]])

        def attach(study: n.ResultStudy) -> n.Answer[n.Study]:
            return n.attach(model, request, n.Result(request.token, Fraction(1), (study,)))

        answer = attach(solved)
        assert (answer.verdict, answer.violating) == ("held", ())
        assert answer.studies[0].occurrences == (0, 3)
        assert answer.studies[0].value("delivered", 0) == [8]
        for case in range(2):
            offered, delivered = [[9], [9]], [[8], [4]]
            offered[case] = delivered[case] = [0]
            failed = _solution(request, spec, offered, delivered)
            status = tuple("failed" if i == case else "ok" for i in range(2))
            outputs = n.CaseOutputs(2, failures={case: n.ForwardingFailure("reaction", "solver failed")})
            with pytest.raises(n.BoundRefused) as exc:
                attach(replace(failed, status=status, case_outputs=outputs))
            (issue,) = exc.value.refusals
            assert (issue.rule, issue.message) == (
                "engine-refused",
                f"question 'draw', state (), study 'cut', case {case}: solver failed",
            )
            assert exc.value.cases == ((0, case),)
        broken = attach(_solution(request, spec, [[9], [9]], [[8], [3]]))
        assert broken.verdict == "violated"
        (violation,) = broken.violating
        assert (violation.case, violation.value, violation.limit) == (1, 6, 5)


def test_exact_and_drawn_verdicts_both_report_base_violation(tmp_path: Path) -> None:
    doc = yaml.safe_load("""
network:
  nodes: {A: {}, B: {}, C: {}, D: {}}
  links:
    ab: {ends: [A, B], capacity: 10}
    bc: {ends: [B, C], capacity: 10}
    ad: {ends: [A, D], capacity: 10}
    dc: {ends: [D, C], capacity: 1}
domains:
  net: {nodes: '**', forwarding: {routing: shortest_paths}}
demands:
  ac: {source: A, destination: C, rate: 10}
failures:
  cut: {links: dc}
questions:
  exact: {type: placement, demands: ac, failures: cut, max_loss: 2}
  drawn: {type: placement, demands: ac, failures: cut, max_loss: 2, iterations: 3, seed: 42}
""")
    for model in _doors(doc, tmp_path / "base-control.yaml"):
        for name in ("exact", "drawn"):
            request = n.ask(model, name)
            (spec,) = request.studies
            if name == "drawn":
                assert spec.cases.occurrences == (0, 3)
            # The base fits 2 units via B and 1 via D. Cutting dc sends all 10 via B.
            result = _solution(request, spec, [[10], [10]], [[3], [10]])
            answer = n.attach(model, request, n.Result(request.token, Fraction(1), (result,)))
            assert answer.verdict == "violated"
            (violation,) = answer.violating
            assert (violation.case, violation.bound, violation.value, violation.limit) == (
                0,
                "max_loss",
                7,
                2,
            )


def _raise_bound_refused() -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    doc["demands"]["ac"]["priority"] = 7
    doc["questions"] = {"fit": {"type": "placement", "demands": "ac", "max_loss": 5}}
    model = n.build_model(doc)
    request = n.ask(model, "fit")
    (spec,) = request.studies
    failed = replace(
        _solution(request, spec, [[0]], [[0]]),
        status=("failed",),
        case_outputs=n.CaseOutputs(1, failures={0: n.ForwardingFailure("reaction", "solver failed")}),
    )
    n.attach(model, request, n.Result(request.token, Fraction(1), (failed,)))


def test_bound_refused_crosses_a_spawned_worker_without_studies() -> None:
    with pytest.raises(n.BoundRefused) as original:
        _raise_bound_refused()
    assert original.value.cases == ((0, 0),)
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as pool:
        with pytest.raises(n.BoundRefused) as spawned:
            pool.submit(_raise_bound_refused).result(timeout=6)
    for error in (pickle.loads(pickle.dumps(original.value)), spawned.value):
        assert type(error) is n.BoundRefused
        assert error.studies == ()
        assert error.refusals == original.value.refusals
        assert error.args == original.value.args
        assert str(error) == str(original.value)


def test_loss_key_names_a_set_not_an_address_prefix(tmp_path: Path) -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    trip = {"source": "A", "destination": "C", "rate": 3}
    doc["demands"] = {"gold": {"demands": {"g": trip}}, "golden": trip}
    doc["questions"] = {
        "fit": {
            "type": "placement",
            "demands": "**",
            "max_loss": [{"demands": "gold", "limit": 0}, {"demands": "golden", "limit": 0}],
        }
    }
    for model in _doors(doc, tmp_path / "demand-keys.yaml"):
        request = n.ask(model, "fit")
        assert model.demands.address(request.demands.rows) == ["gold/g", "golden"]
        study = _solution(request, request.studies[0], [[3, 3]], [[3, 0]])
        answer = n.attach(model, request, n.Result(request.token, Fraction(1), (study,)))
        assert answer.verdict == "violated"
        assert answer.violating == (
            n.Violation((), None, 0, "max_loss", 1, None, 3, 0, context=answer.studies[0].context(0)),
        )


@pytest.mark.parametrize(
    ("offered", "delivered", "lost_capacity", "lost_path", "excused", "verdict"),
    [
        (120, 48, 0, 72, 0, "violated"),
        (100, 50, 50, 0, 20, "held"),
    ],
    ids=["no-path-counts", "excused-does-not-count"],
)
def test_loss_bound_compares_offered_minus_delivered(
    tmp_path: Path,
    offered: int,
    delivered: int,
    lost_capacity: int,
    lost_path: int,
    excused: int,
    verdict: str,
) -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    doc["demands"]["ac"]["rate"] = 120
    doc["questions"] = {"fit": {"type": "placement", "demands": "ac", "max_loss": 60}}
    for model in _doors(doc, tmp_path / "loss-account.yaml"):
        request = n.ask(model, "fit")
        study = _solution(
            request,
            request.studies[0],
            [[offered]],
            [[delivered]],
            lost_capacity=[[lost_capacity]],
            lost_path=[[lost_path]],
            excused=[[excused]],
        )
        answer = n.attach(model, request, n.Result(request.token, Fraction(1), (study,)))
        assert answer.studies[0].value("lost_capacity", 0) == [lost_capacity]
        assert answer.verdict == verdict
        if verdict == "violated":
            assert answer.violating == (
                n.Violation(
                    (), None, 0, "max_loss", None, None, 72, 60, context=answer.studies[0].context(0)
                ),
            )
        else:
            assert not answer.violating


def test_loss_map_and_utilization_keep_all_rows(tmp_path: Path) -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    doc["demands"] = {
        "gold": {"demands": {"g": {"source": "A", "destination": "C", "rate": 9, "priority": 0}}},
        "bulk": {"source": "A", "destination": "C", "rate": 1, "priority": 1},
    }
    q = {
        "type": "placement",
        "demands": "**",
        "max_loss": [{"demands": "gold/g", "limit": 2}, {"demands": "gold", "limit": 3}],
    }
    doc["questions"] = {"loss": q, "both": q | {"max_utilization": 0.8}}
    for model in _doors(doc, tmp_path / "loss.yaml"):
        r = n.ask(model, "loss")
        rs = _solution(r, r.studies[0], [[9, 1]], [[5, 0]])
        answer = n.attach(model, r, n.Result(r.token, Fraction(1), (rs,)))
        assert answer.violating == (
            n.Violation((), None, 0, "max_loss", 0, None, 4, 2, context=answer.studies[0].context(0)),
            n.Violation((), None, 0, "max_loss", 1, None, 4, 3, context=answer.studies[0].context(0)),
        )
        r = n.ask(model, "both")
        fullest = n.Fullest((0, 0), 5, 6, 0)
        both = replace(rs, fullest=(fullest,))
        full = n.attach(model, r, n.Result(r.token, Fraction(1), (both,)))
        context = full.studies[0].context(0)
        assert full.violating == (
            *(replace(violation, context=context) for violation in answer.violating),
            n.Violation(
                (),
                None,
                0,
                "max_utilization",
                None,
                (0, 0),
                Fraction(5, 6),
                Fraction(4, 5),
                context=context,
            ),
        )


def test_computed_placement_refuses_unaccounted_loss_by_leaf_and_demand() -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    model = n.build_model(doc)
    request = n.ask(model, "survive-one-cut")
    (spec,) = request.studies
    valid = _solution(request, spec, [[4]] * 4, [[4], [3], [4], [4]])

    def attach(study: n.ResultStudy) -> n.Answer[n.Study]:
        return n.attach(model, request, n.Result(request.token, Fraction(1), (study,)))

    assert attach(valid).studies[0].leaf_value("lost_capacity", 1) == [1]
    zero = np.zeros_like(valid.lost_capacity)
    wrong_leaf = replace(valid, leaf_amounts={**valid.leaf_amounts, "lost_capacity": zero})
    with pytest.raises(ValueError, match=r"case 1 leaf 0 loses 1 but its causes count 0"):
        attach(replace(wrong_leaf, lost_capacity=zero))
    with pytest.raises(ValueError, match=r"case 1 leaf 0 loses 1 but its causes count 0"):
        attach(wrong_leaf)
    with pytest.raises(ValueError, match="leaf lost_capacity does not sum to demand position 0"):
        attach(replace(valid, lost_capacity=zero))


def test_domain_free_capacity_retains_declared_metrics(tmp_path: Path) -> None:
    doc: dict[str, Any] = {
        "network": {
            "nodes": dict.fromkeys(("s", "x", "m", "t"), dict[str, object]()),
            "links": {
                "gate": {"ends": ["s", "x"], "capacity": 1},
                "direct": {"ends": ["x", "t"], "capacity": 1, "metric": {"x": 9, "t": 2}},
                "hop1": {"ends": ["x", "m"], "capacity": 1},
                "hop2": {"ends": ["m", "t"], "capacity": 1},
            },
        },
        "questions": {"flow": {"type": "max_flow", "source": "s", "destination": "t"}},
    }
    for model in _doors(doc, tmp_path / "capacity.yaml"):
        request = n.ask(model, "flow")
        assert not request.network.routing_domains and not request.forwarding_models
        assert model.links.address(request.network.link_rows) == ["direct", "gate", "hop1", "hop2"]
        assert request.network.metric.from_a.decode(range(4)) == [2, 1, 1, 1]
        assert request.network.metric.from_b.decode(range(4)) == [9, 1, 1, 1]
        assert request.network.capacity.from_a.decode(range(4)) == [1, 1, 1, 1]
        assert isinstance(request.forwarding, n.ForwardingModel)
        assert request.forwarding.routing == "centralized_te"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        *(
            ("type", name)
            for name in (
                "MaximumSupportedDemand",
                "TunnelCountAnalysis",
                "CostPower",
                "cost",
                "NetworkStats",
                "network_stats",
                "BuildGraph",
                "ports",
                "reach",
                "power_space",
                "paths",
                "sensitivity",
            )
        ),
        ("failure_states", ["stale"]),
        ("stale", True),
        ("outputs", {"edge_flows": True}),
        ("details", True),
        ("interaction", "simultaneous"),
        ("failure_trace", True),
        ("workers", 3),
        ("aggregation_level", 1),
        ("include_disabled", True),
        ("excluded_nodes", ["A"]),
        ("excluded_links", ["bc"]),
        ("question", "prior"),
        ("answer", True),
        ("draw", True),
        ("counts", [1]),
        ("design_demand", 10),
        ("add_reverse", True),
        ("alpha_start", 1),
        ("alpha_min", 0.1),
        ("alpha_max", 2),
        ("alpha_tolerance", 0.01),
        ("growth_factor", 2),
        ("max_bracket_iters", 4),
        ("max_bisect_iters", 4),
        ("scale_start", 1),
        ("scale_min", 0.1),
        ("scale_max", 2),
        ("scale_tolerance", 0.01),
        ("max_fill", 1),
        ("target", "C"),
        ("offer", 2),
        ("capacities", "reach"),
    ],
)
def test_an_unknown_question_input_is_an_ordinary_refusal(tmp_path: Path, field: str, value: object) -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    doc["questions"] = {"fit": {"type": "placement", "demands": "ac", field: value}}
    if field == "type":
        rule = "type"
        message = (
            f"question 'fit': undeclared question type {value!r}. "
            "Write one of: placement, max_flow, max_scale, loss_over_time"
        )
    else:
        rule, message = "unknown-key", f"question 'fit': undeclared field {field!r}"
        suggestion = {"interaction": "iterations", "question": "questions", "counts": "count"}.get(field)
        if suggestion:
            message += f". Did you mean {suggestion!r}?"
    _refused(doc, tmp_path / "old.yaml", rule, message, ("questions", "fit", field), exact=True)


@pytest.mark.parametrize(("value", "shape"), [({"questions": "most"}, "map"), ([], "list")])
def test_a_scale_of_another_shape_is_a_type_refusal_at_the_field(
    tmp_path: Path, value: object, shape: str
) -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    doc["questions"] = {"fit": {"type": "placement", "demands": "ac", "scale": value}}
    message = f"question 'fit' scale: invalid value shape {shape}"
    _refused(doc, tmp_path / "scale.yaml", "type", message, ("questions", "fit", "scale"), exact=True)


def test_requirements_section_and_unselected_loss_key(tmp_path: Path) -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    path = tmp_path / "bounds.yaml"
    _refused(
        doc | {"requirements": {}},
        path,
        "unknown-key",
        "undeclared section 'requirements'",
        ("requirements",),
        exact=True,
    )
    with pytest.raises(n.Refused, match="ask\\(model, name\\)"):
        n.ask(n.build_model(doc), {"requirements": "survive-one-cut"})
    doc["questions"] = {
        "fit": {"type": "placement", "demands": "ac", "max_loss": [{"demands": "absent", "limit": 0}]}
    }
    _refused(
        doc,
        path,
        "name-does-not-resolve",
        "'absent' names no record",
        ("questions", "fit", "max_loss", n.Index(0), "demands"),
    )


def test_scale_search_takes_each_state_base_and_drawn_case(tmp_path: Path) -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    doc["questions"] = {
        "search": {
            "type": "max_scale",
            "demands": "ac",
            "resolution": 1,
            "maintenance": {"swap": {"any": 1}},
            "failures": ["any-link"],
            "iterations": 1,
            "seed": 3,
        }
    }
    for model in _doors(doc, tmp_path / "scale-states.yaml"):
        request = n.ask(model, "search")
        first, second = request.studies
        assert (first.state, second.state) == (0, 1)
        assert [len(study.cases.causes) for study in (first, second)] == [2, 2]
        assert first.cases.occurrences == second.cases.occurrences == (0, 1)
        assert first.cases.traces == second.cases.traces
        assert first.cases.causes == second.cases.causes
        a = _proved(request, _solution(request, first, [[], []], [[], []]), (1, 2))
        b = _proved(request, _solution(request, second, [[], []], [[], []]), (2, 3))
        result = n.Result(request.token, Fraction(1), (a, b))
        answer = n.attach(model, request, result)
        assert answer.scalar == 1
        study = answer.studies[0]
        assert study.cases is first.cases
        assert study.occurrences == first.cases.occurrences == (0, 1)
        assert study.cases.traces is not None
        assert study.cases.traces == first.cases.traces
        missing = replace(result, studies=(a, _proved(request, b, (2, None))))
        answer = n.attach(model, request, missing)
        assert answer.scalar is None
        assert answer.studies[0].value("scale", 1) == 2
        assert answer.studies[1].value("scale", 1) is None


def test_preservation_request_excludes_run_controls_cost_and_requirements(tmp_path: Path) -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    doc["questions"] = {"fit": {"type": "placement", "demands": "ac", "max_loss": 1}}
    for model in _doors(doc, tmp_path / "request.yaml"):
        request = n.ask(model, "fit")
        assert request.max_loss == (n.DemandBound(None, 1, (0,)),)
        for name in ("outputs", "workers", "search", "failure_trace", "cost", "requirement", "requirements"):
            assert not hasattr(request, name)
        with pytest.raises(TypeError, match="failure_trace"):
            n.ask(model, "fit", **cast(Any, {"failure_trace": True}))


def test_failed_eligible_case_refuses_boundary_with_diagnostic(tmp_path: Path) -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    for model in _doors(doc, tmp_path / "engine-failure.yaml"):
        request = n.ask(model, "survive-one-cut")
        (spec,) = request.studies
        rs = _solution(request, spec, [[9], [0], [9], [9]], [[7], [0], [7], [7]])
        bad = replace(
            rs,
            status=("ok", "failed", "ok", "ok"),
            case_outputs=n.CaseOutputs(
                4, failures={1: n.ForwardingFailure("reaction", "no route computation")}
            ),
        )
        with pytest.raises(n.BoundRefused) as exc:
            n.attach(model, request, n.Result(request.token, Fraction(1), (bad,)))
        (issue,) = exc.value.refusals
        assert (issue.rule, issue.message) == (
            "engine-refused",
            "question 'survive-one-cut', state (), study 'any-link', case 1: no route computation",
        )
        assert exc.value.studies[0].value("delivered", 0) == [7]
        with pytest.raises(ValueError, match="no route computation"):
            exc.value.studies[0].value("delivered", 1)


def test_bound_refusal_points_to_the_failed_question(tmp_path: Path) -> None:
    text = """\
units: {resolution: 1}
network:
  nodes: {a: {}, b: {}}
  links: {ab: {ends: [a, b], capacity: 10}}
domains:
  net: {nodes: '**', forwarding: {routing: shortest_paths}}
demands:
  first: {source: a, destination: b, rate: 3, priority: 1}
  second: {source: a, destination: b, rate: 3, priority: 2}
questions:
  fit:
    type: placement
    demands: '**'
    max_utilization: 0.8
    max_loss:
      - {demands: second, limit: 2}
      - {demands: first, limit: 1}
"""
    path = tmp_path / "bound.yaml"
    path.write_text(text)
    for model, source in (
        (n.read_model(path), str(path)),
        (n.build_model(cast(dict[str, object], yaml.safe_load(text))), None),
    ):
        request = n.ask(model, "fit")
        (spec,) = request.studies
        ok = _solution(request, spec, [[3, 3]], [[3, 3]], fullest=(n.Fullest((0, 0), 6, 10, 0),))

        def attach(study: n.ResultStudy) -> n.Answer[n.Study]:
            return n.attach(model, request, n.Result(request.token, Fraction(1), (study,)))

        assert attach(ok).verdict == "held"
        prefix = "question 'fit', state (), study None, case 0: "
        failed = _solution(request, spec, [[0, 0]], [[0, 0]])
        with pytest.raises(n.BoundRefused) as exc:
            attach(
                replace(
                    failed,
                    status=("failed",),
                    case_outputs=n.CaseOutputs(
                        1, failures={0: n.ForwardingFailure("reaction", "solver failed")}
                    ),
                )
            )
        points = (n.Place(source, 12, 5, ("questions", "fit")),) if source is not None else ()
        assert exc.value.refusals == (n.Refusal("engine-refused", prefix + "solver failed", points),)


def test_violations_and_delivery_rows_carry_their_own_case_context() -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    doc["questions"]["whole-swap"]["max_utilization"] = 0.5
    model = n.build_model(doc)
    for question, losses in (("survive-one-cut", [[1, 5, 3, 9]]), ("whole-swap", [[1], [5], [3], [9]])):
        request = n.ask(model, question)
        bounded = request.max_utilization is not None
        result = tuple(
            _solution(
                request,
                spec,
                [[9]] * len(row),
                [[9 - loss] for loss in row],
                # The swap leaves the link from B to C in service in every state.
                fullest=(n.Fullest((2, 1), 8, 8, 0),) * len(row) if bounded else None,
            )
            for spec, row in zip(request.studies, losses, strict=True)
        )
        answer = n.attach(model, request, n.Result(request.token, Fraction(1), result))
        assert answer.violating
        if bounded:
            assert {v.state for v in answer.violating if v.bound == "max_utilization"} == {
                s.state for s in answer.studies
            }
        for v in answer.violating:
            (study,) = [s for s in answer.studies if (s.state, s.name) == (v.state, v.study)]
            assert v.context == study.context(v.case)
            assert (v.context.state, v.context.study, v.context.case) == (v.state, v.study, v.case)
        for study in answer.studies:
            assert study.cases is not None
            for case in range(len(study.cases.causes)):
                assert study.context(case).case == case
                assert {row.context for row in study.delivery(case)} == {study.context(case)}


def _scale_reference_model(extra_demands: dict[str, Any] | None = None) -> n.Model:
    return n.build_model(
        {
            "network": {
                "nodes": {"s": {}, "t": {}},
                "links": {"st": {"ends": ["s", "t"], "capacity": 10}},
            },
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {"d": {"source": "s", "destination": "t", "rate": 1}} | (extra_demands or {}),
            "questions": {
                "most": {"type": "max_scale", "demands": "d", "resolution": 1},
                "scaled": {"type": "placement", "demands": "**", "scale": "most"},
            },
        }
    )


@pytest.mark.parametrize("bad", [0, -1, True, 0.5, np.int64(1)])
def test_scale_dependency_refuses_a_nonpositive_or_inexact_answer_quantum(bad: Any) -> None:
    model = _scale_reference_model()
    answer = _scale_answer(model, "most", 1)
    assert n.ask(model, "scaled", answers={"most": answer}).network.units.resolution == 1
    with pytest.raises(n.Refused) as refused:
        n.ask(model, "scaled", answers={"most": replace(answer, q=bad)})
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message, issue.elements) == (
        "range",
        "Give a max_scale answer with a positive exact quantum for 'most'",
        ("most",),
    )
    assert issue.places[0].key_path == ("questions", "scaled", "scale")


def test_pair_range_message_names_the_scale_answer() -> None:
    model = _scale_reference_model({"huge": {"source": "s", "destination": "t", "rate": 2**55}})
    answer = _scale_answer(model, "most", 1)
    # The same rate fits the pair storage at q=1 but not at q=1/512.
    assert list(n.ask(model, "scaled", answers={"most": answer}).pairs.units()) == [1, 2**55]
    with pytest.raises(n.Refused) as refused:
        n.ask(model, "scaled", answers={"most": replace(answer, q=Fraction(1, 512))})
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message, issue.elements) == (
        "range",
        "demand 'huge' asks too many whole units on one pair at the quantum 1/512 of scale answer 'most'. "
        "Rerun the scale search at a coarser resolution.",
        ("huge",),
    )
    assert issue.places[0].key_path == ("demands", "huge", "rate")


def test_attach_refuses_zero_capacity_in_a_fullest_direction() -> None:
    doc = yaml.safe_load(_example("bounds.yaml"))
    doc["questions"] = {"fit": {"type": "placement", "demands": "ac", "max_utilization": 0.9}}
    model = n.build_model(doc)
    request = n.ask(model, "fit")
    study = _solution(request, request.studies[0], [[3]], [[3]], fullest=(n.Fullest((0, 0), 3, 6, 0),))
    assert n.attach(model, request, n.Result(request.token, Fraction(1), (study,))).verdict == "held"
    for load in (0, 3):
        invalid = replace(study, fullest=(n.Fullest((0, 0), load, 0, 0),))
        with pytest.raises(
            ValueError, match="gives 0 units of capacity to its fullest direction, which has 6"
        ):
            n.attach(model, request, n.Result(request.token, Fraction(1), (invalid,)))
