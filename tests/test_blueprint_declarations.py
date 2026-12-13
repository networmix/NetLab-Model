"""Regressions in composed blueprint declarations and family-wide writes."""

from dataclasses import replace
from typing import cast

import numpy as np
import pytest
import yaml
from numpy.typing import NDArray

from netlab_model import _facts, _identity, build_model
from netlab_model._columns import Ints, PlaceIndex, ValueColumn
from netlab_model._members import Coordinate, CoordinateKey, coordinate_key
from netlab_model._records import RecordValue


def document(text: str) -> dict[str, object]:
    return cast(dict[str, object], yaml.safe_load(text))


@pytest.mark.parametrize("overlay", ["params: {port.count: 2}", "blueprint: Site"])
def test_blueprint_plans_grouped_children_in_each_member_partition(overlay: str) -> None:
    model = build_model(
        document(f"""
blueprints:
  Site:
    params: {{port.count: 1}}
    nodes:
      port: {{count: required}}
      seed: {{attrs.zone: red}}
      rack: {{expand: {{vars: [{{r: {{nodes: seed, group_by: attrs.zone}}}}]}}}}
network: {{nodes: {{site: {{count: 2, blueprint: Site}}, 'site[2]': {{{overlay}}}}}}}
rules: [{{nodes: site, set: {{attrs.owner: ops}}}}]
""")
    )
    addresses = list(model.nodes.addresses)
    assert [name for name in addresses if "/rack[" in name] == ["site[1]/rack[red]", "site[2]/rack[red]"]
    assert ("site[2]/port[2]" in addresses) == overlay.startswith("params")


def test_keyed_blueprint_keeps_reads_through_the_instances_location() -> None:
    model = build_model(
        document("""
physical: {room: {}}
blueprints:
  Site: {location: room, params: {port.count: 1}, nodes: {port: {count: required}}}
network: {nodes: {site: {count: 2, blueprint: Site}, 'site[2]': {params: {port.count: 2}}}}
rules:
  - {nodes: site, match: {location.attrs.zone: west}, set: {attrs.selected: true}}
  - {physical: room, set: {attrs.zone: west}}
""")
    )
    assert model.nodes.column("attrs.selected").decode(model.nodes.rows(["site"])) == [True, True]


def test_grouped_column_keeps_absolute_address_in_a_nested_instance() -> None:
    model = build_model(
        document("""
blueprints: {Rack: {expand: {vars: [{z: {nodes: /seed, group_by: attrs.site}}]}}}
network:
  nodes:
    seed: {attrs.site: root}
    site: {nodes: {seed: {attrs.site: local}, rack: {blueprint: Rack}}}
rules: [{nodes: /seed, set: {attrs.source: stable}}]
""")
    )
    assert [name for name in model.nodes.addresses if "rack[" in name] == ["site/rack[root]"]


def test_one_tag_does_linear_work_on_distinct_old_tag_maps(monkeypatch: pytest.MonkeyPatch) -> None:
    comparisons = 0
    size = 128
    write = _facts._map_leaf  # pyright: ignore[reportPrivateUsage]

    class CountedCodes(np.ndarray[tuple[int, ...], np.dtype[np.int32]]):
        def __eq__(self, other: object) -> NDArray[np.bool_]:  # pyright: ignore[reportIncompatibleMethodOverride]
            nonlocal comparisons
            comparisons += len(self)
            return cast(NDArray[np.bool_], super().__eq__(other))  # pyright: ignore[reportUnknownMemberType]

    def count(
        column: ValueColumn,
        path: tuple[str, ...],
        rows: Ints,
        raw: RecordValue,
        site: int,
        places: PlaceIndex,
    ) -> ValueColumn:
        return write(replace(column, codes=column.codes.view(CountedCodes)), path, rows, raw, site, places)

    monkeypatch.setattr(_facts, "_map_leaf", count)
    assets = [f"p{i:05d}" for i in range(size)]
    model = build_model(
        {
            "network": {"nodes": {"sw": {"expand": {"vars": [{"v": assets}]}, "attrs.asset": "$v"}}},
            "rules": [{"nodes": "sw", "set": {"attrs.owner": "ops"}}],
        }
    )
    assert 0 < comparisons <= 3 * size
    assert model.nodes.column("attrs.owner").decode(range(size)) == ["ops"] * size
    assert model.nodes.column("attrs.asset").decode(range(size)) == assets


def test_rebuild_indexes_the_new_table_once_for_all_prior_selections(monkeypatch: pytest.MonkeyPatch) -> None:
    keys = 0
    size = 64

    def count(value: Coordinate) -> CoordinateKey:
        nonlocal keys
        keys += 1
        return coordinate_key(value)

    monkeypatch.setattr(_identity, "coordinate_key", count)
    tags = [f"p{i:04d}" for i in range(1, size + 1)]
    nodes = {
        "leaf": {"count": size},
        "agg": {"expand": {"vars": [{"p": {"nodes": "leaf", "group_by": "attrs.pod"}}]}},
    }
    rules = [{"nodes": f"leaf[{i}]", "set": {"attrs.pod": tag}} for i, tag in enumerate(tags, 1)]
    model = build_model({"network": {"nodes": nodes}, "rules": rules})
    assert keys <= 2 * size
    assert list(model.nodes.addresses[:size]) == [f"agg[{tag}]" for tag in tags]
    assert model.nodes.column("attrs.pod").decode(model.nodes.rows(["leaf"])) == tags
