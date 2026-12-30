"""Derive what BGP runs on in a routing domain, and judge the drains and policies written for it."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, NoReturn, cast

import numpy as np

from ._arrays import frozen_array
from ._columns import State
from ._integer_text import model_number
from ._layout import concat
from ._link_directions import LinkDirections
from ._members import IntArray
from ._order import strong_components
from ._question_reading import written_field
from ._records import Number, Place, RecordValue, Refusal, Refused, refuse
from ._routing import drain_domains, routing_mask
from ._size import TooLarge, admit, row_limit
from ._time_facts import fact_place, required_fact

if TYPE_CHECKING:
    from ._forwarding import ForwardingModel
    from ._maintenance import PlanState
    from ._model import Model
    from ._placement import Request, RequestNetwork

# The private 32-bit AS numbers (RFC 6996).
_PRIVATE_ASNS = range(4200000000, 4294967295)


@dataclass(frozen=True, slots=True, eq=False)
class BgpSessions:
    """One position per session: eBGP in the order of the links, then iBGP."""

    a: IntArray
    b: IntArray
    link: IntArray
    """The link whose two ports an eBGP session joins, or -1 for iBGP between two loopbacks."""


@dataclass(frozen=True, slots=True, eq=False)
class BgpPlan:
    """What the intact network runs. A failure closes a session and does not change this plan."""

    domain: int
    asn: Mapping[int, int]
    part: Mapping[int, int]
    """The part of its AS that a router is in, named by the first router of the part.

    The routers of a part have an IGP path to each other. An AS can have several parts. Each has iBGP
    sessions and LSPs of its own."""
    own_only: frozenset[int]
    """The routers that announce only routes with an empty AS path over eBGP."""
    allowas_in: Mapping[int, int]
    """How many times each router accepts its own AS number in a path."""
    sessions: BgpSessions
    igp_links: tuple[int, ...]
    """The links inside an AS. The IGP runs on these and no others."""
    drain_asn: int
    """The AS number a drained router puts into the paths it sends inside its own AS."""
    forwarding: ForwardingModel
    """The domain's own forwarding, which the LSPs of meshes rely on."""
    decision_delay: Number | None
    """None in a static question, as is `spf_delay`."""
    spf_delay: Number | None


def check_protocol_domain(model: Model, network: RequestNetwork, policy: ForwardingModel) -> None:
    assert policy.domain is not None
    nodes, domain = model.nodes, policy.domain
    name = model.domains.addresses[domain]
    routing = policy.place(("routing",))
    if len(network.routing_domains) != 1:
        names = tuple(model.domains.address(routing_mask(model.domains).nonzero()[0]))
        raise refuse(
            "not-implemented",
            f"{policy.routing} needs one routing domain. Found {', '.join(names)}. Put all nodes into one",
            routing,
            elements=names,
        )
    routers = sorted(map(int, network.leaves))
    if outside := set(routers).difference(map(int, model.domains.relation("routers").targets_at(domain))):
        names = tuple(nodes.address(sorted(outside)))
        raise refuse(
            "not-implemented",
            f"{name}: {policy.routing} needs one routing domain that holds every node. "
            f"Outside it: {', '.join(names)}",
            routing,
            elements=(name, *names),
        )


def check_protocol_messages(model: Model, network: RequestNetwork, policy: ForwardingModel) -> None:
    """Check the facts of a time question about when messages of the protocol arrive and are acted on."""
    assert policy.domain is not None
    links = model.links
    message = "a BGP" if policy.routing == "bgp" else "an Open/R"
    delays = network.require_delay()
    for i, link in enumerate(network.link_rows.tolist()):
        if not (delays.from_a.value_at(i) and delays.from_b.value_at(i)):
            wire = links.identity(link)
            raise refuse(
                "range",
                f"{wire}: {message} message needs a positive delay to cross the link",
                fact_place(model, links, link, "delay"),
                elements=(wire,),
            )

    if policy.routing == "open_r":
        required_fact(model, model.domains, policy.domain, "spf_delay")


def check_settled_bgp(
    model: Model,
    policies: Sequence[ForwardingModel],
    question_place: Place,
    *,
    kept: bool,
    excluding: bool,
    delay_limited: bool,
) -> None:
    """Refuse a static question that a settled state of BGP cannot answer.

    `policies` are those of the question and of the domain that its meshes run over.
    """
    domain = next(policy.domain for policy in policies if policy.routing == "bgp")
    assert domain is not None
    name = model.domains.addresses[domain]
    message = None
    if kept:
        message = "computes the paths of each state again. Remove forwarding.from, or give it a table"
    elif excluding:
        message = "cannot use exclude on a demand"
    elif delay_limited:
        message = "cannot use max_delay"
    if message is not None:
        raise refuse(
            "not-implemented",
            f"{name}: a static question over bgp {message}",
            question_place,
            elements=(name,),
        )
    for policy in policies:
        mesh = policy.mesh
        about, elements = (name, (name,)) if mesh is None else (f"{name}: mesh {mesh!r}", (name, mesh))
        if policy.admission != "none":
            place, advice = policy.place(), "admission: none"
        elif mesh is None:
            continue
        elif policy.routing != "centralized_te":
            place, advice = policy.place(("routing",)), "routing: centralized_te"
        elif policy.options.get("traffic_matrix") == "forecast":
            place, advice = policy.place(("traffic_matrix",)), "traffic_matrix: measured"
        else:
            continue
        raise refuse(
            "not-implemented",
            f"{about}: a static question over bgp needs {advice}",
            place,
            elements=elements,
        )


def check_bgp_pairs(request: Request, question_place: Place) -> None:
    """Refuse a demand between groups of routers, whose pairs can choose different paths."""
    for leaf in request.leaves:
        if len(leaf.source) != 1 or len(leaf.destination) != 1:
            name = request.model.demands.addresses[int(request.demands.rows[leaf.demand])]
            raise refuse(
                "not-implemented",
                f"Demand {name!r} is between groups of routers, and over bgp each pair has paths of its "
                "own. Write mode: pairwise",
                question_place,
                elements=(name,),
            )


def _parts(asn: Mapping[int, int], network: RequestNetwork, igp: object) -> list[list[int]]:
    """Group the routers of each AS that have an IGP path to each other with nothing failed.

    A direction without capacity is left out of routing. An adjacency of Open/R needs both directions.
    """
    routers = sorted(asn)
    index = {row: i for i, row in enumerate(routers)}
    ahead: list[list[int]] = [[] for _ in routers]
    behind: list[list[int]] = [[] for _ in routers]
    capacity = network.capacity
    for a, b, there, back in zip(
        network.a.tolist(),
        network.b.tolist(),
        capacity.from_a.values(),
        capacity.from_b.values(),
        strict=True,
    ):
        if a not in index or b not in index or asn[a] != asn[b]:
            continue
        if igp == "open_r" and not (there and back):
            continue
        for sender, receiver, able in ((index[a], index[b], there), (index[b], index[a], back)):
            if able:
                ahead[sender].append(receiver)
                behind[receiver].append(sender)
    return sorted(sorted(routers[i] for i in part) for part in strong_components(ahead, behind))


def divided_systems(model: Model) -> frozenset[int]:
    """The AS numbers that several parts of the network have, between which the IGP has no path both ways.

    This reads the network with nothing failed and the IGP of its routing domains, without a question. A node
    without `asn` is in no part.
    """
    from ._placement import resolved_network

    column = model.nodes.get_column("asn")
    if column is None:
        return frozenset()
    network = resolved_network(model)
    stated = column.state == State.STATED
    asn = {row: cast(int, column.value_at(row)) for row in map(int, network.leaves) if stated[row]}
    domains = model.domains
    policies = (
        written_field(domains, row, "forwarding") for row in map(int, routing_mask(domains).nonzero()[0])
    )
    open_r = any(isinstance(policy, Mapping) and policy.get("igp") == "open_r" for policy in policies)
    parts = Counter(asn[members[0]] for members in _parts(asn, network, "open_r" if open_r else None))
    return frozenset(number for number, count in parts.items() if count > 1)


def bgp_plan(model: Model, network: RequestNetwork, policy: ForwardingModel, *, timed: bool) -> BgpPlan:
    assert policy.domain is not None
    nodes, links, domain = model.nodes, model.links, policy.domain
    name = model.domains.addresses[domain]
    routing = policy.place(("routing",))
    routers = sorted(map(int, network.leaves))
    igp = "igp" in policy.options
    asn = {row: cast(int, required_fact(model, nodes, row, "asn")) for row in routers}
    external: list[int] = []
    internal: list[int] = []
    for i, (link, a, b) in enumerate(
        zip(network.link_rows.tolist(), network.a.tolist(), network.b.tolist(), strict=True)
    ):
        if asn[a] != asn[b]:
            external.append(i)
            continue
        if not igp:
            wire = links.identity(link)
            raise refuse(
                "rule-refused",
                f"{wire} joins two routers of AS {asn[a]}. Write igp: shortest_paths in the forwarding of "
                f"{name!r}, or give {nodes.addresses[a]!r} and {nodes.addresses[b]!r} different asn values",
                fact_place(model, links, link),
                routing,
                elements=(wire, name),
            )
        internal.append(link)
    meshes = _parts(asn, network, policy.options.get("igp"))
    _admit_sessions(model, len(external), meshes, name, routing)

    def timer(field: str) -> Number:
        return model_number(cast(Number, required_fact(model, model.domains, domain, field)))

    return BgpPlan(
        domain,
        MappingProxyType(asn),
        MappingProxyType({row: members[0] for members in meshes for row in members}),
        frozenset(row for row in routers if nodes.value("ebgp_export", row) == "own"),
        MappingProxyType({row: cast(int, nodes.value("allowas_in", row) or 0) for row in routers}),
        _sessions(network, external, meshes),
        tuple(internal),
        _drain_asn(model),
        policy,
        timer("decision_delay") if timed else None,
        timer("spf_delay") if timed and igp else None,
    )


def _admit_sessions(
    model: Model, external: int, meshes: Sequence[list[int]], name: str, place: Place
) -> None:
    """A full mesh grows as the square of its routers: check the count before the sessions are made."""
    count = external + sum(len(members) * (len(members) - 1) // 2 for members in meshes)
    limit = row_limit.set(model._max_rows)  # pyright: ignore[reportPrivateUsage]
    try:
        admit(count, f"BGP sessions of {name!r}", place, elements=(name,))
    except TooLarge as error:
        raise Refused(error.refusals) from None
    finally:
        row_limit.reset(limit)


def _sessions(network: RequestNetwork, external: list[int], meshes: Sequence[list[int]]) -> BgpSessions:
    left: list[IntArray] = [network.a[external]]
    right: list[IntArray] = [network.b[external]]
    for members in meshes:
        if len(members) < 2:
            continue
        rows = np.asarray(members, dtype=np.int64)
        first, second = np.triu_indices(len(rows), 1)
        left.append(rows[first])
        right.append(rows[second])
    a, b = concat(left), concat(right)
    link = np.full(len(a), -1, dtype=np.int64)
    link[: len(external)] = network.link_rows[external]
    return BgpSessions(frozen_array(a), frozen_array(b), frozen_array(link))


def _drain_asn(model: Model) -> int:
    """The largest private number that no node has, so that no router drops a path for holding it."""
    taken = {cast(int | None, written_field(model.nodes, row, "asn")) for row in range(len(model.nodes))}
    return next(number for number in reversed(_PRIVATE_ASNS) if number not in taken)


def refuse_mesh_prepend(model: Model, policy: ForwardingModel, state: PlanState) -> NoReturn:
    assert policy.mesh is not None
    if state.as_path_prepend:
        node, _ = state.as_path_prepend[0]
        row = drain_domains(model, node)[0]
    else:
        link, advertiser, _ = state.link_as_path_prepend[0]
        a, b = LinkDirections(model.links, model.nodes).rows(link)
        # A link drain makes the opposite end prepend back toward the drained direction's sender.
        row = drain_domains(model, b if advertiser == a else a, link)[0]
    domains = model.domains
    name = domains.addresses[row]
    raise refuse(
        "no-drain-policy",
        f"{name}: drain.soft.as_path_prepend is not read by {policy.routing} in mesh {policy.mesh!r}",
        fact_place(model, domains, row, "drain", ("soft", "as_path_prepend")),
        policy.place(("routing",)),
        elements=(name, policy.mesh),
    )


def drain_refusals(model: Model) -> list[Refusal]:
    """Judge each written drain by the routing of its domain."""
    domains = model.domains
    issues: list[Refusal] = []
    for row in map(int, (domains.column("drain").state == State.STATED).nonzero()[0]):
        drain = cast(Mapping[str, RecordValue], written_field(domains, row, "drain"))
        forwarding = written_field(domains, row, "forwarding")
        policy: Mapping[str, RecordValue] = forwarding if isinstance(forwarding, Mapping) else {}
        soft = drain.get("soft")
        fields: Mapping[str, RecordValue] = soft if isinstance(soft, Mapping) else {}
        path, problem = (("soft",) if soft is not None else ()), None
        if policy.get("routing") == "open_r" and ("hard" in drain or "metric" not in fields):
            path, problem = (("hard",) if "hard" in drain else path), "open_r supports only drain.soft.metric"
        elif policy.get("routing") != "bgp":
            if "as_path_prepend" in fields:
                path = ("soft", "as_path_prepend")
                reader = policy.get("routing")
                problem = "drain.soft.as_path_prepend " + (
                    f"is not read by {reader}" if reader else "needs routing: bgp"
                )
        elif "hard" in drain:
            path, problem = ("hard",), "a hard drain is unavailable under bgp"
        elif "as_path_prepend" not in fields:
            problem = "write drain.soft.as_path_prepend under bgp"
        elif "metric" in fields and "igp" not in policy:
            path, problem = ("soft", "metric"), "drain.soft.metric needs an igp"
        elif "metric" not in fields and "igp" in policy:
            problem = "write drain.soft.metric with an igp"
        if problem is not None:
            name = domains.addresses[row]
            error = refuse(
                "no-drain-policy",
                f"{name}: {problem}",
                fact_place(model, domains, row, "drain", path),
                elements=(name,),
            )
            issues.extend(error.refusals)
    return issues


def policy_refusals(model: Model) -> list[Refusal]:
    """Refuse a BGP policy of nodes, other than the default, if no node that has it runs BGP.

    A column keeps only the last place that wrote a value, so this does not judge each rule:
    the outcome would depend on the order of rules that set the same value.
    """
    return [*_unread_policy(model, "ebgp_export", "all"), *_unread_policy(model, "allowas_in", 0)]


def _unread_policy(model: Model, field: str, default: RecordValue) -> Sequence[Refusal]:
    nodes, domains = model.nodes, model.domains
    column = nodes.get_column(field)
    if column is None:
        return ()
    stated = map(int, (column.state == State.STATED).nonzero()[0])
    rows = [row for row in stated if column.value_at(row) != default]
    if not rows:
        return ()
    reader = None
    for domain in map(int, routing_mask(domains).nonzero()[0]):
        forwarding = written_field(domains, domain, "forwarding")
        routing = forwarding.get("routing") if isinstance(forwarding, Mapping) else None
        routers = domains.relation("routers").targets_at(domain)
        if routing == "bgp" and not set(rows).isdisjoint(map(int, routers)):
            return ()
        if reader is None and rows[0] in routers:
            reader = routing
    names = tuple(nodes.address(rows))
    return refuse(
        "rule-refused",
        f"{field}: {column.value_at(rows[0])} "
        + (f"is not read by {reader}" if reader else "needs routing: bgp")
        + f". It has no effect on {names[0]!r}"
        + (f" and {len(names) - 1} more" if len(names) > 1 else ""),
        fact_place(model, nodes, rows[0], field),
        elements=names,
    ).refusals
