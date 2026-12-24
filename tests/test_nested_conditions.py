"""A condition on a value that campaigns change works the same at every depth of a selection."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from typing import Any

import pytest
from _case_labels import case_labels
from test_campaign_capacity import bundled, row, timed
from test_campaign_capacity_questions import bounds, failing, third
from test_campaigns import bad, carried

import netlab_model as n

FAST = {"capacity": 20}
NESTED: list[dict[str, Any]] = [
    {"links": {"links": "**", "match": FAST}},
    {"links": {"links": {"links": "**", "match": FAST}}},
    {"links": {"links": "**"}, "match": FAST},
    {"links": {"links": "**", "match": {"capacity": {">": 15}}}, "match": {"capacity": {"<": 25}}},
    {"links": [{"links": ["x", "z"], "match": FAST}, "y"]},
    {"links": [{"links": ["x", {"links": "z"}], "match": FAST}, {"links": "y", "match": FAST}]},
]


def static(doc: dict[str, Any], capacity: int) -> list[str]:
    """What the set takes in a model whose file already gives `x` this capacity."""
    doc = deepcopy(doc)
    doc["network"]["links"]["x"]["capacity"] = capacity
    del doc["campaigns"], doc["questions"]["q"]
    model = n.build_model(doc)
    (study,) = n.ask(model, "fit").studies
    return list(model.links.address(study.cases.links.targets_at(len(study.cases.causes) - 1)))


@pytest.mark.parametrize("selection", NESTED)
def test_a_gate_question_reads_the_capacities_now_at_every_depth(selection: dict[str, Any]) -> None:
    doc = third()
    doc["failures"]["bad"] = {**selection, "any": "all"}
    assert failing(doc) == {("y",): 1}
    assert static(doc, 10) == ["y"]
    assert failing(doc, ("x", 20)) == {("x", "y"): 1}
    assert static(doc, 20) == ["x", "y"]
    # Nothing, `y`, and `x` once it has 20.
    doc["failures"]["bad"]["any"] = 1
    assert bounds(doc) == (3, 3)


def test_a_gate_question_reads_the_capacities_now_in_a_selection_of_domains() -> None:
    doc = third()
    for name, link in (("one", "x"), ("two", "y"), ("three", "z")):
        doc["domains"][name] = {"links": [link], "failure": {}}
    fast = {"domains": ["one", "three"], "match": {"links.capacity": 20}}
    failure: dict[str, Any] = {"domains": {"domains": [fast, "two"]}, "any": "all"}
    doc["failures"] = {"bad": failure}
    assert failing(doc) == {("y",): 1}
    assert failing(doc, ("x", 20)) == {("x", "y"): 1}
    failure["any"] = 1
    assert bounds(doc) == (3, 3)


def test_the_reader_of_a_gate_keeps_the_exact_count_where_work_changes_nothing() -> None:
    doc = third()
    doc["failures"] = {"bad": {"links": [{"links": ["x", "z"], "match": {"capacity": {">": 5}}}], "any": 1}}
    assert bounds(doc) == (3, 3)


@pytest.mark.parametrize("selection", NESTED[:4])
def test_a_failure_follows_a_capacity_at_every_depth(selection: dict[str, Any]) -> None:
    doc = third()
    doc["failures"]["bad"] = {**selection, "any": "all"}
    doc["questions"]["q"]["outages"] = [{"failures": "bad", "while": "matches"}]
    _, request, time = timed(doc)
    (field,) = time.fields
    faults = {
        str(time.targets[fault.target].name): fault.carriers for fault in request.run_value_faults(0, 0)
    }
    assert faults["x"] == {(field.values.index(20),)}
    assert "z" not in faults


@pytest.mark.parametrize(
    "selection",
    [
        {"nodes": {"nodes": "leaf/*", "match": {"attrs.version": 41}}},
        {"nodes": [{"nodes": {"nodes": "**", "match": {"attrs.hall": "a"}}, "match": {"attrs.version": 41}}]},
    ],
)
def test_a_failure_follows_an_attribute_at_every_depth(selection: dict[str, Any]) -> None:
    doc = bad(**{"while": "matches"})
    doc["campaigns"]["sw"]["select"] = {"nodes": ["leaf/a1", "leaf/a2", "leaf/a3"]}
    # No element has the version in the file.
    doc["failures"] = {"bad": {**selection, "any": "all"}}
    _, request, time = timed(doc)
    faults = request.run_value_faults(0, 0)
    assert [time.targets[fault.target].name for fault in faults] == ["leaf/a1", "leaf/a2", "leaf/a3"]
    assert all(carried(time, fault) == [41] for fault in faults)


def test_only_a_bundle_that_a_condition_on_its_capacity_reads_is_refused() -> None:
    doc = bundled("bun/*")
    doc["questions"]["q"]["outages"] = [{"failures": "bad", "while": "matches"}]
    failure: dict[str, Any] = {"links": [{"links": ["bun", "bun/*"], "match": FAST}], "any": "all"}
    doc["failures"] = {"bad": failure}
    with pytest.raises(n.Refused) as error:
        timed(doc)
    (issue,) = error.value.refusals
    assert (issue.rule, issue.elements) == ("not-implemented", ("bad", "bun (a, b)"))
    assert issue.places[0].key_path == ("failures", "bad", "links", n.Index(0), "match")
    failure["links"] = [{"links": "bun/*", "match": FAST}]
    _, request, time = timed(doc)
    names = [str(time.targets[fault.target].name) for fault in request.run_value_faults(0, 0)]
    assert names == ["bun/one", "bun/two"]


def test_other_selections_keep_the_elements_that_match_at_the_start() -> None:
    doc = third()
    fast = {"links": "**", "match": FAST}
    doc["domains"]["quick"] = {"links": fast, "max_unavailable": {"links": 1}}
    doc["domains"]["all"] = {"links": "**"}
    doc["domains"]["net"]["drain"] = {"soft": {"metric": 100}}
    every = {"min_up": [{**fast, "limit": "100%"}]}
    doc["health"] = {
        "quick": {**fast, "require": {"min_up": "100%"}, "phases": [{"drain": "soft"}]},
        "whole": {"domains": "all", "require": every},
    }
    doc["rules"].append(
        {"links": "**", "set": {"time_to_failure": {"mean": 5}, "time_to_repair": {"mean": 1}}}
    )
    doc["questions"]["q"].update(random_failures=fast, iterations=1, seed=1, failures=["bad"])
    doc["failures"] |= {"cut-x": {"links": "x"}, "cut-y": {"links": "y"}}
    doc["questions"]["q"]["outages"] = [{"failures": name, "start": 90} for name in ("cut-x", "cut-y")]
    model, request, time = timed(doc)
    # `x` gets 20 in the run, and `y` has it from the start.
    x, y = row(model, "x"), row(model, "y")
    assert [target.row for target in time.targets] == [x]
    assert [group.identity for group in time.groups] == [("quick", "links", "y"), ("whole", "domains", "all")]
    assert [(process.kind, process.row) for process in time.processes] == [("links", y)]
    assert case_labels(request.model, request.studies[0].cases) == ((), (("bad", "y"),))
    resolver = n.TimeCaseResolver(model)
    broken = [[bool(found) for found in resolver.broken((outage,))] for outage in time.outages]
    assert broken == [[False, False], [True, True]]
    assert [resolver.usage((outage,)) for outage in time.outages] == [(0,), (1,)]


def followed(doc: dict[str, Any], **when: Any) -> dict[str, set[Any]]:
    """The links that `bad` can take in the run, each with the capacities it has then."""
    doc["questions"]["q"]["outages"] = [{"failures": "bad", **(when or {"while": "matches"})}]
    _, request, time = timed(doc)
    (field,) = time.fields
    result: dict[str, set[Any]] = {}
    for fault in request.run_value_faults(0, 0):
        name = str(time.targets[fault.target].name)
        result.setdefault(name, set()).update(field.values[value] for (value,) in fault.carriers)
    return result


@pytest.mark.parametrize(
    "selection",
    [
        {"links": {"links": "**", "match": FAST}, "match": {"attrs": {"exists": True}}},
        {"links": {"links": "**", "match": {"attrs": {"exists": True}}}, "match": FAST},
        {"links": "**", "match": {"capacity": 20, "attrs": {"exists": True}}},
    ],
)
def test_a_new_capacity_gives_a_link_no_attributes(selection: dict[str, Any]) -> None:
    doc = third()
    doc["network"]["links"]["y"]["attrs"] = {"tag": "wire"}
    doc["failures"]["bad"] = {**selection, "any": "all"}
    assert failing(doc, ("x", 20)) == {("y",): 1}
    assert static(doc, 20) == ["y"]
    assert followed(doc).keys() == {"y"}
    assert followed(doc, start=7, end=9).keys() == {"y"}


@pytest.mark.parametrize("inside", [True, False])
def test_the_links_of_a_bundle_can_be_matched_where_another_condition_leaves_it_out(inside: bool) -> None:
    doc = bundled("bun/*")
    bundle = doc["network"]["links"]["bun"]
    bundle["attrs"] = {"tag": "group"}
    for link in bundle["links"].values():
        link["attrs"] = {"tag": "wire"}
    tagged = {"attrs.tag": "wire"}
    first, second = (tagged, FAST) if inside else (FAST, tagged)
    failure: dict[str, Any] = {"links": {"links": ["bun", "bun/*"], "match": first}, "match": second}
    doc["failures"] = {"bad": {**failure, "any": "all"}}
    assert followed(doc) == {"bun/one": {20}, "bun/two": {20}}
    tagged["attrs.tag"] = "group"
    with pytest.raises(n.Refused) as error:
        timed(doc)
    assert [issue.rule for issue in error.value.refusals] == ["not-implemented"]


def test_a_campaign_on_a_bundle_gives_the_values_to_its_links() -> None:
    doc = bundled("bun/*")
    doc["campaigns"]["mark"] = {**doc["campaigns"]["up"], "select": {"links": "bun"}, "set": {"attrs.tag": 1}}
    doc["questions"]["q"].update(campaigns=["up", "mark"], outages=[{"failures": "bad", "while": "matches"}])
    # The bundle never has the tag, so its changing sum does not matter.
    selection = {"links": ["bun", "bun/*"], "match": {"attrs.tag": 1}}
    doc["failures"] = {"bad": {"links": selection, "match": FAST, "any": "all"}}
    _, request, time = timed(doc)
    names = [str(time.targets[fault.target].name) for fault in request.run_value_faults(0, 0)]
    assert names == ["bun/one", "bun/two"]


@pytest.mark.parametrize("nested", [True, False])
def test_a_set_without_a_pick_word_takes_one_element_at_any_time_of_the_run(nested: bool) -> None:
    def chosen(links: object, match: dict[str, Any]) -> dict[str, Any]:
        selection = {"links": links, "match": match}
        return {"links": selection} if nested else selection

    def refused(asked: Callable[[], object]) -> None:
        with pytest.raises(n.Refused, match="selects 2. Write any or probability") as error:
            asked()
        assert [issue.rule for issue in error.value.refusals] == ["presence"]

    doc = third()
    # `y` alone has 20 at the start, and `x` gets it.
    doc["failures"]["bad"] = chosen("**", FAST)
    refused(lambda: failing(doc, ("x", 20)))
    refused(lambda: followed(doc))
    refused(lambda: followed(doc, start=7, end=9))
    doc["failures"]["bad"] = chosen(["x", "z"], FAST)
    assert followed(doc) == {"x": {20}}
    # Two links with different values match together too.
    doc["network"]["links"]["y"]["capacity"] = 30
    doc["failures"]["bad"] = chosen(["x", "y"], {"capacity": {">": 15}})
    refused(lambda: failing(doc, ("x", 20)))
    refused(lambda: followed(doc))
