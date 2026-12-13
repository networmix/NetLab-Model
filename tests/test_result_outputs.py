"""Engine-independent reads of optional study outputs."""

from fractions import Fraction
from pathlib import Path
from typing import Any, SupportsIndex, cast

import numpy as np
import pytest
import yaml
from _answer_inputs import zero_deliveries

import netlab_model as n
from netlab_model import (
    CaseOutputs,
    DenseOutput,
    DenseReading,
    DirectedEdge,
    ForwardingFailure,
    MinCut,
    OutputRow,
    OutputUnavailable,
    Result,
    ResultStudy,
    ask,
    attach,
    build_model,
    question_dependencies,
    read_model,
)
from netlab_model._columns import immutable


@pytest.mark.parametrize("resolution", [0.125, 1])
def test_six_units_and_sixteen_lsp_are_handed_to_engine(tmp_path: Path, resolution: float) -> None:
    # Joint engine check: q=1/8 gives 16 tunnels of 3 quanta each and
    # delivers 6; q=1 yields insufficient_resolution and delivers zero.
    document: dict[str, Any] = {
        "units": {"resolution": resolution},
        "network": {
            "nodes": {"A": {}, "B": {}},
            "links": {
                "little": {"ends": ["A", "B"], "capacity": 2},
                "wide": {"ends": ["A", "B"], "capacity": 10},
            },
        },
        "domains": {
            "net": {
                "nodes": "**",
                "meshes": {
                    "m": {"demands": "d", "routing": "centralized_te", "count": 16, "prefer_headroom": True},
                },
            }
        },
        "demands": {"d": {"source": "A", "destination": "B", "rate": 6}},
        "questions": {"fit": {"type": "placement", "demands": "d"}},
    }
    path = tmp_path / "mesh.yaml"
    path.write_text(yaml.safe_dump(document))
    for model in (build_model(document), read_model(path)):
        request = ask(model, "fit")
        (forwarding,) = request.forwarding_models
        assert request.solver == "netgraph" and request.forwarding is None
        assert request.network.units.resolution == resolution
        assert request.network.capacity.from_a.ints.tolist() == [2, 10]
        assert request.network.capacity.from_b.ints.tolist() == [2, 10]
        assert request.demands.rate.ints.tolist() == [6]
        assert request.demands.forwarding == (0,)
        assert forwarding.routing == "centralized_te"
        assert forwarding.count == 16 and forwarding.options["prefer_headroom"] is True
        assert len(request.studies) == 1 and request.studies[0].cases.causes == ((),)
        (leaf,) = request.leaves
        assert (leaf.demand, leaf.expansion, leaf.source, leaf.destination) == (0, 0, (0,), (1,))


def test_typed_outputs_keep_their_coordinates_and_availability() -> None:
    head = n.TunnelHead(node=2)
    plan = n.TunnelPlan(
        tunnels_per_head=16,
        design_demand=48,
        design_by_head=((head, 48),),
        total_reserved_bandwidth=48,
        heads_with_capacity=(head,),
        insufficient_resolution=False,
        max_fractional_bandwidth_per_tunnel=Fraction(3),
        max_bandwidth_per_tunnel=3,
        planned_bandwidth_per_tunnel=3,
        total_planned_bandwidth=48,
        total_tunnel_cost=16,
        headroom_penalty=0,
        max_lossless_offer=48,
    )
    small_quantum = (OutputRow(0, 0, plan),)
    tunnels = tuple(n.TunnelFlow(i, head, "up", 3, 3, 0) for i in range(16))
    sources = (n.TunnelSource(head, 48, 48, 48, 0, 0),)
    drops = ((DirectedEdge(5, 2), 7),)
    failure = ForwardingFailure("fault", "source installation failed", in_source=True)
    outputs = CaseOutputs(
        3,
        plan={0: small_quantum},
        by_tunnel={0: (OutputRow(0, 0, tunnels),)},
        by_source={0: (OutputRow(0, 0, sources),)},
        drops_by_edge={0: (OutputRow(1, 0, drops),)},
        failures={2: failure},
    )
    assert outputs.read("plan", 0) == small_quantum
    assert outputs.read("by_tunnel", 0) == (OutputRow(0, 0, tunnels),)
    assert outputs.read("by_source", 0) == (OutputRow(0, 0, sources),)
    assert outputs.read("drops_by_edge", 0) == (OutputRow(1, 0, drops),)
    for name in ("plan", "by_tunnel", "by_source", "drops_by_edge"):
        assert outputs.read(name, 1) is None
        assert outputs.read(name, 2) == failure
        assert CaseOutputs(3, failures={2: failure}).read(name, 2) is None
    for retired in ("details", "tunnel_plans"):
        with pytest.raises(ValueError, match=f"no output {retired!r}"):
            outputs.read(retired, 0)


def test_immutable_snapshots_a_read_only_view_of_writable_data() -> None:
    writable = np.array([0, 1, 2, 3], dtype=np.uint8)
    frozen = writable[::2]
    frozen.setflags(write=False)
    saved = immutable(frozen, np.uint8)
    assert saved is not frozen
    converted = immutable(frozen, np.int64)
    writable[0] = 7
    assert saved.tolist() == [0, 2]
    assert converted.dtype == np.dtype(np.int64)
    assert converted.tolist() == [0, 2]
    assert not converted.flags.writeable


def test_immutable_reuses_bytes_backed_data_and_its_views() -> None:
    writable = np.array([1, 2], dtype=np.int64)
    saved = immutable(writable, np.int64)
    assert immutable(saved, np.int64) is saved
    view = saved[::2]
    assert immutable(view, np.int64) is view
    writable[0] = 9
    assert saved.tolist() == [1, 2]
    assert not saved.flags.writeable
    with pytest.raises(ValueError):
        saved.setflags(write=True)


def test_immutable_snapshots_an_owning_array_with_a_reversible_write_flag() -> None:
    owner = np.array([1, 2, 3], dtype=np.int64)
    owner.setflags(write=False)
    saved = immutable(owner, np.int64)
    owner.setflags(write=True)
    owner[0] = 99
    assert saved.tolist() == [1, 2, 3]
    with pytest.raises(ValueError):
        saved.setflags(write=True)


def test_dense_output_snapshots_a_frozen_view_of_a_work_array() -> None:
    work = np.array([[[0], [2]]], dtype=np.int64)
    frozen = work.view()
    frozen.setflags(write=False)
    output = DenseOutput(frozen, (0,), (7,))
    work[0, 0, 0] = 7
    reading = output.at(0)
    assert isinstance(reading, DenseReading) and reading.link(7) == (0, 2)


def test_outputs_distinguish_empty_missing_failed_and_inapplicable_cases() -> None:
    model = build_model(
        {
            "network": {
                "nodes": {"A": {}, "B": {}},
                "links": {
                    "small": {"ends": ["A", "B"], "capacity": 2},
                    "large": {"ends": ["A", "B"], "capacity": 10},
                    "middle": {"ends": ["A", "B"], "capacity": 5},
                },
            },
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {"d": {"source": "A", "destination": "B", "rate": 12}},
            "failures": {"one": {"links": "**", "any": 1}},
            "questions": {"q": {"type": "placement", "demands": "d", "failures": "one"}},
        }
    )
    request = ask(model, "q")
    large, middle, small = map(int, model.links.rows(("large", "middle", "small")))
    healthy = MinCut((DirectedEdge(large, 0), DirectedEdge(middle, 0), DirectedEdge(small, 0)))
    empty_cut = MinCut(())
    unavailable = OutputUnavailable("self_pair")
    failure = ForwardingFailure("loss_iteration", "forwarding entered a cycle")
    arrays = np.asarray([[[0, 0, 0], [10, 5, 2]]], dtype=np.int64)
    residual = DenseOutput(arrays, (0,), (large, middle, small))
    cuts: dict[SupportsIndex, tuple[OutputRow[MinCut], ...]] = {
        0: (OutputRow(0, 0, healthy),),
        1: (OutputRow(0, 0, empty_cut),),
        3: (OutputRow(0, 0, unavailable),),
    }
    outputs = CaseOutputs(4, residual=residual, min_cut=cuts, failures={2: failure})
    arrays.fill(99)
    cuts.clear()
    amounts = np.zeros((4, 1), dtype=np.int64)
    result_study = ResultStudy(
        "one",
        ("ok", "ok", "failed", "ok"),
        amounts,
        amounts,
        amounts,
        amounts,
        amounts,
        None,
        None,
        (12,),
        (12,),
        (0,),
        (None,),
        case_outputs=outputs,
        state=0,
        leaves=request.leaves,
        leaf_amounts=zero_deliveries(request, 4),
    )
    (study,) = attach(model, request, Result(request.token, Fraction(1), (result_study,))).studies
    numpy_case = np.int64(0)
    assert study.output("min_cut", numpy_case) == (OutputRow(0, 0, healthy),)
    assert study.failure(numpy_case) is None
    assert study.value("delivered", numpy_case) == [0]
    assert study.output("min_cut", 1) == (OutputRow(0, 0, empty_cut),)
    assert study.output("min_cut", 2) == study.failure(2) == failure
    assert study.output("min_cut", 3) == (OutputRow(0, 0, unavailable),)
    assert study.output("residual", 1) is None
    assert study.output("plan", 0) is None
    values = study.output("residual", 0)
    assert isinstance(values, DenseReading)
    assert values.values.dtype == np.dtype(np.int64)
    assert values.values.tolist() == [[0, 0, 0], [10, 5, 2]]
    with pytest.raises(ValueError):
        values.values.setflags(write=True)
    for invalid in (-1, 4, True, np.bool_(True), 0.0):
        bad_case = cast(Any, invalid)
        with pytest.raises(ValueError, match="no case"):
            study.failure(bad_case)
        with pytest.raises(ValueError, match="no case"):
            study.output("min_cut", bad_case)
        with pytest.raises(ValueError, match="no case"):
            study.value("delivered", bad_case)


def test_numpy_case_indices_work_on_dense_and_ragged_outputs() -> None:
    case = np.int64(1)
    rows = (OutputRow(0, 0, MinCut((DirectedEdge(7, 2),))),)
    outputs = CaseOutputs(2, min_cut={case: rows})
    assert outputs.read("min_cut", case) == rows
    assert type(next(iter(outputs.min_cut))) is int
    values = np.asarray([[[2], [3]]], dtype=np.int64)
    dense = DenseOutput(values, (case,), (7,))
    reading = dense.at(case)
    assert isinstance(reading, DenseReading) and reading.link(7) == (2, 3)
    assert type(dense.cases[0]) is int
    reason = OutputUnavailable("inapplicable")
    masked = DenseOutput(values, (case,), (7,), unavailable={case: reason})
    assert masked.at(case) == reason
    for invalid in (True, np.bool_(True), 1.0):
        bad_case = cast(Any, invalid)
        with pytest.raises(ValueError, match="no case"):
            outputs.read("min_cut", bad_case)
        with pytest.raises(ValueError, match="no case"):
            dense.at(bad_case)

    class IndexedCase:
        def __index__(self) -> int:
            return 1

    assert outputs.read("min_cut", IndexedCase()) == rows
    assert dense.at(IndexedCase()) is not None
    with pytest.raises(ValueError, match="duplicate case"):
        CaseOutputs(2, min_cut={1: rows, IndexedCase(): rows})


def test_result_producers_must_use_matching_case_axes() -> None:
    zero = np.zeros((1, 2, 1), dtype=np.int64)
    unavailable = OutputUnavailable("inapplicable")
    valid = DenseOutput(zero, (1,), (7,), unavailable={1: unavailable})
    outputs = CaseOutputs(2, residual=valid)
    assert outputs.read("residual", 1) == unavailable
    assert outputs.read("residual", 0) is None
    with pytest.raises(ValueError, match="no case 2"):
        outputs.read("residual", 2)
    with pytest.raises(ValueError, match="integer dtype"):
        DenseOutput(cast(Any, zero + 0.5), (1,), (7,))
    with pytest.raises(ValueError, match="do not match"):
        DenseOutput(zero, (), (7,))
    with pytest.raises(ValueError, match="no case"):
        DenseOutput(zero, (1,), (7,), unavailable=cast(Any, {(1, 0): unavailable}))
    with pytest.raises(ValueError, match="do not match the study"):
        CaseOutputs(1, residual=valid)
    with pytest.raises(ValueError, match="no case 2"):
        CaseOutputs(2, failures={2: ForwardingFailure("failed", "stop")})


def test_question_dependencies_uses_the_same_scale_resolution_as_ask() -> None:
    model = read_model(Path(__file__).parent / "data" / "statement" / "s-scale.yaml")
    assert question_dependencies(model) == {"fit": ("supported",), "supported": ()}

    model = build_model(
        {
            "network": {"nodes": {"A": {}, "B": {}}, "links": {"ab": {"ends": ["A", "B"], "capacity": 10}}},
            "domains": {"net": {"nodes": "**", "forwarding": {"routing": "shortest_paths"}}},
            "demands": {"d": {"source": "A", "destination": "B", "rate": 2}},
            "questions": {
                "supported": {"type": "max_scale", "demands": "d"},
                "night": {
                    "questions": {
                        "relative": {
                            "type": "placement",
                            "demands": "d",
                            "scale": "supported",
                        },
                        "absolute": {
                            "type": "placement",
                            "demands": "d",
                            "scale": "/supported",
                        },
                        "supported": {"type": "max_scale", "demands": "d"},
                    },
                },
            },
        }
    )
    assert question_dependencies(model) == {
        "night/absolute": ("supported",),
        "night/relative": ("night/supported",),
        "night/supported": (),
        "supported": (),
    }
