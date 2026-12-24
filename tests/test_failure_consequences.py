"""Exercise consequence shapes that depend on resolved failure records and carriers."""

from fractions import Fraction

import pytest
from _case_labels import case_labels, trace_labels

from netlab_model import Refused, ask, build_model


def test_inline_causes_distinguish_the_sets_and_the_wires_they_pick() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {"a": {}, "b": {}, "t": {}},
                "links": {"wire": {"ends": [["a", "b"], "t"], "capacity": 10}},
            },
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {"d": {"source": "a", "destination": "t", "rate": 1}},
            "failures": {
                "p": {
                    "modes": [
                        {
                            "weight": 1,
                            "failures": [{"nodes": "a"}, {"links": "wire", "any": "all"}, {"nodes": "a"}],
                        }
                    ],
                },
                "choice": {"nodes": "a", "any": 1},
            },
            "questions": {
                "certain": {"type": "placement", "demands": "d", "failures": "p"},
                "exact": {"type": "placement", "demands": "d", "failures": "choice"},
            },
        }
    )
    request = ask(model, "certain")
    (study,) = request.studies
    assert study.cases is not None
    assert case_labels(request.model, study.cases) == (
        (),
        (
            ("p/modes/[0]/failures/[0]", "a"),
            ("p/modes/[0]/failures/[1]", "wire (a, t)"),
            ("p/modes/[0]/failures/[1]", "wire (b, t)"),
            ("p/modes/[0]/failures/[2]", "a"),
        ),
    )
    (exact,) = ask(model, "exact").studies
    assert exact.cases is not None
    assert exact.cases.chances == (0, 1)


def test_draw_keeps_the_earliest_trace_when_a_pick_merges_into_the_healthy_case() -> None:
    document: dict[str, object] = {
        "network": {"nodes": {"a": {}, "b": {}}, "links": {"ab": {"ends": ["a", "b"], "capacity": 1}}},
        "domains": {
            "empty": {"failure": {}},
            "net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}},
        },
        "demands": {"d": {"source": "a", "destination": "b", "rate": 1}},
        "failures": {
            "pick": {"domains": "empty"},
            "p": {"modes": [{"weight": 1, "failures": ["pick"]}, {"weight": 1, "failures": []}]},
        },
        "questions": {
            "q": {
                "type": "placement",
                "demands": "d",
                "failures": "p",
                "iterations": 2,
                "seed": 1,
            },
        },
    }
    model = build_model(document)
    (drawn,) = ask(model, "q").studies
    assert drawn.kind == "drawn"
    assert drawn.cases.chances is None
    assert drawn.cases.occurrences == (2,)
    assert case_labels(model, drawn.cases) == ((("pick", "empty"),),)
    assert trace_labels(model, drawn.cases) == ((0, 1, ()),)


def test_counted_policy_names_each_members_own_inline_set() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {"a": {}, "z": {}},
                "links": {"wire": {"count": 2, "ends": ["a", "z"], "capacity": 1}},
            },
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {"d": {"source": "a", "destination": "z", "rate": 1}},
            "failures": {
                "p": {
                    "expand": {"vars": [{"k": [1, 2]}]},
                    "modes": [{"weight": 1, "failures": [{"links": "wire[$k]"}]}],
                }
            },
            "questions": {
                "q": {
                    "expand": {"vars": [{"k": [1, 2]}]},
                    "type": "placement",
                    "demands": "d",
                    "failures": "p[$k]",
                }
            },
        }
    )
    for index in (1, 2):
        (study,) = ask(model, f"q[{index}]").studies
        assert study.name == f"p[{index}]"
        cases = study.cases
        assert cases is not None
        wire = f"wire[{index}]"
        assert model.links.address(cases.links.targets_at(1)) == [wire]
        assert case_labels(model, cases) == ((), ((f"p[{index}]/modes/[0]/failures/[0]", wire),))


def test_draw_follows_numeric_address_order_in_a_twelve_member_pool() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {"a": {}, "z": {}},
                "links": {"wire": {"count": 12, "ends": ["a", "z"], "capacity": 1}},
            },
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {"d": {"source": "a", "destination": "z", "rate": 1}},
            "failures": {"cut": {"links": "wire", "any": 1}},
            "questions": {
                "q": {
                    "type": "placement",
                    "demands": "d",
                    "failures": "cut",
                    "iterations": 8,
                    "seed": 0,
                },
            },
        }
    )
    (study,) = ask(model, "q").studies
    cases = study.cases
    assert cases is not None
    assert cases.occurrences == (0, 2, 2, 1, 1, 1, 1)
    assert trace_labels(model, cases) == (
        None,
        (0, 0, (("cut", "wire[12]"),)),
        (1, 0, (("cut", "wire[1]"),)),
        (2, 0, (("cut", "wire[10]"),)),
        (3, 0, (("cut", "wire[8]"),)),
        (5, 0, (("cut", "wire[9]"),)),
        (6, 0, (("cut", "wire[7]"),)),
    )


def test_exact_study_uses_decimal_mode_weights() -> None:
    document: dict[str, object] = {
        "network": {"nodes": {"a": {}, "z": {}}, "links": {"az": {"ends": ["a", "z"], "capacity": 1}}},
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "a", "destination": "z", "rate": 1}},
        "failures": {
            "cut": {"links": "az"},
            "p": {"modes": [{"weight": 0.9, "failures": []}, {"weight": 0.1, "failures": ["cut"]}]},
        },
        "questions": {"q": {"type": "placement", "demands": "d", "failures": "p"}},
    }
    cases = ask(build_model(document), "q").studies[0].cases
    assert cases is not None
    assert cases.chances == (Fraction(9, 10), Fraction(1, 10))


def test_draw_compares_binary_uniform_to_decimal_probability() -> None:
    model = build_model(
        {
            "network": {"nodes": {"a": {}, "b": {}}},
            "failures": {"threshold": {"nodes": "a", "probability": 0.6379822605426824}},
            "questions": {
                "q": {
                    "type": "max_flow",
                    "source": "a",
                    "destination": "b",
                    "failures": "threshold",
                    "iterations": 1,
                    "seed": 3,
                }
            },
        }
    )
    # The second uniform from b"[3,0]" is 0x1.46a59c60eafe6p-1, just below the written decimal.
    cases = ask(model, "q").studies[0].cases
    assert cases.occurrences == (0, 1)
    assert model.nodes.address(cases.nodes.targets_at(0)) == []
    assert model.nodes.address(cases.nodes.targets_at(1)) == ["a"]
    assert case_labels(model, cases) == ((), (("threshold", "a"),))
    assert trace_labels(model, cases) == (None, (0, 0, (("threshold", "a"),)))


@pytest.mark.parametrize(("offset", "mode", "node"), [(0, 2, "b"), (1, 0, "a")])
def test_draw_uses_exact_mode_intervals(offset: int, mode: int, node: str) -> None:
    # The first uniform from b"[0,0]" is 4542917286927559 / 2**53.
    first = 4542917286927559 * 128 + offset
    model = build_model(
        {
            "network": {"nodes": {"a": {}, "b": {}}},
            "failures": {
                "policy": {
                    "modes": [
                        {"weight": first, "failures": [{"nodes": "a"}]},
                        {"weight": 0, "failures": [{"nodes": "b"}]},
                        {"weight": 2**60 + offset - first, "failures": [{"nodes": "b"}]},
                    ]
                }
            },
            "questions": {
                "q": {
                    "type": "max_flow",
                    "source": "a",
                    "destination": "b",
                    "failures": "policy",
                    "iterations": 1,
                    "seed": 0,
                }
            },
        }
    )
    cases = ask(model, "q").studies[0].cases
    assert cases.occurrences == (0, 1)
    assert model.nodes.address(cases.nodes.targets_at(1)) == [node]
    assert trace_labels(model, cases) == (None, (0, mode, ((f"policy/modes/[{mode}]/failures/[0]", node),)))


@pytest.mark.parametrize("probability", [0, 1])
def test_certain_probability_still_consumes_a_uniform(probability: int) -> None:
    model = build_model(
        {
            "network": {"nodes": {"a": {}, "b": {}}},
            "failures": {
                "certain": {"nodes": "a", "probability": probability},
                "half": {"nodes": "b", "probability": 0.5},
                "policy": {"modes": [{"weight": 1, "failures": ["certain", "half"]}]},
            },
            "questions": {
                "q": {
                    "type": "max_flow",
                    "source": "a",
                    "destination": "b",
                    "failures": "policy",
                    "iterations": 1,
                    "seed": 0,
                }
            },
        }
    )
    # The third uniform from b"[0,0]" is below 1/2. Skipping the second would put "half" above 1/2.
    cases = ask(model, "q").studies[0].cases
    assert cases.occurrences == (0, 1)
    assert model.nodes.address(cases.nodes.targets_at(1)) == (["a", "b"] if probability else ["b"])
    picks = (("certain", "a"), ("half", "b")) if probability else (("half", "b"),)
    assert trace_labels(model, cases) == (None, (0, 0, picks))


@pytest.mark.parametrize(("seed", "rule"), [(1.5, "type"), (-1, "range")])
def test_draw_seed_must_be_a_nonnegative_whole_number(seed: float | int, rule: str) -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "network": {
                    "nodes": {"a": {}, "z": {}},
                    "links": {"az": {"ends": ["a", "z"], "capacity": 1}},
                },
                "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
                "demands": {"d": {"source": "a", "destination": "z", "rate": 1}},
                "failures": {"cut": {"links": "az"}},
                "questions": {
                    "q": {
                        "type": "placement",
                        "demands": "d",
                        "failures": "cut",
                        "iterations": 1,
                        "seed": seed,
                    }
                },
            }
        )
    (issue,) = error.value.refusals
    assert issue.rule == rule
    assert issue.message == "write seed as a whole number of 0 or more"
    assert issue.places[0].key_path == ("questions", "q", "seed")


@pytest.mark.parametrize("circuits", [False, True])
def test_carrier_resolution_keeps_candidates_and_each_carriers_count(circuits: bool) -> None:
    link: dict[str, object] = {"ends": ["u", "v"]}
    rules: list[dict[str, object]] = []
    if circuits:
        rules.append({"links": "wire", "set": {"capacity": 30, "via": {"path/rail[1..2]": 3}}})
    else:
        link.update(via="path", capacity=10)
    document: dict[str, object] = {
        "physical": {"P": {}, "Q": {}, "path": {"ends": ["P", "Q"], "physical": {"rail": {"count": 2}}}},
        "network": {"nodes": {"u": {"location": "P"}, "v": {"location": "Q"}}, "links": {"wire": link}},
        "rules": rules,
        "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
        "demands": {"d": {"source": "u", "destination": "v", "rate": 1}},
        "failures": {
            "partial": {"physical": "path/rail[1]"},
            "whole": {"physical": "path/rail", "any": "all"},
        },
        "questions": {
            "partial": {"type": "placement", "demands": "d", "failures": "partial"},
            "whole": {"type": "placement", "demands": "d", "failures": "whole"},
        },
    }
    with pytest.raises(Refused, match="Name the specific carrier") as error:
        build_model(document)
    (issue,) = error.value.refusals
    assert issue.rule == "names-two"
    assert issue.elements == ("path/rail[1]", "path/rail[2]")

    if circuits:
        rules[0] = {"links": "wire", "set": {"capacity": 30, "via": {"path/rail[1]": 3, "path/rail[2]": 3}}}
    else:
        link["via"] = "path/rail[2]"
    model = build_model(document)
    whole = ask(model, "whole").studies[0].cases
    assert whole is not None
    assert model.links.address(whole.links.targets_at(1)) == ["wire"]
    assert whole.circuits[1] == ()
    if circuits:
        case = ask(model, "partial").studies[0].cases
        assert case is not None
        assert not len(case.links.targets_at(1))
        ((wire, carrier, count),) = case.circuits[1]
        assert model.links.address([wire]) == ["wire"]
        assert model.physical.address([carrier]) == ["path/rail[1]"]
        assert count == 3
    else:
        case = ask(model, "partial").studies[0].cases
        assert case is not None
        assert len(case.links.state) == 1
        assert not len(case.links.targets_at(0))
        assert case.circuits == ((),)
