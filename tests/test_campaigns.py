"""Campaigns: which elements a stage takes, whose plan does the work, and which failures follow the values."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from copy import deepcopy
from fractions import Fraction
from typing import Any

import pytest
from test_answers_causes import failure_event, targets
from test_answers_causes import time_document as answered

import netlab_model as n


def network(**question: Any) -> dict[str, Any]:
    """Five leaves in two halls on one spine, and one campaign that takes them to version 41."""
    leaves = {
        "a1": {"attrs": {"hall": "a", "turn": 5, "weight": 1}},
        "a2": {"attrs": {"hall": "a", "turn": 4, "weight": 3}},
        "a3": {"attrs": {"hall": "a", "turn": 3, "weight": 0}},
        "b1": {"attrs": {"hall": "b", "turn": 2, "weight": 1}},
        "b2": {"attrs": {"hall": "b", "turn": 1, "weight": 1, "version": 40}},
    }
    return {
        "network": {
            "nodes": {"spine": {}, "leaf": {"nodes": leaves}},
            "links": {f"up-{name}": {"ends": [f"leaf/{name}", "spine"], "capacity": 10} for name in leaves},
        },
        "rules": [{"nodes": "**", "set": {"detection_time": 0}}],
        "domains": {
            "net": {
                "nodes": "**",
                "forwarding": {"routing": "shortest_paths", "admission": "none"},
                "drain": {"soft": {"metric": 100}},
            }
        },
        "demands": {"d": {"source": "leaf/a1", "destination": "leaf/b1", "rate": 1}},
        "health": {"each": {"nodes": "leaf/*", "require": {"min_up": "100%"}}},
        "maintenance": {
            "push": {"duration": 60, "phases": [], "max_parallel": 2},
            "reload": {"duration": 60, "phases": [{"effect": "down"}], "require": {"min_up": "100%"}},
        },
        "campaigns": {"sw": campaign()},
        "questions": {
            "q": {
                "type": "loss_over_time",
                "demands": "d",
                "horizon": 1000,
                "campaigns": ["sw"],
                **question,
            }
        },
    }


def campaign(*stages: dict[str, Any], **fields: Any) -> dict[str, Any]:
    return {
        "select": {"nodes": "leaf"},
        "set": {"attrs.version": 41},
        "start": 0,
        "via": ["push"],
        "stages": list(stages) or [{"first": "100%", "order": ["name"]}],
        **fields,
    }


RUNS = {"iterations": 200, "seed": 7}


def timed(doc: dict[str, Any]) -> tuple[n.Request, n.TimeRequest]:
    request = n.ask(n.build_model(doc), "q")
    assert request.time is not None
    return request, request.time


def refusals(doc: dict[str, Any]) -> list[tuple[str, tuple[tuple[object, ...], ...]]]:
    with pytest.raises(n.Refused) as error:
        n.ask(n.build_model(doc), "q")
    return [(issue.rule, tuple(place.key_path for place in issue.places)) for issue in error.value.refusals]


def names(time: n.TimeRequest, stages: tuple[tuple[int, ...], ...]) -> list[list[str]]:
    return [[str(time.targets[i].name).split("/")[1] for i in stage] for stage in stages]


def composed(*stages: dict[str, Any], run: int = 1, **fields: Any) -> list[list[str]]:
    drawn = any("any" in stage for stage in stages)
    doc = network(**(RUNS if drawn else {}))
    doc["campaigns"]["sw"] = campaign(*stages, **fields)
    request, time = timed(doc)
    return names(time, request.run_stages(0, run if drawn else 0)[0])


def test_the_request_states_targets_values_and_stages() -> None:
    doc = network()
    doc["campaigns"]["sw"] = campaign(
        {"first": 1, "order": ["name"], "hold": 5, "done": "50%"},
        {"select": {"nodes": ["leaf/b1", "leaf/b2"]}, "via": ["reload"], "rollback": {"after": 7}},
        healthy=["each"],
        hold=9,
        rollback={"after": 3, "via": ["reload"]},
    )
    doc["maintenance"]["own"] = {"select": {"nodes": "spine"}, "duration": 1, "phases": [{"drain": "soft"}]}
    doc["questions"]["q"].update(maintenance=["own"], finish_by=900)
    _, time = timed(doc)
    assert [target.name for target in time.targets] == [f"leaf/{x}" for x in ("a1", "a2", "a3", "b1", "b2")]
    (field,) = time.fields
    assert (field.name, set(field.values)) == ("attrs.version", {None, 40, 41})
    assert [field.values[i] for i in field.initial] == [None, None, None, None, 40]
    assert [plan.name for plan in time.maintenance] == ["own", "push", "reload"]
    assert [plan.campaign for plan in time.maintenance] == [False, True, True]
    assert [plan.max_parallel for plan in time.maintenance] == [None, 2, None]
    assert [[task.target for task in plan.tasks] for plan in time.maintenance] == [
        [None],
        [0, 1, 2, 3, 4],
        [0, 1, 2, 3, 4],
    ]
    (sw,) = time.campaigns
    assert (sw.name, sw.start, sw.targets) == ("sw", 0, (0, 1, 2, 3, 4))
    assert [(field.name, field.values[value]) for _, value in sw.set] == [("attrs.version", 41)]
    assert [len(groups) for groups in sw.judges] == [1] * 5
    first, second = sw.stages
    assert first == n.CampaignStage(Fraction(1, 2), 5, (1,) * 5, n.Rollback(3, (2,) * 5), True)
    # A rollback without via goes the way of its stage.
    assert second == n.CampaignStage(Fraction(1), 9, (2,) * 5, n.Rollback(7, (2,) * 5), False)


def test_a_stage_tops_up_what_earlier_stages_took() -> None:
    by_name = {"order": ["name"]}
    # Half of five is three. A smaller stage after it removes nothing.
    assert composed({"first": 1, **by_name}, {"first": "50%", **by_name}, {"first": 2, **by_name}) == [
        ["a1"],
        ["a1", "a2", "a3"],
        ["a1", "a2", "a3"],
    ]
    # The written order need not be that of the stage before.
    assert composed({"first": 1, **by_name}, {"first": 3, "order": ["attrs.turn"]}) == [
        ["a1"],
        ["a1", "b2", "b1"],
    ]
    # One in each hall, then two in each: a hall that already has its share takes no more.
    assert composed(
        {"select": {"nodes": "leaf/a2"}},
        {"first": 1, "per": "attrs.hall", **by_name},
        {"first": 2, "per": "attrs.hall", **by_name},
    ) == [["a2"], ["a2", "b1"], ["a2", "b1", "a1", "b2"]]


def test_a_random_stage_draws_once_for_each_run() -> None:
    doc = network(**RUNS)
    doc["campaigns"]["sw"] = campaign({"any": 1, "weight_by": "attrs.weight"}, {"any": "100%"})
    del doc["network"]["nodes"]["leaf"]["nodes"]["a3"]["attrs"]["weight"]
    assert refusals(doc) == [("missing-fact", (("campaigns", "sw", "stages", n.Index(0), "weight_by"),))]
    doc = network(iterations=3000, seed=7)
    doc["campaigns"]["sw"] = campaign({"any": 1, "weight_by": "attrs.weight"}, {"any": "100%"})
    request, time = timed(doc)
    runs = len(request.studies[0].time_runs)
    assert runs == 3001
    seen: Counter[str] = Counter()
    for run in range(1, runs):
        first, everyone = names(time, request.run_stages(0, run)[0])
        assert everyone[:1] == first and sorted(everyone) == ["a1", "a2", "a3", "b1", "b2"]
        seen[first[0]] += 1
    # The weights are 1, 3, 0, 1 and 1. Three standard deviations of a share near one half are 0.03.
    assert seen["a3"] == 0
    for name, weight in {"a1": 1, "a2": 3, "b1": 1, "b2": 1}.items():
        assert seen[name] / 3000 == pytest.approx(weight / 6, abs=0.03)
    assert request.run_stages(0, 0) == request.run_stages(0, 1)
    assert request.run_stages(0, 1) == n.ask(n.build_model(doc), "q").run_stages(0, 1)


def test_a_target_without_weight_counts_once_an_earlier_stage_has_it() -> None:
    everyone = {"any": "100%", "weight_by": "attrs.weight"}
    # `a3` has no weight, and no random stage takes it.
    assert composed({"select": {"nodes": "leaf/a3"}}, everyone)[1][0] == "a3"
    # Four of the five are taken at random already, so the next stage needs nobody.
    weighed = {"any": 4, "weight_by": "attrs.turn"}
    smaller = {"any": 4, "weight_by": "attrs.none"}
    leaves = {"a1": 1, "a2": 0, "a3": 0, "b1": 0, "b2": 0}
    doc = network(**RUNS)
    for name, weight in leaves.items():
        doc["network"]["nodes"]["leaf"]["nodes"][name]["attrs"]["none"] = weight
    doc["campaigns"]["sw"] = campaign(weighed, smaller)
    request, time = timed(doc)
    first, second = names(time, request.run_stages(0, 1)[0])
    assert first == second and len(first) == 4
    doc["campaigns"]["sw"] = campaign(weighed, {**smaller, "any": 5})
    assert [rule for rule, _ in refusals(doc)] == ["rule-refused"]
    doc = network(**RUNS)
    for stages in ([everyone], [{"any": 1}, everyone]):
        doc["campaigns"]["sw"] = campaign(*stages)
        assert [rule for rule, _ in refusals(doc)] == ["rule-refused"]


def weighted(weights: dict[str, int], *stages: dict[str, Any]) -> dict[str, Any]:
    doc = network(**RUNS)
    leaves = doc["network"]["nodes"]["leaf"]["nodes"]
    for name in [name for name in leaves if name not in weights]:
        del leaves[name], doc["network"]["links"][f"up-{name}"]
    for name, weight in weights.items():
        leaves[name]["attrs"]["w"] = weight
    doc["demands"]["d"]["destination"] = "spine"
    doc["campaigns"]["sw"] = campaign(*stages)
    return doc


def test_a_stage_after_a_random_one_is_sure_of_some_targets() -> None:
    first = {"first": 2, "order": ["name"]}
    everyone = {"any": 3, "weight_by": "attrs.w"}
    # The second stage takes `a1` whichever leaf the first one drew, so `a1` needs no weight.
    request, time = timed(weighted({"a1": 0, "a2": 1, "a3": 1}, {"any": 1}, first, everyone))
    assert all(len(names(time, request.run_stages(0, run)[0])[2]) == 3 for run in range(1, 50))
    # One of `a1` and `a2` and one of `b1` and `b2` are drawn, so the next stage takes `a2` in any case.
    one_each = {"any": 1, "per": "attrs.hall"}
    leaves = {"a1": 1, "a2": 0, "b1": 1, "b2": 1}
    request, time = timed(
        weighted(leaves, one_each, {"first": 3, "order": ["name"]}, {"any": 4, "weight_by": "attrs.w"})
    )
    assert all(len(names(time, request.run_stages(0, run)[0])[2]) == 4 for run in range(1, 50))
    # `a2` is left out when the first stage drew `a3`.
    assert refusals(weighted({"a1": 1, "a2": 0, "a3": 1}, {"any": 1}, first, everyone))
    # The first stage can only take the two with a weight, and the second adds the third.
    doc = weighted({"a1": 0, "a2": 1, "a3": 1}, {"any": 2, "weight_by": "attrs.w"}, everyone)
    for name, turn in {"a1": 1, "a2": 0, "a3": 0}.items():
        doc["network"]["nodes"]["leaf"]["nodes"][name]["attrs"]["turn"] = turn
    doc["campaigns"]["sw"]["stages"][1]["weight_by"] = "attrs.turn"
    request, time = timed(doc)
    assert set(names(time, request.run_stages(0, 1)[0])[1]) == {"a1", "a2", "a3"}


def test_groups_are_equal_values_of_any_shape() -> None:
    halls = {"a1": {"id": 1, "in": ["x"]}, "a2": {"in": ["x"], "id": 1}, "a3": {"id": True, "in": ["x"]}}
    doc = network()
    leaves = doc["network"]["nodes"]["leaf"]["nodes"]
    for name in leaves:
        leaves[name]["attrs"]["hall"] = halls.get(name, "b")
    doc["campaigns"]["sw"] = campaign({"first": 1, "order": ["name"], "per": "attrs.hall"})
    request, time = timed(doc)
    assert sorted(names(time, request.run_stages(0, 0)[0])[0]) == ["a1", "a3", "b1"]


def test_a_random_stage_of_one_candidate_draws_nothing() -> None:
    doc = network()
    doc["campaigns"]["sw"] = campaign({"any": 1}, select={"nodes": "leaf/a1"})
    request, _ = timed(doc)
    assert len(request.studies[0].time_runs) == 1
    assert request.run_stages(0, 0) == (((0,),),)


def bad(*sets: dict[str, Any], **outage: Any) -> dict[str, Any]:
    """A failure `bad` of the leaves on version 41, or the given sets as one policy."""
    chance = any("probability" in item or "any" in item for item in sets)
    drawn = RUNS if outage.pop("runs", False) or chance else {}
    doc = network(outages=[{"failures": "bad", **outage}], **drawn)
    match = {"nodes": "leaf/*", "match": {"attrs.version": 41}}
    doc["failures"] = {
        "bad": {"modes": [{"weight": 1, "failures": [{**match, **s} for s in sets or ({"any": "all"},)]}]}
    }
    return doc


def carried(time: n.TimeRequest, fault: n.ValueFault) -> list[object]:
    (field,) = time.fields
    return [field.values[value] for (value,) in fault.carriers]


def test_a_failure_takes_every_target_that_can_get_the_value() -> None:
    doc = bad(**{"while": "matches"})
    doc["campaigns"]["sw"]["select"] = {"nodes": ["leaf/a1", "leaf/a2", "leaf/a3"]}
    doc["network"]["nodes"]["leaf"]["nodes"]["b1"]["attrs"]["version"] = 41
    request, time = timed(doc)
    faults = request.run_value_faults(0, 0)
    # `b1` has the version from the start and no campaign reaches it, so it is a target of the request too.
    assert [time.targets[f.target].name for f in faults] == ["leaf/a1", "leaf/a2", "leaf/a3", "leaf/b1"]
    assert all(carried(time, fault) == [41] for fault in faults)
    assert {(fault.start, fault.after, fault.lasts) for fault in faults} == {(None, 0, None)}
    assert [plan.tasks[-1].target for plan in time.maintenance] == [2]


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ({"while": "matches"}, (None, 0, None)),
        (
            {"while": "matches", "after": {"mean": 5, "distribution": "constant"}},
            (None, 5, None),
        ),
        ({"while": "matches", "start": 30}, (30, 0, None)),
        ({"start": 30, "end": 50}, (30, 0, 20)),
        ({"start": 30}, (30, 0, 970)),
        (
            {
                "after": {"mean": 5, "distribution": "constant"},
                "time_to_repair": {"mean": 6, "distribution": "constant"},
            },
            (None, 5, 6),
        ),
        ({"time_to_repair": {"mean": 6, "distribution": "constant"}}, (None, 0, 6)),
    ],
)
def test_the_form_of_an_outage(written: dict[str, Any], expected: tuple[object, ...]) -> None:
    request, _ = timed(bad(**written))
    faults = request.run_value_faults(0, 0)
    assert len(faults) == 5
    assert {(fault.start, fault.after, fault.lasts) for fault in faults} == {expected}


def test_a_value_that_a_rule_states_at_zero_changes_like_a_written_one() -> None:
    doc = bad(**{"while": "matches"})
    written = timed(doc)[0].run_value_faults(0, 0)
    assert len(written) == 5
    del doc["network"]["nodes"]["leaf"]["nodes"]["b2"]["attrs"]["version"]
    doc["rules"].append({"nodes": "leaf/*", "set": {"attrs.version": 40}})
    ruled = timed(doc)[0].run_value_faults(0, 0)
    assert [(fault.target, fault.causes) for fault in ruled] == [
        (fault.target, fault.causes) for fault in written
    ]


def test_a_value_that_is_absent_at_zero_leaves_what_stands_in_its_place() -> None:
    """`attrs.os` of `a1` is a text, so it has no `attrs.os.version`, and failures still see the text."""
    doc = bad(**{"while": "matches"})
    leaves = doc["network"]["nodes"]["leaf"]["nodes"]
    leaves["a1"]["attrs"]["os"] = "Linux"
    leaves["b1"]["attrs"]["os"] = {"version": 40}
    doc["campaigns"]["sw"].update(select={"nodes": "leaf/b1"}, set={"attrs.os.version": 41})
    doc["failures"]["bad"]["modes"][0]["failures"] = [
        {"nodes": "leaf/a1", "match": {"attrs.os": "Linux"}},
        {"nodes": "leaf/b1", "match": {"attrs.os.version": 41}},
    ]
    request, time = timed(doc)
    found = {(time.targets[f.target].name, tuple(carried(time, f))) for f in request.run_value_faults(0, 0)}
    assert found == {("leaf/a1", (None,)), ("leaf/b1", (41,))}


def test_draws_belong_to_the_element_and_the_value() -> None:
    doc = bad({"probability": 0.5}, after={"mean": 100}, time_to_repair={"mean": 10})
    request, time = timed(doc)
    assert request.run_value_faults(0, 0) == ()
    doc["campaigns"]["sw"]["select"] = {"nodes": ["leaf/a1", "leaf/a2", "leaf/a3"]}
    fewer, small = timed(doc)
    count = 0
    lengths: list[float] = []
    for run in range(1, 201):
        every = {time.targets[f.target].name: f for f in request.run_value_faults(0, run)}
        some = {small.targets[f.target].name: f for f in fewer.run_value_faults(0, run)}
        # The other leaves do not move the draws of these.
        assert {name: (f.after, f.lasts) for name, f in every.items() if "/a" in name} == {
            name: (f.after, f.lasts) for name, f in some.items()
        }
        count += len(every)
        lengths += [float(f.after) for f in every.values()]
    # 1000 draws of one half: three standard deviations are 47. The mean of about 500 lengths has 4.5.
    assert count == pytest.approx(500, abs=48)
    assert sum(lengths) / len(lengths) == pytest.approx(100, abs=14)


def test_a_bad_release_is_drawn_once_for_each_run_and_value() -> None:
    doc = network(outages=[{"failures": "bad", "while": "matches"}], **RUNS)
    doc["campaigns"]["next"] = campaign(set={"attrs.version": 42}, start=100)
    doc["questions"]["q"]["campaigns"] = ["sw", "next"]
    item = {"nodes": "leaf/*", "match": {"attrs.version": {">=": 41}}, "any": "all"}
    doc["failures"] = {"bad": {"modes": [{"weight": 3, "failures": []}, {"weight": 1, "failures": [item]}]}}
    request, time = timed(doc)
    seen: Counter[frozenset[object]] = Counter()
    for run in range(1, 201):
        by_value: Counter[object] = Counter()
        for fault in request.run_value_faults(0, run):
            (value,) = carried(time, fault)
            by_value[value] += 1
        assert set(by_value.values()) <= {5}
        seen[frozenset(by_value)] += 1
    # Each version is bad in a quarter of the runs, whatever the other is.
    assert sum(seen.values()) == 200
    assert seen[frozenset()] / 200 == pytest.approx(9 / 16, abs=0.11)
    assert seen[frozenset({41, 42})] / 200 == pytest.approx(1 / 16, abs=0.06)


def struck(request: n.Request, runs: int = 200) -> Counter[int]:
    """In how many runs each number of failures by value occurs."""
    return Counter(len(request.run_value_faults(0, run)) for run in range(1, runs + 1))


def test_policies_that_share_a_set_draw_it_apart() -> None:
    doc = network(
        outages=[{"failures": name, "while": "matches", "after": {"mean": 100}} for name in ("p", "q")],
        **RUNS,
    )
    doc["campaigns"]["sw"]["select"] = {"nodes": "leaf/a1"}
    doc["failures"] = {
        "half": {"nodes": "leaf/a1", "match": {"attrs.version": 41}, "probability": 0.5},
        "p": {"modes": [{"weight": 1, "failures": ["half"]}]},
        "q": {"modes": [{"weight": 1, "failures": ["half"]}]},
    }
    request, _ = timed(doc)
    # Two draws of one half agree in half of the runs: three standard deviations of 200 are 0.11.
    assert struck(request)[1] / 200 == pytest.approx(1 / 2, abs=0.11)
    for run in range(1, 201):
        lengths = [fault.after for fault in request.run_value_faults(0, run)]
        assert len(set(lengths)) == len(lengths)


def test_a_set_that_a_mode_names_twice_is_drawn_twice() -> None:
    doc = network(outages=[{"failures": "p", "while": "matches"}], **RUNS)
    doc["failures"] = {
        "half": {"nodes": "leaf/a1", "match": {"attrs.version": 41}, "probability": 0.5},
        "p": {"modes": [{"weight": 1, "failures": ["half", "half"]}]},
    }
    # As in a static question, one of the two draws takes the leaf in three quarters of the runs.
    assert 1 - struck(timed(doc)[0])[0] / 200 == pytest.approx(3 / 4, abs=0.1)


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ({"on": True, "tag": 0.5}, {"on": True, "tag": "1/2"}),
        ({"on": True, "tag": [1]}, {"on": True, "tag": [True]}),
        ({"on": True, "tag": {"number": "1/2"}}, {"on": True, "tag": 0.5}),
    ],
)
def test_values_that_differ_only_inside_draw_apart(one: Any, other: Any) -> None:
    doc = network(outages=[{"failures": "bad", "while": "matches"}], **RUNS)
    doc["campaigns"] = {
        "sw": campaign(select={"nodes": "leaf/a1"}, set={"attrs.release": one}),
        "next": campaign(select={"nodes": "leaf/a1"}, set={"attrs.release": other}, start=100),
    }
    doc["questions"]["q"]["campaigns"] = ["sw", "next"]
    doc["failures"] = {"bad": {"nodes": "**", "match": {"attrs.release.on": True}, "probability": 0.5}}
    request, time = timed(doc)
    (field,) = time.fields
    assert len({json.dumps(form, sort_keys=True, default=dict) for form in field.forms}) == 3
    assert struck(request)[1] / 200 == pytest.approx(1 / 2, abs=0.11)


def test_a_count_picks_among_all_that_can_get_the_value() -> None:
    request, time = timed(bad({"any": 2, "weight_by": "attrs.weight"}, **{"while": "matches"}))
    seen: Counter[str] = Counter()
    for run in range(1, 201):
        faults = request.run_value_faults(0, run)
        assert len({fault.target for fault in faults}) == 2
        seen.update(str(time.targets[fault.target].name) for fault in faults)
    assert seen["leaf/a3"] == 0 and seen["leaf/a2"] == max(seen.values())
    doc = bad({"any": 5, "weight_by": "attrs.weight"}, **{"while": "matches"})
    assert [rule for rule, _ in refusals(doc)] == ["range"]


@pytest.mark.parametrize(
    ("change", "rule", "path"),
    [
        ({"via": ["reload", "push"]}, "stated-twice", ("via",)),
        ({"via": ["spine"]}, "rule-refused", ("via",)),
        ({"rollback": {"after": 5}}, "presence", ("rollback",)),
        ({"healthy": ["spine"]}, "rule-refused", ("healthy",)),
        ({"set": {"metric": 5}}, "not-implemented", ("set", "metric")),
        ({"set": {}}, "presence", ("set",)),
        ({"stages": []}, "presence", ("stages",)),
        ({"stages": [{"first": 1}]}, "presence", ("stages", n.Index(0), "first")),
        ({"stages": [{"first": 1, "any": 1}]}, "presence", ("stages", n.Index(0))),
        ({"stages": [{"hold": 1}]}, "presence", ("stages", n.Index(0))),
        ({"stages": [{"any": 6}]}, "range", ("stages", n.Index(0), "any")),
        ({"stages": [{"any": 3, "per": "attrs.hall"}]}, "range", ("stages", n.Index(0), "any")),
        (
            {"stages": [{"first": 1, "order": ["attrs.hall"]}]},
            "rule-refused",
            ("stages", n.Index(0), "order"),
        ),
        (
            {"stages": [{"first": 1, "order": ["attrs.version"]}]},
            "missing-fact",
            ("stages", n.Index(0), "order", n.Index(0)),
        ),
        ({"stages": [{"any": 1, "order": ["name"]}]}, "rule-refused", ("stages", n.Index(0), "order")),
        (
            {"stages": [{"select": {"nodes": "spine"}}]},
            "selection-finds-nothing",
            ("stages", n.Index(0), "select"),
        ),
    ],
)
def test_a_wrong_campaign_is_refused_at_its_field(
    change: dict[str, Any], rule: str, path: tuple[object, ...]
) -> None:
    doc = network(**RUNS)
    doc["health"]["spine"] = {"nodes": "spine", "require": {"min_up": "100%"}}
    doc["maintenance"]["spine"] = {**doc["maintenance"]["push"], "select": {"nodes": "spine"}}
    doc["campaigns"]["sw"].update(change)
    assert refusals(doc) == [(rule, (("campaigns", "sw", *path),))]
    # The model refuses it whether or not a question asks for the campaign.
    doc["questions"]["q"] = {"type": "placement", "demands": "d"}
    assert refusals(doc) == [(rule, (("campaigns", "sw", *path),))]


def test_one_start_cannot_want_two_values_of_a_field() -> None:
    doc = network()
    doc["campaigns"]["other"] = campaign(set={"attrs.version": 42})
    doc["questions"]["q"]["campaigns"] = ["*"]
    ((rule, places),) = refusals(doc)
    assert rule == "invalid-question"
    assert set(places) == {
        ("questions", "q", "campaigns"),
        ("campaigns", "other", "start"),
        ("campaigns", "sw", "start"),
    }
    doc["campaigns"]["other"]["set"] = {"attrs.bios": 42}
    assert [c.name for c in timed(doc)[1].campaigns] == ["other", "sw"]
    doc["campaigns"]["sw"]["start"] = 0
    doc["campaigns"]["other"].update(set={"attrs.version": 42}, start=1)
    assert [c.name for c in timed(doc)[1].campaigns] == ["sw", "other"]


@pytest.mark.parametrize(
    ("outage", "rule", "field"),
    [
        ({"while": "matches", "end": 5}, "rule-refused", "end"),
        ({"while": "matches", "time_to_repair": {"mean": 5}}, "rule-refused", "time_to_repair"),
        ({"while": "matches", "start": 1, "after": {"mean": 5}}, "rule-refused", "after"),
        ({"start": 1, "after": {"mean": 5}, "time_to_repair": {"mean": 5}}, "rule-refused", "start"),
        ({"after": {"mean": 5}}, "presence", "after"),
        ({"start": 5, "end": 5}, "range", "end"),
        ({}, "presence", "start"),
    ],
)
def test_an_outage_of_no_known_form_is_refused(outage: dict[str, Any], rule: str, field: str) -> None:
    doc = bad(runs=1, **outage)
    assert refusals(doc) == [(rule, (("questions", "q", "outages", n.Index(0), field),))]


def test_a_failure_by_value_needs_a_campaign_that_changes_the_value() -> None:
    doc = bad(**{"while": "matches"})
    del doc["questions"]["q"]["campaigns"]
    assert refusals(doc) == [("rule-refused", (("questions", "q", "outages", n.Index(0), "while"),))]
    doc["questions"]["q"]["outages"] = [{"failures": "one", "start": 5}]
    doc["failures"] = {"one": {"nodes": "leaf/*", "match": {"attrs.version": 41}, "any": "all"}}
    # Nothing has the version at the start, and nothing brings it.
    assert refusals(doc) == [
        ("selection-finds-nothing", (("questions", "q", "outages", n.Index(0), "failures"),))
    ]
    doc["questions"]["q"]["campaigns"] = ["sw"]
    request, time = timed(doc)
    assert time.outages == () and len(request.run_value_faults(0, 0)) == 5
    # A set that reads nothing the campaigns set is an outage at a fixed time, as without them.
    doc["failures"]["one"] = {"nodes": "leaf/a1"}
    request, time = timed(doc)
    assert len(time.outages) == 1 and request.run_value_faults(0, 0) == ()
    doc["questions"]["q"]["outages"] = [{"failures": "one", "while": "matches"}]
    assert refusals(doc) == [("rule-refused", (("questions", "q", "outages", n.Index(0), "failures"),))]


@pytest.mark.parametrize("pick", [{}, {"any": "all"}, {"any": 1}, {"probability": 0.5}])
def test_a_static_question_refuses_a_set_that_nothing_matches_yet(pick: dict[str, Any]) -> None:
    """Else it would answer that the traffic survives a failure which it never tried."""
    doc = network()
    doc["questions"]["fit"] = {"type": "placement", "demands": "d", "failures": ["bad"]}
    doc["failures"] = {"bad": {"nodes": "leaf/*", "match": {"attrs.version": 41}, **pick}}
    model = n.build_model(doc)
    with pytest.raises(n.Refused) as error:
        n.ask(model, "fit")
    (issue,) = error.value.refusals
    assert (issue.rule, issue.places[0].key_path) == ("selection-finds-nothing", ("failures", "bad", "nodes"))
    # Without campaigns the model itself is refused, by the same rule at the same place.
    del doc["campaigns"], doc["maintenance"]["push"], doc["questions"]["q"]
    with pytest.raises(n.Refused) as error:
        n.build_model(doc)
    assert [(i.rule, i.places[0].key_path) for i in error.value.refusals][0] == (
        issue.rule,
        issue.places[0].key_path,
    )


@pytest.mark.parametrize("wrong", [{"nodes": "leaf"}, {"match": {"attrs.version": 43}}])
def test_a_failure_that_no_value_can_bring_is_refused(wrong: dict[str, Any]) -> None:
    # The group `leaf` has no version of its own, and no campaign brings version 43.
    doc = bad(wrong, **{"while": "matches"})
    assert refusals(doc) == [
        ("selection-finds-nothing", (("questions", "q", "outages", n.Index(0), "failures"),))
    ]


def test_what_a_question_must_say_about_its_draws_and_work() -> None:
    doc = network()
    doc["campaigns"]["sw"] = campaign({"any": 1})
    assert refusals(doc) == [("presence", (("questions", "q", "campaigns"),))]
    assert refusals(network(**RUNS)) == [("presence", (("questions", "q", "iterations"),))]
    doc = network(maintenance=["push"])
    assert [rule for rule, _ in refusals(doc)] == ["rule-refused"]
    del doc["questions"]["q"]["campaigns"]
    # A plan that selects nothing of its own works only for campaigns.
    assert [rule for rule, _ in refusals(doc)] == ["presence"]


@pytest.mark.parametrize("ruled", [("one",), ("one", "two")])
@pytest.mark.parametrize(
    ("field", "own", "other"),
    [
        ("require", {"min_up": [{"links": "up[$i]", "limit": 1}]}, {"min_up": "100%"}),
        ("phases", [{"drain": "soft"}, {"after": "$i", "effect": "down"}], [{"effect": "down"}]),
        ("windows", [{"start": "$i", "end": 90}], [{"start": 3, "end": 90}]),
    ],
)
def test_a_rule_on_one_plan_leaves_the_variables_of_another_bound(
    ruled: tuple[str, ...], field: str, own: Any, other: Any
) -> None:
    """The plans `two` and `one` get the field from rules or write it themselves, and `own` reads its `$i`."""

    def document(rules: bool) -> dict[str, Any]:
        doc = network(maintenance=["own", *ruled])
        doc["network"]["nodes"]["leaf"] = {"count": 2}
        doc["network"]["links"] = {
            "up": {"expand": {"vars": [{"m": [1, 2]}]}, "ends": ["leaf[$m]", "spine"], "capacity": 10}
        }
        doc["demands"]["d"].update(source="leaf[1]", destination="leaf[2]")
        down = [{"effect": "down"}]
        doc["maintenance"] = {
            "own": {
                "expand": {"vars": [{"i": [1, 2]}]},
                "select": {"nodes": "leaf[$i]"},
                "duration": 60,
                "phases": down,
                field: own,
            }
        }
        for name in ruled:
            plan = {"select": {"nodes": "spine"}, "duration": 60, "phases": down, "attrs": {"id": name}}
            doc["maintenance"][name] = plan if rules else {**plan, field: other}
            if rules:
                if field == "phases":
                    del plan["phases"]
                target = {"maintenance": "**", "match": {"attrs.id": name}}
                doc["rules"].append({"maintenance": target, "set": {field: other}})
        del doc["campaigns"], doc["questions"]["q"]["campaigns"], doc["health"]
        return doc

    _, written = timed(document(False))
    _, set_by_rules = timed(document(True))
    assert [(p.name, p.windows, p.tasks) for p in set_by_rules.maintenance] == [
        (p.name, p.windows, p.tasks) for p in written.maintenance
    ]
    first, second = set_by_rules.maintenance[0].tasks[0], set_by_rules.maintenance[1].tasks[0]
    assert (first.phases, first.bounds) != (second.phases, second.bounds) or field == "windows"


def test_the_resolver_on_work_for_campaigns() -> None:
    doc = bad(**{"while": "matches"})
    doc["campaigns"]["sw"]["via"] = ["reload"]
    doc["maintenance"]["live"] = {"select": {"nodes": "spine"}, "duration": 5, "phases": []}
    doc["questions"]["q"]["maintenance"] = ["live"]
    model = n.build_model(doc)
    request = n.ask(model, "q")
    time = request.time
    assert time is not None
    resolver = n.TimeCaseResolver(model)
    live, reload = time.maintenance
    (quiet,), (first, second, *_) = live.tasks, reload.tasks
    fault = next(f for f in request.run_value_faults(0, 0) if f.target == first.target).at(0, 9)
    # Work without phases takes nothing.
    assert resolver.resolve((), tasks=[(quiet, 0)]) == resolver.resolve(())
    assert resolver.touched(quiet) == ()
    with pytest.raises(ValueError, match="has no phase 1"):
        resolver.resolve((), tasks=[(quiet, 1)])
    assert resolver.failed(first, [fault]) and not resolver.failed(second, [fault])
    assert not resolver.failed(first, [])
    # Each task needs its own element up, but a failure that the work replaces does not count.
    assert resolver.unmet(first, []) == () and resolver.unmet(second, [fault]) == ()
    (breach,) = resolver.unmet(first, [fault])
    assert (breach.bound, breach.value, breach.limit) == ("min_up", 0, 1)
    assert resolver.unmet(first, [fault], replacing=[fault]) == ()


def test_a_static_question_cannot_use_a_plan_that_selects_or_does_nothing() -> None:
    doc = network()
    del doc["questions"]["q"]["campaigns"]
    doc["questions"]["q"] = {"type": "placement", "demands": "d", "maintenance": ["push"]}
    assert [rule for rule, _ in refusals(doc)] == ["presence"]
    doc["maintenance"]["push"]["select"] = {"nodes": "spine"}
    assert len(refusals(doc)) == 1


def test_a_model_without_campaigns_asks_as_before() -> None:
    doc = network()
    asked = deepcopy(doc)
    del doc["campaigns"], doc["questions"]["q"]["campaigns"]
    _, time = timed(doc)
    assert (time.targets, time.fields, time.campaigns, time.maintenance) == ((), (), (), ())
    del asked["questions"]["q"]["campaigns"]
    assert timed(asked)[1].maintenance == ()


def closed(doc: dict[str, Any], **change: Any) -> tuple[n.Model, n.Request, n.TimeRunResult]:
    """A run in which version 41 goes to `a1` and `b2`, takes one down and is closed."""
    model = n.build_model(doc)
    request = n.ask(model, "q")
    time = request.time
    assert time is not None

    def event(instant: int, element: Any, kind: str, **more: Any) -> dict[str, Any]:
        if isinstance(element, str):
            return {"instant": instant, "element": {"campaign": element}, "kind": kind, **more}
        return {"instant": instant, "element": {"task": element}, "kind": kind, "cause": element[0], **more}

    def job(plan: str, name: str, start: int, stop: int | None, version: int | None) -> list[dict[str, Any]]:
        task = (plan, "nodes", f"leaf/{name}")
        form = {"absent": True} if version is None else {"value": version}
        body = {"set": {"attrs.version": form}, "change": {}, "work_effect": "none"}
        rows = [event(start, task, "task_start", **body, campaigns=["sw"])]
        return rows if stop is None else [*rows, event(stop, task, "task_end", **body)]

    events = [
        event(0, "sw", "campaign_stage", stage=0),
        *job("push", "a1", 0, 60, 41),
        *job("push", "b2", 0, 60, 41),
        event(60, "sw", "campaign_affected", affected=1, targets=[("nodes", "leaf/a1")]),
        event(60, "sw", "campaign_sick", ill=1, of=2, targets=[("nodes", "leaf/a1")]),
        event(160, "sw", "campaign_closed", stage=0),
        *job("reload", "a1", 160, 220, None),
        *job("reload", "b2", 160, 220, 40),
    ]
    events.sort(key=lambda row: (row["instant"], row["kind"] not in ("task_end",)))
    for i, row in enumerate(events, 1):
        row["position"] = i
    totals = [
        {"plan": plan, "done": 2, "not_started": 0, "not_finished": 0, "end": end}
        for plan, end in (("push", 60), ("reload", 220))
    ]
    end = 1000
    fields: dict[str, Any] = {
        "context": {
            "model": {
                "digest": n.view_digest(model),
                "document_digest": model._answer_document_digest(),  # pyright: ignore[reportPrivateUsage]
            },
            "question": "q",
            "case": 0,
        },
        "run": {
            "status": "deadline_exceeded",
            "horizon": end,
            "covered": (0, end),
            "time_unit": time.unit,
            "rate_unit": request.network.units.rate,
            "precision": request.network.units.precision,
            "quiet_time": time.quiet_time,
        },
        "loss": ({"period": (0, end), "leaf": {"demand": "d", "expansion": 0}, "volume": 0},),
        "downtime": ({"period": (0, end), "demand": "d", "duration": 0},),
        "peak": None,
        "convergence": {},
        "events": tuple(events),
        "tasks": tuple(totals),
        "health": tuple({"group": group.identity, "broken": (), "drained": ()} for group in time.groups),
        **change,
    }
    return model, request, n.TimeRunResult(**fields)


def two_leaves() -> dict[str, Any]:
    doc = network(finish_by=500)
    doc["campaigns"]["sw"] = campaign(
        select={"nodes": ["leaf/a1", "leaf/b2"]},
        healthy=["each"],
        rollback={"after": 100, "via": ["reload"]},
    )
    return doc


def attached(doc: dict[str, Any], **change: Any) -> tuple[n.Answer[n.TimeStudy], dict[str, Any]]:
    model, request, run = closed(doc, **change)
    answer = n.attach(model, request, n.Result(request.token, Fraction(1), (n.TimeStudy((run,)),)))
    return answer, n.project_answers(model, [answer], versions={"netlab-sim": "sim"})


def test_attach_derives_what_campaigns_did_from_the_events() -> None:
    answer, document = attached(two_leaves())
    (run,) = answer.studies[0].runs
    (row,) = run.campaigns
    assert (row["outcome"], row["end"], row["sick"], row["affected"]) == (
        "closed",
        160,
        [[60, 160, 1, 2]],
        [[60, 1]],
    )
    values: dict[str, Any] = dict(run.values[0])
    assert len(run.values) == 1
    old = [{"absent": True, "count": 1}, {"value": 40, "count": 1}]
    assert [(step["start"], step["stop"], step["counts"]) for step in values["steps"]] == [
        (0, 60, old),
        (60, 220, [{"value": 41, "count": 2}]),
        (220, 1000, old),
    ]
    assert (values["most"], values["most_time"]) == (2, 840)
    result = document["answers"][0]["result"]
    assert result["campaigns"] == [
        {
            "campaign": "sw",
            "start": 0,
            "stages": 1,
            "targets": 2,
            "plans": ["push", "reload"],
            "set": {"attrs.version": {"value": 41}},
        }
    ]
    assert result["fields"] == [
        {
            "field": "attrs.version",
            "initial": [
                {"absent": True, "targets": [["nodes", "leaf/a1"]]},
                {"value": 40, "targets": [["nodes", "leaf/b2"]]},
            ],
        }
    ]
    assert n.build_answers(document) == document
    # A campaign that was closed is over, but it did not meet the deadline.
    (finish,) = answer.maintenance_finish()
    assert (finish.in_time, finish.unfinished) == (0, 0)


def test_the_counts_of_values_may_come_in_any_order() -> None:
    bound = attached(two_leaves())[0].studies[0].runs[0]

    def counted(change: Callable[[list[dict[str, Any]]], list[dict[str, Any]]]) -> tuple[Any, ...]:
        rows: Any = bound.values
        return tuple(
            {**row, "steps": [{**step, "counts": change(list(step["counts"]))} for step in row["steps"]]}
            for row in rows
        )

    turned = counted(lambda counts: counts[::-1])
    assert turned != bound.values
    _, document = attached(two_leaves(), campaigns=bound.campaigns, values=turned)
    assert n.build_answers(document) == document
    wrong = counted(lambda counts: [{**row, "count": row["count"] + 1} for row in counts])
    for given in ({"values": wrong}, {"values": wrong, "campaigns": bound.campaigns}):
        with pytest.raises(ValueError, match="but the run's events give"):
            attached(two_leaves(), **given)


def test_attach_refuses_rows_and_events_that_do_not_fit_the_request() -> None:
    _, _, run = closed(two_leaves())
    wrong = [{**attached(two_leaves())[0].studies[0].runs[0].campaigns[0], "outcome": "finished"}]
    with pytest.raises(ValueError, match="but the run's events give"):
        attached(two_leaves(), campaigns=tuple(wrong))

    def changed(find: Callable[[dict[str, Any]], bool], more: dict[str, Any]) -> tuple[dict[str, Any], ...]:
        rows: list[dict[str, Any]] = [dict(row) for row in run.events]
        return tuple({**row, **more} if find(row) else row for row in rows)

    task = ("push", "nodes", "leaf/a1")
    damages: tuple[tuple[Callable[[dict[str, Any]], bool], dict[str, Any], str], ...]
    damages = (
        (lambda row: row["kind"] == "campaign_stage", {"element": {"campaign": "x"}}, "no campaign 'x'"),
        (
            lambda row: row["kind"] == "task_end" and row["element"]["task"] == task,
            {"instant": 59},
            "needs its task_end at 60",
        ),
        (
            lambda row: "targets" in row,
            {"targets": [("nodes", "leaf/b1")]},
            "must name targets of the campaign in the order",
        ),
        (
            lambda row: row["element"].get("task") == task,
            {"set": {"attrs.version": {"value": 43}}},
            "a value that no campaign gives",
        ),
    )
    for find, more, message in damages:
        with pytest.raises(ValueError, match=message):
            attached(two_leaves(), events=changed(find, more))


def test_a_failure_by_value_is_one_that_its_own_run_drew() -> None:
    doc = bad({"probability": 0.5}, after={"mean": 100}, time_to_repair={"mean": 10})
    doc["questions"]["q"]["iterations"] = 2
    del doc["health"]
    request, time = timed(doc)
    nodes = [str(target.name) for target in time.targets]
    drawn = [{nodes[f.target] for f in request.run_value_faults(0, run)} for run in range(3)]
    # Nothing is drawn in the control run, and the two draws differ.
    assert not drawn[0] and drawn[1] - drawn[2] and drawn[2] - drawn[1]
    stage = {"instant": 0, "position": 1, "element": {"campaign": "sw"}, "kind": "campaign_stage", "stage": 0}
    task = {"plan": "push", "done": 0, "not_started": 0, "not_finished": 0, "end": 0}
    document = answered(request.model, "q", tasks=[task], events=[stage])
    runs = document["answers"][0]["result"]["studies"][0]["runs"]
    cause = {"kind": "value", "failure": "bad/modes/[0]/failures/[0]"}
    for run, own in zip(runs, drawn, strict=True):
        for node in nodes:
            event = failure_event(cause, instant=73)
            event |= {"element": {"node": node}, "change": {"down": targets(nodes=[node])}}
            run["events"].append(event)
            if node in own:
                n.build_answers(document, model=request.model)
            else:
                with pytest.raises(ValueError, match="cause: nothing in this run makes the element fail"):
                    n.build_answers(document, model=request.model)
            run["events"].pop()
