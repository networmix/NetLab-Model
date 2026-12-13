"""Structural regression coverage for loading populations from a few records."""

from __future__ import annotations

import sys
from pathlib import Path
from types import FrameType
from typing import TYPE_CHECKING

import netlab_model
from netlab_model import read_model

if TYPE_CHECKING:
    from _typeshed import TraceFunction

MEDIUM_FABRIC = """network:
  nodes:
    fab:
      nodes:
        spine: {count: 208}
        pod:
          count: 25
          nodes: {rack: {count: 396}, agg: {count: 4}}
          links:
            up: {count: 2, ends: [rack, agg], capacity: 100, attrs: {kind: edge}}
      links:
        fabric: {ends: [pod/agg, spine], capacity: 400}
demands:
  cross: {source: 'fab/pod[1]/rack[1]', destination: 'fab/pod[25]/agg[1]', rate: 1}
questions:
  fit: {type: placement, demands: cross}
"""


def test_read_fabric_scales_with_declarations(tmp_path: Path) -> None:
    """Increasing the population keeps interpreter work tied to the declarations."""
    path = tmp_path / "fabric.yaml"
    assert netlab_model.__file__ is not None
    package = str(Path(netlab_model.__file__).resolve().parent) + "/"
    lines = 0

    def trace(frame: FrameType, event: str, _arg: object) -> TraceFunction | None:
        nonlocal lines
        if event == "call" and not frame.f_code.co_filename.startswith(package):
            return None
        if event == "line":
            lines += 1
        return trace

    readings: list[tuple[int, int]] = []
    for pods in (5, 25):
        text = MEDIUM_FABRIC.replace("count: 25", f"count: {pods}").replace("pod[25]", f"pod[{pods}]")
        path.write_text(text, encoding="utf-8")
        lines = 0
        previous = sys.gettrace()
        sys.settrace(trace)
        try:
            model = read_model(path)
        finally:
            sys.settrace(previous)
        n = len(model.links)
        assert n == 4000 * pods
        assert len(model.nodes) == 209 + 401 * pods
        ends = [0, n - 1]
        assert model.links.address(ends) == ["fab/fabric", f"fab/pod[{pods}]/up[2]"]
        assert model.links.column("end_a").decode(ends) == ["fab/pod[1]/agg[1]", f"fab/pod[{pods}]/agg[4]"]
        assert model.links.column("end_b").decode(ends) == ["fab/spine[1]", f"fab/pod[{pods}]/rack[396]"]
        assert model.links.column("attrs.kind").decode([n - 1]) == ["edge"]
        readings.append((n, lines))
    assert readings[1][1] <= 1.10 * readings[0][1], f"Python lines for both fabric sizes: {readings}"


def test_generic_keyed_record_cost_is_independent_of_family_size(tmp_path: Path) -> None:
    path = tmp_path / "generic.yaml"
    assert netlab_model.__file__ is not None
    package = str(Path(netlab_model.__file__).resolve().parent) + "/"
    kinds = ("physical", "domains", "failures", "components", "results")
    counts: list[int] = []
    required = {"failures": ", nodes: leaf"}
    for count in (8, 10000):
        text = "network: {nodes: {leaf: {}}}\nquestions: {q: {type: placement}}\n" + "".join(
            f"{kind}:\n"
            f"  z: {{count: {count}{required.get(kind, '')}}}\n"
            "  'z[1]': {attrs.role: marked}\n"
            f"  a: {{expand: {{vars: [{{i: [x, y]}}]}}, count: {count}{required.get(kind, '')}}}\n"
            "  'a[y][1]': {attrs.role: marked}\n"
            for kind in kinds
        )
        path.write_text(text, encoding="utf-8")
        if not counts:
            read_model(path)  # Populate the schema caches before tracing either size.
        lines = 0

        def trace(frame: FrameType, event: str, _arg: object) -> TraceFunction | None:
            nonlocal lines
            if event == "call" and not frame.f_code.co_filename.startswith(package):
                return None
            if event == "line":
                lines += 1
            return trace

        previous = sys.gettrace()
        sys.settrace(trace)
        try:
            model = read_model(path)
        finally:
            sys.settrace(previous)
        counts.append(lines)
        for kind in kinds:
            table = model.tables()[kind]
            assert len(table) == 3 * count
            assert table.address([0, count, 2 * count, 3 * count - 1]) == [
                "a[x][1]",
                "a[y][1]",
                "z[1]",
                f"z[{count}]",
            ]
            assert table.column("attrs.role").decode([count, 2 * count]) == ["marked", "marked"]
    assert abs(counts[1] - counts[0]) <= 2000, f"Python line count grew with emitted members: {counts}"
