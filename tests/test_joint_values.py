"""Which values an element can have together in a run of campaigns, and what failure sets take by them."""

from __future__ import annotations

from typing import Any

import pytest
from test_campaign_capacity import network, timed
from test_campaign_capacity_questions import bounds, third

import netlab_model as n
from netlab_model._reachable import CampaignOnElement, reachable_values


def campaign(start: int, *plans: int, rollback: bool = False, late: bool = False, **values: int) -> Any:
    """A campaign on the fields `x` and `y`. It takes the element with its first stage unless it is `late`."""
    fields = tuple(("xy".index(name), value) for name, value in values.items())
    return CampaignOnElement(start, fields, plans or (0,), not late, (9,) if rollback else (), rollback)


@pytest.mark.parametrize(
    ("campaigns", "values"),
    [
        # One job sets both fields, and no state has only one of them.
        ([campaign(0, x=1, y=1)], {(0, 0), (1, 1)}),
        # So does one job for two campaigns that open together and share a plan.
        ([campaign(0, x=1), campaign(0, y=1)], {(0, 0), (1, 1)}),
        # Two plans are two jobs, in any order.
        ([campaign(0, 0, x=1), campaign(0, 1, y=1)], {(0, 0), (1, 0), (0, 1), (1, 1)}),
        # The job of the first campaign can end before the second opens, or wait and do both.
        ([campaign(0, x=1), campaign(5, y=1)], {(0, 0), (1, 0), (1, 1)}),
        # The first can take the element later than the second.
        ([campaign(0, x=1, late=True), campaign(5, y=1)], {(0, 0), (1, 0), (0, 1), (1, 1)}),
        # The later one wins the field that both set. If the first job waited, one job brings the rest too.
        ([campaign(0, x=1, y=1), campaign(5, x=2)], {(0, 0), (1, 1), (2, 1)}),
        # With a plan of its own the later one can also come before that rest, or after it.
        ([campaign(0, 0, x=1, y=1), campaign(5, 1, x=2)], {(0, 0), (1, 1), (2, 1), (2, 0), (0, 1)}),
        # A rollback takes back what its campaign set. The second release then has the first below it.
        ([campaign(0, x=1), campaign(5, x=2, y=2, rollback=True)], {(0, 0), (1, 0), (2, 2)}),
    ],
)
def test_an_element_has_the_values_that_an_order_of_the_campaigns_gives(
    campaigns: list[CampaignOnElement], values: set[tuple[int, int]]
) -> None:
    assert reachable_values(campaigns, (0, 0)) == values


def test_many_releases_with_rollbacks_are_read_at_once() -> None:
    # Every release sets both fields to values of its own, so the element has the values of one release.
    releases = [campaign(i, x=i, y=i, rollback=True, late=True) for i in range(1, 41)]
    assert reachable_values(releases, (0, 0)) == {(i, i) for i in range(41)}


def release(pick: dict[str, Any], *campaigns: dict[str, Any]) -> dict[str, Any]:
    """`x` has 10 and an old tag, `y` has 20 and an old tag, and `bad` takes links with 20 and an old tag."""
    doc = network(x={"attrs": {"tag": "old"}}, y={"attrs": {"tag": "old"}, "capacity": 20})
    up = {**doc["campaigns"]["up"], "select": {"links": "x"}}
    doc["campaigns"] = {f"c{i}": {**up, **own} for i, own in enumerate(campaigns)}
    match = {"capacity": 20, "attrs.tag": "old"}
    doc["failures"] = {"bad": {"links": {"links": "**", "match": match}, **pick}}
    doc["questions"]["q"].update(
        campaigns=list(doc["campaigns"]), outages=[{"failures": "bad", "start": 7, "end": 9}]
    )
    return doc


TOGETHER = {"set": {"capacity": 20, "attrs.tag": "new"}}
APART = {"set": {"capacity": 20}}, {"set": {"attrs.tag": "new"}, "start": 10}


def taken(doc: dict[str, Any], runs: range) -> set[str]:
    _, request, time = timed(doc)
    return {str(time.targets[f.target].name) for i in runs for f in request.run_value_faults(0, i)}


def test_values_that_no_state_has_together_do_not_match() -> None:
    # One job takes `x` from 10 and old to 20 and new. Only `y` ever has 20 and old.
    assert taken(release({}, TOGETHER), range(1)) == {"y"}
    drawn = release({"any": "all"}, TOGETHER)
    assert taken(drawn, range(1)) == {"y"}


def test_values_that_a_state_has_together_match() -> None:
    # Now `x` has 20 and old between the two jobs.
    doc = release({"any": 1}, *APART)
    doc["questions"]["q"].update(iterations=40, seed=1)
    assert taken(doc, range(1, 41)) == {"x", "y"}
    with pytest.raises(n.Refused) as error:
        n.build_model(release({}, *APART))
    assert [issue.rule for issue in error.value.refusals] == ["presence"]


def test_a_pick_counts_only_links_that_have_the_values_together() -> None:
    # `x` and `y` each have 20 and each have the old tag, but only `y` has both at one moment.
    with pytest.raises(n.Refused) as error:
        n.build_model(release({"any": 2}, TOGETHER))
    (issue,) = error.value.refusals
    assert (issue.rule, issue.elements) == ("range", ("bad",))
    assert "picks 2 elements, but only 1 can get" in issue.message
    assert taken(release({"any": 2}, *APART), range(1)) == {"x", "y"}


def test_fields_that_nothing_reads_cost_nothing() -> None:
    # Twelve releases that can go back, each of its own field. All their states together are far too many.
    doc = release({}, *({"set": {f"attrs.v{i}": 1}, "start": i} for i in range(11)), TOGETHER)
    doc["health"] = {"each": {"links": "**", "require": {"min_up": "100%"}}}
    for body in doc["campaigns"].values():
        body.update(healthy=["each"], rollback={"after": 1})
    assert taken(doc, range(1)) == {"y"}


def test_a_campaign_that_starts_after_the_run_gives_no_values() -> None:
    doc = release({}, {"set": {"capacity": 20}, "start": 100}, {"set": {"attrs.tag": "new"}})
    assert taken(doc, range(1)) == {"y"}


SPLIT = {"capacity": {"a": 7, "b": 8}}


@pytest.mark.parametrize("inside", [False, True])
def test_a_link_outside_the_selection_does_not_matter(inside: bool) -> None:
    # `y` has another capacity in each direction, which no condition on a capacity can read.
    doc = network(y=SPLIT)
    part = {"ends": ["a", "b"], "capacity": 10}
    doc["network"]["links"]["bun"] = {"ends": ["a", "b"], "links": {"one": part, "two": part}}
    doc["campaigns"]["up"]["select"] = {"links": "bun/*"}
    chosen: dict[str, Any] = {"links": "bun/*", "match": {"capacity": 20}}
    doc["failures"] = {"bad": {**({"links": chosen} if inside else chosen), "any": "all"}}
    doc["questions"]["q"]["outages"] = [{"failures": "bad", "start": 7, "end": 9}]
    assert taken(doc, range(1)) == {"bun/one", "bun/two"}


@pytest.mark.parametrize("inside", [False, True])
def test_a_link_outside_the_selected_domains_does_not_matter(inside: bool) -> None:
    doc = third()
    doc["network"]["links"]["z"].update(SPLIT)
    for name in "xy":
        doc["domains"][name] = {"links": name, "failure": {}}
    chosen: dict[str, Any] = {"domains": ["x", "y"], "match": {"links.capacity": 20}}
    doc["failures"]["bad"] = {**({"domains": chosen} if inside else chosen), "any": 1}
    stated, most = bounds(doc)
    assert stated == most


def test_only_an_element_that_can_have_a_value_is_read_with_it() -> None:
    # The set takes `y` whatever its capacity is. `x` never has the two capacities of `y`.
    doc = network(y=SPLIT)
    doc["campaigns"]["up"]["select"] = {"links": "x"}
    match = {"capacity": {"not": 20}, "attrs.tag": {"exists": False}}
    doc["failures"] = {"bad": {"links": ["y", {"links": "x", "match": match}], "any": "all"}}
    doc["questions"]["q"]["outages"] = [{"failures": "bad", "while": "matches"}]
    assert taken(doc, range(1)) == {"x", "y"}
