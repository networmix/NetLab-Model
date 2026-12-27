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
    loads: tuple[tuple[int, Exact, Exact], ...]
    """What it carries: a priority, its rate outside the tunnels and its rate inside."""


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


def tunnel_loads(
    request: Request, offers: Iterable[TunnelOffer], tunnels: Iterable[Tunnel]
) -> dict[tuple[int, int], Exact]:
    """What offers put on links over their tunnels, by link and sending node.

    Each tunnel carries the share of its LSPs along its whole path, also over a
    full link. The rates are whole units of the question's resolution.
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
    groups: dict[tuple[str, int, int], list[Tunnel]] = defaultdict(list)
    for tunnel in tunnels:
        groups[tunnel.mesh, tunnel.head, tunnel.tail].append(tunnel)
    loads: dict[tuple[int, int], int] = defaultdict(int)
    for offer in offers:
        group = groups.get((offer.mesh, offer.head, offer.tail), [])
        numbers = sorted(number for tunnel in group for number in tunnel.lsps)
        shares = lsp_units(0, ceil(Fraction(offer.rate) / unit), len(numbers))
        units = dict(zip(numbers, shares, strict=True))
        for tunnel in group:
            node, share = tunnel.head, sum(units[number] for number in tunnel.lsps)
            for link in tunnel.links:
                loads[link, node] += share
                a, b = ends[link]
                node = b if node == a else a
    return {edge: model_number(units * unit) for edge, units in loads.items() if units}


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
