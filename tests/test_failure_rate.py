"""A rate of failures per length and time, and the share of time an element spends in repair."""

from __future__ import annotations

from copy import deepcopy
from fractions import Fraction
from typing import Any

import pytest

import netlab_model as n

YEAR = 31_536_000
RATE = {"events": 1, "length": 1000, "duration": YEAR}  # One failure in 1000 km in a year.
REPAIR = {"mean": 32_400, "distribution": "constant"}


def document(**lengths: float | None) -> dict[str, Any]:
    """A ring of three sites whose sides run over one cable each."""
    lengths = lengths or {"west": 100, "east": 250, "south": 0}
    ends = {"west": ["X", "Y"], "east": ["Y", "Z"], "south": ["Z", "X"]}
    cables: dict[str, Any] = {
        name: {"ends": ends[name], "attrs": {"kind": "cable"}, **({} if km is None else {"length": km})}
        for name, km in lengths.items()
    }
    return {
        "physical": {"X": {}, "Y": {}, "Z": {}, **cables},
        "network": {
            "nodes": {
                name: {"location": site, "detection_time": 0}
                for name, site in (("x", "X"), ("y", "Y"), ("z", "Z"))
            },
            "links": {
                name: {"ends": [end.lower() for end in ends[name]], "capacity": 10, "via": name}
                for name in lengths
            },
        },
        "rules": [
            {
                "physical": "**",
                "match": {"attrs.kind": "cable"},
                "set": {"time_to_failure": {"rate": dict(RATE)}, "time_to_repair": dict(REPAIR)},
            }
        ],
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths", "admission": "none"}}},
        "demands": {"d": {"source": "x", "destination": "y", "rate": 5}},
        "failures": {
            "cuts": {"physical": "**", "match": {"attrs.kind": "cable"}, "probability": "steady_state"}
        },
        "questions": {
            "moment": {"type": "placement", "demands": "d", "failures": "cuts"},
            "year": {
                "type": "loss_over_time",
                "demands": "d",
                "horizon": YEAR,
                "random_failures": {"physical": "**", "match": {"attrs.kind": "cable"}},
                "seed": 3,
                "iterations": 2,
            },
        },
    }


def refusal(doc: dict[str, Any], question: str | None = None) -> n.Refusal:
    with pytest.raises(n.Refused) as error:
        model = n.build_model(doc)
        assert question is not None, "the model builds"
        n.ask(model, question)
    (issue,) = error.value.refusals
    return issue


def means(doc: dict[str, Any]) -> dict[str, tuple[object, str]]:
    request = n.ask(n.build_model(doc), "year")
    assert request.time is not None
    return {
        request.model.physical.addresses[process.row]: (process.uptime.mean, process.uptime.distribution)
        for process in request.time.processes
    }


def test_a_rate_gives_each_length_its_mean_time_and_no_length_no_failures() -> None:
    # 1000 km fail once a year: 100 km once in 10 years, 250 km once in 4, a cable of no length never.
    assert means(document()) == {
        "west": (10 * YEAR, "exponential"),
        "east": (4 * YEAR, "exponential"),
    }


def test_the_rate_is_the_written_mean_in_another_form() -> None:
    doc = document()
    written = deepcopy(doc)
    written["rules"] = []
    for name, mean in (("west", 10 * YEAR), ("east", 4 * YEAR), ("south", 10**30)):
        written["physical"][name].update(time_to_failure={"mean": mean}, time_to_repair=dict(REPAIR))

    def histories(document: dict[str, Any]) -> list[list[tuple[object, object, str]]]:
        document["questions"]["year"]["horizon"] = 100 * YEAR
        request = n.ask(n.build_model(document), "year")
        assert request.time is not None
        return [
            [
                (fault.start, fault.end, fault.causes[0][1][0])
                for fault in run.process_faults(request.model, request.time)
            ]
            for run in request.studies[0].time_runs
        ]

    drawn = histories(doc)
    assert any(drawn) and drawn == histories(written)


def test_the_length_unit_and_a_chain_are_read() -> None:
    doc = document(west=100_000)
    doc["units"] = {"length": "m"}
    doc["rules"][0]["set"]["time_to_failure"]["rate"]["length"] = 1_000_000
    assert means(doc) == {"west": (10 * YEAR, "exponential")}
    chain = document(west=None)
    chain["physical"].update(
        M={}, one={"ends": ["X", "M"], "length": 30}, two={"ends": ["M", "Y"], "length": 20}
    )
    chain["physical"]["west"]["segments"] = ["one", "two"]
    assert means(chain) == {"west": (20 * YEAR, "exponential")}  # 30 + 20 km.


def test_steady_state_is_the_share_of_time_in_repair() -> None:
    # Repair takes 32 400 s. The cycle is the mean time to failure and the repair.
    west = Fraction(32_400, 10 * YEAR + 32_400)
    east = Fraction(32_400, 4 * YEAR + 32_400)
    (study,) = n.ask(n.build_model(document()), "moment").studies
    assert study.kind == "exact" and study.cases.chances is not None
    cases = {
        tuple(sorted(name for _, name in causes)): chance
        for causes, chance in zip(_elements(study), study.cases.chances, strict=True)
    }
    assert cases == {
        (): (1 - west) * (1 - east),
        ("west",): west * (1 - east),
        ("east",): (1 - west) * east,
        ("east", "west"): west * east,
    }


def _elements(study: n.RequestStudy) -> list[list[tuple[str, str]]]:
    links = {0: "east", 1: "south", 2: "west"}
    return [
        [("links", links[int(row)]) for row in study.cases.links.targets_at(case)]
        for case in range(len(study.cases.links.state))
    ]


def test_steady_state_reads_any_distribution_by_its_mean_on_nodes_and_links() -> None:
    doc = document()
    doc["rules"].append(
        {
            "links": "**",
            "set": {
                "time_to_failure": {"mean": 30, "distribution": "weibull", "shape": 2},
                "time_to_repair": {"mean": 10, "distribution": "lognormal", "sigma": 1},
            },
        }
    )
    doc["failures"]["cuts"] = {"links": ["west", "east"], "probability": "steady_state"}
    (study,) = n.ask(n.build_model(doc), "moment").studies
    assert sorted(study.cases.chances or ()) == [
        Fraction(1, 16),
        Fraction(3, 16),
        Fraction(3, 16),
        Fraction(9, 16),
    ]
    doc["questions"]["moment"].update(iterations=4000, seed=5)
    (drawn,) = n.ask(n.build_model(doc), "moment").studies
    assert drawn.cases.occurrences is not None
    healthy = int(drawn.cases.occurrences[0])
    assert abs(healthy - 4000 * 9 / 16) < 4 * (4000 * 9 / 16 * 7 / 16) ** 0.5


def test_no_risk_leaves_only_the_healthy_state() -> None:
    doc = document()
    doc["rules"][0]["set"]["time_to_failure"]["rate"]["events"] = 0
    (study,) = n.ask(n.build_model(doc), "moment").studies
    assert study.cases.chances == (1,)
    assert means(doc) == {}


def test_missing_facts_name_every_element() -> None:
    doc = document(west=None, east=None, south=5)
    del doc["failures"], doc["questions"]["moment"]
    issue = refusal(doc, "year")
    assert (issue.rule, issue.elements) == ("missing-fact", ("east", "west"))
    assert "length" in issue.message
    doc = document(west=None, east=None, south=5)
    issue = refusal(doc)
    assert (issue.rule, issue.elements) == ("missing-fact", ("east", "west"))
    doc = document()
    del doc["rules"][0]["set"]["time_to_repair"]
    issue = refusal(doc)
    assert (issue.rule, issue.elements) == ("missing-fact", ("east", "south", "west"))
    assert "time_to_repair" in issue.message


@pytest.mark.parametrize("question", ["moment", "year"])
def test_the_same_metres_are_not_counted_twice(question: str) -> None:
    doc = document(west=50)
    doc["physical"].update(M={}, one={"ends": ["X", "M"], "length": 30, "attrs": {"kind": "cable"}})
    doc["physical"]["two"] = {"ends": ["M", "Y"], "length": 20}
    doc["physical"]["west"] = {"ends": ["X", "Y"], "segments": ["one", "two"], "attrs": {"kind": "cable"}}
    if question == "year":
        del doc["failures"], doc["questions"]["moment"]
    issue = refusal(doc, question)
    assert (issue.rule, issue.elements) == ("rule-refused", ("one", "west"))


@pytest.mark.parametrize(
    ("value", "rule", "key"),
    [
        ({}, "presence", ()),
        ({"mean": 5, "rate": RATE}, "rule-refused", ("rate",)),
        ({"rate": RATE, "distribution": "constant"}, "rule-refused", ("distribution",)),
        ({"rate": {**RATE, "length": 0}}, "range", ("rate", "length")),
        ({"rate": {**RATE, "duration": 0}}, "range", ("rate", "duration")),
        ({"rate": {**RATE, "events": -1}}, "range", ("rate", "events")),
    ],
)
def test_a_wrong_rate_is_refused_at_its_field(value: dict[str, Any], rule: str, key: tuple[str, ...]) -> None:
    doc = document(west=100)
    doc["rules"] = []
    del doc["failures"], doc["questions"]
    doc["physical"]["west"]["time_to_failure"] = value
    issue = refusal(doc)
    assert (issue.rule, issue.places[0].key_path) == (rule, ("physical", "west", "time_to_failure", *key))


def test_a_rate_needs_an_element_with_a_length() -> None:
    doc = document(west=100)
    del doc["failures"], doc["questions"]
    doc["network"]["links"]["west"]["time_to_failure"] = {"rate": RATE}
    issue = refusal(doc)
    assert (issue.rule, issue.elements) == ("rule-refused", ("west (x, y)",))
    assert "physical" in issue.message
    repair = document(west=100)
    repair["rules"][0]["set"]["time_to_repair"] = {"rate": RATE}
    assert refusal(repair).rule == "unknown-key"


def test_steady_state_needs_elements_with_a_process() -> None:
    doc = document()
    doc["domains"]["west-side"] = {"physical": "west", "failure": {}}
    doc["failures"]["cuts"] = {"domains": "west-side", "probability": "steady_state"}
    issue = refusal(doc)
    assert (issue.rule, issue.elements) == ("rule-refused", ("cuts",))
    doc = document()
    doc["failures"]["cuts"] = {"links": "west", "from": "x", "probability": "steady_state"}
    assert refusal(doc).rule == "rule-refused"


def test_the_policy_reports_the_resolved_chances() -> None:
    doc = document()
    doc["failures"]["policy"] = {"modes": [{"weight": 1, "failures": ["cuts"]}]}
    (mode,) = n.failure_policy(n.build_model(doc), "policy")
    (item,) = mode.failures
    assert (item.pick, item.amount) == ("probability", "steady_state")
    assert item.chances == (
        Fraction(32_400, 4 * YEAR + 32_400),
        0,
        Fraction(32_400, 10 * YEAR + 32_400),
    )


def chain(*sets: Any) -> dict[str, Any]:
    """A cable of two spliced pieces, 30 and 20 long, that fails once per 50 of length and unit of time."""
    doc = document(west=None)
    doc["physical"].update(
        M={},
        one={"ends": ["X", "M"], "length": 30, "attrs": {"kind": "cable"}},
        two={"ends": ["M", "Y"], "length": 20, "attrs": {"kind": "cable"}},
    )
    doc["physical"]["west"]["segments"] = ["one", "two"]
    doc["rules"][0]["set"] = {
        "time_to_failure": {"rate": {"events": 1, "length": 50, "duration": 1}},
        "time_to_repair": {"mean": 1},
    }
    sources: dict[str, Any] = {
        name: {"physical": name, "probability": "steady_state"} for name in ("one", "two", "west")
    }
    sources["both"] = {"modes": [{"weight": 1, "failures": list(sets)}]}
    doc["failures"] = sources
    doc["questions"] = {"moment": {"type": "placement", "demands": "d", "failures": "both"}}
    return doc


def out(doc: dict[str, Any]) -> Fraction:
    """The chance that the link is down."""
    cases = n.ask(n.build_model(doc), "moment").studies[0].cases
    assert cases.chances is not None
    return sum(
        (Fraction(p) for i, p in enumerate(cases.chances) if len(cases.links.targets_at(i))), Fraction(0)
    )


def test_sets_drawn_together_count_each_failure_once() -> None:
    # The whole cable fails once per unit of time and is under repair for one: half of the time.
    assert out(chain("west")) == Fraction(1, 2)
    # The pieces fail 3/5 and 2/5 times per unit: up 5/8 and 5/7 of the time, both up 25/56.
    assert out(chain("one", "two")) == Fraction(31, 56)
    inline = {"physical": "one", "probability": "steady_state"}
    for sets in (("one", "west"), ("west", "one"), (inline, "west")):
        issue = refusal(chain(*sets))
        assert (issue.rule, set(issue.elements)) == ("rule-refused", {"one", "west"}), sets
        assert "count twice" in issue.message


@pytest.mark.parametrize("uptime", [{"rate": {"events": 1, "length": 50, "duration": 1}}, {"mean": 1}])
def test_one_element_is_not_drawn_by_two_sets_of_a_mode(uptime: dict[str, Any]) -> None:
    inline = {"physical": "west", "probability": "steady_state"}
    doc = chain("west", inline)
    doc["rules"][0]["set"]["time_to_failure"] = uptime
    issue = refusal(doc)
    assert (issue.rule, issue.elements) == ("rule-refused", ("west",))
    # Modes exclude each other, and a number is the author's own chance.
    doc["failures"]["both"]["modes"] = [{"weight": 1, "failures": [item]} for item in ("west", inline)]
    assert out(doc) == Fraction(1, 2)
    doc["failures"]["both"]["modes"] = [
        {"weight": 1, "failures": ["west", {"physical": "west", "probability": 0.5}]}
    ]
    assert out(doc) == Fraction(3, 4)
