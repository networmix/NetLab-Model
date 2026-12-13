"""Recorded hop spellings and the local wires they select."""

from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from _netgraph import netgraph_replay

from netlab_model import (
    BoundTable,
    Index,
    Refused,
    ask,
    attach,
    build_model,
    build_results,
    forwarding_records,
    read_model,
    read_results,
    view_digest,
    write_model,
)

_VIEW = "sha256:6aafaa9689f7cf9bfa440174aefb0c5861c462a7e700e10ead428740c49e0830"
_INPUT = f"""
network:
  nodes: {{s: {{}}, a: {{}}, m: {{}}, z: {{}}}}
  links:
    fan: {{ends: [s, [a, z]], capacity: 10}}
    mid: {{ends: [s, m], capacity: 10}}
domains:
  one: {{nodes: [s, a, m, z], links: [fan, mid], forwarding: {{routing: shortest_paths, admission: none}}}}
demands:
  traffic: {{source: s, destination: z, rate: 3}}
results:
  given:
    model: {{digest: '{_VIEW}', producer: local fixture}}
    forwarding:
      - {{node: s, domain: one, destination: z, next_hops: HOPS}}
      - {{node: a, domain: one, destination: z, action: drop}}
      - {{node: m, domain: one, destination: z, action: drop}}
      - {{node: z, domain: one, destination: z, action: receive}}
questions:
  fit:
    type: placement
    demands: traffic
    forwarding: {{table: given, domain: {{s: one}}}}
"""


def test_hop_sorts_by_first_wire_and_keeps_all_local_wires(tmp_path: Path) -> None:
    # The order of the wires is fan to a, mid to m, fan to z.
    source = tmp_path / "model.yaml"
    source.write_text(
        _INPUT.replace("HOPS", "[{link: fan, from: s, to: z}, {link: mid}, {link: fan, from: s, to: a}]")
    )
    model = read_model(source)
    source.write_text(write_model(model))
    request = ask(read_model(source), "fit")
    table = request.forwarding
    assert isinstance(table, BoundTable)
    (key,) = (key for key in table.keys if key.action == "next_hops")
    assert tuple(model.links.identity(link) for link in key.hops) == (
        "fan (a, s)",
        "mid (m, s)",
        "fan (s, z)",
    )
    assert request.solver == "netgraph"
    assert request.forwarding_models[0].admission == "none"
    assert request.domain == {"s": "one"}
    study = attach(request.model, request, netgraph_replay(request, 1)).studies[0]
    assert study.value("delivered", 0) == [1]
    assert study.leaf_value("offered", 0) == [3]
    assert study.leaf_value("delivered", 0) == [1]
    assert study.leaf_value("dropped", 0) == [2]


def test_hops_sharing_a_local_wire_are_refused_at_both_entries(tmp_path: Path) -> None:
    source = tmp_path / "model.yaml"
    source.write_text(
        _INPUT.replace("HOPS", "[{link: fan, from: s, to: a}, {link: fan, from: s, to: a, weight: 1}]")
    )
    model = read_model(source)
    with pytest.raises(Refused) as error:
        ask(model, "fit")
    (refusal,) = error.value.refusals
    assert refusal.rule == "stated-twice"
    assert "fan (a, s)" in refusal.message
    assert "once" in refusal.message
    prefix = ("results", "given", "forwarding", Index(0), "next_hops")
    assert tuple(place.key_path for place in refusal.places) == (
        (*prefix, Index(0)),
        (*prefix, Index(1)),
    )


def test_failed_selection_with_a_name_and_recursive_address_keeps_the_named_holder() -> None:
    document = cast(
        dict[str, Any],
        yaml.safe_load("""
network:
  nodes: {s: {}, t: {}}
  links:
    h: {ends: [s, t], links: {a: {capacity: 6}, b: {capacity: 4}}}
    u: {ends: [s, t], capacity: 1}
domains: {one: {nodes: [s, t], transit: false, forwarding: {routing: shortest_paths}}}
demands: {d: {source: s, destination: t, rate: 1}}
results:
  cut:
    model: {producer: fixture}
    case: {down: [{links: [h, '**']}]}
    forwarding:
      - {node: s, domain: one, destination: t, action: drop}
      - {node: t, domain: one, destination: t, action: receive}
questions: {fit: {type: placement, demands: d, forwarding: {table: cut}}}
"""),
    )
    model = build_model({k: v for k, v in document.items() if k != "results"})
    cut = document["results"]["cut"]
    cut["model"]["digest"] = view_digest(model)
    model = build_model({k: v for k, v in document.items() if k != "results"})
    model = build_model(document)
    table = ask(model, "fit").forwarding
    assert isinstance(table, BoundTable)
    assert model.links.address(table.capture.down.links) == ["h", "h/a", "h/b", "u"]


def test_bound_column_is_used_in_snapshot_names_and_rows(tmp_path: Path) -> None:
    source = tmp_path / "model.yaml"
    source.write_text(
        _INPUT.replace("  given:\n", "  given:\n    expand: {vars: [{device: [s]}]}\n")
        .replace("node: s,", "node: $device,")
        .replace("table: given,", "table: 'given[s]',")
        .replace("HOPS", "[{link: fan, from: s, to: z}, {link: mid}, {link: fan, from: s, to: a}]")
    )
    model = read_model(source)
    table = ask(model, "fit").forwarding
    assert isinstance(table, BoundTable)
    assert table.name == "given[s]"
    (key,) = (key for key in table.keys if key.action == "next_hops")
    assert model.nodes.address([key.node]) == ["s"]


def test_block_handoff_checks_its_second_router() -> None:
    document = cast(
        dict[str, Any],
        yaml.safe_load("""
network: {nodes: {H: {nodes: {x: {}, y: {}}}, t: {}, u: {}}}
domains:
  one: {nodes: [H, t], transit: false, forwarding: {routing: shortest_paths}}
  other: {nodes: [H/x, u], transit: false, forwarding: {routing: shortest_paths}}
demands: {d: {source: H/x, destination: t, rate: 1}}
results:
  table:
    model: {producer: fixture}
    forwarding:
      - {node: H, domain: one, destination: t, hand_to: other}
questions: {fit: {type: placement, demands: d, forwarding: {table: table}}}
"""),
    )
    model = build_model({k: v for k, v in document.items() if k != "results"})
    table = document["results"]["table"]
    table["model"]["digest"] = view_digest(model)
    with pytest.raises(Refused) as error:
        ask(build_model(document), "fit")
    (issue,) = error.value.refusals
    assert issue.rule == "no-router"
    assert issue.elements == ("#1", "H/y")
    assert issue.places[0].key_path == ("results", "table", "forwarding", Index(0), "hand_to")


def test_study_records_each_case_and_replays_a_results_file(tmp_path: Path) -> None:
    fixture = Path(__file__).parent / "data/statement/s-table.yaml"
    document = cast(dict[str, Any], yaml.safe_load(fixture.read_text()))
    question = document["questions"]["study"]
    digest = view_digest(build_model(document))
    for table in document["results"].values():
        table["model"]["digest"] = digest
    model = build_model(document)
    request = ask(model, "study")
    answer = attach(model, request, netgraph_replay(request, 1))
    study = answer.studies[0]
    assert study.table(0) == "healthy"
    assert study.table(1) == "cut"
    assert study.value("delivered", 0) == [6]
    assert study.value("delivered", 1) == [4]
    names = {(0, case): f"recorded-{case}" for case in (0, 1)}
    recorded = forwarding_records(answer, names, producer="fixture replay")
    path = tmp_path / "results.yaml"
    path.write_text(yaml.safe_dump(recorded))
    question["forwarding"]["table"] = list(names.values())
    with_external = build_model(document)
    request = ask(with_external, "study", results=read_results(path))
    assert request == ask(with_external, "study", results=build_results(recorded))
    changed = cast(dict[str, Any], yaml.safe_load(path.read_text()))
    changed["results"]["recorded-1"]["model"]["producer"] = "another fixture"
    assert request != ask(with_external, "study", results=build_results(changed))
    study = attach(with_external, request, netgraph_replay(request, 1)).studies[0]
    assert study.table(1) == "recorded-1"
    assert study.value("delivered", 1) == [4]


def test_multi_table_request_keeps_the_written_forwarding_and_admission(tmp_path: Path) -> None:
    cases = cast(
        dict[str, list[dict[str, Any]]],
        yaml.safe_load((Path(__file__).parent / "data/cases-tables.yaml").read_text()),
    )
    case = next(case for case in cases["cases"] if case["id"] == "A01-a-question-binds-its-table")
    source = tmp_path / "study.yaml"
    source.write_text(
        case["docs"][0].rstrip()
        + "\n"
        + "  study-lossy: {type: placement, demands: traffic, failures: [p-cut], "
        + "forwarding: {table: [healthy, cut]}}\n"
    )
    document = yaml.safe_load(source.read_text())
    document["domains"]["amber"]["forwarding"] = {"routing": "shortest_paths", "admission": "none"}
    digest = view_digest(build_model(document))
    for table in document["results"].values():
        table["model"]["digest"] = digest
    source.write_text(yaml.safe_dump(document, sort_keys=False))
    model = read_model(source)
    request = ask(model, "study-lossy")
    assert request.forwarding == {"table": ("healthy", "cut")}
    assert request.forwarding_models[0].admission == "none"
    (study,) = attach(model, request, netgraph_replay(request)).studies
    assert [study.value("delivered", case) for case in (0, 1)] == [[6], [4]]


@pytest.mark.parametrize("question", ["study", "healthy-only"])
def test_table_study_refuses_single_directions_before_matching(question: str, tmp_path: Path) -> None:
    fixture = Path(__file__).parent / "data/statement/s-table.yaml"
    doc = cast(dict[str, Any], yaml.safe_load(fixture.read_text()))
    doc["failures"]["p-cut"]["from"] = "b"
    digest = view_digest(build_model(doc))
    for table in doc["results"].values():
        table["model"]["digest"] = digest
    path = tmp_path / "directional-study.yaml"
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    for model in (build_model(doc), read_model(path)):
        with pytest.raises(Refused) as refused:
            ask(model, question)
        (issue,) = refused.value.refusals
        assert issue.rule == "presence"
        assert "p (b, t) from b" in issue.message
