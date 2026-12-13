"""Routing pairs and routers agree across declaration and selection routes."""

from pathlib import Path

import pytest
import yaml

from netlab_model import Absent, Model, Refused, State, build_model, read_model, select


def _assert_wire(
    model: Model,
    member: str,
    a: str,
    b: str,
    reason: str | Absent,
    pair: tuple[str | Absent, str | Absent],
    owners: tuple[str, ...],
    names_a: tuple[str, ...],
    names_b: tuple[str, ...],
) -> None:
    rows = model.links.link_rows([(member, a, b)])
    assert len(rows) == 1
    row = int(rows[0])
    for field, expected in zip(("pair_a", "pair_b", "pair_reason"), (*pair, reason), strict=True):
        assert model.links.column(field).decode(rows) == [expected]
    for field, expected_targets in zip(
        ("pair_owners", "pair_names_a", "pair_names_b"), (owners, names_a, names_b), strict=True
    ):
        relation = model.links.relation(field)
        assert model.domains.address(relation.targets_at(row)) == list(expected_targets)
        assert relation.state[row] == (State.STATED if expected_targets else State.ABSENT)


@pytest.mark.parametrize("count", [1, 3])
@pytest.mark.parametrize("by_rule", [False, True])
@pytest.mark.parametrize("by_holder", [False, True])
@pytest.mark.parametrize("facet_leaf", [False, True])
def test_routing_outputs_across_membership_routes(
    count: int, by_rule: bool, by_holder: bool, facet_leaf: bool
) -> None:
    left = [f"S/a[{j}]" for j in range(1, count + 1)]
    right = [f"Z/q[{j}]" for j in range(1, count + 1)]
    members: dict[str, dict[str, object]] = {
        "east": {
            "nodes": ["S"] if by_holder else [*left, "S/b"],
            "links": ["shared"] if by_holder else ["S/up", "shared"],
        },
        "west": {"nodes": ["Z"] if by_holder else right, "links": ["shared"]},
    }
    facet: dict[str, object] = {"drain.hard": "exclude"} if facet_leaf else {"transit": False}
    records: dict[str, object] = {
        "network": {
            "nodes": {
                "S": {
                    "nodes": {"a": {"count": count}, "b": {}},
                    "links": {
                        "up": {
                            "expand": {"vars": [{"i": list(range(1, (count) + 1))}]},
                            "ends": ["a[$i]", "b"],
                            "capacity": 10,
                        }
                    },
                },
                "Z": {"nodes": {"q": {"count": count}}},
                "u": {},
                "v": {},
            },
            "links": {
                "shared": {"ends": ["v", "u"], "capacity": 10},
                "cross": {
                    "expand": {"vars": [{"i": list(range(1, (count) + 1))}]},
                    "ends": ["Z/q[$i]", "S/a[$i]"],
                    "capacity": 10,
                },
                "unresolved": {"ends": ["u", "Z/q[1]"], "capacity": 10},
            },
        },
        "domains": {name: {} if by_rule else {**roster, **facet} for name, roster in members.items()},
        "rules": [{"domains": name, "set": {**roster, **facet}} for name, roster in members.items()]
        if by_rule
        else [],
    }
    model = build_model(records)
    routers = model.domains.relation("routers")
    for name, expected in (("east", [*left, "S/b", "u", "v"]), ("west", [*right, "u", "v"])):
        row = int(model.domains.rows([name])[0])
        assert routers.state[row] == State.STATED
        assert model.nodes.address(routers.targets_at(row)) == expected

    for j, (a, b) in enumerate(zip(left, right, strict=True), 1):
        _assert_wire(
            model, f"S/up[{j}]", a, "S/b", "member-link", ("east", "east"), ("east",), ("east",), ("east",)
        )
        _assert_wire(model, f"cross[{j}]", a, b, "named-ends", ("east", "west"), (), ("east",), ("west",))
    _assert_wire(
        model, "shared", "u", "v", "several-member-links", (Absent(), Absent()), ("east", "west"), (), ()
    )
    _assert_wire(model, "unresolved", "Z/q[1]", "u", "unresolved-end", ("west", Absent()), (), ("west",), ())


def test_a_holding_link_row_has_no_pair_or_names() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {"a": {}, "b": {}},
                "links": {"L": {"ends": ["a", "b"], "links": {"w": {"capacity": 10}}}},
            },
            "domains": {
                "east": {
                    "transit": False,
                    "forwarding": {"routing": "shortest_paths"},
                    "links": ["L"],
                    "nodes": ["a", "b"],
                }
            },
        }
    )
    _assert_wire(model, "L", "a", "b", Absent(), (Absent(), Absent()), (), (), ())
    _assert_wire(model, "L/w", "a", "b", "member-link", ("east", "east"), ("east",), ("east",), ("east",))


@pytest.mark.parametrize(
    ("kind", "name"),
    [
        ("domains", "routers"),
        *(
            ("links", name)
            for name in ("pair_a", "pair_b", "pair_reason", "pair_owners", "pair_names_a", "pair_names_b")
        ),
    ],
)
def test_routing_results_are_not_selectable_fields(kind: str, name: str) -> None:
    model = build_model(
        {
            "network": {"nodes": {"a": {}, "b": {}}, "links": {"ab": {"ends": ["a", "b"], "capacity": 10}}},
            "domains": {
                "east": {"transit": False, "forwarding": {"routing": "shortest_paths"}, "links": ["ab"]}
            },
        }
    )
    with pytest.raises(Refused) as wrong:
        select(model, {kind: "**", "match": {name: {"exists": True}}})
    assert [issue.rule for issue in wrong.value.refusals] == ["invalid-condition"]


@pytest.mark.parametrize("route", ["file", "producer"])
@pytest.mark.parametrize("by_rule", [False, True])
@pytest.mark.parametrize(("inside", "bad_sum"), [(False, False), (True, False), (False, True), (True, True)])
def test_capacity_refusal_precedes_routing_inside_check(
    tmp_path: Path, route: str, by_rule: bool, inside: bool, bad_sum: bool
) -> None:
    small = ["a"] if inside else ["c"]
    declarations: dict[str, object] = {
        "network": {
            "nodes": {name: {} for name in ("a", "b", "c", "d")},
            "links": {
                "bundle": {
                    "ends": ["c", "d"],
                    **({"capacity": 1} if bad_sum else {}),
                    "links": {"fibre": {"capacity": 2}},
                }
            },
        },
        "domains": {
            "large": {"transit": False, "forwarding": {"routing": "shortest_paths"}, "nodes": ["a", "b"]},
            "small": {"transit": False} if by_rule else {"transit": False, "nodes": small},
        },
        "rules": [{"domains": "small", "set": {"nodes": small}}] if by_rule else [],
    }
    path = tmp_path / "model.yaml"
    path.write_text(yaml.safe_dump(declarations, sort_keys=False), encoding="utf-8")

    def load() -> Model:
        return read_model(path) if route == "file" else build_model(declarations)

    if not inside and not bad_sum:
        model = load()
        assert len(model.domains.relation("routers").targets) == 3
        return

    with pytest.raises(Refused) as wrong:
        load()
    observed = {issue.rule: issue for issue in wrong.value.refusals}
    expected = {"rule-refused"} if bad_sum else {"routing-domain-inside"}
    assert set(observed) == expected
    assert len(wrong.value.refusals) == 1
    if not bad_sum:
        issue = observed["routing-domain-inside"]
        assert issue.elements == ("small", "large")
        assert {place.key_path for place in issue.places} == {("domains", "small"), ("domains", "large")}
    if bad_sum:
        issue = observed["rule-refused"]
        assert {place.key_path for place in issue.places} == {
            ("network", "links", "bundle", "capacity"),
        }


def test_capacity_refusal_precedes_containment_cycle() -> None:
    document: dict[str, object] = {
        "network": {
            "nodes": {name: {} for name in ("a", "b", "c", "d")},
            "links": {"bundle": {"ends": ["c", "d"], "capacity": 1, "links": {"fibre": {"capacity": 2}}}},
        },
        "domains": {
            "large": {
                "transit": False,
                "forwarding": {"routing": "shortest_paths"},
                "nodes": ["a", "b"],
                "domains": ["small"],
            },
            "small": {
                "transit": False,
                "forwarding": {"routing": "shortest_paths"},
                "nodes": ["a"],
                "domains": ["large"],
            },
        },
    }
    with pytest.raises(Refused) as wrong:
        build_model(document)
    assert [issue.rule for issue in wrong.value.refusals] == ["rule-refused"]
