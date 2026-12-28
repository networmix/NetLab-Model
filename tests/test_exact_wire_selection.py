"""Binding and diagnostics for selections that name one wire by its ends."""

from typing import Any

import pytest

from netlab_model import Refused, ask, build_model

WIRE = {"link": "up", "from": "s[1]/a", "to": "s[1]/b"}
BOUND_WIRE = {"link": "up", "from": "s[$k]/a", "to": "s[$k]/b"}


def _document() -> dict[str, Any]:
    outage = {"mean": 10, "distribution": "constant"}
    return {
        "network": {
            "nodes": {"s": {"count": 2, "nodes": {"a": {}, "b": {}}}},
            "links": {
                "up": {
                    "ends": ["s[$i]/a", "s[$i]/b"],
                    "capacity": 10,
                    "time_to_failure": outage,
                    "time_to_repair": outage,
                },
            },
        },
        "rules": [{"nodes": "**", "set": {"detection_time": 0, "fib_update_time": 0}}],
        "domains": {
            "net": {
                "nodes": "**",
                "links": "**",
                "spf_delay": 0,
                "forwarding": {"routing": "shortest_paths"},
            },
        },
        "demands": {"d": {"source": "s[1]/a", "destination": "s[1]/b", "rate": 1}},
        "questions": {"q": {"type": "placement", "demands": "d"}},
    }


@pytest.mark.parametrize("kind", ["domains", "failures"])
@pytest.mark.parametrize("form", ["expand", "member-key"])
@pytest.mark.parametrize("nested", [False, True])
def test_wire_ends_take_each_members_bound_index(kind: str, form: str, nested: bool) -> None:
    doc = _document()
    if nested:
        doc["network"]["links"]["up"]["expand"] = {"vars": [{"i": [1, 2]}]}
        selector = {"links": {**BOUND_WIRE, "link": "up[$k]"}, "match": {"capacity": 10}}
    else:
        selector = BOUND_WIRE
    member: dict[str, Any] = {"links": selector}
    if kind == "domains":
        member["failure"] = {}
    if form == "expand":
        doc.setdefault(kind, {})["pick"] = {**member, "expand": {"vars": [{"k": [1, 2]}]}}
    else:
        doc.setdefault(kind, {}).update({"pick": {"count": 2}, "pick[$k]": member})
    if kind == "domains":
        doc["failures"] = {"f": {"domains": "pick[1]"}}
        doc["questions"]["q"]["failures"] = "f"
    if kind == "failures":
        doc["questions"]["q"]["failures"] = "pick[1]"

    model = build_model(doc)
    table = model.tables()[kind]
    relation = table.relation("contains_links" if kind == "domains" else "links")
    addresses = ("up[1]", "up[2]") if nested else ("up", "up")
    for index, address in enumerate(addresses, start=1):
        row = table.row(f"pick[{index}]")
        (wire,) = relation.targets_at(row)
        assert model.links.identity(int(wire)) == f"{address} (s[{index}]/a, s[{index}]/b)"
    (study,) = ask(model, "q").studies
    assert len(study.cases.causes) == 2
    (wire,) = study.cases.links.targets_at(1)
    assert model.links.identity(int(wire)) == f"{addresses[0]} (s[1]/a, s[1]/b)"
    assert study.cases.edges == ((), ())


def _with_selection(place: str, value: Any) -> dict[str, Any]:
    doc = _document()
    q = doc["questions"]["q"]
    if place == "domain":
        doc["domains"]["cut"] = {"links": value}
    elif place == "routing-domain":
        doc["domains"]["net"]["links"] = value
    elif place == "failure":
        doc["failures"] = {"f": {"links": value, "any": "all"}}
        q["failures"] = "f"
    elif place == "health":
        doc["health"] = {"h": {"links": value, "require": {"min_up": 1}}}
    elif place in {"min_up", "min_passing"}:
        doc["health"] = {"h": {"domains": "net", "require": {place: [{"links": value, "limit": 1}]}}}
    elif place == "work":
        doc["maintenance"] = {
            "w": {"select": {"links": value}, "duration": 10, "phases": [{"effect": "down"}]}
        }
        q["maintenance"] = ["w"]
    elif place in {"work-min_up", "work-min_passing"}:
        doc["maintenance"] = {
            "w": {
                "select": {"domains": "net"},
                "duration": 10,
                "phases": [{"effect": "down"}],
                "require": {place.removeprefix("work-"): [{"links": value, "limit": 1}]},
            },
        }
        q.update(type="loss_over_time", horizon=100, maintenance=["w"])
    elif place in {"campaign", "stage"}:
        doc["maintenance"] = {"w": {"duration": 10, "phases": []}}
        doc["campaigns"] = {
            "c": {
                "select": {"links": value if place == "campaign" else "up"},
                "set": {"attrs.version": 2},
                "start": 10,
                "via": ["w"],
                "stages": (
                    [{"select": {"links": value}}]
                    if place == "stage"
                    else [{"first": "100%", "order": ["name"]}]
                ),
            },
        }
    elif place == "random_failures":
        q.update(type="loss_over_time", horizon=100, iterations=1, seed=3, random_failures={"links": value})
    elif place == "rule":
        doc["rules"].append({"links": value, "set": {"attrs.mark": True}})
    elif place == "demand-exclude":
        doc["demands"]["d"]["exclude"] = {"links": value}
    elif place == "flow-exclude":
        doc["questions"]["q"] = {
            "type": "max_flow",
            "source": "s[1]/a",
            "destination": "s[1]/b",
            "exclude": {"links": value},
        }
    return doc


@pytest.mark.parametrize(
    "place",
    [
        "domain",
        "routing-domain",
        "failure",
        "health",
        "min_up",
        "min_passing",
        "work",
        "work-min_up",
        "work-min_passing",
        "campaign",
        "stage",
        "random_failures",
        "rule",
        "demand-exclude",
        "flow-exclude",
    ],
)
@pytest.mark.parametrize(
    ("written", "example", "corrected"),
    [
        ({"link": "up", "from": "s[1]/a"}, "{link: ab, from: a, to: b}", WIRE),
        (
            {**WIRE, "match": {"capacity": 10}},
            "{links: {link: ab, from: a, to: b}, match:",
            {"links": WIRE, "match": {"capacity": 10}},
        ),
        ({"links": "up", "from": "s[1]/a"}, "{links: ab}", {"links": "up"}),
    ],
    ids=["incomplete-wire", "wire-with-filter", "direction-inside-links"],
)
def test_wire_refusal_recommends_a_form_the_field_accepts(
    place: str, written: Any, example: str, corrected: Any
) -> None:
    with pytest.raises(Refused) as refused:
        ask(build_model(_with_selection(place, written)), "q")
    (issue,) = refused.value.refusals
    assert issue.rule == "unknown-key"
    assert example in issue.message
    ask(build_model(_with_selection(place, corrected)), "q")
