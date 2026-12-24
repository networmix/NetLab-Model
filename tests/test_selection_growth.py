"""Structural growth checks for large groups of written selections and overlays."""

import sys
from collections.abc import Callable
from pathlib import Path
from types import FrameType
from typing import Any

import pytest
import yaml

from netlab_model import build_model, read_model, select, write_model


def _work(
    operation: Callable[[], object], module: str | None = None, *, functions: set[str] | None = None
) -> int:
    count = 0

    def trace(frame: FrameType, event: str, _: object) -> Any:
        nonlocal count
        filename = frame.f_code.co_filename
        if event == "call":
            if "/netlab_model/" not in filename or module is not None and not filename.endswith(module):
                return None
            if functions is not None:
                owner: FrameType | None = frame
                while owner is not None and owner.f_code.co_name in {"<listcomp>", "<dictcomp>", "<genexpr>"}:
                    owner = owner.f_back
                if owner is None or owner.f_code.co_name not in functions:
                    return None
        if event == "line":
            count += 1
        return trace

    original = sys.gettrace()
    sys.settrace(trace)
    try:
        operation()
    finally:
        sys.settrace(original)
    return count


def _family(mode: str, width: int) -> tuple[dict[str, object], list[str], str]:
    if mode == "counted":
        return {"count": width}, [f"[{index + 1}]" for index in range(width)], "[$k]"
    names = [f"site-{index}" for index in range(width)]
    lanes = ["east"] * width if mode == "zip" else ["east", "west"]
    return (
        {"expand": {"mode": mode, "vars": [{"site": names}, {"lane": lanes}]}},
        [f"[{name}][east]" for name in names],
        "[$site][$lane]",
    )


@pytest.mark.parametrize("mode", ("counted", "zip", "cartesian"))
def test_keyed_member_and_lookup_work_scales_in_both_dimensions(mode: str) -> None:
    work: list[tuple[int, int, int, int]] = []
    for width, overlays in ((48, 12), (192, 48)):
        base, keys, binding = _family(mode, width)
        addresses = [f"p{key}" for key in keys[:overlays]]
        document = {
            "physical": {
                "p": base,
                "a": {},
                "b": {},
                "peer": {**base, "ends": ["a", "b"]},
                **{f"peer{key}": {"length": i + 1} for i, key in enumerate(keys[:overlays])},
                **{
                    name: {"segments": [f"peer{keys[i] if mode == 'counted' else binding}"]}
                    for i, name in enumerate(addresses)
                },
            }
        }
        model = build_model(document)
        table = model.physical
        rows = table.rows(addresses)
        assert table.effective("length").value.decode(rows) == list(range(1, overlays + 1))
        relation = table.relation("segments")
        assert [table.address(relation.targets_at(int(row))) for row in rows] == [
            [f"peer{key}"] for key in keys[:overlays]
        ]
        work.append(
            (
                _work(
                    lambda: build_model(document), functions={"rows_in_axis", "index_rows", "coordinate_key"}
                ),
                _work(lambda: build_model(document), functions={"fill_axis"}),
                _work(lambda: build_model(document), functions={"_coordinate_codes"}),
                _work(lambda: table.rows(addresses), "_address_resolution.py"),
            )
        )
    assert all(large <= 5 * small for small, large in zip(*work, strict=True)), (mode, work)


@pytest.mark.parametrize("mode", ("counted", "zip", "cartesian"))
def test_question_lookup_only_visits_selected_demand_groups(mode: str) -> None:
    work: list[int] = []
    for demands, questions in ((24, 12), (96, 48)):
        base, keys, _ = _family(mode, demands)
        question_names = [f"q-{i:02}" for i in range(questions)]
        model_document: dict[str, object] = {
            "network": {"nodes": {"a": {}, "b": {}}},
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {
                "d": {**base, "source": "a", "destination": "b", "rate": 1},
                **{f"d{key}": {"priority": i} for i, key in enumerate(keys)},
            },
            "questions": {
                name: {"type": "placement", "demands": f"d{key}"}
                for name, key in zip(question_names, keys[:questions], strict=True)
            },
        }
        model = build_model(model_document)
        relation = model.questions.relation("demands")
        assert [
            model.demands.address(relation.targets_at(int(row)))
            for row in model.questions.rows(question_names)
        ] == [[f"d{key}"] for key in keys[:questions]]
        work.append(_work(lambda: build_model(model_document), functions={"_selected_demands"}))
    assert work[1] <= 5 * work[0], (mode, work)


def test_explicit_axis_does_not_walk_a_counted_target() -> None:
    def load(count: int) -> object:
        model = build_model(
            {
                "network": {
                    "nodes": {"a": {"count": count}, "b": {}},
                    "links": {
                        "w": {"expand": {"vars": [{"k": [1]}]}, "ends": ["a[$k]", "b"], "capacity": 10},
                    },
                },
            }
        )
        assert model.links.identity(0) == "w[1] (a[1], b)"
        return model

    small, large = [_work(lambda: load(n), "_address_resolution.py") for n in (16, 512)]
    assert large <= 1.5 * small, (small, large)


def test_distinct_union_selection_work_scales_with_written_items() -> None:
    base: dict[str, object] = {"network": {"nodes": {"a": {"count": 100}}}}
    observations: list[tuple[int, int, int]] = []
    for n in (24, 48):
        doc = {**base, "domains": {"D": {"nodes": [f"a[{i}]" for i in range(1, n + 1)]}}}
        model = build_model(doc)
        assert len(model.domains.relation("nodes").targets) == n
        selector = {"nodes": [f"a[{i}]" for i in range(1, n + 1)]}
        assert len(select(model, selector).rows) == n
        observations.append(
            (
                _work(lambda: build_model(doc)),
                _work(lambda: select(model, selector)),
                _work(lambda: write_model(model)),
            )
        )
    assert all(b <= 2.5 * a for a, b in zip(*observations, strict=True)), observations


def test_healthy_request_does_not_visit_every_demand_in_python() -> None:
    from netlab_model import ask

    observations: list[int] = []
    for n in (16, 256):
        model = build_model(
            {
                "network": {
                    "nodes": {"a": {"count": n}, "b": {}},
                    "links": {"w": {"ends": ["a", "b"], "capacity": 1}},
                },
                "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
                "demands": {
                    "d": {
                        "expand": {"vars": [{"k": list(range(1, (n) + 1))}]},
                        "source": "a[$k]",
                        "destination": "b",
                        "rate": 1,
                    }
                },
                "questions": {"q": {"type": "placement", "demands": "d"}},
            }
        )
        assert len(ask(model, "q").demands.rows) == n
        observations.append(_work(lambda: ask(model, "q")))
    assert observations[1] <= 1.25 * observations[0], observations


def _larger_input(dimension: str, size: int) -> dict[str, object]:
    if dimension == "members":
        return {"physical": {"p": {"count": size}}}
    if dimension == "records":
        return {"physical": {f"p-{i}": {"length": i} for i in range(size)}}
    if dimension == "keyed":
        return {
            "physical": {
                "p": {"count": 80},
                **{f"p[{i}]": {"length": i} for i in range(1, size + 1)},
            }
        }
    if dimension == "selections":
        return {
            "network": {"nodes": {"a": {"count": 80}}},
            "domains": {"D": {"nodes": [f"a[{i}]" for i in range(1, size + 1)]}},
        }
    if dimension == "demands":
        # A counted family with repeated endpoints keeps its written size fixed.
        # Distinct keyed endpoints are measured in test_work_bounds.
        return {
            "network": {"nodes": {"a": {}, "b": {}}},
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {"d": {"count": size, "source": "a", "destination": "b", "rate": 1}},
            "questions": {"q": {"type": "placement", "demands": "d"}},
        }
    return {
        "physical": {
            "join": {"count": size + 1},
            "p": {"count": size},
            **{f"p[{i}]": {"ends": [f"join[{i}]", f"join[{i + 1}]"]} for i in range(1, size + 1)},
            "trace": {"segments": [f"p[{i}]" for i in range(1, size + 1)]},
        }
    }


@pytest.mark.parametrize("dimension", ("members", "records", "keyed", "selections", "demands", "references"))
def test_model_io_growth_by_dimension(dimension: str, tmp_path: Path) -> None:
    data: list[tuple[int, int, int]] = []
    for n in (8, 128) if dimension in {"members", "demands"} else (24, 48):
        document = _larger_input(dimension, n)
        model = build_model(document)
        path = tmp_path / f"{n}.yaml"
        path.write_text(yaml.safe_dump(document), encoding="utf-8")
        assert read_model(path) == model
        data.append(
            (
                _work(lambda: read_model(path)),
                _work(lambda: build_model(document)),
                _work(lambda: write_model(model)),
            )
        )
    limit = 1.25 if dimension in {"members", "demands"} else 2.5
    assert all(large <= limit * small for small, large in zip(*data, strict=True)), (dimension, data)


def test_typed_field_walk_visits_written_records_instead_of_their_members() -> None:
    measured: list[int] = []
    for width in (4, 1024):
        document: dict[str, object] = {
            "components": {"P": {}},
            "physical": {
                f"room-{i}": {"count": width, "length": i, "hardware": {"component": "P"}} for i in range(8)
            },
        }
        model = build_model(document)
        assert len(model.physical) == 8 * width
        assert model.physical.column("length").decode([0, width]) == [0, 1]
        measured.append(_work(lambda: build_model(document), functions={"_typed_value", "_check_scalar"}))
    assert measured[1] == measured[0], measured
