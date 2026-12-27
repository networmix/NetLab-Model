"""Health policies, domain limits and phases, as a simulator reads them from the model."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

import netlab_model as n


def network() -> dict[str, Any]:
    """Two pods of a router with two leaves each, joined by a bundle of two lines and a spare link."""
    return {
        "physical": {
            "east": {},
            "west": {},
            "cable": {"ends": ["east", "west"], "length": 1},
        },
        "network": {
            "nodes": {
                **{
                    pod: {"nodes": {"leaf": {"count": 2}, "router": {"location": site}}}
                    for pod, site in (("p", "east"), ("q", "west"))
                },
            },
            "links": {
                "bundle": {
                    "ends": ["p/router", "q/router"],
                    "links": {"line": {"count": 2, "ends": ["p/router", "q/router"], "capacity": 10}},
                },
                "spare": {"ends": ["p/router", "q/router"], "capacity": 20, "via": "cable"},
                "down": {"ends": ["p/router", "p/leaf"], "capacity": 5},
            },
        },
        "rules": [{"nodes": "**", "set": {"detection_time": 0}}],
        "domains": {
            "net": {
                "nodes": "**",
                "forwarding": {"routing": "shortest_paths", "admission": "none"},
                "drain": {"soft": {"metric": 100}, "hard": "exclude"},
            },
            "pods": {"domains": {"one": {"nodes": "p"}, "two": {"nodes": "q"}}},
        },
        "demands": {"d": {"source": "p/router", "destination": "q/router", "rate": 5}},
        "questions": {"q": {"type": "loss_over_time", "demands": "d", "horizon": 100}},
    }


def policy(select: dict[str, Any], require: dict[str, Any], **fields: Any) -> dict[str, Any]:
    return {**select, "require": require, **fields}


def bound(resolver: n.TimeCaseResolver, active: tuple[n.TimedFault, ...] = (), **work: Any) -> list[Any]:
    """Each group's broken bounds as (bound, index, value, limit)."""
    return [
        [(b.bound, b.index, b.value, b.limit) for b in breaches]
        for breaches in resolver.broken(active, work.get("tasks", ()))
    ]


def ready(
    doc: dict[str, Any], *failures: dict[str, Any]
) -> tuple[n.TimeRequest, n.TimeCaseResolver, tuple[n.TimedFault, ...]]:
    """The time request of a document whose failures all last from 0 to 50."""
    doc["failures"] = {f"f{i}": failure for i, failure in enumerate(failures)}
    doc["questions"]["q"]["outages"] = [
        {"failures": f"f{i}", "start": 0, "end": 50} for i in range(len(failures))
    ]
    model = n.build_model(doc)
    time = n.ask(model, "q").time
    assert time is not None
    return time, n.TimeCaseResolver(model), time.outages


def refusals(doc: dict[str, Any]) -> list[tuple[str, tuple[object, ...]]]:
    with pytest.raises(n.Refused) as error:
        n.ask(n.build_model(doc), "q")
    return [(issue.rule, tuple(place.key_path for place in issue.places)) for issue in error.value.refusals]


@pytest.mark.parametrize(
    ("limit", "needed"),
    [("75%", 5), ("0%", 0), ("100%", 6), ("83.4%", 6), ("83.3%", 5), (4, 4)],
)
def test_a_minimum_share_rounds_up(limit: int | str, needed: int) -> None:
    # Six leaves: 75% is 4.5, 83.3% is 4.998 and 83.4% is 5.004.
    doc = network()
    doc["domains"]["all"] = {"nodes": ["p", "q"]}
    doc["health"] = {"h": policy({"domains": "all"}, {"min_up": [{"nodes": "**", "limit": limit}]})}
    _, resolver, active = ready(doc, {"nodes": "**", "any": "all"})
    expected = [("min_up", 0, 0, needed)] if needed else []
    assert bound(resolver, active) == [expected] and bound(resolver) == [[]]


@pytest.mark.parametrize(("limit", "allowed"), [("50%", 3), ("49%", 2), ("0%", 0), (0, 0), (9, 9)])
def test_a_maximum_share_rounds_down(limit: int | str, allowed: int) -> None:
    doc = network()
    doc["domains"]["all"] = {"nodes": ["p", "q"], "max_unavailable": {"nodes": limit}}
    time, _, _ = ready(doc)
    assert time.limits == (n.AvailabilityLimit("all", "nodes", allowed),)


def test_drop_breaks_passing_and_not_up_and_a_drain_breaks_neither() -> None:
    doc = network()
    doc["health"] = {
        "silent": policy(
            {"nodes": "p/router"},
            {"min_up": "100%", "min_passing": "100%"},
            phases=[{"drain": "soft"}, {"after": 270, "drain": "hard"}],
        )
    }
    time, resolver, (drop,) = ready(doc, {"nodes": "p/router", "effect": "drop"})
    assert bound(resolver, (drop,)) == [[("min_passing", 0, 0, 1)]]
    (group,) = time.groups
    assert group.identity == ("silent", "nodes", "p/router")
    row = n.build_model(doc).nodes.addresses.index("p/router")
    soft, hard = (resolver.resolve((drop,), drains=((group, phase),)).drains for phase in (0, 1))
    assert (soft.soft.nodes, soft.exclude.nodes) == ((row,), ())
    assert (hard.soft.nodes, hard.exclude.nodes) == ((), (row,))
    assert soft.tasks == ()
    _, resolver, (down,) = ready(doc, {"nodes": "p/router"})
    assert bound(resolver, (down,)) == [[("min_up", 0, 0, 1), ("min_passing", 0, 0, 1)]]


def test_a_selection_reads_inside_its_group() -> None:
    doc = network()
    line = {"links": "bundle/line[1]"}
    require = {"min_up": [{"links": "*", "limit": "100%"}]}
    doc["health"] = {
        "lag": policy({"links": "bundle"}, require),
        "links-of-a-router": policy(
            {"nodes": "p/router"},
            {"min_up": [{"links": "*", "limit": "100%"}, {"links": "**", "limit": "100%"}]},
        ),
        "itself": policy({"links": "bundle"}, {"min_up": "100%"}),
    }
    time, resolver, (cut,) = ready(doc, line)
    assert [group.identity[0] for group in time.groups] == ["itself", "lag", "links-of-a-router"]
    # The bundle is up while one line is. The router has 4 bundles and links, and 5 wires at `**`.
    assert bound(resolver, (cut,)) == [
        [],
        [("min_up", 0, 1, 2)],
        [("min_up", 1, 4, 5)],
    ]
    _, resolver, active = ready(doc, line, {"links": "bundle/line[2]"})
    assert bound(resolver, active) == [
        [("min_up", 0, 0, 1)],
        [("min_up", 0, 0, 2)],
        [("min_up", 0, 3, 4), ("min_up", 1, 3, 5)],
    ]


def test_a_holder_counts_its_own_leaves() -> None:
    doc = network()
    doc["health"] = {
        "pod": policy({"nodes": "p"}, {"min_up": [{"nodes": "leaf", "limit": "100%"}]}),
        "domain": policy({"domains": "pods/*"}, {"min_up": "60%"}),
    }
    # pods/one: 3 nodes and no link of its own inside, 60% of 3 is 1.8.
    _, resolver, active = ready(doc, {"nodes": "p/leaf[1]"}, {"nodes": "p/router"})
    assert bound(resolver, active[:1]) == [[], [], [("min_up", 0, 1, 2)]]
    assert bound(resolver, active) == [[("min_up", 0, 1, 2)], [], [("min_up", 0, 1, 2)]]


def test_consequences_of_a_cable_and_a_domain_count() -> None:
    doc = network()
    doc["domains"]["pods"]["domains"]["one"]["failure"] = {}
    doc["health"] = {
        "spare": policy({"links": "spare"}, {"min_up": "100%"}),
        "leaf": policy({"nodes": "p/leaf[1]"}, {"min_up": "100%"}),
    }
    _, resolver, (cable, pod) = ready(doc, {"physical": "cable"}, {"domains": "pods/one"})
    leaf, spare = [("min_up", 0, 0, 1)], [("min_up", 0, 0, 1)]
    assert bound(resolver, (cable,)) == [[], spare]
    assert bound(resolver, (pod,)) == [leaf, spare]


def maintenance(select: dict[str, Any], phases: list[dict[str, Any]], **fields: Any) -> dict[str, Any]:
    return {"select": select, "duration": 40, "phases": phases, **fields}


WORK: list[dict[str, Any]] = [
    {"drain": "soft"},
    {"after": 10, "effect": "down"},
    {"after": 30, "drain": "soft"},
]


def test_phases_of_a_task_drain_then_take_down_then_drain() -> None:
    doc = network()
    doc["maintenance"] = {"os": maintenance({"nodes": "p/leaf[1]"}, WORK)}
    doc["questions"]["q"]["maintenance"] = ["os"]
    counted = {
        f"counts-{word}": policy({"nodes": "p/leaf[1]"}, {"min_up": "100%"}, counts=[word])
        for word in ("failures", "maintenance")
    }
    doc["health"] = {"both": policy({"nodes": "p/leaf[1]"}, {"min_up": "100%"}), **counted}
    time, resolver, _ = ready(doc)
    (task,) = time.maintenance[0].tasks
    assert task.phases == (n.Phase(0, "soft", False), n.Phase(10, None, True), n.Phase(30, "soft", False))
    row = n.build_model(doc).nodes.addresses.index("p/leaf[1]")
    states = [resolver.resolve((), tasks=((task, phase),)) for phase in range(3)]
    assert [(state.failures.nodes, state.drains.soft.nodes) for state in states] == [
        ((), (row,)),
        ((row,), ()),
        ((), (row,)),
    ]
    assert all(state.drains.tasks == (task.identity,) for state in states)
    broken = [("min_up", 0, 0, 1)]
    assert bound(resolver, tasks=((task, 0),)) == [[], [], []]
    assert bound(resolver, tasks=((task, 1),)) == [broken, [], broken]


def test_a_static_question_on_the_state_of_a_task_that_is_down_adds_to_it() -> None:
    doc = network()
    doc["maintenance"] = {"os": maintenance({"links": "bundle/line[1]"}, WORK)}
    doc["questions"]["q"]["maintenance"] = ["os"]
    doc["questions"]["fit"] = {"type": "placement", "demands": "d", "failures": "f0"}
    time, resolver, _ = ready(doc, {"links": "bundle/line[2]"})
    (task,) = time.maintenance[0].tasks
    base = resolver.resolve((), tasks=((task, 1),))
    model = resolver.model
    (study,) = n.ask(model, "fit", base=base).studies
    held = [set(map(int, study.cases.links.targets_at(case))) for case in range(2)]
    lines = [model.links.addresses.index(f"bundle/line[{i}]") for i in (1, 2)]
    assert held[0] == {lines[0]} and held[1] >= set(lines)


def test_usage_counts_failures_works_and_drains_once() -> None:
    doc = network()
    doc["domains"]["all"] = {"nodes": ["p", "q"], "max_unavailable": {"nodes": 9}}
    doc["domains"]["pods"]["max_unavailable"] = {"domains": 1}
    doc["domains"]["wires"] = {"links": "**", "max_unavailable": {"links": 9, "counts": ["maintenance"]}}
    doc["maintenance"] = {"pod": maintenance({"nodes": "p"}, [{"drain": "hard"}])}
    doc["health"] = {"router": policy({"nodes": "**"}, {"min_passing": "100%"}, phases=[{"drain": "hard"}])}
    doc["questions"]["q"]["maintenance"] = ["pod"]
    time, resolver, (drop,) = ready(doc, {"nodes": "p/router", "effect": "drop"})
    assert [(limit.domain, limit.kind) for limit in time.limits] == [
        ("all", "nodes"),
        ("pods", "domains"),
        ("wires", "links"),
    ]
    (task,) = time.maintenance[0].tasks
    groups = {group.identity[2]: group for group in time.groups}
    router, far = groups["p/router"], groups["q/leaf[1]"]
    assert resolver.usage(()) == (0, 0, 0)
    assert resolver.usage((drop,)) == (1, 0, 0)
    # The drained router is the dropped one, and counts once.
    assert resolver.usage((drop,), (), ((router, 0),)) == (1, 0, 0)
    assert resolver.usage((drop,), (), ((router, 0), (far, 0))) == (2, 0, 0)
    # The pod takes its 3 nodes, itself as a domain, and every one of the 5 wires, all at its router.
    assert resolver.usage((drop,), ((task, 0),), ((far, 0),)) == (4, 1, 5)


def test_a_task_touches_the_groups_whose_members_it_takes() -> None:
    doc = network()
    doc["domains"]["rack"] = {"nodes": ["p/leaf"]}
    doc["health"] = {
        "far": policy({"nodes": "q/router"}, {"min_up": "100%"}),
        "lag": policy({"links": "bundle"}, {"min_up": [{"links": "*", "limit": 1}]}),
        "rack": policy({"domains": "rack"}, {"min_up": "50%"}),
        "spare": policy({"links": "spare"}, {"min_up": "100%"}),
    }
    doc["maintenance"] = {
        "a-leaf": maintenance({"nodes": "p/leaf[1]"}, [{"drain": "soft"}]),
        "b-router": maintenance({"nodes": "p/router"}, [{"drain": "soft"}]),
        "c-pod": maintenance({"domains": "pods/one"}, [{"drain": "soft"}]),
    }
    doc["domains"]["pods"]["domains"]["one"]["failure"] = {}
    doc["questions"]["q"]["maintenance"] = ["a-leaf", "b-router", "c-pod"]
    time, resolver, (leaf, cable, pod, silent) = ready(
        doc,
        {"nodes": "p/leaf[1]"},
        {"physical": "cable"},
        {"domains": "pods/one"},
        {"nodes": "p/router", "effect": "drop"},
    )
    names = [group.identity[0] for group in time.groups]
    assert names == ["far", "lag", "rack", "spare"]
    tasks = {plan.name: plan.tasks[0] for plan in time.maintenance}

    def touched(task: str, *active: n.TimedFault) -> set[str]:
        return {names[i] for i in resolver.touched(tasks[task], active)}

    assert touched("a-leaf") == {"rack"}
    # The leaf is down already, itself or with its domain, so work on it takes no member.
    assert touched("a-leaf", leaf) == touched("a-leaf", pod) == set()
    # A router takes the links that end at it, and a cable cut has taken one of them already.
    assert touched("b-router") == {"lag", "spare"}
    assert touched("b-router", cable) == {"lag"}
    assert touched("c-pod") == {"lag", "rack", "spare"}
    assert touched("c-pod", leaf, cable) == {"lag", "rack"}
    # A silent router is not down: work on it does take its links.
    assert touched("b-router", silent) == {"lag", "spare"}


def test_a_gate_names_question_groups_and_policies() -> None:
    doc = network()
    fits = {"type": "placement", "demands": "d", "max_loss": 0}
    doc["questions"]["safe"] = {"questions": {"fits": fits}}
    doc["health"] = {name: policy({"nodes": "p/router"}, {"min_up": "100%"}) for name in ("a", "plane")}
    doc["maintenance"] = {
        "os": maintenance({"nodes": "p/leaf[1]"}, [{"drain": "soft"}], gate=["safe", "plane"])
    }
    doc["questions"]["q"]["maintenance"] = ["os"]
    time, _, _ = ready(doc)
    assert (time.maintenance[0].gate, time.maintenance[0].gate_policies) == (("safe/fits",), (1,))
    clash = deepcopy(doc)
    clash["health"]["safe"] = clash["health"].pop("a")
    assert refusals(clash) == [
        (
            "invalid-question",
            (("health", "safe"), ("maintenance", "os", "gate", n.Index(0)), ("questions", "safe")),
        )
    ]
    clash["maintenance"]["os"]["gate"] = ["plane"]
    assert n.ask(n.build_model(clash), "q").time is not None
    doc["maintenance"]["os"]["gate"] = ["nobody"]
    assert refusals(doc) == [("invalid-question", (("maintenance", "os", "gate", n.Index(0)),))]


def test_the_order_of_tasks_and_groups_is_read_and_not_judged() -> None:
    doc = network()
    doc["network"]["nodes"]["p"]["nodes"]["router"]["attrs"] = {"turn": 2.0}
    doc["health"] = {"h": policy({"nodes": "*/router"}, {"min_up": "100%"}, order=["attrs.turn"])}
    doc["maintenance"] = {
        "os": maintenance({"nodes": "*/router"}, [{"drain": "soft"}], order=["attrs.turn", "attrs.other"])
    }
    doc["questions"]["q"]["maintenance"] = ["os"]
    time, _, _ = ready(doc)
    assert [group.rank for group in time.groups] == [(2,), (None,)]
    assert [task.rank for task in time.maintenance[0].tasks] == [(2, None), (None, None)]


def test_respected_limits_are_positions_among_all_limits() -> None:
    doc = network()
    doc["domains"]["all"] = {"nodes": ["p", "q"], "max_unavailable": {"nodes": 1}}
    doc["domains"]["pods"]["max_unavailable"] = {"domains": 1, "nodes": 2}
    doc["health"] = {
        "h": policy({"nodes": "p/router"}, {"min_up": "100%"}, respect_limits="pods"),
        "none": policy({"nodes": "p/router"}, {"min_up": "100%"}, respect_limits=[]),
    }
    time, _, _ = ready(doc)
    assert [(limit.domain, limit.kind, limit.max_unavailable) for limit in time.limits] == [
        ("all", "nodes", 1),
        ("pods", "nodes", 2),
        ("pods", "domains", 1),
    ]
    assert [item.respect for item in time.health] == [(1, 2), ()]


@pytest.mark.parametrize(
    ("section", "value", "rule", "path"),
    [
        ("health", policy({"nodes": "p"}, {}), "presence", ("require",)),
        ("health", {"require": {"min_up": 1}}, "presence", ()),
        (
            "health",
            policy({"nodes": "p"}, {"max_loss_ratio": 0}),
            "unknown-key",
            ("require", "max_loss_ratio"),
        ),
        ("health", policy({"nodes": "p"}, {"min_up": 2}), "range", ("require", "min_up")),
        ("health", policy({"nodes": "p"}, {"min_up": "101%"}), "type", ("require", "min_up")),
        ("health", policy({"nodes": "p"}, {"min_up": "half"}), "type", ("require", "min_up")),
        (
            "health",
            policy({"nodes": "p"}, {"min_up": [{"nodes": "q", "limit": 1}]}),
            "name-does-not-resolve",
            ("require", "min_up", n.Index(0)),
        ),
        (
            "health",
            policy({"nodes": "p"}, {"min_up": [{"nodes": "*", "match": {"attrs.role": "x"}, "limit": 1}]}),
            "selection-finds-nothing",
            ("require", "min_up", n.Index(0), "limit"),
        ),
        (
            "health",
            policy({"nodes": "p"}, {"min_up": [{"limit": 1}]}),
            "presence",
            ("require", "min_up", n.Index(0)),
        ),
        (
            "health",
            policy({"nodes": "p"}, {"min_up": 1}, phases=[{"drain": "soft"}, {"drain": "hard"}]),
            "range",
            ("phases", n.Index(1)),
        ),
        (
            "health",
            policy({"nodes": "p"}, {"min_up": 1}, phases=[{"after": 5, "drain": "soft"}]),
            "range",
            ("phases", n.Index(0), "after"),
        ),
        (
            "health",
            policy({"nodes": "p"}, {"min_up": 1}, phases=[{"effect": "down"}]),
            "unknown-key",
            ("phases", n.Index(0), "effect"),
        ),
        (
            "health",
            policy({"nodes": "p"}, {"min_up": 1}, respect_limits="pods"),
            "presence",
            ("respect_limits",),
        ),
        ("maintenance", {"select": {"nodes": "p"}, "duration": 100}, "presence", ()),
        (
            "maintenance",
            maintenance({"nodes": "p"}, [{"drain": "soft", "effect": "down"}]),
            "presence",
            ("phases", n.Index(0)),
        ),
        (
            "maintenance",
            maintenance({"nodes": "p"}, [{"drain": "soft"}, {"after": 40, "drain": "hard"}]),
            "range",
            ("phases", n.Index(1), "after"),
        ),
        (
            "maintenance",
            maintenance({"nodes": "p"}, [{"drain": "soft"}], windows=[{"start": 0, "end": 9, "period": 8}]),
            "range",
            ("windows", n.Index(0), "period"),
        ),
    ],
)
def test_a_wrong_policy_or_plan_is_refused_at_its_field(
    section: str, value: dict[str, Any], rule: str, path: tuple[object, ...]
) -> None:
    doc = network()
    doc[section] = {"x": value}
    if section == "maintenance":
        doc["questions"]["q"]["maintenance"] = ["x"]
    assert refusals(doc) == [(rule, ((section, "x", *path),))]


@pytest.mark.parametrize("value", [{}, {"counts": ["health"]}, {"links": 1}])
def test_a_limit_names_something_the_domain_contains(value: dict[str, Any]) -> None:
    doc = network()
    doc["domains"]["rack"] = {"nodes": "p/leaf", "max_unavailable": value}
    kind = ("links",) if "links" in value else ()
    rule = "selection-finds-nothing" if kind else "presence"
    assert refusals(doc) == [(rule, (("domains", "rack", "max_unavailable", *kind),))]


def test_events_of_another_model_and_unknown_phases_are_refused() -> None:
    doc = network()
    doc["health"] = {"h": policy({"nodes": "p/router"}, {"min_up": "100%"}, phases=[{"drain": "soft"}])}
    doc["maintenance"] = {"os": maintenance({"nodes": "q/router"}, [{"drain": "soft"}])}
    doc["questions"]["q"]["maintenance"] = ["os"]
    time, resolver, _ = ready(doc)
    (task,), (group,) = time.maintenance[0].tasks, time.groups
    with pytest.raises(ValueError, match="has no phase 1"):
        resolver.resolve((), tasks=((task, 1),))
    with pytest.raises(ValueError, match="has no phase -1"):
        resolver.usage((), (), ((group, -1),))
    with pytest.raises(ValueError, match="must pair"):
        resolver.broken((), (task,))  # pyright: ignore[reportArgumentType]
    other = network()
    foreign, _, _ = ready({**doc, "demands": {**other["demands"], "e": other["demands"]["d"]}})
    with pytest.raises(ValueError, match="another model"):
        resolver.touched(foreign.maintenance[0].tasks[0])
    with pytest.raises(ValueError, match="another model"):
        resolver.resolve((), drains=((foreign.groups[0], 0),))


def test_a_model_with_health_survives_writing_and_saving(tmp_path: Any) -> None:
    doc = network()
    doc["domains"]["pods"]["max_unavailable"] = {"domains": "50%"}
    doc["health"] = {
        "h": policy(
            {"domains": "pods/*"},
            {"min_up": [{"nodes": "**", "limit": "75%"}]},
            phases=[{"drain": "soft"}],
            respect_limits="pods",
        )
    }
    doc["maintenance"] = {"os": maintenance({"nodes": "p/leaf"}, WORK)}
    doc["questions"]["q"]["maintenance"] = ["os"]
    model = n.build_model(doc)
    path = tmp_path / "model.yaml"
    path.write_text(n.write_model(model))
    n.save_model(model, tmp_path / "model.zip")
    for other in (n.read_model(path), n.load_model(tmp_path / "model.zip")):
        assert other == model
        assert n.ask(other, "q").time == n.ask(model, "q").time


def test_static_states_keep_the_limits_of_the_domains() -> None:
    doc = network()
    del doc["questions"]["q"]
    plans: dict[str, Any] = {
        "leaves": {"select": {"nodes": "**/leaf"}, "phases": [{"drain": "soft"}]},
        "routers": {"select": {"nodes": "*/router"}, "phases": [{"drain": "hard"}]},
    }
    doc["maintenance"] = plans
    doc["questions"]["fit"] = {"type": "placement", "demands": "d", "maintenance": ["leaves", "routers"]}

    def states(**limits: Any) -> list[tuple[str, ...]]:
        built = deepcopy(doc)
        for domain, value in limits.items():
            built["domains"]["pods"]["domains"][domain]["max_unavailable"] = value
        request = n.ask(n.build_model(built), "fit")
        return [tuple(str(task[2]) for task in state.tasks) for state in request.states]

    assert len(states()) == 2**6
    # Up to 1 of the 3 nodes of pod p: 1 + 3 states. All 8 states of pod q.
    assert len(states(one={"nodes": 1})) == 4 * 8
    assert len(states(one={"nodes": 1}, two={"nodes": "34%"})) == 4 * 4
    assert states(one={"nodes": 0}, two={"nodes": 0}) == [()]
    # A limit that counts no maintenance does not hold it back.
    assert len(states(one={"nodes": 0, "counts": ["failures"]})) == 2**6
    doc["maintenance"]["routers"]["phases"] = [{"drain": "hard"}, {"after": 5, "effect": "down"}]
    # Each of the 4 leaves is out or drained. Each of the 2 routers is out, drained or down.
    assert len(states()) == 2**4 * 3**2
