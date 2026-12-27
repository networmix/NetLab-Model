"""Bind the tunnel controller of a time question and define what it exchanges with a simulator."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from fractions import Fraction
from math import ceil
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, cast

from ._forwarding import ForwardingReader
from ._integer_text import model_number
from ._question_reading import written_field
from ._records import Number, RecordValue, refuse
from ._time import check_time_routing
from ._time_facts import fact_place, required_fact

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ._forwarding import ForwardingModel
    from ._model import Model
    from ._placement import Request
    from ._time import TimeRequest

Exact = int | Fraction

_PERIOD_S = 30


@dataclass(frozen=True, slots=True)
class TunnelController:
    """When the controller of a domain's meshes reads the network, in the model's time unit."""

    domain: int
    forwarding: ForwardingModel
    """The domain's own forwarding, which the tunnel ends and the controller rely on."""
    period: Number
    delay: Number
    """From a read until the routers have the new tunnels to install."""
    phase: Number
    """From time zero to the first read."""
    mode: Literal["worst", "mean", "given"]
    """How the question chose the phase: a whole period, half a period or a number."""

    def record(self) -> Mapping[str, RecordValue]:
        """The fields a run writes as ``run.controller``."""
        return MappingProxyType(
            {"period": self.period, "delay": self.delay, "phase": self.phase, "mode": self.mode}
        )


@dataclass(frozen=True, slots=True)
class TopologyEdge:
    """One direction of a link as the controller sees it."""

    link: int
    from_: int
    metric: int
    capacity: Exact
    loads: tuple[tuple[int, str | None, Exact], ...]
    """What it carries: a priority, the mesh whose tunnels carry it or None, and its rate."""


@dataclass(frozen=True, slots=True)
class TunnelOffer:
    """The traffic one router sends into a mesh toward one tail. Zero still asks for tunnels."""

    mesh: str
    head: int
    tail: int
    rate: Exact


@dataclass(frozen=True, slots=True)
class Tunnel:
    """The LSPs of one head and tail in a mesh that take the same strict path.

    The links are model rows in order from the head. The LSPs of a mesh from a
    head to a tail are numbered from 0, and `lsps` holds the numbers on this path.
    """

    mesh: str
    head: int
    tail: int
    links: tuple[int, ...]
    lsps: tuple[int, ...]


def lsp_units(first: int, units: int, lsps: int) -> tuple[int, ...]:
    """Share whole units among the LSPs that a head has in a mesh toward a tail.

    All traffic that enters these LSPs is numbered in one sequence, demand after
    demand in the order of their addresses and leaves. Unit `x` takes the LSP at
    position `x % lsps` of those in use, in the order of their numbers. Return how
    many of the `units` that start at number `first` each LSP takes.
    """
    end = first + units
    return tuple((end - j + lsps - 1) // lsps - (first - j + lsps - 1) // lsps for j in range(lsps))


def expected_loads(
    request: Request,
    topology: Iterable[TopologyEdge],
    offers: Iterable[TunnelOffer],
    installed: Iterable[Tunnel],
    placed: Iterable[Tunnel],
) -> dict[tuple[str, int, int], Exact]:
    """What the meshes of `offers` will put on links, by mesh, link and sending node.

    An LSP stays if `placed` has it on the path it takes in `installed`, with as many
    units. What such LSPs carry is measured in the `topology`, together for a mesh. An
    LSP that moves will carry its units along its whole path, as far as one can know.
    On a link that it leaves, the measured load counts up to the units of those that stay.
    """
    network = request.network
    resolution = network.units.resolution
    assert not isinstance(resolution, str), "a simulator needs an explicit resolution"
    unit = Fraction(resolution)
    ends = dict(
        zip(
            network.link_rows.tolist(),
            zip(network.a.tolist(), network.b.tolist(), strict=True),
            strict=True,
        )
    )
    sent = {(offer.mesh, offer.head, offer.tail): ceil(Fraction(offer.rate) / unit) for offer in offers}

    def units(
        tunnels: Iterable[Tunnel],
    ) -> dict[tuple[tuple[str, int, int], int], tuple[tuple[int, ...], int]]:
        """The path and the units of every LSP."""
        groups: dict[tuple[str, int, int], dict[int, tuple[int, ...]]] = defaultdict(dict)
        for t in tunnels:
            groups[t.mesh, t.head, t.tail].update(dict.fromkeys(t.lsps, t.links))
        return {
            (group, number): (paths[number], share)
            for group, paths in groups.items()
            for number, share in zip(sorted(paths), lsp_units(0, sent.get(group, 0), len(paths)), strict=True)
        }

    before, after = units(installed), units(placed)
    stay: dict[tuple[str, int, int], int] = defaultdict(int)
    move: dict[tuple[str, int, int], int] = defaultdict(int)
    for lsp, (path, share) in after.items():
        loads = stay if before.get(lsp) == (path, share) else move
        (mesh, node, _), _ = lsp
        for link in path:
            loads[mesh, link, node] += share
            a, b = ends[link]
            node = b if node == a else a
    measured = {
        (mesh, edge.link, edge.from_): ceil(Fraction(rate) / unit)
        for edge in topology
        for _, mesh, rate in edge.loads
        if mesh is not None
    }
    total = {
        key: min(measured.get(key, 0), stay.get(key, 0)) + move.get(key, 0)
        for key in stay.keys() | move.keys()
    }
    return {key: model_number(count * unit) for key, count in total.items() if count}


def tunnel_controller(
    model: Model, question: int, time: TimeRequest, policies: Sequence[ForwardingModel]
) -> TunnelController | None:
    """Bind the controller of the meshes this question uses, or None if it uses none."""
    meshes = [policy for policy in policies if policy.mesh is not None]
    phase = written_field(model.questions, question, "controller_phase")
    if not meshes:
        if phase is not None:
            name = model.questions.addresses[question]
            raise refuse(
                "rule-refused",
                f"question {name!r}: controller_phase has no effect, because no demand of it uses a mesh",
                fact_place(model, model.questions, question, "controller_phase"),
                elements=(name,),
            )
        return None
    domains = model.domains
    rows = sorted({cast(int, policy.domain) for policy in meshes})
    names = tuple(domains.address(rows))
    if len(rows) > 1:
        raise refuse(
            "not-implemented",
            f"Time questions use the meshes of one domain. Found {', '.join(names)}",
            *(policy.place() for policy in meshes),
            elements=names,
        )
    (domain,), (name,) = rows, names
    forwarding = ForwardingReader(model).read(domain).forwarding
    if forwarding is None:
        raise refuse(
            "presence",
            f"{name}: write forwarding on the domain. In a time question its meshes rely on its routing",
            meshes[0].place(),
            elements=(name,),
        )
    check_time_routing(model, forwarding)
    delay = model_number(cast(Number, required_fact(model, domains, domain, "controller_delay")))
    written = written_field(domains, domain, "controller_period")
    second = 1000 if time.unit == "ms" else 1
    period = _PERIOD_S * second if written is None else model_number(cast(Number, written))
    mode: Literal["worst", "mean", "given"] = "given"
    if phase is None or phase == "worst":
        mode, first = "worst", period
    elif phase == "mean":
        mode, first = "mean", model_number(Fraction(period, 2))
    else:
        first = model_number(cast(Number, phase))
    if first > period:
        question_name = model.questions.addresses[question]
        raise refuse(
            "range",
            f"question {question_name!r}: controller_phase {first} must be at most the period {period} "
            f"of the controller in {name!r}",
            fact_place(model, model.questions, question, "controller_phase"),
            elements=(question_name, name),
        )
    return TunnelController(domain, forwarding, period, delay, first, mode)
