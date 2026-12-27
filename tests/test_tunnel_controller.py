"""The tunnel controller of a time question: what binds it, and what a run records of it."""

import json
import re
from dataclasses import replace
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

import netlab_model as n

BACKBONE = """\
units: {rate: Gb/s, time: ms, resolution: 1}
network:
  nodes: {R: {asn: 65000}, E1: {asn: 65000}, E2: {asn: 65000}, X: {asn: 65100}}
  links:
    R-E1: {ends: [R, E1], metric: 10}
    R-E2: {ends: [R, E2], metric: 20}
    E1-E2: {ends: [E1, E2], metric: 5}
    E1-X: {ends: [E1, X]}
    E2-X: {ends: [E2, X]}
rules:
  - {nodes: '**', set: {detection_time: 20, fib_update_time: 50, local_repair: true, switchover: false}}
  - {links: '**', set: {delay: 1, capacity: 100}}
domains:
  wan:
    nodes: '**'
    spf_delay: 10
    decision_delay: 10
    controller_delay: 1000
    forwarding: {routing: bgp, igp: shortest_paths, admission: none}
    meshes:
      gold: {demands: {match: {attrs.class: gold}}, count: 2, routing: centralized_te, admission: none}
demands:
  gold: {source: R, destination: X, rate: 40, attrs: {class: gold}}
  rest: {source: R, destination: X, rate: 10}
failures: {cut: {links: R-E1, effect: down}}
questions:
  loss: {type: loss_over_time, demands: '**', failures: cut, horizon: 60000}
  tunnels: {type: loss_over_time, demands: gold, failures: cut, horizon: 60000, controller_phase: 15000}
  plain: {type: loss_over_time, demands: rest, failures: cut, horizon: 60000}
"""


def model(*edits: tuple[str, str]) -> n.Model:
    text = BACKBONE
    for old, new in edits:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    return n.build_model(n.read_document(text, name="backbone.yaml"))


def test_the_controller_reads_a_period_after_zero_unless_the_question_says_when() -> None:
    loss = n.ask(model(), "loss").controller
    assert loss is not None and (loss.period, loss.delay, loss.phase) == (30000, 1000, 30000)
    assert loss.forwarding.routing == "bgp"
    tunnels = n.ask(model(), "tunnels").controller
    assert tunnels is not None and (tunnels.period, tunnels.phase) == (30000, 15000)
    assert n.ask(model(), "plain").controller is None


def test_the_default_period_follows_the_time_unit_and_the_phase_follows_the_period() -> None:
    seconds = model(("time: ms", "time: s"), ("60000}\n  tunnels", "60}\n  tunnels"))
    controller = n.ask(seconds, "loss").controller
    assert controller is not None and (controller.period, controller.phase) == (30, 30)
    short = n.ask(
        model(("controller_delay: 1000", "controller_delay: 0\n    controller_period: 2500.5")), "loss"
    )
    assert short.controller is not None
    assert (short.controller.period, short.controller.delay) == (Fraction(5001, 2), 0)
    assert short.controller.phase == short.controller.period


@pytest.mark.parametrize("period", [30000, 2501, 0.3])
def test_a_word_for_the_phase_follows_the_period(period: float) -> None:
    exact = Fraction(str(period))
    for written, phase, mode in (
        ("worst", exact, "worst"),
        ("mean", exact / 2, "mean"),
        (period, exact, "given"),
    ):
        bound = model(
            ("controller_delay: 1000", f"controller_delay: 1000\n    controller_period: {period}"),
            ("controller_phase: 15000", f"controller_phase: {written}"),
        )
        controller = n.ask(bound, "tunnels").controller
        assert controller is not None and (controller.phase, controller.mode) == (phase, mode)
        assert controller.record() == {"period": exact, "delay": 1000, "phase": phase, "mode": mode}


def test_an_unwritten_phase_is_the_worst_and_another_word_is_refused_at_its_place() -> None:
    controller = n.ask(model(), "loss").controller
    assert controller is not None and controller.mode == "worst"
    with pytest.raises(n.Refused) as caught:
        model(("controller_phase: 15000", "controller_phase: best"))
    (issue,) = caught.value.refusals
    assert issue.message == (
        "question 'tunnels' controller_phase: invalid value 'best'. Write one of: worst, mean"
    )
    line = next(i for i, text in enumerate(BACKBONE.splitlines(), 1) if "controller_phase" in text)
    assert (issue.places[0].source, issue.places[0].line) == ("backbone.yaml", line)


def test_a_question_whose_demands_are_all_in_meshes_still_gets_the_bgp_plan() -> None:
    request = n.ask(model(), "tunnels")
    assert [policy.mesh for policy in request.forwarding_models] == ["gold"]
    assert request.bgp is not None
    assert len(request.bgp.igp_links) == 3


@pytest.mark.parametrize(
    ("question", "edit", "rule", "message"),
    [
        (
            "loss",
            ("    controller_delay: 1000\n", ""),
            "missing-fact",
            "Write controller_delay on 'wan'",
        ),
        (
            "tunnels",
            ("controller_phase: 15000", "controller_phase: 30001"),
            "range",
            "question 'tunnels': controller_phase 30001 must be at most the period 30000 "
            "of the controller in 'wan'",
        ),
        (
            "plain",
            ("demands: rest, failures: cut,", "demands: rest, failures: cut, controller_phase: 1,"),
            "rule-refused",
            "question 'plain': controller_phase has no effect, because no demand of it uses a mesh",
        ),
        (
            "tunnels",
            ("    forwarding: {routing: bgp, igp: shortest_paths, admission: none}\n", ""),
            "presence",
            "wan: write forwarding on the domain. In a time question its meshes rely on its routing",
        ),
    ],
)
def test_what_is_refused(question: str, edit: tuple[str, str], rule: str, message: str) -> None:
    with pytest.raises(n.Refused) as caught:
        n.ask(model(edit), question)
    (issue,) = caught.value.refusals
    assert (issue.rule, issue.message) == (rule, message)


@pytest.mark.parametrize("phase", [0, -1])
def test_the_first_read_is_after_zero(phase: int) -> None:
    with pytest.raises(n.Refused, match="controller_phase"):
        model(("controller_phase: 15000", f"controller_phase: {phase}"))


GOLD: dict[str, Any] = {
    "mesh": "wan/gold",
    "head": "R",
    "tail": "E1",
    "links": ({"link": "R-E1"},),
    "lsps": (0, 1),
}
AROUND = {**GOLD, "links": ({"link": "R-E2"}, {"link": "E1-E2"})}
EVENTS: tuple[dict[str, Any], ...] = (
    {
        "instant": 0,
        "position": 1,
        "element": {"link": "R-E1"},
        "kind": "failed",
        "cause": "cut",
        "change": {"down": {"links": ("R-E1",)}},
    },
    {
        "instant": 0,
        "position": 2,
        "element": {"tunnel": GOLD},
        "kind": "tunnel_down",
        "cause": {"link": "R-E1"},
    },
    {
        "instant": 31050,
        "position": 1,
        "element": {"domain": "wan"},
        "kind": "tunnels_installed",
        "cycle": 1,
        "read": 30000,
        "removed": (GOLD,),
        "added": (AROUND,),
    },
)


def answer(
    bound: n.Model, run: dict[str, Any], events: tuple[dict[str, Any], ...], *, loads: bool = False
) -> n.Answer[n.TimeStudy]:
    request = n.ask(bound, "loss")
    assert request.time is not None
    names = ("gold", "rest")
    period = (0, 60000)
    context = {
        "model": {
            "digest": n.view_digest(bound),
            "document_digest": "sha256:" + sha256(n.write_model(bound).encode()).hexdigest(),
        },
        "question": "loss",
        "study": "cut",
    }
    units = request.network.units
    metadata = {
        "status": "converged",
        "horizon": 60000,
        "covered": period,
        "time_unit": "ms",
        "rate_unit": units.rate,
        "precision": units.precision,
        "quiet_time": 0,
        **run,
    }
    healthy = n.TimeRunResult(
        {**context, "case": 0, "control": True},
        metadata,
        tuple({"period": period, "leaf": {"demand": d, "expansion": 0}, "volume": 0} for d in names),
        tuple({"period": period, "demand": d, "duration": 0} for d in names),
        None,
        {"start": 31050},
        (),
    )
    cut = replace(healthy, context={**context, "case": 1}, events=events)
    study = n.TimeStudy((healthy, cut))
    if loads:
        idle = ((n.LoadInterval(*period, 0, 100),),) * 2
        series = (n.LoadSeries(("domain", "wan"), idle),)
        rows = tuple(replace(row, loads=series) for row in study.runs)
        study = n.TimeStudy(rows, scopes=request.network.bind_loads(("R-E1",)))
    return n.attach(bound, request, n.Result(request.token, Fraction(1), (study,)))


CONTROLLER = {"controller": {"period": 30000, "delay": 1000, "phase": 30000, "mode": "worst"}}


def test_a_run_with_tunnels_is_written_and_read(tmp_path: Path) -> None:
    bound = model()
    document = n.project_answers(bound, [answer(bound, CONTROLLER, EVENTS)], versions={"netlab-sim": "0"})
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    _, run = n.read_answers(path)["answers"][0]["result"]["studies"][0]["runs"]
    assert run["run"]["controller"] == CONTROLLER["controller"]
    down, installed = run["events"][1:]
    assert down["element"]["tunnel"]["links"] == [{"link": "R-E1"}]
    assert installed["added"][0]["links"] == [{"link": "R-E2"}, {"link": "E1-E2"}]


def test_a_run_with_tunnels_can_leave_the_loss_of_its_load_series_unrecorded() -> None:
    bound = model()
    recorded = answer(bound, CONTROLLER, EVENTS, loads=True)
    document = n.project_answers(bound, [recorded], versions={"netlab-sim": "0"})
    assert n.build_answers(document) == document
    for run in document["answers"][0]["result"]["studies"][0]["runs"]:
        assert run["loads"][0]["loss"] is None
        del run["loads"][0]["loss"]
    with pytest.raises(ValueError, match=r"runs/0/loads/0/loss: required field is missing"):
        n.build_answers(document)


@pytest.mark.parametrize(
    "run",
    [
        {},
        {"controller": {**CONTROLLER["controller"], "phase": 15000}},
        {"controller": {**CONTROLLER["controller"], "mode": "given"}},
    ],
    ids=["missing", "other phase", "other mode"],
)
def test_a_run_records_the_controller_of_its_request(run: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="time run controller does not match the request"):
        answer(model(), run, ())


def test_an_event_names_a_tunnel_over_links_of_the_model() -> None:
    bound = model()
    wrong = {**EVENTS[1], "element": {"tunnel": {**GOLD, "links": ({"link": "R-E9"},)}}}
    with pytest.raises(ValueError, match=re.escape("events/1/element: unknown wire 'R-E9'")):
        answer(bound, CONTROLLER, (EVENTS[0], wrong))


def test_the_records_compare_by_value() -> None:
    tunnel = n.Tunnel("gold", 0, 1, (0,), (0, 1))
    assert tunnel == replace(tunnel) and tunnel != replace(tunnel, lsps=(1, 2))
    assert n.TunnelOffer("gold", 0, 1, 0) == n.TunnelOffer("gold", 0, 1, Fraction(0))


@pytest.mark.parametrize("question", ["plain", "tunnels", "loss"])
def test_check_selected_routing_before_requesting_timers(question: str) -> None:
    bound = model(
        ("bgp, igp: shortest_paths", "centralized_te"),
        (", resolution: 1", ""),
        ("detection_time: 20, ", ""),
        ("    controller_delay: 1000\n", ""),
    )
    with pytest.raises(n.Refused, match="does not implement centralized_te") as error:
        n.ask(bound, question)
    (reason,) = error.value.refusals
    assert reason.elements == ("wan",)
    assert reason.places[0].key_path == ("domains", "wan", "forwarding", "routing")


@pytest.mark.parametrize(
    ("demands", "lsps", "shares"),
    [
        # Each demand continues where the one before it stopped.
        ((1, 1), 2, ((1, 0), (0, 1))),
        ((2, 2), 3, ((1, 1, 0), (1, 0, 1))),
        ((3, 1, 2), 4, ((1, 1, 1, 0), (0, 0, 0, 1), (1, 1, 0, 0))),
        ((0, 5), 3, ((0, 0, 0), (2, 2, 1))),
        ((1, 1), 1, ((1,), (1,))),
    ],
)
def test_demands_share_the_lsps_in_one_sequence(
    demands: tuple[int, ...], lsps: int, shares: tuple[tuple[int, ...], ...]
) -> None:
    first = 0
    for units, share in zip(demands, shares, strict=True):
        assert n.lsp_units(first, units, lsps) == share
        first += units


def test_a_share_counts_the_units_whose_numbers_fall_on_the_lsp() -> None:
    for lsps in range(1, 6):
        for first in range(12):
            for units in range(12):
                numbers = [x % lsps for x in range(first, first + units)]
                assert n.lsp_units(first, units, lsps) == tuple(map(numbers.count, range(lsps)))


def expected(
    placed: list[n.Tunnel], measured: dict[tuple[str, str, int], int]
) -> dict[tuple[str, str, int], n.Number]:
    """`expected_loads` by mesh, link and sending node, with `IN_USE` installed.

    `RATES` enter the mesh. The numbers are the rows of `NODES` and `LINKS`.
    """
    request = n.ask(model(), "loss")
    names = dict(enumerate(LINKS))
    assert request.model.links.address(list(names)) == LINKS
    assert request.model.nodes.address([0, 1, 2]) == NODES
    topology = [
        n.TopologyEdge(
            row,
            node,
            1,
            200,
            tuple((0, m, rate) for (m, *at), rate in measured.items() if at == [name, node]),
        )
        for row, name in names.items()
        for node in range(3)
    ]
    offers = [n.TunnelOffer("gold", *ends, rate) for ends, rate in RATES.items()]
    loads = n.expected_loads(request, topology, offers, IN_USE, placed)
    return {(mesh, names[row], node): rate for (mesh, row, node), rate in loads.items()}


NODES = ["E1", "E2", "R"]
LINKS = ["E1-E2", "E1-X", "E2-X", "R-E1", "R-E2"]
RATES = {(2, 0): 6, (2, 1): 3}
DIRECT, VIA_E2 = (3,), (4, 0)
"""The ways from R to E1. The second one passes R-E2 as LSPs to E2 do."""
IN_USE = [n.Tunnel("gold", 2, 0, DIRECT, (0, 1)), n.Tunnel("gold", 2, 1, (4,), (0,))]
MEASURED = {("gold", "R-E1", 2): 4, ("gold", "R-E2", 2): 2, ("bulk", "R-E1", 2): 9}


def test_lsps_that_stay_count_with_their_measured_load() -> None:
    assert expected(IN_USE, MEASURED) == {("gold", "R-E1", 2): 4, ("gold", "R-E2", 2): 2}


def test_only_the_lsps_that_move_are_planned() -> None:
    # LSP 1 to E1 moves with its 3 units. The 3 of LSP 0 can all be among the 4 measured.
    split = [n.Tunnel("gold", 2, 0, DIRECT, (0,)), n.Tunnel("gold", 2, 0, VIA_E2, (1,))]
    assert expected([*split, IN_USE[1]], MEASURED) == {
        ("gold", "R-E1", 2): 3,
        ("gold", "R-E2", 2): 2 + 3,
        ("gold", "E1-E2", 1): 3,
    }


def test_an_lsp_with_other_units_is_planned() -> None:
    # Without LSP 1, LSP 0 carries all 6 units on the path it had.
    alone = [n.Tunnel("gold", 2, 0, DIRECT, (0,)), IN_USE[1]]
    assert expected(alone, MEASURED) == {("gold", "R-E1", 2): 6, ("gold", "R-E2", 2): 2}
