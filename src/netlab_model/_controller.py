"""Bind the tunnel controller of a time question and define what it exchanges with a simulator."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, cast

from ._forwarding import ForwardingReader
from ._integer_text import model_number
from ._question_reading import written_field
from ._records import Number, RecordValue, refuse
from ._time_facts import fact_place, required_fact

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ._forwarding import ForwardingModel
    from ._model import Model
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
    loads: tuple[tuple[int, Exact], ...]
    """The traffic beside the meshes that it carries, as priorities and rates."""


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


def check_mesh_domain(model: Model, meshes: Sequence[ForwardingModel]) -> tuple[int, ...]:
    """The row of the domain that holds the meshes of a time question, if it uses any."""
    rows = tuple(sorted({cast(int, policy.domain) for policy in meshes}))
    if len(rows) > 1:
        names = tuple(model.domains.address(rows))
        raise refuse(
            "not-implemented",
            f"Time questions use the meshes of one domain. Found {', '.join(names)}. NetLab-Sim runs "
            "one routing domain. Put all nodes and meshes into one, or, if no link, demand or shared risk "
            "joins the domains, write a model for each",
            *(policy.place() for policy in meshes),
            elements=names,
        )
    return rows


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
    (domain,) = check_mesh_domain(model, meshes)
    name = domains.addresses[domain]
    forwarding = ForwardingReader(model).read(domain).forwarding
    if forwarding is None:
        raise refuse(
            "presence",
            f"{name}: write forwarding on the domain. In a time question its meshes rely on its routing",
            meshes[0].place(),
            elements=(name,),
        )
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
