"""Check a max_scale search for everything it shows that needs no solver.

Attaching a result, projecting an answer and reading a detached answers document all run the one check here.
Only the module can say what a case's demands ask at each multiple, so a detached document, which carries no
model, is checked for the relations among its own fields.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from fractions import Fraction
from functools import cached_property
from math import ceil, floor
from typing import Literal, cast

from ._answer_evidence import PlacementTotals, ScaleProbe, ScaleSearch
from ._open_capacities import whole_amount
from ._replay import DemandFlow, DemandTree, DemandUnplaced, flow_excused, offer_units, tree_flows
from ._result_outputs import check_failure

Exact = int | Fraction
SearchPath = tuple[str | int, ...]

_STOPS = ("resolution", "up_to", "offer_range", "unbounded")
_OUTCOMES = ("feasible", "infeasible", "below_resolution", "range", "failed")
# The probe outcome that shows the next multiple does not fit, by stop reason.
_WITNESS = {"resolution": "infeasible", "offer_range": "range"}


class SearchRefusal(ValueError):
    """A search that does not prove its factor, and the field of the search that shows it."""

    def __init__(self, message: str, path: SearchPath = ()) -> None:
        super().__init__(message)
        self.path = path


class NoLimit(ValueError):
    """Every judged case fits every multiple, so the question has no largest scale."""


@dataclass(frozen=True, slots=True)
class _Mixed:
    """A split whose children are not all counted or all left out."""

    count: int
    counted: tuple[int, ...]  # The children whose every flow counts, in order.
    mixed: tuple[tuple[int, _Part], ...]


# True counts every unit a tree is offered, False none, a split of both counts each child's share.
_Part = bool | _Mixed


def tree_ends(tree: DemandTree) -> frozenset[int]:
    """The node rows a demand's flows start or end at."""
    return frozenset(row for flow in tree_flows(tree) for row in (*flow.sources, *flow.targets))


def _part(tree: DemandTree, down: frozenset[int]) -> _Part:
    if isinstance(tree, DemandFlow):
        return not flow_excused(tree.sources, tree.targets, down)
    if isinstance(tree, DemandUnplaced):
        return False
    parts = [_part(child, down) for child in tree.children]
    if all(part is True for part in parts):
        return True
    if all(part is False for part in parts):
        return False
    return _Mixed(
        len(parts),
        tuple(i for i, part in enumerate(parts) if part is True),
        tuple((i, part) for i, part in enumerate(parts) if isinstance(part, _Mixed)),
    )


def _counted_units(part: _Part, units: int) -> int:
    if isinstance(part, bool):
        return units if part else 0
    # Remainder units go to the first children.
    each, extra = divmod(units, part.count)
    total = each * len(part.counted) + bisect_left(part.counted, extra)
    return total + sum(_counted_units(child, each + (i < extra)) for i, child in part.mixed)


@dataclass(frozen=True, slots=True)
class ScaleOffer:
    """What the demands of a case ask at a scale of one, in the model's rate unit.

    `excused` is the rate of the flows whose sources or destinations all failed, and `offered` that of the
    others. Discarded shares are in neither. Both grow with the scale.
    """

    offered: Exact
    excused: Exact


ScaleDemand = tuple[Exact, DemandTree, frozenset[int]]
"""A demand's rate at a scale of one, its flows, and the nodes at their ends."""


def _counted_share(part: _Part) -> Fraction:
    if isinstance(part, bool):
        return Fraction(part)
    return (len(part.counted) + sum(_counted_share(child) for _, child in part.mixed)) / Fraction(part.count)


@dataclass(frozen=True)
class ScaleDemands:
    """The demands of a scale search, in request order."""

    rows: tuple[ScaleDemand, ...]

    @cached_property
    def _placed(self) -> Fraction:
        """The rate of all demands that have flows, before any failure."""
        return sum(
            (Fraction(amount) for amount, tree, _ in self.rows if not isinstance(tree, DemandUnplaced)),
            Fraction(0),
        )

    def offer(self, down: frozenset[int]) -> ScaleOffer:
        """The rates that a case with these failed nodes offers and excuses at a scale of one."""
        excused = Fraction(0)
        for amount, tree, ends in self.rows:
            # Only a demand with a failed end can have an excused flow.
            if not ends.isdisjoint(down) and not isinstance(tree, DemandUnplaced):
                excused += amount * (1 - _counted_share(_part(tree, down)))
        return ScaleOffer(whole_amount(self._placed - excused), whole_amount(excused))


class CaseDemand:
    """What a case's demands ask at each multiple of a grid, as the module computes it.

    A demand's offer is its rate times the factor, rounded up to whole units of q and split over its flows,
    remainders first. A flow whose sources or destinations all failed in the case is excused, and a share
    with no flow is discarded: neither is asked.
    """

    def __init__(
        self,
        resolution: Exact,
        up_to: Exact | None,
        q: Fraction,
        demands: Iterable[ScaleDemand],
        down: frozenset[int],
    ) -> None:
        self.resolution, self.up_to, self._q = resolution, up_to, q
        amounts: list[Exact] = []
        parts: list[_Part] = []
        for amount, tree, ends in demands:
            if amount > 0:
                amounts.append(amount)
                # A tree with no failed end has no excused flow.
                parts.append(_part(tree, down) if ends & down else not isinstance(tree, DemandUnplaced))
        self._amounts, self._parts = tuple(amounts), tuple(parts)
        # Units per grid step of each demand; equal rates round alike.
        self._steps = sorted({amount * resolution / q for amount in self._amounts})

    @property
    def counted(self) -> bool:
        """Whether some demand still asks units at a growing factor."""
        return any(part is not False for part in self._parts)

    def offers(self, scale: Exact) -> tuple[int, ...]:
        return tuple(offer_units(amount * scale, self._q) for amount in self._amounts)

    def asked(self, scale: Exact) -> int:
        """The units the case's counted flows ask at `scale`."""
        return sum(
            _counted_units(part, units) for part, units in zip(self._parts, self.offers(scale), strict=True)
        )

    def index(self, scale: Exact) -> int:
        return int(Fraction(scale) / self.resolution)

    def first_alike(self, index: int) -> int:
        """The first grid multiple whose offers all equal those at `index`."""
        first = 1
        for step in self._steps:
            units = ceil(step * index)
            # Offers at k equal `units` while step x k is above units - 1.
            first = max(first, floor((units - 1) / step) + 1)
        return first

    def on_grid(self, factor: object) -> bool:
        return (
            type(factor) in (int, Fraction)
            and cast(Exact, factor) > 0
            and (Fraction(cast(Exact, factor)) / self.resolution).denominator == 1
            and (self.up_to is None or cast(Exact, factor) <= self.up_to)
        )

    def grid(self) -> str:
        return f"resolution {self.resolution}" + ("" if self.up_to is None else f" up to {self.up_to}")


def least_scale(judged: Iterable[tuple[str | None, Exact | None]]) -> Exact | None:
    """The least factor of the judged cases, each given as its stop reason and factor.

    A case with stop `unbounded` fits every multiple and limits nothing; a case with no factor leaves the
    answer without one. Raise `NoLimit` when cases are judged and none limits the answer.
    """
    judged = tuple(judged)
    factors = [factor for stop, factor in judged if stop != "unbounded"]
    if judged and not factors:
        raise NoLimit("every judged case fits every multiple of resolution, so there is no largest scale")
    if None in factors:
        return None
    return min(cast(list[Exact], factors), default=None)


def check_search(
    search: object,
    factor: object,
    q: Fraction,
    *,
    totals: PlacementTotals | None,
    placement: bool,
    demand: CaseDemand | None,
) -> None:
    """Refuse a search that does not establish `factor` as the largest fitting multiple of its case.

    `totals` and `placement` are the best placement's totals and whether its rows are given. With the case's
    `demand`, each probe's totals must ask exactly what the case asks at its scale, probes with the same
    offers must agree, and every multiple above the factor, up to the solver's bound or `up_to`, must not
    fit: it was probed and did not fit, it has the offers of such a probe above it, or it is at or above a
    probe that cannot be offered (offers only grow with the factor). The bound itself is the solver's
    claim. Without the demand, the search is checked for the relations among its own fields.
    """
    if not isinstance(search, ScaleSearch):
        raise SearchRefusal(f"give its search as a ScaleSearch, not {type(search).__name__}")
    history = cast(Sequence[object], search.history)
    for i, probe in enumerate(history):
        _check_probe(probe, i, q, demand)
    probes = cast(Sequence[ScaleProbe], history)
    _check_agreement(probes, demand)
    stop, bound, best = search.stop_reason, search.bound, search.best_probe
    if stop not in _STOPS:
        raise SearchRefusal(f"stop reason {stop!r} is none of {', '.join(_STOPS)}", ("stop_reason",))
    if bound is not None and (type(bound) not in (int, Fraction) or bound < 0):
        raise SearchRefusal(f"bound {bound!r} is no exact number at least 0", ("bound",))
    if best is not None and (type(best) is not int or not 0 <= best < len(probes)):
        raise SearchRefusal(f"no probe {best!r} gives its scale", ("best_probe",))
    if stop == "unbounded":
        _check_unbounded(search, factor, probes, totals, placement, demand)
        return
    chosen = None if best is None else probes[best]
    if (None if chosen is None else chosen.scale) != factor or (
        chosen is not None and chosen.outcome != "feasible"
    ):
        raise SearchRefusal(f"its best probe is no feasible probe at its scale {factor}", ("best_probe",))
    fitting = [probe.scale for probe in probes if probe.outcome == "feasible"]
    if fitting and max(fitting) != factor:
        raise SearchRefusal(f"probe scale {max(fitting)} fits above its scale {factor}", ("best_probe",))
    if chosen is None:
        if totals is not None or placement:
            raise SearchRefusal("a search without a best probe has no best placement")
    elif totals is not None and totals != chosen.totals:
        raise SearchRefusal(f"its best placement totals differ from those of probe {best}", ("totals",))
    if bound is not None and factor is not None and bound < cast(Exact, factor):
        raise SearchRefusal(f"bound {bound} is below its scale {factor}", ("bound",))
    if demand is None:
        # Without the grid, the probe that settles the stop lies somewhere above the factor.
        outcome = _WITNESS.get(stop)
        if outcome is not None and not any(
            probe.outcome == outcome and (factor is None or probe.scale > cast(Exact, factor))
            for probe in probes
        ):
            raise SearchRefusal(
                f"stop {stop!r} has no {outcome} probe above scale {factor}", ("stop_reason",)
            )
        if stop == "up_to":
            # The factor is up_to itself, so it exists and no multiple above it is asked.
            if factor is None:
                raise SearchRefusal("stop 'up_to' needs a feasible probe at its scale", ("stop_reason",))
            above = [i for i, probe in enumerate(probes) if probe.scale > cast(Exact, factor)]
            if above:
                raise SearchRefusal(
                    f"stop 'up_to' says scale {factor} is up_to, but probe {above[0]} lies above it",
                    ("history", above[0], "scale"),
                )
        return
    _check_cover(probes, stop, bound, factor, demand)


def _check_probe(probe: object, i: int, q: Fraction, demand: CaseDemand | None) -> None:
    """A probe gives exactly the evidence of its outcome, and its totals ask what the case asks."""
    at: SearchPath = ("history", i)
    if not isinstance(probe, ScaleProbe):
        raise SearchRefusal(f"probe {i} is a {type(probe).__name__}, not a ScaleProbe", at)
    if probe.index != i:
        raise SearchRefusal(f"probe {i} has index {probe.index!r}", (*at, "index"))
    scale = probe.scale
    if type(scale) not in (int, Fraction) or scale <= 0:
        raise SearchRefusal(f"probe {i}: scale {scale!r} is no positive exact number", (*at, "scale"))
    if demand is not None and not demand.on_grid(scale):
        raise SearchRefusal(f"probe {i}: scale {scale!r} is off the grid of {demand.grid()}", (*at, "scale"))
    outcome = probe.outcome
    if outcome not in _OUTCOMES:
        raise SearchRefusal(f"probe {i} has unknown outcome {outcome!r}", (*at, "outcome"))
    wanted = {
        "totals": outcome in ("feasible", "infeasible"),
        "range_refusal": outcome == "range",
        "failure": outcome == "failed",
    }
    for field, present in wanted.items():
        given = getattr(probe, field) is not None
        # A probe below the resolution may give its totals.
        if given != present and not (field == "totals" and outcome == "below_resolution"):
            raise SearchRefusal(
                f"probe {i} is {outcome}, so it {'gives' if present else 'gives no'} {field}", (*at, field)
            )
    if outcome == "failed":
        try:
            check_failure(probe.failure, f"probe {i}")
        except ValueError as error:
            raise SearchRefusal(str(error), (*at, "failure")) from None
    if outcome == "range":
        refusal = probe.range_refusal
        assert refusal is not None
        if refusal.q != q:
            raise SearchRefusal(
                f"probe {i} could not be offered at quantum {refusal.q}, but the case's quantum is {q}",
                (*at, "range_refusal", "q"),
            )
    totals = probe.totals
    if totals is None:
        return
    if outcome in ("feasible", "infeasible") and totals.feasible is not (outcome == "feasible"):
        raise SearchRefusal(
            f"probe {i} is {outcome} but its totals say feasible={totals.feasible!r}",
            (*at, "totals", "feasible"),
        )
    if demand is not None and totals.reference_request_units != (asked := demand.asked(scale)):
        raise SearchRefusal(
            f"probe {i}: its totals ask {totals.reference_request_units} units, but the case asks {asked} at "
            f"scale {scale}",
            (*at, "totals", "reference_request_units"),
        )


def _check_agreement(probes: Sequence[ScaleProbe], demand: CaseDemand | None) -> None:
    """Refuse outcomes that contradict each other: offers only grow with the factor, and equal offers fit
    alike."""
    # A probe that cannot be offered comes first among probes of its scale.
    by_scale = sorted(range(len(probes)), key=lambda i: (probes[i].scale, probes[i].outcome != "range"))
    asked: tuple[int, int] | None = None
    unofferable: int | None = None
    for i in by_scale:
        probe = probes[i]
        totals = probe.totals
        if totals is not None:
            if asked is not None and totals.reference_request_units < asked[1]:
                raise SearchRefusal(
                    f"probe {i} asks {totals.reference_request_units} units at scale {probe.scale}, "
                    f"fewer than the {asked[1]} of probe {asked[0]} at a smaller scale",
                    ("history", i, "totals", "reference_request_units"),
                )
            asked = i, totals.reference_request_units
        if probe.outcome == "range" and unofferable is None:
            unofferable = i
        elif probe.outcome in ("feasible", "infeasible") and unofferable is not None:
            raise SearchRefusal(
                f"probe {i} is {probe.outcome} at scale {probe.scale}, but probe {unofferable} could not be "
                f"offered at scale {probes[unofferable].scale}",
                ("history", i, "outcome"),
            )
    # Without the model, only probes at the same scale are known to have the same offers.
    alike = "scale" if demand is None else "offers"
    seen: dict[object, int] = {}
    for i in by_scale:
        probe = probes[i]
        if probe.outcome not in ("feasible", "infeasible", "range"):
            continue
        first = seen.setdefault(probe.scale if demand is None else demand.offers(probe.scale), i)
        if probes[first].outcome != probe.outcome:
            raise SearchRefusal(
                f"probe {i} is {probe.outcome} at scale {probe.scale}, but probe {first} has the same "
                f"{alike} and is {probes[first].outcome}",
                ("history", i, "outcome"),
            )


def _check_unbounded(
    search: ScaleSearch,
    factor: object,
    probes: Sequence[ScaleProbe],
    totals: PlacementTotals | None,
    placement: bool,
    demand: CaseDemand | None,
) -> None:
    """A case is unbounded only when every positive-rate share is discarded or excused. Otherwise the counted
    demand eventually exceeds any finite capacity."""
    if factor is not None or search.bound is not None or search.best_probe is not None:
        raise SearchRefusal("stop 'unbounded' gives no scale, best probe or bound")
    if totals is not None or placement:
        raise SearchRefusal("stop 'unbounded' has no best placement")
    for i, probe in enumerate(probes):
        if probe.outcome != "feasible":
            raise SearchRefusal(
                f"stop 'unbounded' says every multiple fits, but probe {i} is {probe.outcome}"
            )
        if cast(PlacementTotals, probe.totals).reference_request_units:
            raise SearchRefusal(f"stop 'unbounded' says nothing is asked, but probe {i} asks units")
    if demand is None:
        return
    if demand.up_to is not None:
        raise SearchRefusal(f"stop 'unbounded' needs a grid without up_to, not {demand.grid()}")
    if demand.counted:
        raise SearchRefusal(
            "stop 'unbounded' says every multiple fits, but a demand with live ends grows without bound"
        )


def _check_cover(
    probes: Sequence[ScaleProbe],
    stop: Literal["resolution", "up_to", "offer_range"],
    bound: object,
    factor: object,
    demand: CaseDemand,
) -> None:
    """The stop reason names the multiple after the factor, and probes exclude every multiple above it."""
    resolution, up_to, grid = demand.resolution, demand.up_to, demand.grid()
    following = (0 if factor is None else cast(Exact, factor)) + resolution
    if stop == "up_to":
        established = up_to is not None and factor == up_to
    else:
        established = any(probe.scale == following and probe.outcome == _WITNESS[stop] for probe in probes)
    if not established:
        raise SearchRefusal(f"stop {stop!r} does not establish scale {factor} as the largest on {grid}")
    limits = [demand.index(cast(Exact, limit)) for limit in (bound, up_to) if limit is not None]
    last = min(limits, default=None)
    # Grid multiples, by index, that the probes show do not fit; None reaches every larger multiple.
    excluded: list[tuple[int, int | None]] = []
    for probe in probes:
        n = demand.index(probe.scale)
        if probe.outcome == "infeasible":
            excluded.append((demand.first_alike(n), n))
        elif probe.outcome == "range":
            excluded.append((n, None))
    need: int | None = demand.index(following)
    for start, end in sorted(excluded, key=lambda span: span[0]):
        if need is None or last is not None and need > last or start > need:
            break
        need = None if end is None else max(need, end + 1)
    if need is not None and (last is None or need <= last):
        reach = "with no bound" if last is None else f"up to {last * resolution}"
        raise SearchRefusal(
            f"scale {need * resolution} was not shown not to fit, so the search {reach} does not establish "
            f"scale {factor} as the largest on {grid}"
        )
