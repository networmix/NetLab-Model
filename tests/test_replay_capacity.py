"""Check table placement at the quantum and requirement boundaries."""

import re
from fractions import Fraction
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from _netgraph import netgraph_replay

from netlab_model import (
    BoundTable,
    Index,
    Model,
    Place,
    Refused,
    ask,
    attach,
    build_model,
    build_results,
    load_model,
    read_model,
    read_results,
    save_model,
    view_digest,
    write_model,
)


def _network(capacity: float, rate: float, resolution: str | int | float) -> dict[str, Any]:
    return {
        "units": {"resolution": resolution},
        "network": {
            "nodes": {"s": {}, "t": {}},
            "links": {"st": {"ends": ["s", "t"], "capacity": capacity}},
        },
        "domains": {
            "one": {"nodes": ["s", "t"], "transit": False, "forwarding": {"routing": "shortest_paths"}}
        },
        "demands": {"traffic": {"source": "s", "destination": "t", "rate": rate}},
        "questions": {
            "replay": {"type": "placement", "demands": "traffic", "forwarding": {"table": "installed"}},
        },
    }


def _snapshot(document: dict[str, Any], name: str = "installed", failed: tuple[str, ...] = ()) -> None:
    document.setdefault("results", {})[name] = {
        "model": {"producer": "fixture"},
        "case": {"down": list(failed)},
        "forwarding": [
            {"node": "s", "domain": "one", "destination": "t", "next_hops": [{"link": "st"}]},
            {"node": "t", "domain": "one", "destination": "t", "action": "receive"},
        ],
    }


def _seal(document: dict[str, Any]) -> None:
    model = build_model({key: value for key, value in document.items() if key != "results"})
    for record in document["results"].values():
        record["model"]["digest"] = view_digest(model)


def _file_and_records(document: dict[str, Any], path: Path) -> tuple[Model, Model]:
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return read_model(path), build_model(document)


def _qlink_document() -> dict[str, Any]:
    language = (Path(__file__).parents[1] / "docs" / "language.md").read_text()
    example = re.search(r"# replay\.yaml\n(.*?)\n```", language, re.S)
    assert example is not None
    document = cast(dict[str, Any], yaml.safe_load(example[1]))
    document["domains"]["amber"].pop("meshes")
    document["demands"] = {name: {"source": "s", "destination": "t", "rate": 8} for name in ("left", "right")}
    document["questions"] = {
        "both": {"type": "placement", "demands": "**", "forwarding": {"table": "cut"}},
        "single": {"type": "placement", "demands": "left", "forwarding": {"table": "cut"}},
        "target": {
            "type": "placement",
            "demands": "left",
            "forwarding": {"table": "cut"},
            "failures": "blackhole",
        },
    }
    document["failures"] = {"blackhole": {"links": "qlink", "effect": "drop"}}
    _seal(document)
    return document


def test_qlink_handover_keeps_both_claims_and_admits_them_in_whole_turns(tmp_path: Path) -> None:
    document = _qlink_document()
    cases = _file_and_records(document, tmp_path / "replay.yaml")
    assert cases[0] == cases[1]
    for model in cases:
        both = ask(model, "both")
        table = both.forwarding
        assert isinstance(table, BoundTable)
        assert (table.name, table.digest) == ("cut", view_digest(model))
        assert model.links.address(table.capture.down.links) == ["p"]
        rows = model.links.rows(["qlink"])
        assert both.network.capacity.from_a.decode(rows) == [4]
        assert model.demands.address(both.demands.rows) == ["left", "right"]
        assert both.demands.priority.decode([0, 1]) == [0, 0]
        assert both.pairs.units(1).tolist() == [8, 8]
        assert [(leaf.demand, leaf.expansion) for leaf in both.leaves] == [(0, 0), (1, 0)]
        assert both.forwarding_models[0].admission == "controlled"
        b, t = map(int, model.nodes.rows(["b", "t"]))
        # qlink's four units go in turns, left then right, to the two rows of eight.
        (shared,) = attach(model, both, netgraph_replay(both)).studies
        assert shared.leaf_value("admitted", 0) == [2, 2]
        assert shared.leaf_value("unadmitted", 0) == [6, 6]
        assert shared.loads(0, rows) == [{b: 4, t: 0}]
        single = ask(model, "single")
        (study,) = attach(model, single, netgraph_replay(single)).studies
        assert study.leaf_value("admitted", 0) == [4]
        assert study.leaf_value("unadmitted", 0) == [4]
        assert study.loads(0, rows) == [{0: 4, 2: 0}]
        target = ask(model, "target")
        (replayed,) = attach(model, target, netgraph_replay(target)).studies
        assert replayed.leaf_value("admitted", 1) == [4]
        assert replayed.leaf_value("delivered", 1) == [0]
        assert replayed.leaf_value("dropped", 1) == [4]
        assert replayed.leaf_value("lost_path", 1) == [4]
        assert replayed.loads(1, model.links.rows(["sb", "qlink"])) == [{0: 0, 1: 4}, {0: 0, 2: 0}]


def test_recorded_rows_that_fit_at_capture_share_the_target_in_turns(tmp_path: Path) -> None:
    document = yaml.safe_load("""
units: {resolution: 1}
network:
  nodes: {s: {}, b: {local_repair: true}, t: {}}
  links:
    sb: {ends: [s, b], capacity: 10}
    p: {ends: [b, t], capacity: 6}
    qlink: {ends: [b, t], capacity: 4}
domains:
  net: {nodes: '**', forwarding: {routing: shortest_paths}}
demands:
  left: {source: s, destination: t, rate: 4}
  right: {source: s, destination: t, rate: 4}
failures:
  cut: {links: p}
results:
  installed:
    model: {}
    forwarding:
      - {node: s, domain: net, destination: t, next_hops: [{link: sb}]}
      - {node: b, domain: net, destination: t, next_hops: [{link: p}, {link: qlink}]}
      - {node: t, domain: net, destination: t, action: receive}
questions:
  healthy: {type: placement, demands: '**', forwarding: {table: installed}}
  target: {type: placement, demands: '**', forwarding: {table: installed}, failures: cut}
""")
    _seal(document)
    for model in _file_and_records(document, tmp_path / "target-contention.yaml"):
        capture = ask(model, "healthy")
        (study,) = attach(model, capture, netgraph_replay(capture)).studies
        # Each row splits its four units 2/2. Both outgoing wires carry four at capture.
        assert study.leaf_value("admitted", 0) == study.leaf_value("delivered", 0) == [4, 4]
        assert study.loads(0, model.links.rows(["p", "qlink"])) == [{0: 4, 2: 0}, {0: 4, 2: 0}]
        target = ask(model, "target")
        assert model.links.address(target.studies[0].cases.links.targets_at(1)) == ["p"]
        # With p cut, b repairs to qlink alone: its four units pass in turns, left then right.
        (shared,) = attach(model, target, netgraph_replay(target)).studies
        assert shared.leaf_value("admitted", 1) == [4, 4]
        assert shared.leaf_value("delivered", 1) == [2, 2]
        assert shared.leaf_value("lost_capacity", 1) == shared.leaf_value("dropped", 1) == [2, 2]
        b = int(model.nodes.rows(["b"])[0])
        assert shared.loads(1, model.links.rows(["qlink"]))[0][b] == 4


def test_table_comparison_reads_bound_rows_and_check_binds_digest(tmp_path: Path) -> None:
    document = _network(4, 3, 1)
    for name in ("installed", "reordered", "different"):
        _snapshot(document, name)
        document["questions"][name] = {
            "type": "placement",
            "demands": "traffic",
            "forwarding": {"table": name},
        }
    snapshots = document["results"]
    snapshots["reordered"]["forwarding"].reverse()
    snapshots["different"]["forwarding"][0]["next_hops"][0]["weight"] = 2
    _seal(document)
    for model in _file_and_records(document, tmp_path / "tables.yaml"):
        installed, reordered, different = (ask(model, name).forwarding for name in snapshots)
        assert isinstance(installed, BoundTable)
        assert isinstance(reordered, BoundTable)
        assert isinstance(different, BoundTable)
        assert installed.keys == reordered.keys
        assert installed.keys != different.keys
    document["network"]["links"]["st"]["capacity"] = 5
    for model in _file_and_records(document, tmp_path / "edited-network.yaml"):
        with pytest.raises(Refused) as exc:
            ask(model, "installed")
        (issue,) = exc.value.refusals
        assert issue.rule == "does-not-verify"
        assert issue.message.endswith(f"computed {view_digest(model)}. Write a table computed on this model")
        assert issue.places[0].key_path == ("results", "installed", "model", "digest")


def test_recorded_full_offers_share_a_full_link_by_highest_averages(tmp_path: Path) -> None:
    document = _network(9, 8, 1)
    document["demands"]["extra"] = {"source": "s", "destination": "t", "rate": 4}
    document["questions"]["replay"]["demands"] = "**"
    document["domains"]["one"]["forwarding"]["admission"] = "none"
    _snapshot(document)
    _seal(document)
    for model in _file_and_records(document, tmp_path / "full.yaml"):
        request = ask(model, "replay")
        assert model.demands.address(request.demands.rows) == ["extra", "traffic"]
        assert request.pairs.units(1).tolist() == [4, 8]
        assert request.forwarding_models[0].admission == "none"
        # Nine units by highest averages of 4 and 8: traffic, extra (tie at 4), traffic, traffic,
        # extra (tie at 2), traffic, traffic, extra (tie at 4/3), traffic.
        (study,) = attach(model, request, netgraph_replay(request)).studies
        assert study.leaf_value("delivered", 0) == [3, 6]
        assert study.leaf_value("dropped", 0) == study.leaf_value("lost_capacity", 0) == [1, 2]
    document["demands"]["extra"]["rate"] = 1
    for model in _file_and_records(document, tmp_path / "fits.yaml"):
        request = ask(model, "replay")
        (study,) = attach(model, request, netgraph_replay(request)).studies
        assert study.leaf_value("delivered", 0) == [1, 8]
        assert study.leaf_value("dropped", 0) == [0, 0]
        assert study.loads(0, (0,), scope=("domain", "one")) == [{0: 9, 1: 0}]


@pytest.mark.parametrize("recorded_offers", [False, True])
def test_contending_rows_share_in_turns_and_the_capture_keeps_its_place(
    tmp_path: Path,
    recorded_offers: bool,
) -> None:
    text = """\
units: {resolution: 1}
network:
  nodes: {s: {}, t: {}}
  links:
    st: {ends: [s, t], capacity: 6}
domains:
  net: {nodes: '**', forwarding: {routing: shortest_paths, admission: none}}
demands:
  left: {source: s, destination: t, rate: 4}
  right: {source: s, destination: t, rate: 4}
questions:
  replay: {type: placement, demands: '**', forwarding: {table: snap}}
"""
    record_template = """\
results:
  snap:
    model: {digest: DIGEST}
    forwarding:
      - {node: s, domain: net, destination: t, next_hops: [{link: st}]}
      - {node: t, domain: net, destination: t, action: receive}
"""
    if recorded_offers:
        record_template += """\
    offers:
      q: 1
      rows:
        - {demand: left, expansion: 0, sources: [{node: s, units: 4}]}
        - {demand: right, expansion: 0, sources: [{node: s, units: 4}]}
"""
    model_path, record_path = tmp_path / "study.yaml", tmp_path / "capture.yaml"
    model_path.write_text(text)
    model = read_model(model_path)
    record = record_template.replace("DIGEST", view_digest(model))
    record_path.write_text(record)
    capture = (
        Place(str(record_path), 8, 7, ("results", "snap", "offers"))
        if recorded_offers
        else Place(str(record_path), 5, 7, ("results", "snap", "forwarding"))
    )
    for read_model_file in (True, False):
        source = model if read_model_file else build_model(cast(dict[str, object], yaml.safe_load(text)))
        for read_capture_file in (True, False):
            results = (
                read_results(record_path)
                if read_capture_file
                else build_results(cast(dict[str, object], yaml.safe_load(record)))
            )
            request = ask(source, "replay", results=results)
            ((item,),) = request.replays
            if read_capture_file:
                assert item.table.capture_place() == capture
            # Six units in turns, left then right.
            (study,) = attach(source, request, netgraph_replay(request)).studies
            assert study.leaf_value("delivered", 0) == [3, 3]
            assert study.leaf_value("lost_capacity", 0) == [1, 1]

    model_path.write_text(text.replace("capacity: 6", "capacity: 8"))
    model = read_model(model_path)
    record_path.write_text(record_template.replace("DIGEST", view_digest(model)))
    request = ask(model, "replay", results=read_results(record_path))
    assert attach(model, request, netgraph_replay(request)).studies[0].leaf_value("delivered", 0) == [4, 4]


@pytest.mark.parametrize(("demand_scale", "question_scale"), [(100, 1), (2, 50)])
def test_replay_rounds_the_product_of_rate_and_scales_once(demand_scale: int, question_scale: int) -> None:
    document = _network(20, 0.145, 1)
    document["demands"]["traffic"]["scale"] = demand_scale
    document["questions"]["replay"]["scale"] = question_scale
    document["questions"]["replay"].update(max_utilization=1)
    _snapshot(document)
    _seal(document)
    model = build_model(document)
    request = ask(model, "replay")
    result = attach(model, request, netgraph_replay(request))
    assert result.studies[0].value("offered", 0) == [15]
    assert result.studies[0].value("delivered", 0) == [15]
    assert result.verdict == "held"


def test_named_carrier_and_capacity_survive_replay_and_storage(tmp_path: Path) -> None:
    document = _network(10, 12, 1)
    document["network"]["links"]["st"] = {"ends": ["s", "t"], "capacity": 10, "via": {"lane[p]": 2}}
    document["network"]["nodes"] = {"s": {"location": "p"}, "t": {"location": "q"}}
    document["physical"] = {
        "p": {},
        "q": {},
        "r": {},
        "lane": {"expand": {"vars": [{"end": ["p", "r"]}]}, "ends": ["$end", "q"], "length": 7},
        "lane[r]": {"length": 99},
    }
    document["failures"] = {"discarded": {"physical": "lane[r]"}, "kept": {"physical": "lane[p]"}}
    for failure in document["failures"]:
        document["questions"][failure] = {"type": "placement", "demands": "traffic", "failures": failure}
    _snapshot(document)
    _seal(document)
    model = build_model(document)
    stored, written = tmp_path / "model.stored", tmp_path / "model.yaml"
    save_model(model, stored)
    written.write_text(write_model(model))
    assert read_model(written) == load_model(stored) == model
    for restored in (model, load_model(stored)):
        links = restored.links
        assert links.get_column("length") is None
        rows = restored.physical.rows(["lane[p]"])
        assert restored.physical.effective("length").value.decode(rows) == [7]
        assert restored.physical.address(links.relation("runs_over").targets) == ["lane[p]"]
        for name, expected in (("discarded", []), ("kept", ["st"])):
            cases = ask(restored, name).studies[0].cases
            assert cases is not None and restored.links.address(cases.links.targets) == expected
        request = ask(restored, "replay")
        study = attach(restored, request, netgraph_replay(request)).studies[0]
        assert study.value("delivered", 0) == [10]


@pytest.mark.parametrize(
    ("capacity", "rate", "resolution", "quantum", "expected"),
    [
        (0.1, 0.1, "auto", Fraction(1, 32768), Fraction(3276, 32768)),
        (2.5, 3, 1, Fraction(1), Fraction(2)),
        (0, 1, 1, Fraction(1), Fraction(0)),
        (1, 1, 1, Fraction(1), Fraction(1)),
    ],
)
def test_replay_rounds_capacity_in_units_of_the_quantum(
    capacity: float, rate: float, resolution: str | int, quantum: Fraction, expected: Fraction
) -> None:
    document = _network(capacity, rate, resolution)
    _snapshot(document)
    _seal(document)
    document["questions"]["replay"].update(max_utilization=1)
    model = build_model(document)
    request = ask(model, "replay")
    replayed = attach(model, request, netgraph_replay(request, quantum))
    assert replayed.studies[0].value("delivered", 0) == [expected]
    assert replayed.verdict == "held"


def test_zero_loss_is_violated_with_unit_fill_at_a_supplied_quantum() -> None:
    document = _network(0.1, 0.1, "auto")
    _snapshot(document)
    _seal(document)
    document["questions"]["replay"].update(max_utilization=1, max_loss=0)
    model = build_model(document)
    request = ask(model, "replay")
    assert attach(model, request, netgraph_replay(request, Fraction(1, 32768))).verdict == "violated"


def test_fill_uses_floored_capacity_at_the_result_quantum() -> None:
    document = _network(9.6, 9, 1)
    _snapshot(document)
    _seal(document)
    document["questions"]["replay"].update(max_utilization=0.9)
    model = build_model(document)
    request = ask(model, "replay")
    answer = attach(model, request, netgraph_replay(request))
    (study,) = answer.studies
    assert study.value("delivered", 0) == [9]
    assert answer.q == 1
    assert answer.verdict == "violated"
    (violation,) = answer.violating
    assert (violation.value, violation.limit) == (1, Fraction(9, 10))


def test_max_flow_refuses_a_table_at_the_table_operand() -> None:
    document = _network(1, 1, 1)
    _snapshot(document)
    _seal(document)
    document["questions"]["flow"] = {
        "type": "max_flow",
        "source": "s",
        "destination": "t",
        "forwarding": {"table": "installed"},
    }
    with pytest.raises(Refused) as error:
        build_model(document)
    (issue,) = error.value.refusals
    assert issue.rule == "rule-refused"
    assert issue.places[0].key_path == ("questions", "flow", "forwarding")
    assert "max_flow does not take forwarding" in issue.message


def test_mixed_admission_losses_are_aligned_to_demands_and_pairs() -> None:
    document = _network(4, 6, 1)
    document["demands"]["traffic"]["priority"] = 0
    document["demands"]["uncontrolled"] = {
        "source": "s",
        "destination": "t",
        "rate": 5,
        "priority": -1,
    }
    document["domains"]["one"]["meshes"] = {
        "uncontrolled": {
            "routing": "centralized_te",
            "count": 1,
            "demands": "uncontrolled",
            "admission": "none",
        }
    }
    document["questions"]["replay"]["demands"] = ["traffic", "uncontrolled"]
    _snapshot(document)
    _seal(document)
    model = build_model(document)
    request = ask(model, "replay")
    study = attach(model, request, netgraph_replay(request)).studies[0]
    # The uncontrolled pair uses 4 and drops 1. The next pair has no residual.
    assert model.demands.address(request.pairs.demand) == ["uncontrolled", "traffic"]
    assert model.demands.address(request.demands.rows) == ["uncontrolled", "traffic"]
    for read in (study.value, study.leaf_value):
        assert read("unadmitted", 0) == [0, 6]
        assert read("dropped", 0) == [1, 0]
        assert read("delivered", 0) == [4, 0]
        with pytest.raises(ValueError, match="no quantity 'admitted'"):
            read("admitted", 0)
    uncontrolled, controlled = study.delivery(0)
    assert uncontrolled.demand == "uncontrolled" and "unadmitted" not in uncontrolled.units
    assert controlled.demand == "traffic" and controlled.units["unadmitted"] == 6
    assert uncontrolled.context == controlled.context == study.context(0)


def test_study_excuses_failed_target_and_checks_whole_placement_loads() -> None:
    document = _network(20, 8, 1)
    document["network"]["nodes"]["u"] = {}
    document["network"]["links"]["su"] = {"ends": ["s", "u"], "capacity": 10}
    document["domains"]["one"]["nodes"].append("u")
    document["demands"].update(
        {
            "extra": {"source": "s", "destination": "u", "rate": 1},
            "up": {"source": "s", "destination": "u", "rate": 9},
        }
    )
    document["failures"] = {"target-down": {"nodes": "t"}}
    document["questions"]["replay"].update(
        demands="**", failures=["target-down"], forwarding={"table": ["cut", "healthy"]}
    )
    _snapshot(document, "healthy")
    _snapshot(document, "cut", ("t",))
    for table in document["results"].values():
        table["forwarding"].extend(
            [
                {"node": "s", "domain": "one", "destination": "u", "next_hops": [{"link": "su"}]},
                {"node": "u", "domain": "one", "destination": "u", "action": "receive"},
            ]
        )
    _seal(document)
    document["questions"]["replay"]["max_utilization"] = 0.9
    model = build_model(document)
    request = ask(model, "replay")
    answer = attach(model, request, netgraph_replay(request))
    study = answer.studies[0]
    assert model.demands.address(request.demands.rows) == ["extra", "traffic", "up"]
    assert study.value("offered", 0) == [1, 8, 9]
    for read in (study.value, study.leaf_value):
        assert read("offered", 1) == [1, 0, 9]
        assert read("excused", 1) == [0, 8, 0]
        assert tuple(
            read(name, 1)[1]
            for name in (
                "offered",
                "delivered",
                "lost_capacity",
                "lost_path",
                "excused",
            )
        ) == (0, 0, 0, 0, 8)
    assert answer.verdict == "violated"
    assert [(v.study, v.case, v.value, v.limit) for v in answer.violating] == [
        ("target-down", 0, 1, Fraction(9, 10)),
        ("target-down", 1, 1, Fraction(9, 10)),
    ]


@pytest.mark.parametrize("missing_router", [False, True])
def test_a_block_row_must_have_a_router_and_local_hop_at_every_leaf(
    missing_router: bool, tmp_path: Path
) -> None:
    document = _network(10, 4, 1)
    document["network"] = {
        "nodes": {"pod": {"nodes": {"x": {}, "y": {}}}, "t": {}},
        "links": {
            "st": {"ends": ["pod/x", "t"], "capacity": 10},
            "yt": {"ends": ["pod/y", "t"], "capacity": 10},
        },
    }
    document["domains"]["one"]["nodes"] = ["pod/x", "t"] if missing_router else ["pod", "t"]
    document["demands"]["traffic"]["source"] = "pod/x"
    _snapshot(document)
    send = document["results"]["installed"]["forwarding"][0]
    send["node"] = "pod/x"
    _seal(document)
    assert ask(build_model(document), "replay").replays

    send["node"] = "pod"
    _seal(document)
    source = tmp_path / "table.yaml"
    source.write_text(write_model(build_model(document)))
    code, text = build_model(document), read_model(source)
    assert code == text
    for model in (code, text):
        with pytest.raises(Refused) as failure:
            ask(model, "replay")
        (issue,) = failure.value.refusals
        assert issue.rule == ("no-router" if missing_router else "no-local-hop")
        assert "pod/y" in issue.message
        path = ("results", "installed", "forwarding", Index(0))
        assert issue.places[0].key_path == ((*path, "domain") if missing_router else path)


@pytest.mark.parametrize(("sender", "receiver"), [("s", "t"), ("t", "s")])
def test_replay_reads_sending_capacity_for_delivery_loads_and_fill(sender: str, receiver: str) -> None:
    document = _network(10, 8, 1)
    document["network"]["links"]["st"]["capacity"] = {sender: 10, receiver: 2}
    demand = document["demands"]["traffic"]
    demand.update(source=sender, destination=receiver)
    document["questions"]["replay"].update(max_utilization=0.9)
    _snapshot(document)
    rows = document["results"]["installed"]["forwarding"]
    rows[0].update(node=sender, destination=receiver)
    rows[1].update(node=receiver, destination=receiver)
    _seal(document)
    model = build_model(document)
    request = ask(model, "replay")
    answer = attach(model, request, netgraph_replay(request))
    (study,) = answer.studies
    assert study.value("delivered", 0) == [8]
    (wire,) = map(int, model.links.rows(["st"]))
    (node,) = map(int, model.nodes.rows([sender]))
    assert study.loaded(0) == [(wire, node, 8, 10)]
    assert answer.verdict == "held"
    assert answer.violating == ()


@pytest.mark.parametrize("change", ["hard", "drop"])
def test_replay_accounts_for_hard_drains_and_drops(change: str) -> None:
    document = _network(10, 6, 1)
    _snapshot(document)
    _seal(document)
    clean = build_model(document)
    clean_request = ask(clean, "replay")
    assert attach(clean, clean_request, netgraph_replay(clean_request)).studies[0].value("delivered", 0) == [
        6
    ]
    if change == "hard":
        document["domains"]["one"]["drain"] = {"hard": "exclude"}
        document["maintenance"] = {"work": {"select": {"nodes": "s"}, "phases": [{"drain": "hard"}]}}
        document["questions"]["replay"]["maintenance"] = ["work"]
    else:
        document["failures"] = {"cut": {"links": "st", "effect": "drop"}}
        document["questions"]["replay"].update(failures=["cut"], forwarding={"table": ["installed"]})
    _seal(document)
    request = ask(build_model(document), "replay")
    answer = attach(request.model, request, netgraph_replay(request))
    study, case = (answer.studies[1], 0) if change == "hard" else (answer.studies[0], 1)
    assert study.value("offered", case) == [6]
    assert study.value("delivered", case) == [0]
    assert study.value("lost_path", case) == [6]


@pytest.mark.parametrize("cut", [False, True])
@pytest.mark.parametrize("resolution", [1, "auto"])
def test_recorded_subunit_capacity_refuses_at_the_written_link(cut: bool, resolution: str | int) -> None:
    document = _network(10 if cut else 0.9, 5, resolution)
    if cut:
        document["network"]["nodes"] = {"s": {"location": "p"}, "t": {"location": "q"}}
        document["network"]["links"]["st"]["via"] = {"broken": 91, "live": 9}
        document["physical"] = {
            "p": {},
            "q": {},
            "broken": {"ends": ["p", "q"]},
            "live": {"ends": ["p", "q"]},
        }
        document["failures"] = {"cut": {"physical": "broken"}}
        document["questions"]["replay"]["failures"] = "cut"
    _snapshot(document)
    _seal(document)
    model = build_model(document)
    request = ask(model, "replay")
    if resolution == 1:
        with pytest.raises(Refused, match="below one unit of the quantum 1") as refused:
            netgraph_replay(request)
        (issue,) = refused.value.refusals
        assert issue.places[0].key_path == (
            ("failures", "cut") if cut else ("network", "links", "st", "capacity")
        )
    else:
        result = netgraph_replay(request)
        (study,) = result.studies
        assert result.q == (Fraction(1, 512) if cut else Fraction(1, 4096))
        assert study.delivered.tolist() == ([[2560], [460]] if cut else [[3686]])
