"""Tasks under way act together, on drains and with failures, in static and time questions."""

from typing import Any

import pytest
from _case_labels import case_labels
from test_time_questions import time_document

import netlab_model as n


def watch(select: dict[str, Any]) -> dict[str, Any]:
    """Drain hard whatever stops passing traffic."""
    return {**select, "require": {"min_passing": "100%"}, "phases": [{"drain": "hard"}]}


def carriers() -> dict[str, Any]:
    doc = time_document()
    doc["physical"] = {
        "pa": {},
        "pb": {},
        "P": {"ends": ["pa", "pb"]},
        "Q": {"ends": ["pa", "pb"]},
    }
    doc["network"]["nodes"]["A"]["location"] = "pa"
    doc["network"]["nodes"]["B"]["location"] = "pb"
    doc["network"]["links"]["ab"].update(capacity=75, via={"P": 2, "Q": 1})
    doc["domains"]["net"]["drain"] = {"hard": "exclude"}
    doc["health"] = {"watch": watch({"links": "ab"})}
    doc["failures"] = {
        "p": {"physical": "P", "effect": "drop"},
        "cut": {"physical": "Q"},
        "q-drop": {"physical": "Q", "effect": "drop"},
    }
    return doc


def test_policies_and_initial_cases_resolve_the_real_carrier_batch() -> None:
    doc = carriers()
    q = doc["questions"]["q"]
    q.update(failures=["p"], outages=[{"failures": "cut", "start": 0}])
    request = n.ask(n.build_model(doc), "q")
    assert request.time is not None
    control, failed = request.studies[0].time_runs
    (cut,) = request.time.outages
    resolve = n.TimeCaseResolver(request.model).resolve
    drains = ((request.time.groups[0], 0),)
    case = resolve((failed.initial, cut), drains=drains)
    assert case.failures.drop_links == (0,)
    assert case.drains.exclude.links == (0,)
    assert n.case_capacities(request.model, request.network, case.failures.circuits) == {0: (50, 50)}
    assert case_labels(request.model, request.studies[0].cases) == ((), (("p", "P"),))
    assert request.studies[0].cases.circuits == (case.failures.circuits, case.failures.circuits)
    assert resolve((control.initial, cut)) == resolve((cut,))
    assert resolve((cut,)).failures.drop_links == ()
    with pytest.raises(n.Refused, match="only some circuits"):
        resolve((failed.initial,), drains=drains)

    del q["failures"]
    q["outages"] = [{"failures": name, "start": 0} for name in ("p", "q-drop")]
    simultaneous = n.ask(n.build_model(doc), "q")
    assert simultaneous.time is not None
    both = simultaneous.time.outages
    resolve = n.TimeCaseResolver(simultaneous.model).resolve
    drains = ((simultaneous.time.groups[0], 0),)
    assert resolve(both, drains=drains).drains.exclude.links == (0,)
    assert resolve(reversed(both), drains=drains).drains.exclude.links == (0,)
    with pytest.raises(n.Refused, match="only some circuits"):
        resolve(both[:1], drains=drains)


def test_a_holder_group_drains_the_same_leaves_as_static_maintenance() -> None:
    doc = time_document()
    doc["network"]["nodes"] = {
        "H": {"nodes": {"A": {"detection_time": 0}, "B": {"detection_time": 0}}},
        "X": {"detection_time": 0},
    }
    doc["network"]["links"] = {k: {"ends": [f"H/{k}", "X"], "capacity": 10} for k in ("A", "B")}
    doc["demands"]["d"].update(source="H/A", destination="X")
    doc["domains"]["net"].update(nodes=["H/A", "H/B", "X"], drain={"hard": "exclude"})
    doc["health"] = {"watch": watch({"nodes": "H"})}
    doc["failures"] = {"holder": {"nodes": "H", "effect": "drop"}}
    doc["questions"]["q"]["outages"] = [{"failures": "holder", "start": 0}]
    doc["maintenance"] = {"work": {"select": {"nodes": "H"}, "phases": [{"drain": "hard"}]}}
    doc["questions"]["static"] = {"type": "placement", "demands": "d", "maintenance": ["work"]}
    model = n.build_model(doc)
    request = n.ask(model, "q")
    assert request.time is not None
    faults = request.time.outages
    static = n.ask(model, "static").states[-1].exclude
    assert model.nodes.address(static.nodes) == ["H/A", "H/B"]
    drains = ((request.time.groups[0], 0),)
    assert n.TimeCaseResolver(model).resolve(faults, drains=drains).drains.exclude == static


def test_a_run_realises_only_the_drains_of_its_active_tasks() -> None:
    doc = time_document()
    doc["domains"]["net"]["drain"] = {"hard": "exclude"}
    doc["maintenance"] = {
        key: {"select": {"links": "ab"}, "phases": [{"drain": key}], "duration": 2}
        for key in ("soft", "hard")
    }
    doc["questions"]["q"]["maintenance"] = ["soft", "hard"]
    answer = n.ask(n.build_model(doc), "q")
    assert answer.time is not None
    hard, soft = (plan.tasks[0] for plan in answer.time.maintenance)
    assert (hard.phases[0].drain, soft.phases[0].drain) == ("hard", "soft")
    resolve = n.TimeCaseResolver(answer.model).resolve
    result = resolve((), tasks=((soft, 0), (hard, 0)))
    assert result.drains.exclude.links == (0,)
    assert not result.drains.metric
    with pytest.raises(n.Refused, match="soft"):
        resolve((), tasks=((soft, 0),))
    doc["questions"]["q"]["maintenance"] = {"soft": {"any": 1}}
    with pytest.raises(n.Refused, match="soft"):
        n.ask(n.build_model(doc), "q")


def test_domain_drop_names_an_expressible_failure_in_both_forms() -> None:
    doc = time_document()
    doc["domains"]["rack"] = {"nodes": "A", "failure": {}}
    doc["failures"] = {"rack-drop": {"domains": "rack", "effect": "drop"}}
    answer = doc["questions"]["q"]
    for field, value, path in (
        ("failures", ["rack-drop"], ("questions", "q", "failures")),
        (
            "outages",
            [{"failures": "rack-drop", "start": 0}],
            ("questions", "q", "outages", n.Index(0), "failures"),
        ),
    ):
        answer[field] = value
        with pytest.raises(n.Refused, match=r"cannot drop domain 'rack'.*nodes: \['A'\]") as error:
            n.ask(n.build_model(doc), "q")
        assert error.value.refusals[0].places[0].key_path == path
        del answer[field]
    doc["failures"]["rack-drop"] = {"nodes": "A", "effect": "drop"}
    answer["outages"] = [{"failures": "rack-drop", "start": 0}]
    request = n.ask(n.build_model(doc), "q")
    assert request.time is not None
    assert n.TimeCaseResolver(request.model).resolve(request.time.outages).failures.drop_nodes == (0,)


def test_outage_accepts_numeric_whole_pool_but_not_a_choice() -> None:
    doc = time_document()
    doc["network"]["nodes"]["C"] = {"detection_time": 0}
    doc["network"]["links"]["bc"] = {"ends": ["B", "C"], "capacity": 10}
    doc["failures"] = {"pair": {"links": ["ab", "bc"], "any": 2}}
    doc["questions"]["q"]["outages"] = [{"failures": "pair", "start": 0}]
    request = n.ask(n.build_model(doc), "q")
    assert request.time is not None
    cut = n.TimeCaseResolver(request.model).resolve(request.time.outages).failures
    assert request.model.links.address(cut.links) == ["ab", "bc"]
    doc["failures"]["pair"]["any"] = 1
    with pytest.raises(n.Refused, match="leaves a choice"):
        n.ask(n.build_model(doc), "q")


def test_active_tasks_use_static_typed_order_regardless_of_arrival() -> None:
    doc = time_document()
    doc["network"]["nodes"]["r"] = {"count": 10, "detection_time": 0}
    doc["domains"]["net"]["drain"] = {"hard": "exclude"}
    doc["maintenance"] = {
        "work": {"select": {"nodes": ["r[10]", "r[2]"]}, "phases": [{"drain": "hard"}], "duration": 2},
    }
    doc["questions"]["q"]["maintenance"] = ["work"]
    doc["questions"]["static"] = {"type": "placement", "demands": "d", "maintenance": ["work"]}
    model = n.build_model(doc)
    request = n.ask(model, "q")
    assert request.time is not None
    tasks = [(task, 0) for task in request.time.maintenance[0].tasks]
    static = n.ask(model, "static").states[-1]
    assert static.tasks == (("work", "nodes", "r[2]"), ("work", "nodes", "r[10]"))
    resolve = n.TimeCaseResolver(model).resolve
    assert resolve((), tasks=tasks).drains == resolve((), tasks=reversed(tasks)).drains == static
