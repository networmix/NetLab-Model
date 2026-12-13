"""Python work follows written records and reports."""

import sys
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from types import FrameType
from typing import Any, cast

import numpy as np
import pytest
from _composition_inputs import compose_records

import netlab_model
from netlab_model import _dependencies, _facts, _order, build_model, select, write_model
from netlab_model._order import Access
from netlab_model._records import RecordValue, model_value_key


def work(operation: Callable[[], object]) -> int:
    assert netlab_model.__file__ is not None
    package = str(Path(netlab_model.__file__).parent) + "/"
    lines = 0

    def trace(frame: FrameType, event: str, _: object) -> Any:
        nonlocal lines
        if event == "call" and not frame.f_code.co_filename.startswith(package):
            return None
        if event == "line":
            lines += 1
        return trace

    old = sys.gettrace()
    sys.settrace(trace)
    try:
        operation()
    finally:
        sys.settrace(old)
    return lines


def demand_matrix(size: int) -> dict[str, object]:
    return {
        "network": {"nodes": {"a": {"count": size}, "b": {}}},
        "demands": {
            "d": {"count": size, "destination": "b", "rate": 1},
            "d[$i]": {"source": "a[$i]"},
        },
        "questions": {"q": {"type": "placement", "demands": "d"}},
    }


def test_no_pairwise_python_scan_when_demands_only_share_one_end() -> None:
    small, large = (demand_matrix(size) for size in (12, 72))
    assert len(build_model(small).demands) < len(build_model(large).demands)
    counts = [work(lambda: build_model(document)) for document in (small, large)]
    assert counts[1] <= counts[0] + 500, counts


def test_exact_select_and_late_wire_lookup_keep_fixed_python_work() -> None:
    wanted = 2**90 + 1

    def checks(size: int) -> tuple[int, int]:
        model = build_model(
            {
                "network": {
                    "nodes": {"a": {}, "b": {"count": size}},
                    "links": {
                        "w": {"ends": ["a", "b"], "capacity": wanted},
                    },
                }
            }
        )
        query = {"links": "w", "match": {"capacity": wanted}}
        wrong = {"links": "w", "match": {"capacity": float(wanted)}}
        assert len(select(model, query).rows) == size
        assert len(select(model, wrong).rows) == 0
        wire = [("w", f"b[{size}]", "a")]
        assert model.links.link_rows(wire).tolist() == [size - 1]
        return work(lambda: select(model, query)), work(lambda: model.links.link_rows(wire))

    small, large = checks(16), checks(512)
    assert all(b <= a + 400 for a, b in zip(small, large, strict=True)), (small, large)


def test_duplicate_expansion_and_writer_dont_visit_emitted_members() -> None:
    def declared(count: int) -> dict[str, object]:
        return {"physical": {"rail": {"count": count, "expand": {"vars": [{"s": ["r", "b"]}]}}}}

    counts: list[tuple[int, int]] = []
    for count in (16, 512):
        doc = declared(count)
        model = compose_records(doc, doc)
        assert len(model.physical) == 2 * count
        assert "expand:" in write_model(model)
        counts.append((work(lambda: compose_records(doc, doc)), work(lambda: write_model(model))))
    assert all(b <= a + 500 for a, b in zip(*counts, strict=True)), counts


def test_segment_resolution_does_not_scan_group_collections() -> None:
    def records(size: int) -> dict[str, object]:
        return {
            "physical": {
                "A": {},
                "Z": {},
                "root": {"ends": ["A", "Z"]},
                **{
                    f"p{i}": {
                        "ends": ["A", "Z"],
                        "physical": {
                            "fibre": {"segments": ["/root"]},
                            "trace": {"segments": ["fibre"]},
                        },
                    }
                    for i in range(size)
                },
            }
        }

    small, large = records(20), records(40)
    model = build_model(large)
    segments = model.physical.relation("segments")
    assert len(segments.targets) == 80
    for i in range(40):
        (row,) = model.physical.rows([f"p{i}/trace"])
        assert model.physical.address(segments.targets_at(int(row))) == [f"p{i}/fibre"]
    assert work(lambda: build_model(large)) <= 2.25 * work(lambda: build_model(small))


def _order_work(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Count the edges of each order graph and the reads of each step's read set that is spelled out."""
    work = {"edges": 0, "reads": 0}
    components, flat = _order.strong_components, _order.Expansions.flat

    def edges(after: Sequence[Sequence[int]], before: Sequence[Sequence[int]]) -> Iterator[set[int]]:
        work["edges"] += sum(map(len, before))
        return components(after, before)

    def reads(expansions: _order.Expansions, reader: _order.Reads) -> set[Access]:
        found = flat(expansions, reader)
        work["reads"] += len(found)
        return found

    monkeypatch.setattr(_order, "strong_components", edges)
    monkeypatch.setattr(_order.Expansions, "flat", reads)
    return work


def _copied_cells(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Count the cells copied from the working arrays and pools while map statements are merged."""
    copied = [0]

    class Cells(np.ndarray[Any, np.dtype[Any]]):
        def __array_finalize__(self, source: object) -> None:
            if source is not None and self.base is None:
                copied[0] += self.size

    class Slots(list[Any]):
        def __iter__(self) -> Iterator[Any]:
            copied[0] += len(self)
            return super().__iter__()

        def copy(self) -> list[Any]:
            copied[0] += len(self)
            return super().copy()

    def counted(write: Callable[..., None]) -> Callable[..., None]:
        def run(working: object, *statement: object) -> None:
            for name, held in list(vars(working).items()):
                if type(held) is np.ndarray:
                    setattr(working, name, held.view(Cells))
                elif type(held) is list:
                    setattr(working, name, Slots(cast(list[Any], held)))
            write(working, *statement)

        return run

    monkeypatch.setattr(_facts._ComposedValues, "write", counted(_facts._ComposedValues.write))  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(_facts._PlaceSets, "add", counted(_facts._PlaceSets.add))  # pyright: ignore[reportPrivateUsage]
    return copied


@pytest.mark.parametrize("size", (16, 64))
def test_ports_under_one_route_share_the_reads_of_its_segments(
    size: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    physical: dict[str, object] = {"a": {}, "b": {}}
    physical.update((f"j{i}", {}) for i in range(size + 1))
    physical.update((f"s{i}", {"ends": [f"j{i}", f"j{i + 1}"], "length": 1}) for i in range(size))
    physical["first"] = {"ends": ["a", "j0"], "length": 1}
    physical["last"] = {"ends": [f"j{size}", "b"], "length": 1}
    physical["route"] = {
        "ends": ["a", "b"],
        "segments": ["first", *(f"s{i}" for i in range(size)), "last"],
        "physical": {f"port{k}": {"ends": ["/a", "/b"]} for k in range(size)},
    }
    built = 0

    def count(*parts: Any, **named: Any) -> Access:
        nonlocal built
        built += 1
        return Access(*parts, **named)

    monkeypatch.setattr(_dependencies, "Access", count)
    order = _order_work(monkeypatch)
    model = build_model(
        {
            "physical": physical,
            "network": {"nodes": {"n": {}}},
            "rules": [{"nodes": "n", "set": {"attrs.seen": True}}],
        }
    )
    # Each port reads the ends of its route, and those read every segment: one expansion serves all ports.
    assert 0 < built <= 24 * (size + size)
    assert 0 < order["edges"] <= 24 * (size + size)
    # Only a step that selects, and the test for ends that wait for nodes, spell a step's reads out.
    assert order["reads"] <= size + size
    ports = model.physical.rows([f"route/port{k}" for k in range(size)])
    assert model.physical.effective("ends").value.decode(ports) == [("a", "b")] * size
    assert model.physical.effective("length").value.decode(model.physical.rows(["route"])) == [size + 2]


@pytest.mark.parametrize("size", (32, 128))
def test_map_rules_on_separate_links_key_each_value_once(size: int, monkeypatch: pytest.MonkeyPatch) -> None:
    names = [f"l{i:04d}" for i in range(size)]
    keyed = 0

    def count(value: RecordValue) -> object:
        nonlocal keyed
        keyed += 1
        return model_value_key(value)

    monkeypatch.setattr(_facts, "model_value_key", count)
    copied = _copied_cells(monkeypatch)
    model = build_model(
        {
            "components": {"optic": {}},
            "network": {
                "nodes": {"a": {}, "b": {}},
                "links": {name: {"ends": ["a", "b"], "capacity": 1} for name in names},
            },
            "rules": [
                {"links": name, "set": {"hardware": {"a": {"component": "optic", "count": i + 1}}}}
                for i, name in enumerate(names)
            ],
        }
    )
    assert 0 < keyed <= 2 * size
    # The column is copied once for the level, not once for each rule.
    assert 0 < copied[0] <= 8 * size
    assert model.links.column("hardware.a.count").decode(model.links.rows(names)) == list(range(1, size + 1))


@pytest.mark.parametrize("size", (64, 128))
def test_rules_with_one_shared_condition_share_its_writers(
    size: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = [f"n{i:04d}" for i in range(size)]
    order = _order_work(monkeypatch)
    model = build_model(
        {
            "physical": {"p": {}},
            "network": {"nodes": {name: {"attrs.id": i, "location": "p"} for i, name in enumerate(names)}},
            "rules": [
                {"nodes": "*", "match": {"location": "p", "attrs.id": i}, "set": {"attrs.ok": True}}
                for i in range(size)
            ],
        }
    )
    # Every rule reads the location of every node; the nodes' locations are written by one step each.
    assert 0 < order["edges"] <= 24 * size
    assert model.nodes.column("attrs.ok").decode(model.nodes.rows(names)) == [True] * size
