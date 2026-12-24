"""Check work bounds and agreement for member-specific values."""

import pytest

from netlab_model import (
    _blueprints,
    _composition,
    _members,
    _order,
    _patterns,
    build_model,
)
from netlab_model._columns import Ints
from netlab_model._patterns import Pattern
from netlab_model._records import Entry, StepIndex, fields


@pytest.mark.parametrize("size", (16, 64))
def test_locally_grouped_children_match_holder_keys_once(size: int, monkeypatch: pytest.MonkeyPatch) -> None:
    rack = {"expand": {"vars": [{"r": {"nodes": "seed", "group_by": "attrs.zone"}}]}}
    holders: dict[str, object] = {"site": {"count": size, "blueprint": "Site"}}
    expected: list[str] = []
    for index in range(1, size + 1):
        holder, zone = f"site[{index}]", f"z{index % 3}"
        holders[holder] = {"nodes": {"seed": {"attrs.zone": zone}}}
        expected.append(f"{holder}/rack[{zone}]")
    calls = 0
    overlaps = 0
    index_rows = _members.index_rows
    match = _order.overlaps

    def count(space: _members.MemberSpace, index: StepIndex, entry: Entry, *, binding: bool = False) -> Ints:
        nonlocal calls
        calls += 1
        return index_rows(space, index, entry, binding=binding)

    def intersect(left: Pattern, right: Pattern) -> bool:
        nonlocal overlaps
        overlaps += 1
        return match(left, right)

    monkeypatch.setattr(_members, "index_rows", count)
    monkeypatch.setattr(_order, "overlaps", intersect)
    model = build_model(
        {
            "blueprints": {"Site": {"nodes": {"seed": {}, "rack": rack}}},
            "network": {"nodes": holders},
            "rules": [{"nodes": "site", "set": {"attrs.owner": "ops"}}],
        }
    )
    assert calls <= 2 * size
    assert overlaps <= 2 * size
    assert [address for address in model.nodes.addresses if "/rack[" in address] == expected
    assert model.nodes.column("attrs.owner").decode(model.nodes.rows(["site"])) == ["ops"] * size


@pytest.mark.parametrize("size", (16, 64))
def test_independent_groups_share_collection_edits(size: int, monkeypatch: pytest.MonkeyPatch) -> None:
    nodes: dict[str, object] = {"inventory": {"count": size, "attrs.zone": "eu"}}
    addresses: list[str] = []
    for index in range(1, size + 1):
        name = f"site{index:03d}"
        nodes[name] = {
            "expand": {"vars": [{"r": {"nodes": f"inventory[{index}]", "group_by": "attrs.zone"}}]}
        }
        nodes[f"{name}[eu]"] = {"attrs.serial": index}
        addresses.append(f"{name}[eu]")

    copied = comparisons = 0
    overlaps = _order.overlaps

    class Counted(dict[str, Entry]):
        def copy(self) -> dict[str, Entry]:
            nonlocal copied
            copied += len(self)
            return super().copy()

    def count_fields(entry: Entry, label: str) -> dict[str, Entry]:
        body = fields(entry, label)
        return Counted(body) if label == "declarations" else body

    def intersect(left: Pattern, right: Pattern) -> bool:
        nonlocal comparisons
        comparisons += 1
        return overlaps(left, right)

    monkeypatch.setattr(_composition, "fields", count_fields)
    monkeypatch.setattr(_order, "overlaps", intersect)
    model = build_model({"network": {"nodes": nodes}})
    assert comparisons <= 2 * size
    assert 0 < copied <= 5 * size + 24
    assert list(model.nodes.addresses[size:]) == addresses
    assert model.nodes.column("attrs.serial").decode(range(size, size * 2)) == list(range(1, size + 1))


@pytest.mark.parametrize("size", (16, 64))
def test_partial_keys_index_member_axes_once(size: int, monkeypatch: pytest.MonkeyPatch) -> None:
    names = [f"site{i:03d}" for i in range(size)]
    roles = ["blue", "red"]
    nodes = {
        "unit": {"expand": {"vars": [{"site": names}, {"role": roles}]}},
        **{f"unit[{site}][*]": {"attrs.serial": i} for i, site in enumerate(names)},
    }
    visited = encoded = indexed = 0
    coordinate_key = _patterns.coordinate_key
    rows_in_axis = _members.MemberSpace.rows_in_axis
    rank_column = _members.Axis.rank_column

    def visit(space: _members.MemberSpace, at: int, left: int, right: int) -> Ints:
        nonlocal visited
        rows = rows_in_axis(space, at, left, right)
        visited += len(rows)
        return rows

    def encode(value: _members.Coordinate) -> _members.CoordinateKey:
        nonlocal encoded
        encoded += 1
        return coordinate_key(value)

    def ranks(axis: _members.Axis) -> Ints:
        nonlocal indexed
        indexed += len(axis.codes)
        return rank_column(axis)

    monkeypatch.setattr(_members.MemberSpace, "rows_in_axis", visit)
    monkeypatch.setattr(_patterns, "coordinate_key", encode)
    monkeypatch.setattr(_members.Axis, "rank_column", ranks)
    model = build_model(
        {"network": {"nodes": nodes}, "rules": [{"nodes": "unit", "set": {"attrs.owner": "ops"}}]}
    )
    # Each key visits its own members, one per role, and no key walks an axis again.
    assert visited == 2 * size
    assert encoded + indexed <= 6 * size
    assert list(model.nodes.addresses) == [f"unit[{site}][{role}]" for site in names for role in roles]
    assert model.nodes.column("attrs.serial").decode(range(2 * size)) == [
        i for i in range(size) for _ in roles
    ]
    assert model.nodes.column("attrs.owner").decode(range(2 * size)) == ["ops"] * (2 * size)


@pytest.mark.parametrize("size", (16, 64))
def test_shape_parameter_validation_does_not_repeat_per_member(
    size: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = [f"dev{i:03d}" for i in range(size)]
    shape = {"vars": [{"v": names}]}
    nodes = {
        "device": {"blueprint": "B"},
        **{f"device[{name}]": {"attrs.asset": i} for i, name in enumerate(names)},
    }
    checked = 0
    check_expansion = _blueprints.check_expansion

    def count(entry: Entry, *, count: Entry | None, root: bool = False) -> None:
        nonlocal checked
        coordinates = fields(entry, "expand")["vars"]
        values = fields(coordinates, "coordinates")["v"].value
        assert isinstance(values, tuple)
        checked += len(values)
        check_expansion(entry, count=count, root=root)

    monkeypatch.setattr(_blueprints, "check_expansion", count)
    model = build_model({"blueprints": {"B": {"params": {"expand": shape}}}, "network": {"nodes": nodes}})
    assert checked == 2 * size
    assert list(model.nodes.addresses) == [f"device[{name}]" for name in names]
    assert model.nodes.column("attrs.asset").decode(range(size)) == list(range(size))
