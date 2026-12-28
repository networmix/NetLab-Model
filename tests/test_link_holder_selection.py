"""Selecting a site link keeps the holder distinct from its forwarding wires."""

from fractions import Fraction
from typing import Any

import pytest
from _case_labels import case_labels
from _composition_inputs import compose_records

from netlab_model import Absent, ActionTargets, Index, Refused, State, ask, build_model

WIRES = (
    "A-B/wire (A/r[1], B/r[1])",
    "A-B/wire (A/r[1], B/r[2])",
    "A-B/wire (A/r[2], B/r[1])",
    "A-B/wire (A/r[2], B/r[2])",
)
HOLDER = "A-B (A, B)"


def test_literal_member_selects_all_its_wires_and_keeps_each_members_marks() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {"left": {}, "peer": {"count": 2}},
                "links": {
                    "one": {"ends": ["left", "peer[1..2]"], "capacity": 10, "attrs": {"tag": "same"}},
                    "two": {"ends": ["left", "peer[1]"], "capacity": 10, "attrs": {"tag": "same"}},
                },
            },
            "domains": {"chosen": {"links": "one"}},
        }
    )
    assert model.links.rows(["one"]).tolist() == model.links.rows(["/one"]).tolist() == [0, 1]
    assert model.domains.relation("links").targets_at(0).tolist() == [0, 1]
    assert model.links.address([0, 1, 2]) == ["one", "one", "two"]
    tag = model.links.column("attrs.tag")
    assert tag.decode(range(3)) == ["same", "same", "same"]
    assert [model.place(int(code)).key_path for code in tag.place] == [
        ("network", "links", name, "attrs", "tag") for name in ("one", "one", "two")
    ]


@pytest.fixture
def sites() -> dict[str, Any]:
    return {
        "units": {"resolution": 1},
        "physical": {"pa": {}, "pb": {}, "ab": {"ends": ["pa", "pb"], "length": 1}},
        "network": {
            "nodes": {
                site: {
                    "location": place,
                    "nodes": {"r": {"count": 2, "attrs": {"edge": True}}},
                }
                for site, place in (("A", "pa"), ("B", "pb"))
            },
            "links": {
                "A-B": {
                    "ends": ["A", "B"],
                    "via": "ab",
                    "attrs": {"kind": "site"},
                    "links": {
                        "wire": {
                            "ends": [
                                {"nodes": f"{site}/*", "match": {"attrs.edge": True}} for site in ("A", "B")
                            ],
                            "capacity": 200,
                        }
                    },
                },
                "local": {"ends": ["A/r[1]", "A/r[2]"], "capacity": 10},
            },
        },
        "domains": {
            "net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}, "drain": {"hard": "exclude"}}
        },
        "questions": {"q": {"type": "max_flow", "source": "A/**", "destination": "B/**", "mode": "combine"}},
    }


@pytest.mark.parametrize("picked", [{"links": "A-B"}, {"links": "*", "match": {"attrs.kind": "site"}}])
def test_site_link_fails_as_one_element_before_its_wires_are_taken_down(
    sites: dict[str, Any], picked: dict[str, Any]
) -> None:
    sites["failures"] = {"site": picked, "carrier": {"physical": "ab"}}
    sites["questions"]["q"]["failures"] = ["site", "carrier"]
    model = build_model(sites)
    outer, *wires = model.links.rows(["A-B", "A-B/wire"]).tolist()
    pool = model.failures.relation("links").targets_at(int(model.failures.rows(["site"])[0]))
    assert pool.tolist() == [outer]
    assert model.links.effective("capacity").value.decode([outer, *wires]) == [800, 200, 200, 200, 200]
    studies = {study.name: study for study in ask(model, "q").studies}
    for name, cause in (("site", "A-B"), ("carrier", "ab")):
        cases = studies[name].cases
        assert case_labels(model, cases) == ((), ((name, cause),))
        assert cases.chances == (0, 1)
        assert cases.links.targets_at(0).tolist() == []
        assert tuple(model.links.identity(int(row)) for row in cases.links.targets_at(1)) == (HOLDER, *WIRES)
        assert cases.nodes.targets.size == 0
        assert cases.circuits == cases.edges == ((), ())


@pytest.mark.parametrize("selection", ["**", "A-B/**"])
def test_recursive_failure_pool_picks_forwarding_wires_not_the_holder(
    sites: dict[str, Any], selection: str
) -> None:
    sites["failures"] = {"cut": {"links": selection, "any": 1}}
    sites["questions"]["q"]["failures"] = "cut"
    model = build_model(sites)
    (study,) = ask(model, "q").studies
    expected = (*WIRES, "local (A/r[1], A/r[2])") if selection == "**" else WIRES
    names = (*WIRES, "local") if selection == "**" else WIRES
    assert case_labels(model, study.cases) == ((), *((("cut", name),) for name in names))
    assert study.cases.chances == (0, *((Fraction(1, len(expected)),) * len(expected)))
    assert [
        tuple(model.links.identity(int(row)) for row in study.cases.links.targets_at(case))
        for case in range(len(study.cases.causes))
    ] == [(), *((wire,) for wire in expected)]


def test_domain_named_link_membership_keeps_the_holder_and_all_held_wires(sites: dict[str, Any]) -> None:
    sites["domains"]["site"] = {"links": "A-B"}
    model = build_model(sites)
    (site,) = model.domains.rows(["site"])
    direct = model.domains.relation("links").targets_at(int(site))
    contained = model.domains.relation("contains_links").targets_at(int(site))
    assert tuple(model.links.identity(int(row)) for row in direct) == (HOLDER,)
    assert tuple(model.links.identity(int(row)) for row in contained) == (HOLDER, *WIRES)


def test_failing_domain_contains_the_exact_wire_it_names(sites: dict[str, Any]) -> None:
    wire = {"link": "A-B/wire", "from": "B/r[2]", "to": "A/r[1]"}
    sites["domains"]["cut"] = {"links": wire, "failure": {}}
    sites["failures"] = {"outage": {"domains": "cut"}}
    sites["questions"]["q"]["failures"] = "outage"
    model = build_model(sites)
    (cut,) = model.domains.rows(["cut"])
    rows = model.links.link_rows((("A-B/wire", "A/r[1]", "B/r[2]"),)).tolist()
    assert tuple(model.links.identity(row) for row in rows) == (WIRES[1],)
    for relation in ("links", "contains_links"):
        assert model.domains.relation(relation).targets_at(int(cut)).tolist() == rows
    (study,) = ask(model, "q").studies
    cases = study.cases
    assert case_labels(model, cases) == ((), (("outage", "cut"),))
    assert cases.chances == (0, 1)
    assert cases.links.targets_at(1).tolist() == rows
    assert cases.edges == ((), ())


def test_domain_unites_an_exact_wire_with_another_statement(sites: dict[str, Any]) -> None:
    sites["domains"]["cut"] = {"links": {"link": "A-B/wire", "from": "A/r[1]", "to": "B/r[2]"}}
    model = compose_records(sites, {"domains": {"cut": {"links": "local"}}})
    (cut,) = model.domains.rows(["cut"])
    contained = model.domains.relation("contains_links").targets_at(int(cut))
    assert tuple(model.links.identity(int(row)) for row in contained) == (WIRES[1], "local (A/r[1], A/r[2])")


def test_rule_names_only_the_holder(sites: dict[str, Any]) -> None:
    sites["rules"] = [{"links": "A-B", "set": {"attrs.mark": "site"}}]
    model = build_model(sites)
    (holder,) = model.links.rows(["A-B"])
    mark = model.links.column("attrs.mark")
    assert mark.value_at(int(holder)) == "site"
    assert (mark.state == State.STATED).nonzero()[0].tolist() == [holder]


def test_rule_names_the_held_wires_when_only_they_forward(sites: dict[str, Any]) -> None:
    sites["rules"] = [{"links": "A-B", "match": {"forwards": True}, "set": {"attrs.z": 1}}]
    with pytest.raises(Refused) as refused:
        build_model(sites)
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message, issue.elements) == (
        "selection-finds-nothing",
        "rule's selection finds nothing; only held links match: " + ", ".join(WIRES),
        WIRES,
    )


def test_rule_and_failure_can_match_the_nonforwarding_holder(sites: dict[str, Any]) -> None:
    selection = {"links": "A-B", "match": {"forwards": False}}
    sites["rules"] = [{**selection, "set": {"attrs.h": 1}}]
    sites["failures"] = {"cut": selection}
    sites["questions"]["q"]["failures"] = "cut"
    model = build_model(sites)
    (holder,) = model.links.rows(["A-B"])
    mark = model.links.column("attrs.h")
    assert mark.value_at(int(holder)) == 1
    assert (mark.state == State.STATED).nonzero()[0].tolist() == [holder]

    (study,) = ask(model, "q").studies
    cases = study.cases
    assert case_labels(model, cases) == ((), (("cut", "A-B"),))
    assert cases.chances == (0, 1)
    assert cases.links.targets_at(0).tolist() == []
    assert tuple(model.links.identity(int(row)) for row in cases.links.targets_at(1)) == (HOLDER, *WIRES)


def test_named_holder_hard_drain_is_one_task_and_excludes_all_wires(sites: dict[str, Any]) -> None:
    sites["maintenance"] = {"service": {"select": {"links": "A-B"}, "phases": [{"drain": "hard"}]}}
    sites["questions"]["q"]["maintenance"] = ["service"]
    model = build_model(sites)
    healthy, service = ask(model, "q").states
    assert healthy.tasks == () and healthy.exclude == ActionTargets()
    assert service.tasks == (("service", "links", "A-B"),)
    assert service.exclude.nodes == service.exclude.edges == ()
    assert tuple(model.links.identity(row) for row in service.exclude.links) == WIRES


def test_holder_that_does_not_match_is_not_picked(sites: dict[str, Any]) -> None:
    sites["failures"] = {"cut": {"links": "A-B", "match": {"attrs.kind": "other"}}}
    with pytest.raises(Refused) as refused:
        build_model(sites)
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message, issue.elements) == (
        "selection-finds-nothing",
        "links selection finds nothing",
        ("cut",),
    )


@pytest.fixture
def nested() -> dict[str, Any]:
    return {
        "network": {
            "nodes": {
                site: {
                    "nodes": {
                        "pop": {
                            "attrs": {"tier": "pop"},
                            "nodes": {"r": {"count": 2, "attrs": {"edge": True}}},
                        }
                    }
                }
                for site in ("A", "B")
            },
            "links": {
                "outer": {
                    "ends": ["A", "B"],
                    "links": {
                        "middle": {
                            "ends": [
                                {"nodes": f"{site}/pop", "match": {"attrs.tier": "pop"}}
                                for site in ("A", "B")
                            ],
                            "links": {
                                "wire": {
                                    "ends": [
                                        {"nodes": f"{site}/pop/r", "match": {"attrs.edge": True}}
                                        for site in ("A", "B")
                                    ],
                                    "capacity": 200,
                                }
                            },
                        }
                    },
                }
            },
        },
        "questions": {"q": {"type": "max_flow", "source": "A/**", "destination": "B/**", "mode": "combine"}},
    }


def test_rule_does_not_list_a_held_holder_as_forwarding(nested: dict[str, Any]) -> None:
    nested["rules"] = [{"links": "outer", "match": {"forwards": True}, "set": {"attrs.z": 1}}]
    restated_ends = {"network": {"links": {"outer": {"links": {"middle": {"ends": ["A/pop", "B/pop"]}}}}}}
    with pytest.raises(Refused) as refused:
        compose_records(nested, restated_ends)
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message, issue.elements) == (
        "selection-finds-nothing",
        "rule's selection finds nothing",
        (),
    )


def test_shared_variable_holder_ends_keep_matching_site_indices_together() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {
                    site: {
                        "count": 2,
                        "attrs": {"site": True},
                        "nodes": {
                            "r": {
                                "count": 2,
                                "attrs": {"edge": True},
                            }
                        },
                    }
                    for site in ("A", "B")
                },
                "links": {
                    "AB": {
                        "ends": [
                            {"nodes": f"{site}[$i]", "match": {"attrs.site": True}} for site in ("A", "B")
                        ],
                        "links": {
                            "wire": {
                                "ends": [
                                    {"nodes": f"{site}[$i]/r", "match": {"attrs.edge": True}}
                                    for site in ("A", "B")
                                ],
                                "capacity": 10,
                            }
                        },
                    }
                },
            },
            "failures": {"cut": {"links": "AB", "any": 1}},
            "questions": {
                "q": {
                    "type": "max_flow",
                    "source": "A/**",
                    "destination": "B/**",
                    "mode": "combine",
                    "failures": "cut",
                }
            },
        }
    )
    (study,) = ask(model, "q").studies
    cases = study.cases
    assert cases.chances == (0, Fraction(1, 2), Fraction(1, 2))
    assert case_labels(model, cases) == ((), (("cut", "AB (A[1], B[1])"),), (("cut", "AB (A[2], B[2])"),))
    assert cases.links.targets_at(0).tolist() == []
    for i in (1, 2):
        rows = cases.links.targets_at(i)
        assert tuple(model.links.identity(int(row)) for row in rows) == (
            f"AB (A[{i}], B[{i}])",
            *(f"AB/wire (A[{i}]/r[{a}], B[{i}]/r[{b}])" for a in (1, 2) for b in (1, 2)),
        )
        assert model.links.effective("capacity").value.decode(rows) == [40, 10, 10, 10, 10]


@pytest.mark.parametrize("cut", ["none", "whole", "from"])
def test_nested_holder_with_conditional_ends(nested: dict[str, Any], cut: str) -> None:
    if cut != "none":
        failure = {"links": "outer/middle"}
        if cut == "from":
            failure["from"] = "A/pop"
        nested["failures"] = {"cut": failure}
        nested["questions"]["q"]["failures"] = "cut"
    model = build_model(nested)
    links = model.links
    expected_wires = (
        "outer/middle/wire (A/pop/r[1], B/pop/r[1])",
        "outer/middle/wire (A/pop/r[1], B/pop/r[2])",
        "outer/middle/wire (A/pop/r[2], B/pop/r[1])",
        "outer/middle/wire (A/pop/r[2], B/pop/r[2])",
    )
    expected = ("outer (A, B)", "outer/middle (A/pop, B/pop)", *expected_wires)
    assert tuple(links.identity(row) for row in range(len(links))) == expected
    assert links.column("forwards").decode(range(len(links))) == [False, False, True, True, True, True]
    assert links.column("held_by").decode(range(len(links))) == [-1, 0, 1, 1, 1, 1]
    assert links.effective("capacity").value.decode(range(len(links))) == [800, 800, 200, 200, 200, 200]

    (study,) = ask(model, "q").studies
    cases = study.cases
    assert cases.nodes.targets.size == 0
    if cut == "none":
        assert case_labels(model, cases) == ((),)
        assert cases.links.targets.size == 0 and cases.edges == ((),)
    elif cut == "whole":
        assert case_labels(model, cases) == ((), (("cut", "outer/middle"),))
        assert cases.links.targets_at(0).tolist() == []
        assert tuple(links.identity(int(row)) for row in cases.links.targets_at(1)) == expected[1:]
        assert cases.edges == ((), ())
    else:
        assert case_labels(model, cases) == ((), (("cut", "outer/middle (A/pop, B/pop) from A/pop"),))
        assert cases.links.targets.size == 0 and cases.edges[0] == ()
        assert tuple(
            (links.identity(row), model.nodes.addresses[sender]) for row, sender in cases.edges[1]
        ) == tuple(zip(expected_wires, ("A/pop/r[1]", "A/pop/r[1]", "A/pop/r[2]", "A/pop/r[2]"), strict=True))


@pytest.mark.parametrize("invalid", ["no child", "no match"])
def test_conditional_holder_still_checks_its_ends(nested: dict[str, Any], invalid: str) -> None:
    middle = nested["network"]["links"]["outer"]["links"]["middle"]
    if invalid == "no child":
        middle["links"] = {}
        middle["capacity"] = 200
    else:
        middle["ends"][0]["match"] = {"attrs.tier": "other"}
    with pytest.raises(Refused) as refused:
        build_model(nested)
    at = ("network", "links", "outer", "links", "middle", "ends")
    if invalid == "no child":
        left, right = refused.value.refusals
        for i, (side, issue) in enumerate(zip(("A", "B"), (left, right), strict=True)):
            leaves = (f"{side}/pop/r[1]", f"{side}/pop/r[2]")
            assert issue.rule == "names-holder"
            assert (
                issue.message
                == f"link 'outer/middle' end: '{side}/pop' is a holder with leaves {', '.join(leaves)}"
            )
            assert issue.elements == leaves
            assert tuple(place.key_path for place in issue.places) == ((*at, Index(i), "nodes"),)
    else:
        (issue,) = refused.value.refusals
        assert issue.rule == "selection-finds-nothing"
        assert issue.message == "link 'outer/middle' end: selection finds nothing"
        assert tuple(place.key_path for place in issue.places) == ((*at, Index(0)),)


def test_literal_pairs_share_one_batch_and_keep_rule_order(sites: dict[str, Any]) -> None:
    from unittest.mock import patch

    from netlab_model import _selection

    sites["network"]["links"]["A-B"]["links"]["wire"]["ends"] = ["A/r", "B/r"]
    rules = [
        {"links": "A-B/wire", "match": {"ends": ["B/r[2]", "A"]}, "set": {"attrs.mark": 1}},
        {"links": "local", "set": {"attrs.mark": 2}},
        {"links": "A-B/wire", "match": {"ends": ["A/r[1]", "B/r[1]"]}, "set": {"attrs.mark": 3}},
        {"links": "A-B/wire", "match": {"ends": ["B/r[2]", "A"]}, "set": {"attrs.other": True}},
    ]
    sites["rules"] = rules
    with patch("netlab_model._evaluation.link_pairs", wraps=_selection.link_pairs) as batch:
        model = build_model(sites)
    batch.assert_called_once()
    assert len(batch.call_args.args[1]) == 3
    rows = model.links.rows(["A-B/wire", "local"])
    assert model.links.column("attrs.mark").decode(rows) == [3, 1, Absent(), 1, 2]
    assert model.links.column("attrs.other").decode(rows) == [Absent(), True, Absent(), True, Absent()]
    rules.append({"links": "A-B/wire", "match": {"ends": ["A/r[2]", "B/r[2]"]}, "set": {"attrs.mark": 4}})
    with pytest.raises(Refused) as refused:
        build_model(sites)
    (issue,) = refused.value.refusals
    assert issue.rule == "stated-twice"
    assert [p.key_path for p in issue.places] == [("rules", Index(i), "set", "attrs", "mark") for i in (0, 4)]
    assert model.links.column("attrs.mark").decode(rows) == [3, 1, Absent(), 1, 2]


def test_pair_validates_ends_even_when_link_is_unknown(sites: dict[str, Any]) -> None:
    sites["rules"] = [{"links": "missing", "match": {"ends": ["A", "absent"]}, "set": {"attrs.mark": 1}}]
    with pytest.raises(Refused) as refused:
        build_model(sites)
    (issue,) = refused.value.refusals
    assert (issue.rule, issue.message, issue.elements) == (
        "name-does-not-resolve",
        "address: 'absent' names no record",
        ("absent",),
    )
    assert issue.places[0].key_path == ("rules", Index(0), "match", "ends", Index(1))
