"""Effective fields obey the receiving record's written rules."""

import pytest

from netlab_model import Place, Refused, build_model


@pytest.mark.parametrize(
    ("field", "bad", "rule"),
    [
        ("capacity", -5, "range"),
        ("capacity", "wide", "type"),
        ("capacity", True, "type"),
        ("capacity", [1, 2], "type"),
        ("metric", 1.5, "range"),
    ],
)
def test_link_parameter_is_checked_like_a_direct_field(field: str, bad: object, rule: str) -> None:
    provider: dict[str, object] = {
        "network": {
            "nodes": {
                "site": {"blueprint": "B", "params": {f"line.{field}": bad}},
            },
        },
        "blueprints": {
            "B": {
                "nodes": {"a": {}, "b": {}},
                "links": {"line": {"ends": ["a", "b"]}},
                "params": {f"line.{field}": 5},
            },
        },
    }
    with pytest.raises(Refused) as error:
        build_model(provider)
    (failure,) = error.value.refusals
    assert failure.rule == rule
    assert failure.places == (
        Place("<records#1>", key_path=("network", "nodes", "site", "params", f"line.{field}")),
    )


def test_an_unknown_parameter_field_is_refused_at_the_parameter() -> None:
    with pytest.raises(Refused, match="'line.extra_field' names no field in the blueprint") as error:
        build_model(
            {
                "blueprints": {
                    "B": {
                        "nodes": {"a": {}, "b": {}},
                        "links": {"line": {"ends": ["a", "b"]}},
                        "params": {"line.extra_field": False},
                    }
                },
                "network": {"nodes": {"site": {"blueprint": "B"}}},
            }
        )
    (failure,) = error.value.refusals
    assert failure.rule == "unknown-key"
    assert failure.places == (
        Place("<records#1>", key_path=("blueprints", "B", "params", "line.extra_field")),
    )


def test_an_unknown_blueprint_field_keeps_its_blueprint_place() -> None:
    with pytest.raises(Refused, match="'circuits' names no field in the blueprint") as error:
        build_model({"blueprints": {"Template": {"circuits": {"via": "p"}}}})
    (failure,) = error.value.refusals
    assert failure.rule == "unknown-key"
    assert failure.places == (Place("<records#1>", key_path=("blueprints", "Template", "circuits")),)


def test_required_capacity_can_be_filled_by_instance_or_default() -> None:
    def document(params: dict[str, object], instance: dict[str, object]) -> dict[str, object]:
        return {
            "blueprints": {
                "B": {
                    "nodes": {"a": {}, "b": {}},
                    "links": {"w": {"ends": ["a", "b"], "capacity": "required"}},
                    **params,
                },
            },
            "network": {"nodes": {"site": {"blueprint": "B", **instance}}},
        }

    assert build_model(document({"params": {"w.capacity": 5}}, {})).links.column("capacity").decode([0]) == [
        5
    ]
    assert build_model(document({}, {"links": {"w": {"capacity": 8}}})).links.column("capacity").decode(
        [0]
    ) == [8]
    with pytest.raises(Refused) as error:
        build_model(document({}, {}))
    assert error.value.refusals[0].rule == "presence"


def test_unfilled_count_is_refused_before_constructing_expansion() -> None:
    common = {
        "blueprints": {
            "B": {
                "nodes": {
                    "leaf": {"count": "required", "expand": {"vars": [{"side": ["left", "right"]}]}},
                }
            }
        },
        "network": {"nodes": {"site": {"blueprint": "B"}}},
    }
    with pytest.raises(Refused) as error:
        build_model(common)
    (failure,) = error.value.refusals
    assert failure.rule == "presence"
    assert failure.places[0].key_path == ("network", "nodes", "site")


@pytest.mark.parametrize(
    ("data", "rule", "path"),
    [
        ({"network": {"physical": {"site": {}}}}, "invalid-holder", ("network", "physical")),
        ({"routing": {"igp": {"metric": 1}}}, "unknown-key", ("routing",)),
        ({"failures": {"f": {"path": "^a", "any": 1}}}, "unknown-key", ("failures", "f", "path")),
    ],
)
def test_unsupported_containers_and_selection_paths_are_refused(
    data: dict[str, object],
    rule: str,
    path: tuple[str, ...],
) -> None:
    assert build_model(
        {"network": {"nodes": {"a": {}}}, "failures": {"f": {"nodes": "a", "any": 1}}}
    ).failures.relation("nodes").targets.tolist() == [0]
    with pytest.raises(Refused) as error:
        build_model(data)
    (failure,) = error.value.refusals
    assert failure.rule == rule
    assert failure.places == (Place("<records#1>", key_path=path),)
