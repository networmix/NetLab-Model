"""Read failure records and use the relations they expose."""

from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from netlab_model import Index, Refused, ask, build_model, read_model, write_model
from netlab_model._failures import FailureSet


@pytest.mark.parametrize(
    ("count", "pick", "chances"),
    [
        (20, {"probability": 0}, (1,)),
        (20, {"probability": 1}, (0, 1)),
        (12, {"any": 12, "weight_by": "attrs.w"}, (0, 1)),
        (20, {"any": "all"}, (0, 1)),
        (20, {"probability": 0.5}, None),
    ],
)
def test_exact_ceiling_counts_certain_picks_once(
    count: int, pick: dict[str, object], chances: tuple[int, ...] | None
) -> None:
    model = build_model(
        {
            "network": {
                "nodes": {"s": {}, "t": {}},
                "links": {"span": {"count": count, "ends": ["s", "t"], "capacity": 10, "attrs": {"w": 2}}},
            },
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {"d": {"source": "s", "destination": "t", "rate": 9}},
            "failures": {"pool": {"links": "span", **pick}},
            "questions": {"q": {"type": "placement", "demands": "d", "failures": "pool"}},
        }
    )
    if chances is None:
        with pytest.raises(Refused) as error:
            ask(model, "q")
        assert error.value.refusals[0].rule == "not-implemented"
        assert error.value.refusals[0].message == (
            "study 'pool' has 1048576 exact outcomes. Write iterations and seed for a drawn study"
        )
    else:
        cases = ask(model, "q").studies[0].cases
        assert cases is not None
        assert cases.chances == chances
        assert cases.links.targets_at(0).tolist() == []
        if len(chances) == 2:
            assert cases.links.targets_at(1).tolist() == list(range(count))


def test_failure_weights_use_effective_values_and_rule_assignments(tmp_path: Path) -> None:
    document: dict[str, object] = {
        "network": {
            "nodes": {"a": {}, "b": {}},
            "links": {
                "one": {"ends": ["a", "b"], "capacity": 1},
                "three": {"ends": ["a", "b"], "capacity": 1, "metric": 3, "attrs.risk": 0},
            },
        },
        "failures": {
            "named": {"links": "**", "any": 1, "weight_by": "metric"},
            "policy": {
                "modes": [{"weight": 1, "failures": [{"links": "**", "any": 1, "weight_by": "attrs.risk"}]}],
            },
        },
        "rules": [{"links": "one", "set": {"attrs.risk": 4}}],
    }
    candidate = build_model(document)
    path = tmp_path / "policy.yaml"
    path.write_text(write_model(candidate))
    model = read_model(path)
    assert model == candidate
    records = model._failure_records  # pyright: ignore[reportPrivateUsage]
    named = records.sets[int(model.failures.rows(["named"])[0])]
    assert model.links.address(named.pool) == ["one", "three"]
    assert named.weights == (1, 3)
    (mode,) = records.policies[int(model.failures.rows(["policy"])[0])].modes
    (inline,) = mode.failures
    assert isinstance(inline, FailureSet)
    assert model.links.address(inline.pool) == ["one", "three"]
    assert inline.weights == (4, 0)


def test_a_nonnumeric_effective_weight_names_the_element_at_weight_by() -> None:
    document: dict[str, object] = {
        "network": {"nodes": {"a": {"attrs.label": "cold"}}},
        "failures": {"risk": {"nodes": "a", "any": 1, "weight_by": "attrs.label"}},
    }
    with pytest.raises(Refused) as error:
        build_model(document)
    (issue,) = error.value.refusals
    assert issue.rule == "type"
    assert issue.elements == ("a",)
    assert issue.places[0].key_path == ("failures", "risk", "weight_by")


def test_mode_reference_is_relative_to_its_holder_and_repetitions_are_kept() -> None:
    model = build_model(
        {
            "network": {"nodes": {"a": {}, "b": {}}},
            "failures": {
                "one": {"nodes": "b"},
                "g": {
                    "count": 2,
                    "failures": {
                        "one": {"nodes": "a"},
                        "p": {"modes": [{"weight": 1, "failures": ["one", "/one", "one"]}]},
                    },
                },
            },
        }
    )
    row = int(model.failures.rows(["g[2]/p"])[0])
    records = model._failure_records  # pyright: ignore[reportPrivateUsage]
    policy = records.policies[row]
    (mode,) = policy.modes
    assert mode.weight == 1
    assert mode.failures == tuple(map(int, model.failures.rows(["g[2]/one", "one", "g[2]/one"])))


def test_studies_written_by_a_rule_expand_nested_groups_in_address_order() -> None:
    model = build_model(
        {
            "network": {"nodes": {"a": {}, "b": {}}},
            "failures": {
                "g": {"failures": {"z": {"nodes": "a"}, "a": {"failures": {"x": {"nodes": "b"}}}}},
                "one": {"nodes": "a"},
            },
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {"d": {"source": "a", "destination": "b", "rate": 1}},
            "questions": {"q": {"type": "placement", "demands": "d"}},
            "rules": [{"questions": "q", "set": {"failures": ["one", "g"]}}],
        }
    )
    assert model.questions[0]["failures"] == ("one", "g")
    studies = model._failure_records.studies["questions"]  # pyright: ignore[reportPrivateUsage]
    assert model.failures.address(studies.targets_at(0)) == ["one", "g/a/x", "g/z"]
    request = ask(model, "q")
    assert tuple(study.name for study in request.studies) == ("one", "g/a/x", "g/z")
    cases = [study.cases for study in request.studies]
    assert all(case is not None for case in cases)
    assert [model.nodes.address(case.nodes.targets_at(1)) for case in cases if case is not None] == [
        ["a"],
        ["b"],
        ["a"],
    ]


def test_each_question_reports_its_repeated_studies() -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "network": {"nodes": {"a": {}, "b": {}}},
                "failures": {"s": {"nodes": "a"}, "t": {"nodes": "b"}},
                "questions": {
                    "q1": {"type": "placement", "failures": ["s", "s"]},
                    "q2": {"type": "placement", "failures": ["t", "t"]},
                    "q3": {"type": "placement", "failures": "s"},
                },
            }
        )
    refusals = error.value.refusals
    assert [issue.rule for issue in refusals] == ["stated-twice", "stated-twice"]
    assert [issue.elements for issue in refusals] == [("s",), ("t",)]
    assert [tuple(place.key_path for place in issue.places) for issue in refusals] == [
        (("questions", "q1", "failures", Index(0)), ("questions", "q1", "failures", Index(1))),
        (("questions", "q2", "failures", Index(0)), ("questions", "q2", "failures", Index(1))),
    ]


def test_a_group_refuses_fields_of_sets_and_policies() -> None:
    document: dict[str, object] = {
        "network": {"nodes": {"a": {}}},
        "failures": {
            "group": {
                "failures": {"cut": {"nodes": "a"}},
                "modes": [{"weight": 1, "failures": []}],
                "nodes": "a",
                "any": 1,
                "weight_by": "attrs.risk",
            }
        },
    }
    with pytest.raises(Refused) as error:
        build_model(document)
    issues = error.value.refusals
    assert len(issues) == 4
    assert all(
        issue.rule == "rule-refused" and "write the policy beside its sets" in issue.message
        for issue in issues
    )
    assert {issue.places[0].key_path for issue in issues} == {
        ("failures", "group", name) for name in ("modes", "nodes", "any", "weight_by")
    }


@pytest.mark.parametrize(
    ("change", "path"),
    [
        ({"failures": {"cut": {"links": "ab"}, "p": {"expand_groups": True}}}, ("failures", "p")),
        ({"failures": {"cut": {"links": "ab", "expand_groups": False}, "p": {}}}, ("failures", "cut")),
        ({"rules": [{"failures": "p", "set": {"expand_groups": True}}]}, ("rules", Index(0), "set")),
    ],
)
def test_the_flag_that_spread_a_failure_is_refused_with_what_to_write(
    change: dict[str, Any], path: tuple[object, ...]
) -> None:
    document: dict[str, Any] = {
        "network": {"nodes": {"a": {}, "b": {}}, "links": {"ab": {"ends": ["a", "b"], "capacity": 1}}},
        "failures": {"cut": {"links": "ab"}, "p": {}},
        **change,
    }
    document["failures"]["p"]["modes"] = [{"weight": 1, "failures": ["cut"]}]
    with pytest.raises(Refused) as error:
        build_model(document)
    (issue,) = error.value.refusals
    assert issue.rule == "unknown-key"
    assert issue.places[0].key_path == (*path, "expand_groups")
    for advice in ("domains: <address>", "links: <address>", "write a mode for each link"):
        assert advice in issue.message


@pytest.mark.parametrize(
    ("weighted", "domains", "expected"),
    [
        # Without groups, a link outside all domains fails alone: e has no domain here.
        (False, {"west": "abc", "east": "d"}, {"abc": (3, 5), "d": (1, 5), "e": (1, 5)}),
        (True, {"west": "abc", "east": "d"}, {"abc": (6, 15), "d": (4, 15), "e": (5, 15)}),
        # Domains that share a link fail together only with that link.
        (True, {"west": "abc", "east": "cde"}, {"abc": (3, 15), "abcde": (3, 15), "cde": (9, 15)}),
    ],
)
def test_the_modes_that_the_refusal_advises_keep_the_chances_of_the_links(
    weighted: bool, domains: dict[str, str], expected: dict[str, tuple[int, int]]
) -> None:
    modes: list[dict[str, Any]] = []
    for weight, link in enumerate("abcde", start=1):
        failures: list[dict[str, Any]] = [
            {"domains": name} for name, links in domains.items() if link in links
        ]
        if not failures:
            failures.append({"links": link})
        modes.append({"weight": weight if weighted else 1, "failures": failures})
    network: dict[str, Any] = {
        "nodes": {"S": {}, "T": {}},
        "links": {link: {"ends": ["S", "T"], "capacity": 10} for link in "abcde"},
    }
    records: dict[str, Any] = {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}}
    records |= {name: {"links": list(links), "failure": {}} for name, links in domains.items()}
    model = build_model(
        {
            "network": network,
            "domains": records,
            "failures": {"hit": {"modes": modes}},
            "demands": {"d": {"source": "S", "destination": "T", "rate": 1}},
            "questions": {"q": {"type": "placement", "demands": "d", "failures": "hit"}},
        }
    )
    cases = ask(model, "q").studies[0].cases
    assert cases.chances is not None
    found: dict[str, Fraction] = {}
    for case, chance in enumerate(cases.chances):
        if case:
            down = "".join(model.links.address(cases.links.targets_at(case)))
            found[down] = found.get(down, Fraction(0)) + chance
    assert found == {links: Fraction(*chance) for links, chance in expected.items()}


@pytest.mark.parametrize(
    ("kind", "field", "rule", "hint"),
    (
        ("links", "target_capacity", "unknown-key", "attrs.target_capacity"),
        ("nodes", "location.attrs.risk", "unknown-key", "numeric field"),
        ("links", "ends", "type", "numeric field"),
    ),
)
def test_weight_by_requires_a_field_on_the_selected_elements(
    kind: str, field: str, rule: str, hint: str
) -> None:
    with pytest.raises(Refused) as error:
        build_model(
            {
                "physical": {"P": {"attrs.risk": 2}},
                "network": {
                    "nodes": {"a": {"location": "P"}, "b": {}},
                    "links": {"l": {"ends": ["a", "b"], "capacity": 1}},
                },
                "failures": {"cut": {kind: "**", "any": 1, "weight_by": field}},
            }
        )
    (issue,) = error.value.refusals
    assert issue.rule == rule
    assert field in issue.message and hint in issue.message
    assert issue.places[0].key_path == ("failures", "cut", "weight_by")


def test_a_counted_family_names_each_set_in_address_order() -> None:
    model = build_model(
        {
            "network": {"nodes": {"site": {"count": 12}, "t": {}}},
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {"d": {"source": "site[1]", "destination": "t", "rate": 1}},
            "failures": {"cut": {"expand": {"vars": [{"k": list(range(1, 13))}]}, "nodes": "site[$k]"}},
            "questions": {"q": {"type": "placement", "demands": "d", "failures": ["cut"]}},
        }
    )
    names = [f"cut[{i}]" for i in range(1, 13)]
    records = model._failure_records  # pyright: ignore[reportPrivateUsage]
    assert model.failures.address(records.studies["questions"].targets_at(0)) == names
    request = ask(model, "q")
    assert [study.name for study in request.studies] == names
    cases = [study.cases for study in request.studies]
    assert all(case is not None for case in cases)
    assert [model.nodes.address(case.nodes.targets_at(1)) for case in cases if case is not None] == [
        [f"site[{i}]"] for i in range(1, 13)
    ]


def test_drawn_study_keeps_the_failure_mode_effect() -> None:
    model = build_model(
        {
            "network": {"nodes": {"a": {}, "b": {}}, "links": {"ab": {"ends": ["a", "b"], "capacity": 1}}},
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {"d": {"source": "a", "destination": "b", "rate": 1}},
            "failures": {
                "f": {"links": "ab"},
                "policy": {"modes": [{"weight": 1, "effect": "down", "failures": ["f"]}]},
            },
            "questions": {
                "q": {"type": "placement", "demands": "d", "failures": "policy", "iterations": 2, "seed": 3}
            },
        }
    )
    (study,) = ask(model, "q").studies
    assert study.kind == "drawn"
    assert study.cases.occurrences == (0, 2)
    (row,) = model.failures.rows(("policy",))
    assert model.failures.column("modes").value_at(int(row)) == (
        {"weight": 1, "effect": "down", "failures": ("f",)},
    )
