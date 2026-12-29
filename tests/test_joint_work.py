"""What several tasks take out together: the same in a static state, in a time run and for one element."""

from __future__ import annotations

import sys
from itertools import combinations
from pathlib import Path
from random import Random
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import netlab_model as n


def cables(via: dict[str, list[str]], **domain: Any) -> dict[str, Any]:
    """Links between a and b, each with one circuit on every cable it lists, and work on every cable."""
    names = sorted({cable for used in via.values() for cable in used})
    return {
        "units": {"time": "s"},
        "physical": {"x": {}, "y": {}, **{name: {"ends": ["x", "y"], "length": 1} for name in names}},
        "network": {
            "nodes": {
                "a": {"location": "x", "detection_time": 0},
                "b": {"location": "y", "detection_time": 0},
            },
            "links": {
                link: {"ends": ["a", "b"], "capacity": 10, "via": dict.fromkeys(used, 1)}
                for link, used in via.items()
            },
        },
        "domains": {
            "net": {
                "nodes": "**",
                "forwarding": {"routing": "shortest_paths", "admission": "none"},
                "drain": {"soft": {"metric": 100}, "hard": "exclude"},
            },
            "pool": {"links": "**", **domain},
        },
        "maintenance": {
            "dig": {"select": {"physical": names}, "duration": 10, "phases": [{"effect": "down"}]}
        },
        "demands": {"d": {"source": "a", "destination": "b", "rate": 1}},
        "questions": {
            "states": {"type": "placement", "demands": "d", "maintenance": ["dig"]},
            "t": {"type": "loss_over_time", "demands": "d", "horizon": 100, "maintenance": ["dig"]},
        },
    }


def chosen(state: n.PlanState) -> tuple[Any, ...]:
    return tuple(task[2] for task in state.tasks)


def work(model: n.Model) -> tuple[n.TimeRequest, dict[Any, n.TimedTask]]:
    time = n.ask(model, "t").time
    assert time is not None
    return time, {task.identity[2]: task for plan in time.maintenance for task in plan.tasks}


def test_two_works_that_cut_a_link_together_use_its_place() -> None:
    model = n.build_model(cables({"ab": ["c1", "c2"], "spare": ["c3"]}, max_unavailable={"links": 0}))
    # Each of c1 and c2 leaves ab one circuit. Together they take it down, and c3 takes down spare alone.
    assert [chosen(state) for state in n.ask(model, "states").states] == [(), ("c1",), ("c2",)]
    _, tasks = work(model)
    resolver = n.TimeCaseResolver(model)
    assert [resolver.usage((), [(tasks[c], 0) for c in group]) for group in (["c1"], ["c1", "c2"])] == [
        (0,),
        (1,),
    ]


def test_a_duct_that_falls_with_its_last_subduct_uses_a_place() -> None:
    doc = cables({"ab": ["route"], "spare": ["other"]}, max_unavailable={"links": 0})
    doc["physical"]["route"] = {"ends": ["x", "y"], "segments": ["duct"]}
    doc["physical"]["duct"] = {
        "ends": ["x", "y"],
        "physical": {"sub": {"count": 2, "ends": ["/x", "/y"], "length": 1}},
    }
    doc["maintenance"]["dig"]["select"]["physical"] = ["duct/sub[1]", "duct/sub[2]"]
    states = n.ask(n.build_model(doc), "states").states
    assert [chosen(state) for state in states] == [(), ("duct/sub[1]",), ("duct/sub[2]",)]


def test_static_states_and_time_usage_agree_on_random_cables() -> None:
    random = Random(20261224)
    joint = 0
    for _ in range(40):
        names = [f"c{i}" for i in range(random.randint(2, 4))]
        via = {
            f"l{i}": [c for c in names if random.random() < 0.6] or [random.choice(names)]
            for i in range(random.randint(1, 4))
        }
        limit = random.randint(0, len(via))
        model = n.build_model(cables(via, max_unavailable={"links": limit}))
        _, tasks = work(model)
        resolver = n.TimeCaseResolver(model)
        used = sorted(tasks)
        allowed: set[tuple[str, ...]] = set()
        for size in range(len(used) + 1):
            for group in combinations(used, size):
                lost = sum(set(carriers) <= set(group) for carriers in via.values())
                assert resolver.usage((), [(tasks[c], 0) for c in group]) == (lost,)
                joint += lost > sum(set(carriers) <= {c} for carriers in via.values() for c in group)
                if lost <= limit:
                    allowed.add(group)
        states = n.ask(model, "states").states
        assert {chosen(state) for state in states} == allowed and len(states) == len(allowed)
    assert joint > 20


@pytest.mark.parametrize(
    ("first", "second", "soft", "hard"),
    [("soft", "soft", ["ab"], []), ("soft", "hard", ["ab"], []), ("hard", "hard", [], ["ab"])],
)
def test_drained_cables_drain_the_link_that_would_fall_with_both(
    first: str, second: str, soft: list[str], hard: list[str]
) -> None:
    doc = cables({"ab": ["c1", "c2"], "spare": ["c3"]})
    plans: dict[str, dict[str, Any]] = {
        "one": {"select": {"physical": "c1"}, "phases": [{"drain": first}, {"after": 5, "effect": "down"}]},
        "two": {"select": {"physical": "c2"}, "phases": [{"drain": second}]},
    }
    doc["maintenance"] = {name: {**plan, "duration": 10} for name, plan in plans.items()}
    doc["questions"]["states"]["maintenance"] = doc["questions"]["t"]["maintenance"] = ["one", "two"]
    model = n.build_model(doc)
    _, tasks = work(model)
    resolver = n.TimeCaseResolver(model)

    def drained(state: n.PlanState) -> tuple[list[str], list[str]]:
        return model.links.address(state.soft.links), model.links.address(state.exclude.links)

    both = resolver.resolve((), tasks=[(tasks["c1"], 0), (tasks["c2"], 0)]).drains
    assert drained(both) == (soft, hard)
    assert drained(resolver.resolve((), tasks=[(tasks["c1"], 0)]).drains) == ([], [])
    static: dict[tuple[Any, ...], n.PlanState] = {
        state.tasks: state for state in n.ask(model, "states").states
    }
    named = ("one", "physical", "c1", first), ("two", "physical", "c2")
    assert drained(static[named]) == (soft, hard)
    # With c1 cut, the last circuit rides c2, so its drain is the drain of the link.
    cut = resolver.resolve((), tasks=[(tasks["c1"], 1), (tasks["c2"], 0)]).drains
    assert drained(cut) == ((["ab"], []) if second == "soft" else ([], ["ab"]))
    assert drained(static[(("one", "physical", "c1", "down"), named[1])]) == drained(cut)


def test_the_second_work_takes_the_group_that_falls_with_both() -> None:
    doc = cables({"ab": ["c1", "c2"], "spare": ["c3"]})
    doc["health"] = {"whole": {"links": ["ab", "spare"], "require": {"min_up": 1}}}
    model = n.build_model(doc)
    time, tasks = work(model)
    resolver = n.TimeCaseResolver(model)
    names = [group.identity[2] for group in time.groups]

    def touched(task: str, *running: str) -> list[Any]:
        return [names[i] for i in resolver.touched(tasks[task], (), [(tasks[c], 0) for c in running])]

    assert touched("c2") == [] and touched("c2", "c1") == ["ab"]
    assert touched("c3", "c1") == ["spare"]


def mixed(random: Random) -> dict[str, Any]:
    """A ring over cables, with work on nodes, links, cables and a site, in phases of different effects."""
    size = random.randint(3, 4)
    sites = [f"s{i}" for i in range(size)]
    spans = [f"c{i}{side}" for i in range(size) for side in "ab"]
    phases: list[dict[str, Any]] = [
        {"drain": "soft"},
        {"after": 2, "effect": "down"},
        {"after": 4, "drain": "hard"},
    ]
    plans: dict[str, dict[str, Any]] = {
        "cables": {"select": {"physical": random.sample(spans, 2)}, "phases": phases[: random.randint(1, 3)]},
        "elements": random.choice(
            [
                {"select": {"nodes": random.choice(sites)}, "phases": phases[:2]},
                {"select": {"links": f"l{random.randrange(size)}"}, "phases": phases[1:]},
                {"select": {"domains": "span"}, "phases": phases},
            ]
        ),
    }
    plans["elements"]["phases"] = [
        {**phase, "after": 2 * i} for i, phase in enumerate(plans["elements"]["phases"])
    ]
    failed = {
        "node": {"nodes": random.choice(sites)},
        "cable": {"physical": random.choice(spans)},
        "silent": {"links": f"l{random.randrange(size)}", "effect": "drop"},
    }
    return {
        "units": {"time": "s"},
        "physical": {
            **{f"p{i}": {} for i in range(size)},
            **{
                f"c{i}{side}": {"ends": [f"p{i}", f"p{(i + 1) % size}"], "length": 1}
                for i in range(size)
                for side in "ab"
            },
        },
        "network": {
            "nodes": {site: {"location": f"p{i}", "detection_time": 0} for i, site in enumerate(sites)},
            "links": {
                f"l{i}": {
                    "ends": [sites[i], sites[(i + 1) % size]],
                    "capacity": 10,
                    "via": dict.fromkeys(random.choice([[f"c{i}a"], [f"c{i}a", f"c{i}b"]]), 1),
                }
                for i in range(size)
            },
        },
        "domains": {
            "net": {
                "nodes": "**",
                "forwarding": {"routing": "shortest_paths", "admission": "none"},
                "drain": {"soft": {"metric": 100}, "hard": "exclude"},
            },
            "span": {"physical": random.sample(spans, 2)},
        },
        "maintenance": {name: {**plan, "duration": 10} for name, plan in plans.items()},
        "failures": failed,
        "demands": {"d": {"source": "s0", "destination": "s1", "rate": 1}},
        "questions": {
            "states": {
                "type": "placement",
                "demands": "d",
                "maintenance": ["cables", "elements"],
                "failures": list(failed),
            },
            "gate": {"type": "placement", "demands": "d", "failures": list(failed)},
            "t": {
                "type": "loss_over_time",
                "demands": "d",
                "horizon": 100,
                "maintenance": ["cables", "elements"],
                "outages": [{"failures": name, "start": 0, "end": 50} for name in failed],
            },
        },
    }


@pytest.mark.parametrize("part", range(3))
def test_every_static_state_is_the_state_of_a_run_with_the_same_work_and_failures(part: int) -> None:
    """The work, one failure at a time on top of it and the same question asked by a gate agree."""
    random = Random(7)
    networks = [mixed(random) for _ in range(30)]
    compared = 0
    for document in networks[part::3]:
        model = n.build_model(document)
        time, _ = work(model)
        resolver = n.TimeCaseResolver(model)
        tasks = {task.identity: task for plan in time.maintenance for task in plan.tasks}
        outages = {fault.causes[0][1][0]: fault for fault in time.outages}
        static = n.ask(model, "states")
        for study in static.studies:
            state = static.states[study.state]
            running: list[tuple[n.TimedTask, int]] = []
            for named in state.tasks:
                task = tasks[named[:3]]
                effects = [phase.drain or "down" for phase in task.phases]
                running.append((task, effects.index(named[3]) if len(named) > 3 else 0))
            base = resolver.resolve((), tasks=running)
            assert (base.drains.soft, base.drains.exclude) == (state.soft, state.exclude)
            asked = n.ask(model, "gate", base=base)
            (gate,) = (row for row in asked.studies if row.name == study.name)
            assert study.name is not None
            for i, active in enumerate(((), (outages[study.name],))):
                case = min(i, len(study.cases.causes) - 1)
                failures = resolver.resolve(active, tasks=running).failures
                for cases in (study.cases, gate.cases):
                    assert cases.nodes.targets_at(case).tolist() == list(failures.nodes)
                    assert cases.links.targets_at(case).tolist() == list(failures.links)
                    assert cases.drop_links.targets_at(case).tolist() == list(failures.drop_links)
                    assert cases.circuits[case] == failures.circuits
                compared += 1
    assert compared > 1000


def test_work_on_a_group_of_cables_is_the_work_on_each_of_them() -> None:
    doc = cables({"ab": ["c1", "c2"], "spare": ["c3"]}, physical=["c1", "c2"])
    phases = [{"drain": "soft"}, {"after": 5, "effect": "down"}]
    doc["domains"]["trench"] = {"physical": ["c1", "c2"]}
    doc["maintenance"] = {
        "each": {"select": {"physical": ["c1", "c2"]}, "duration": 10, "phases": phases},
        "all": {"select": {"domains": "trench"}, "duration": 10, "phases": phases},
    }
    doc["questions"]["t"]["maintenance"] = ["each", "all"]
    del doc["questions"]["states"]
    model = n.build_model(doc)
    _, tasks = work(model)
    resolver = n.TimeCaseResolver(model)
    for phase in (0, 1):
        each = resolver.resolve((), tasks=[(tasks["c1"], phase), (tasks["c2"], phase)])
        whole = resolver.resolve((), tasks=[(tasks["trench"], phase)])
        assert (each.failures, each.drains.soft) == (whole.failures, whole.drains.soft)
        assert model.links.address((whole.drains.soft if phase == 0 else whole.failures).links) == ["ab"]


def test_a_nested_group_fails_whole_in_time_and_goes_whole_into_work() -> None:
    doc = cables({"ab": ["c1"], "bare": ["c2"], "spare": ["c3"]}, physical=["c1", "c2"])
    doc["domains"]["trench"] = {"physical": "c1", "failure": {}, "domains": {"duct": {"physical": "c2"}}}
    doc["failures"] = {
        "cable": {"physical": "c1"},
        "trench": {"domains": "trench"},
        "shared": {"expand_groups": True, "modes": [{"weight": 1, "failures": ["cable"]}]},
    }
    doc["maintenance"] = {
        "dig": {
            "select": {"domains": "trench"},
            "duration": 10,
            "phases": [{"drain": "soft"}, {"after": 5, "effect": "down"}],
        }
    }
    doc["questions"]["t"] |= {
        "failures": ["shared"],
        "outages": [{"failures": "trench", "start": 10}],
        "maintenance": ["dig"],
    }
    del doc["questions"]["states"]
    request = n.ask(n.build_model(doc), "t")
    assert request.time is not None
    ((task,),) = (plan.tasks for plan in request.time.maintenance)
    (initial,) = {run.initial for study in request.studies for run in study.time_runs if run.initial.causes}
    resolver, links = n.TimeCaseResolver(request.model), request.model.links
    for faults, tasks in (((initial,), ()), (request.time.outages, ()), ((), ((task, 1),))):
        state = resolver.resolve(faults, tasks=tasks)
        assert links.address(state.failures.links) == ["ab", "bare"]
    assert links.address(resolver.resolve((), tasks=((task, 0),)).drains.soft.links) == ["ab", "bare"]
