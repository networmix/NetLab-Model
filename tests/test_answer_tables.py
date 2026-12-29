"""Case and row identity at the solver boundary."""

import re
import subprocess
import sys
from collections.abc import Iterator
from copy import deepcopy
from dataclasses import replace
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
import yaml
from _netgraph import netgraph_replay
from test_ask_base import result
from yaml.nodes import ScalarNode

import netlab_model as n
from netlab_model import _model  # pyright: ignore[reportPrivateUsage]


def _read_replay_example() -> dict[str, Any]:
    reference = Path(__file__).parents[1] / "docs" / "language.md"
    block = re.search(r"```yaml\n# replay.yaml\n(.*?)\n```", reference.read_text(), re.S)
    assert block is not None
    return cast(dict[str, Any], yaml.safe_load(block[1]))


def test_ask_requires_a_writable_model_at_both_doors(tmp_path: Path) -> None:
    control = _read_replay_example()
    unwritable = {
        **control,
        "blueprints": {
            "B": {
                "physical": {
                    "p": {"count": 1},
                    "p[01]": {"params": {"expand": {"vars": [{"s": ["east", "west"]}]}}},
                    "p[1]": {"params": {"expand": {"vars": [{"s": ["west", "east"]}]}}},
                }
            }
        },
    }
    source = tmp_path / "model.yaml"
    for model in _doors(control, source):
        request = n.ask(model, "controlled")
        answer = n.attach(model, request, result(request, [4]))
        assert answer.view_digest == n.view_digest(model)
        assert answer.document_digest == "sha256:" + sha256(n.write_model(model).encode()).hexdigest()
    source.write_text(yaml.safe_dump(unwritable, sort_keys=False))
    for make in (lambda: n.build_model(unwritable), lambda: n.read_model(source)):
        with pytest.raises(n.Refused) as error:
            make()
        (refusal,) = error.value.refusals
        assert refusal.rule == "missing-rule"
        assert [place.key_path[-3:] for place in refusal.places] == [
            ("p[01]", "params", "expand"),
            ("p[1]", "params", "expand"),
        ]


def _doors(doc: dict[str, Any], path: Path) -> Iterator[n.Model]:
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    yield n.build_model(doc)
    yield n.read_model(path)


@pytest.mark.parametrize("write_first", [False, True])
def test_ask_reuses_one_writer_call_per_model(monkeypatch: pytest.MonkeyPatch, write_first: bool) -> None:
    model = n.build_model(_read_replay_example())
    emit = _model.write_value
    written: list[str] = []

    def observe(records: n.RecordValue) -> str:
        text = emit(records)
        written.append(text)
        return text

    monkeypatch.setattr(_model, "write_value", observe)
    if write_first:
        assert n.write_model(model) == written[0]
    for name in ("controlled", "full-offer", "controlled"):
        request = n.ask(model, name)
        answer = n.attach(model, request, result(request, [4]))
        assert answer.document_digest == "sha256:" + sha256(written[0].encode("utf-8")).hexdigest()
    assert len(written) == 1


@pytest.mark.parametrize("write_again", [False, True])
def test_host_yaml_registrations_do_not_change_model_io_or_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write_again: bool
) -> None:
    document = _read_replay_example()
    document["vars"] = {"label": "blue"}
    model = n.build_model(document)
    first = n.write_model(model)
    assert "label: blue" in first

    for cls in (yaml.CSafeLoader, yaml.CSafeDumper):
        monkeypatch.setattr(cls, "yaml_implicit_resolvers", deepcopy(cls.yaml_implicit_resolvers))
        cls.add_implicit_resolver("!host", re.compile("^blue$"), ["b"])  # pyright: ignore[reportUnknownMemberType]
    monkeypatch.setattr(yaml.CSafeDumper, "yaml_representers", yaml.CSafeDumper.yaml_representers.copy())

    def host_list(dumper: yaml.CSafeDumper, _: list[object]) -> ScalarNode:
        return dumper.represent_str("host-list")  # pyright: ignore[reportUnknownMemberType]

    yaml.CSafeDumper.add_representer(list, host_list)
    assert "host-list" in yaml.dump([1], Dumper=yaml.CSafeDumper)
    path = tmp_path / "model.yaml"
    path.write_text(first, encoding="utf-8")
    assert n.read_model(path) == model
    expected = first if not write_again else n.write_model(model)
    assert expected == first
    request = n.ask(model, "controlled")
    answer = n.attach(model, request, result(request, [4]))
    assert answer.document_digest == "sha256:" + sha256(expected.encode("utf-8")).hexdigest()


def test_host_policy_registered_before_import_cannot_change_attached_digest(tmp_path: Path) -> None:
    source = Path(__file__).resolve().parents[1] / "src"
    input_path = tmp_path / "replay.yaml"
    input_path.write_text(yaml.safe_dump(_read_replay_example(), sort_keys=False), encoding="utf-8")
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            """
from hashlib import sha256
from pathlib import Path
import re
import sys

import yaml

policy = {"flow": False}

def host_list(dumper, value):
    return dumper.represent_sequence("tag:yaml.org,2002:seq", value, flow_style=policy["flow"])

yaml.CSafeDumper.add_representer(list, host_list)
for cls in (yaml.CSafeLoader, yaml.CSafeDumper):
    cls.add_implicit_resolver("!host", re.compile("^blue$"), ["b"])

sys.path.insert(0, sys.argv[1])
import netlab_model as n

assert Path(n.__file__).resolve() == Path(sys.argv[1]) / "netlab_model/__init__.py"
path = Path(sys.argv[2])
document = yaml.safe_load(path.read_text())
document["vars"] = {"label": "blue", "palette": ["red", "green"]}
model = n.build_model(document)
first = n.write_model(model)
assert "label: blue" in first
assert "palette:\\n  - red\\n  - green" in first
policy["flow"] = True
assert yaml.dump(["red", "green"], Dumper=yaml.CSafeDumper) == "[red, green]\\n"
assert n.write_model(model) == first
path.write_text(first, encoding="utf-8")
assert n.read_model(path) == model
request = n.ask(model, "controlled")
sys.path.insert(0, sys.argv[3])
from test_ask_base import result

answer = n.attach(model, request, result(request, [4]))
assert answer.document_digest == "sha256:" + sha256(first.encode("utf-8")).hexdigest()
""",
            str(source),
            str(input_path),
            str(Path(__file__).resolve().parent),
        ],
        check=True,
        timeout=8,
    )


def test_cuts_handoff_preserves_the_surviving_gold_path(tmp_path: Path) -> None:
    """Case 1 delivers 8 with bt loads B=8, T=0."""
    doc = cast(
        dict[str, Any],
        yaml.safe_load("""
network:
  nodes: {S: {}, A: {}, B: {}, T: {}}
  links:
    sa: {ends: [S, A], capacity: 16, metric: 1}
    at: {ends: [A, T], capacity: 10, metric: 1}
    sb: {ends: [S, B], capacity: 24, metric: 2}
    bt: {ends: [B, T], capacity: 12, metric: 2}
domains:
  backbone:
    nodes: '**'
    meshes:
      gold: {demands: video, count: 1, routing: distributed_te}
demands:
  video: {source: S, destination: T, rate: 8, priority: 0}
failures:
  cuts:
    modes:
      - {weight: 3, failures: [{links: at}]}
      - {weight: 1, failures: [{links: [at, bt], any: all}]}
questions:
  fit: {type: placement, demands: video, failures: cuts, max_loss: 0}
"""),
    )
    for model in _doors(doc, tmp_path / "cuts.yaml"):
        request = n.ask(model, "fit")
        (study,) = request.studies
        (gold,) = request.forwarding_models
        (leaf,) = request.leaves
        assert leaf == n.Leaf(
            0, 0, tuple(map(int, model.nodes.rows(["S"]))), tuple(map(int, model.nodes.rows(["T"])))
        )
        assert (request.solver, study.name, gold.mesh, gold.count, gold.routing) == (
            "netgraph",
            "cuts",
            "gold",
            1,
            "distributed_te",
        )
        assert model.domains.address([int(cast(int, gold.domain))]) == ["backbone"]
        assert request.demands.forwarding == (0,)
        assert tuple(request.demands.rate.values()) == (8,)
        assert study.cases.chances == (0, Fraction(3, 4), Fraction(1, 4))
        assert [model.links.address(study.cases.links.targets_at(i)) for i in range(3)] == [
            [],
            ["at"],
            ["at", "bt"],
        ]
        network = request.network
        assert [
            (model.links.addresses[wire], model.nodes.addresses[a], model.nodes.addresses[b], cap, metric)
            for i, (wire, a, b) in enumerate(
                zip(map(int, network.link_rows), map(int, network.a), map(int, network.b), strict=True)
            )
            for cap, metric in [(network.capacity.from_a.value_at(i), network.metric.from_a.value_at(i))]
        ] == [
            ("at", "A", "T", 10, 1),
            ("bt", "B", "T", 12, 2),
            ("sa", "A", "S", 16, 1),
            ("sb", "B", "S", 24, 2),
        ]
        # Columns are at, bt, sa, sb. The healthy case uses S–A–T, case 1 S–B–T,
        # and case 2 has no path. These are input counts for the reader, not an engine run.
        from_a = np.array([[[8, 0, 0, 0]], [[0, 8, 0, 0]], [[0, 0, 0, 0]]], dtype=np.int64)
        from_b = np.array([[[0, 0, 8, 0]], [[0, 0, 0, 8]], [[0, 0, 0, 0]]], dtype=np.int64)
        offered = np.array([[8], [8], [8]], dtype=np.int64)
        delivered = np.array([[8], [8], [0]], dtype=np.int64)
        lost_path = np.array([[0], [0], [8]], dtype=np.int64)
        zero = np.zeros_like(offered)
        scope: n.ScopeKey = ("mesh", "backbone/gold")
        engine = n.ResultStudy(
            "cuts",
            ("ok", "ok", "ok"),
            offered,
            delivered,
            zero,
            lost_path,
            zero,
            None,
            None,
            (8,),
            (8,),
            (0,),
            (None,),
            state=0,
            leaves=request.leaves,
            leaf_amounts={
                "offered": offered,
                "delivered": delivered,
                "lost_capacity": zero,
                "lost_path": lost_path,
                "excused": zero,
            },
            load_scopes=(scope,),
            scope_from_a=from_a,
            scope_from_b=from_b,
        )
        answer = n.attach(model, request, n.Result(request.token, Fraction(1), (engine,)))
        (reading,) = answer.studies
        bt = model.links.rows(["bt"])
        b, t = map(int, model.nodes.rows(["B", "T"]))
        assert reading.value("delivered", 1, scope=scope) == 8
        assert reading.loads(1, bt, scope=scope) == [{b: 8, t: 0}]
        assert [(r.scope, r.link, r.from_, r.to, r.value) for r in reading.load_rows(1, bt, scope=scope)] == [
            (scope, "bt", "B", "T", 8),
            (scope, "bt", "T", "B", 0),
        ]
        assert answer.verdict == "violated"
        context = n.CaseContext(answer.view_digest, "fit", (), "cuts", 2)
        assert reading.context(2) == context
        assert answer.violating == (
            n.Violation((), "cuts", 2, "max_loss", None, None, 8, 0, context=context),
        )
        (row,) = reading.delivery(2)
        assert row.context == context
        assert dict(row.units) == {
            "offered": 8,
            "delivered": 0,
            "lost_capacity": 0,
            "lost_path": 8,
            "excused": 0,
        }

        failed_offered = np.array([[8], [0], [8]], dtype=np.int64)
        failed_delivered = np.array([[8], [0], [0]], dtype=np.int64)
        failed = replace(
            engine,
            status=("ok", "failed", "ok"),
            case_outputs=n.CaseOutputs(
                3, failures={1: n.ForwardingFailure("reaction", "no route computation")}
            ),
            offered=failed_offered,
            delivered=failed_delivered,
            leaf_amounts={**engine.leaf_amounts, "offered": failed_offered, "delivered": failed_delivered},
        )
        with pytest.raises(n.BoundRefused, match="case 1: no route computation") as error:
            n.attach(model, request, n.Result(request.token, Fraction(1), (failed,)))
        (observation,) = error.value.studies
        assert observation.context(1) == replace(context, case=1)
        with pytest.raises(ValueError, match="no route computation"):
            observation.delivery(1)


def test_reordered_domain_axis_and_fractional_loads(tmp_path: Path) -> None:
    """The named defaults send 2 and 7 over X–T."""
    doc = cast(
        dict[str, Any],
        yaml.safe_load("""
network:
  nodes: {L: {}, R: {}, X: {}, T: {}}
  links:
    lx: {ends: [L, X], capacity: 9}
    rx: {ends: [R, X], capacity: 9}
    xt: {ends: [T, X], capacity: 9}
domains:
  left: {nodes: L, forwarding: {routing: shortest_paths}}
  right: {nodes: R, forwarding: {routing: shortest_paths}}
demands:
  d-left: {source: L, destination: T, rate: 2}
  d-right: {source: R, destination: T, rate: 7}
questions:
  fit: {type: placement, demands: '**', max_loss: 0}
"""),
    )
    left: n.ScopeKey = ("domain", "left")
    right: n.ScopeKey = ("domain", "right")
    for model in _doors(doc, tmp_path / "scopes.yaml"):
        request = n.ask(model, "fit")
        forwards = request.forwarding_models
        assert [
            model.domains.addresses[cast(int, forwards[i].domain)] for i in request.demands.forwarding
        ] == ["left", "right"]
        assert [f.routing for f in forwards] == ["shortest_paths", "shortest_paths"]
        assert all(f.mesh is None for f in forwards)
        assert [leaf.source for leaf in request.leaves] == [
            tuple(map(int, model.nodes.rows([name]))) for name in ("L", "R")
        ]
        assert tuple(request.demands.rate.values()) == (2, 7)
        amounts = np.array([[8, 28]], dtype=np.int64)
        zero = np.zeros_like(amounts)
        # Engine scope order is reversed. Its link order is lx, rx, xt, with T before X on xt.
        directions_a = np.array([[[0, 28, 0], [8, 0, 0]]], dtype=np.int64)
        directions_b = np.array([[[0, 0, 28], [0, 0, 8]]], dtype=np.int64)
        engine = n.ResultStudy(
            None,
            ("ok",),
            amounts,
            amounts,
            zero,
            zero,
            zero,
            None,
            None,
            (2, 7),
            (2, 7),
            (0, 0),
            (None, None),
            state=0,
            leaves=request.leaves,
            load_scopes=(right, left),
            leaf_amounts={
                "offered": amounts,
                "delivered": amounts,
                "lost_capacity": zero,
                "lost_path": zero,
                "excused": zero,
            },
            scope_from_a=directions_a,
            scope_from_b=directions_b,
        )

        def attach(candidate: n.ResultStudy) -> n.Answer[n.Study]:
            return n.attach(model, request, n.Result(request.token, Fraction(1, 4), (candidate,)))

        answer = attach(engine)
        (study,) = answer.studies
        xr = model.links.rows(["xt"])
        assert study.scopes == (left, right)
        assert study.scope_of == (0, 1)
        assert study.leaf_value("delivered", 0) == [2, 7]
        assert [(d.demand, d.context, d.units["delivered"]) for d in study.delivery(0)] == [
            ("d-left", study.context(0), 8),
            ("d-right", study.context(0), 28),
        ]
        for scope, amount in ((left, 2), (right, 7), (None, 9)):
            assert [
                (r.context, r.link, r.from_, r.to, r.value) for r in study.load_rows(0, xr, scope=scope)
            ] == [(study.context(0), "xt", "T", "X", 0), (study.context(0), "xt", "X", "T", amount)]
        assert answer.load_basis == "traffic" and answer.rate_unit == "Gb/s" and answer.q == Fraction(1, 4)
        with pytest.raises(n.Refused, match="packet and overhead facts") as wire:
            study.loads(0, xr, basis="wire")
        assert wire.value.refusals[0].rule == "missing-fact"
        without = attach(replace(engine, load_scopes=(), scope_from_a=None, scope_from_b=None))
        assert without.verdict == answer.verdict == "held"
        assert without.studies[0].delivery(0) == study.delivery(0)
        with pytest.raises(ValueError, match="no public loads"):
            without.studies[0].loads(0, xr)
        with pytest.raises(ValueError, match="identify every forwarding scope"):
            attach(replace(engine, load_scopes=(right, right)))
        with pytest.raises(ValueError, match="delivery leaves do not match"):
            attach(replace(engine, leaves=request.leaves[::-1]))
        with pytest.raises(ValueError, match="leaf offered does not sum"):
            attach(
                replace(
                    engine,
                    leaf_amounts={
                        **engine.leaf_amounts,
                        "offered": amounts[:, ::-1],
                        "delivered": amounts[:, ::-1],
                    },
                )
            )
        # Controlled values at the reader boundary test exact units independently of this network's solver.
        quarters = directions_b.copy()
        quarters[0, 0, 2] = 840
        quarters[0, 1, 2] = 3
        converted = attach(replace(engine, scope_from_b=quarters)).studies[0]
        assert converted.load_rows(0, xr, scope=right)[1].value == 210
        assert converted.load_rows(0, xr, scope=left)[1].value == Fraction(3, 4)
        quarters.fill(0)
        assert converted.load_rows(0, xr, scope=right)[1].value == 210
        amounts.fill(0)
        assert study.leaf_value("delivered", 0) == [2, 7]


def test_replay_preserves_two_demands_and_two_wires_under_permutation(tmp_path: Path) -> None:
    doc = cast(
        dict[str, Any],
        yaml.safe_load("""
units: {resolution: 1}
network:
  nodes: {s: {}, a: {attrs.group: last}, b: {attrs.group: first}}
  links: {fan: {ends: [s, [a, b]], capacity: 10}}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands:
  first:
    {source: s, destination: {nodes: [a, b], group_by: attrs.group}, mode: pairwise, rate: 3, priority: 0}
  second:
    {source: s, destination: {nodes: [a, b], group_by: attrs.group}, mode: pairwise, rate: 7, priority: 1}
questions: {fit: {type: placement, demands: '**', forwarding: {table: saved}}}
"""),
    )
    rows = [
        r
        for dst in ("a", "b")
        for r in (
            {
                "node": "s",
                "domain": "net",
                "destination": dst,
                "next_hops": [{"link": "fan", "from": "s", "to": dst}],
            },
            {"node": dst, "domain": "net", "destination": dst, "action": "receive"},
        )
    ]
    views: set[str] = set()
    documents: set[str] = set()
    capture = {
        "results": {"saved": {"model": {"digest": n.view_digest(n.build_model(doc))}, "forwarding": rows}}
    }
    for reverse in (False, True):
        if reverse:
            doc["network"]["nodes"] = dict(reversed(doc["network"]["nodes"].items()))
            doc["network"]["links"]["fan"]["ends"] = [["b", "a"], "s"]
            doc["demands"] = dict(reversed(doc["demands"].items()))
            rows.reverse()
        for model in _doors(doc, tmp_path / "fan.yaml"):
            request = n.ask(model, "fit", results=n.build_results(capture))
            result = netgraph_replay(request)
            answer = n.attach(model, request, result)
            views.add(answer.view_digest)
            documents.add(answer.document_digest)
            (study,) = answer.studies
            assert [
                (r.demand, r.leaf.expansion, model.nodes.address(r.leaf.destination), r.units["delivered"])
                for r in study.delivery(0)
            ] == [
                ("first", 0, ["b"], 2),
                ("first", 1, ["a"], 1),
                ("second", 0, ["b"], 4),
                ("second", 1, ["a"], 3),
            ]
            assert study.leaf_value("delivered", 0) == [2, 1, 4, 3]
            assert study.value("delivered", 0) == [3, 7]
            scoped = study.load_rows(0, model.links.rows(["fan"]), scope=("domain", "net"))
            assert {(r.link, r.from_, r.to): r.value for r in scoped} == {
                ("fan", "s", "a"): 4,
                ("fan", "a", "s"): 0,
                ("fan", "s", "b"): 6,
                ("fan", "b", "s"): 0,
            }
            assert {r.context for r in scoped} == {study.context(0)}
            assert not hasattr(study, "pair_value")
            with pytest.raises(ValueError, match="another request"):
                n.attach(model, n.ask(model, "fit", results=n.build_results(capture)), result)
            with pytest.raises(ValueError, match="another model"):
                n.attach(n.build_model(doc), request, result)
    assert len(views) == 1
    assert len(documents) == 2  # The hash binds the emitted document, not only its resolved network.


def test_load_rows_of_a_later_case_carry_that_case() -> None:
    doc = yaml.safe_load("""
network:
  nodes: {S: {}, T: {}}
  links: {st: {ends: [S, T], capacity: 10}}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands: {d: {source: S, destination: T, rate: 4}}
failures: {cut: {links: st}}
questions: {fit: {type: placement, demands: d, failures: cut}}
""")
    model = n.build_model(doc)
    request = n.ask(model, "fit")
    # Case 1 cuts the only link: the 4 offered are lost to path, nothing is excused.
    offered = np.array([[4], [4]], dtype=np.int64)
    delivered = np.array([[4], [0]], dtype=np.int64)
    zero = np.zeros_like(offered)
    lost_path = np.array([[0], [4]], dtype=np.int64)
    loads = np.array([[[4]], [[0]]], dtype=np.int64)
    study = n.ResultStudy(
        "cut",
        ("ok", "ok"),
        offered,
        delivered,
        zero,
        lost_path,
        zero,
        None,
        None,
        (4,),
        (4,),
        (0,),
        (None,),
        state=0,
        leaves=request.leaves,
        leaf_amounts={
            "offered": offered,
            "delivered": delivered,
            "lost_capacity": zero,
            "lost_path": lost_path,
            "excused": zero,
        },
        load_scopes=(("domain", "net"),),
        scope_from_a=loads,
        scope_from_b=np.zeros_like(loads),
    )
    (reading,) = n.attach(model, request, n.Result(request.token, Fraction(1), (study,))).studies
    rows = reading.load_rows(1, model.links.rows(["st"]), scope=("domain", "net"))
    assert {row.context for row in rows} == {reading.context(1)}
    assert {row.scope for row in rows} == {("domain", "net")}


def test_failed_case_with_leaf_counts_is_refused() -> None:
    doc = yaml.safe_load("""
network:
  nodes: {S: {}, T: {}}
  links: {st: {ends: [S, T], capacity: 10}}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands: {d: {source: S, destination: T, rate: 4}}
failures: {cut: {links: st}}
questions: {fit: {type: placement, demands: d, failures: cut}}
""")
    model = n.build_model(doc)
    request = n.ask(model, "fit")

    def study(count: int) -> n.ResultStudy:
        demand = np.array([[4], [0]], dtype=np.int64)
        zero = np.zeros_like(demand)
        leaf = np.array([[4], [count]], dtype=np.int64)
        return n.ResultStudy(
            "cut",
            ("ok", "failed"),
            demand,
            demand,
            zero,
            zero,
            zero,
            None,
            None,
            (4,),
            (4,),
            (0,),
            (None,),
            case_outputs=n.CaseOutputs(2, failures={1: n.ForwardingFailure("reaction", "no answer")}),
            state=0,
            leaves=request.leaves,
            leaf_amounts={
                "offered": leaf,
                "delivered": leaf,
                "lost_capacity": zero,
                "lost_path": zero,
                "excused": zero,
            },
        )

    n.attach(model, request, n.Result(request.token, Fraction(1), (study(0),)))
    with pytest.raises(ValueError, match="failed-case counts for leaf offered"):
        n.attach(model, request, n.Result(request.token, Fraction(1), (study(4),)))


def test_replay_keeps_each_domain_load_in_its_scope() -> None:
    doc = yaml.safe_load("""
network:
  nodes: {L: {}, A: {}, R: {}, B: {}}
  links:
    la: {ends: [L, A], capacity: 9}
    rb: {ends: [R, B], capacity: 9}
domains:
  left: {nodes: [L, A], links: [la], forwarding: {routing: shortest_paths, admission: none}}
  right: {nodes: [R, B], links: [rb], forwarding: {routing: shortest_paths, admission: none}}
demands:
  d-left: {source: L, destination: A, rate: 2}
  d-right: {source: R, destination: B, rate: 7}
questions:
  fit: {type: placement, demands: '**', forwarding: {table: saved, domain: {L: left, R: right}}}
""")
    model = n.build_model(doc)
    forwarding = [
        {"node": "L", "domain": "left", "destination": "A", "next_hops": [{"link": "la"}]},
        {"node": "A", "domain": "left", "destination": "A", "action": "receive"},
        {"node": "R", "domain": "right", "destination": "B", "next_hops": [{"link": "rb"}]},
        {"node": "B", "domain": "right", "destination": "B", "action": "receive"},
    ]
    saved = n.build_results(
        {"results": {"saved": {"model": {"digest": n.view_digest(model)}, "forwarding": forwarding}}}
    )
    request = n.ask(model, "fit", results=saved)
    (study,) = n.attach(model, request, netgraph_replay(request, 1)).studies
    rows = model.links.rows(["la", "rb"])
    expected: dict[n.ScopeKey | None, dict[tuple[str, str], int]] = {
        ("domain", "left"): {("la", "L"): 2, ("rb", "R"): 0},
        ("domain", "right"): {("la", "L"): 0, ("rb", "R"): 7},
        None: {("la", "L"): 2, ("rb", "R"): 7},
    }
    for scope, want in expected.items():
        got = {(row.link, row.from_): row.value for row in study.load_rows(0, rows, scope=scope)}
        assert {key: got[key] for key in want} == want


def test_unwritable_inputs_stop_before_serialization_and_only_a_reading_writes_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = _read_replay_example()
    doc["blueprints"] = {
        "B": {
            "physical": {
                "p": {"count": 1},
                "p[01]": {"params": {"expand": {"vars": [{"s": ["east", "west"]}]}}},
                "p[1]": {"params": {"expand": {"vars": [{"s": ["west", "east"]}]}}},
            }
        }
    }
    write = _model.write_model
    calls: list[n.Model] = []

    def observe(candidate: n.Model) -> str:
        calls.append(candidate)
        return write(candidate)

    monkeypatch.setattr(_model, "write_model", observe)
    with pytest.raises(n.Refused, match="writing different forms"):
        n.build_model(doc)
    assert not calls
    model = n.build_model(_read_replay_example())
    answers: list[n.Answer[n.Study]] = []
    for name in ("controlled", "full-offer", "controlled"):
        request = n.ask(model, name)
        answers.append(n.attach(model, request, result(request, [4])))
        answers[-1].studies[0].delivery(0)
    assert not calls
    assert len({answer.document_digest for answer in answers}) == 1 and calls == [model]


def test_replay_delivery_rows_show_admission_only_where_it_is_controlled() -> None:
    model = n.build_model(_read_replay_example())
    expected = {
        "controlled": {
            "offered": 8,
            "admitted": 4,
            "delivered": 4,
            "unadmitted": 4,
            "dropped": 0,
            "excused": 0,
            "lost_capacity": 0,
            "lost_path": 0,
        },
        "full-offer": {
            "offered": 8,
            "delivered": 4,
            "dropped": 4,
            "excused": 0,
            "lost_capacity": 4,
            "lost_path": 0,
        },
    }
    for name, units in expected.items():
        request = n.ask(model, name)
        (study,) = n.attach(model, request, netgraph_replay(request)).studies
        (row,) = study.delivery(0)
        assert dict(row.units) == units


def test_placement_loads_without_scope_slices_are_refused() -> None:
    doc = yaml.safe_load("""
network:
  nodes: {S: {}, T: {}}
  links: {st: {ends: [S, T], capacity: 10}}
domains: {net: {nodes: '**', forwarding: {routing: shortest_paths}}}
demands: {d: {source: S, destination: T, rate: 4}}
questions: {fit: {type: placement, demands: d}}
""")
    model = n.build_model(doc)
    request = n.ask(model, "fit")
    amounts = np.array([[4]], dtype=np.int64)
    zero = np.zeros_like(amounts)
    study = n.ResultStudy(
        request.studies[0].name,
        ("ok",),
        amounts,
        amounts,
        zero,
        zero,
        zero,
        np.array([[4]], dtype=np.int64),
        np.array([[0]], dtype=np.int64),
        (4,),
        (4,),
        (0,),
        (None,),
        state=0,
        leaves=request.leaves,
        leaf_amounts={
            "offered": amounts,
            "delivered": amounts,
            "lost_capacity": zero,
            "lost_path": zero,
            "excused": zero,
        },
    )
    with pytest.raises(ValueError, match="placement loads require every forwarding scope"):
        n.attach(model, request, n.Result(request.token, Fraction(1), (study,)))
