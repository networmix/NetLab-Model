"""Records and exact arithmetic for placement delay bounds."""

from collections.abc import Hashable, Iterable, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Literal, cast, overload

from ._result_outputs import whole_count

Exact = int | Fraction
UnitsWithin = int | tuple[int, int]
ExactOrBounds = Exact | tuple[Exact, Exact]


@dataclass(frozen=True, slots=True)
class DemandBound:
    """One limit on a question's demands: its place in the written list, or None for a single number.

    `positions` are the demands it covers, in request order.
    """

    key: int | None
    limit: Exact
    positions: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class DelayRefusal:
    """Why the solver could not count the units in time, and the position of the demand that prevents it."""

    kind: Literal["ambiguous", "not-covered"]
    demand: int
    message: str


@dataclass(frozen=True, slots=True)
class DelayWithin:
    """The units within one delay limit, and those delivered and offered, in whole units of `q`.

    `within` is a pair of the least and the most units in time if the solver proved only these bounds.
    """

    key: int | None
    limit: Exact
    within: UnitsWithin
    delivered: int
    offered: int

    @property
    def share(self) -> Fraction | tuple[Fraction, Fraction] | None:
        """The share of the offered units that arrived in time, or None if nothing was offered."""
        if not self.offered:
            return None
        if isinstance(self.within, tuple):
            least, most = self.within
            return Fraction(least, self.offered), Fraction(most, self.offered)
        return Fraction(self.within, self.offered)


def delay_counts(within: object, delivered: object, offered: object) -> tuple[UnitsWithin, int, int]:
    """Check the counts of one delay limit. A pair of bounds is a tuple, or a list in a document."""
    d, o = whole_count(delivered, "delivered"), whole_count(offered, "offered")
    if isinstance(within, (tuple, list)):
        bounds = tuple(whole_count(value, "within") for value in cast("Sequence[object]", within))
        if len(bounds) != 2 or not bounds[0] < bounds[1]:
            raise ValueError(
                "bounds of within need two counts in ascending order; write an exact count as one"
            )
        w, most = bounds, bounds[1]
    else:
        w = most = whole_count(within, "within")
    if not most <= d <= o:
        raise ValueError("delay counts need 0 <= within <= delivered <= offered")
    return w, d, o


def fewer_at_wider_limit(counts: Iterable[tuple[Hashable, Exact, UnitsWithin]]) -> int | None:
    """The position of a count below that of the same demands at a tighter limit, or None.

    Each count comes with its demands and its limit. Of bounds, the greatest count is compared with the least
    one of the tighter limit.
    """
    ordered = sorted(
        (limit, -(within[1] if isinstance(within, tuple) else within), i, demands, within)
        for i, (demands, limit, within) in enumerate(counts)
    )
    least: dict[Hashable, int] = {}
    for _, most, i, demands, within in ordered:
        if -most < least.get(demands, 0):
            return i
        least[demands] = max(least.get(demands, 0), within[0] if isinstance(within, tuple) else within)
    return None


@overload
def late_share(within: int, offered: int) -> Fraction: ...
@overload
def late_share(within: UnitsWithin, offered: int) -> Fraction | tuple[Fraction, Fraction]: ...
def late_share(within: UnitsWithin, offered: int) -> Fraction | tuple[Fraction, Fraction]:
    """The share of the offered units that is not in time; for bounds the least and the greatest share."""
    if isinstance(within, tuple):
        least, most = within
        return late_share(most, offered), late_share(least, offered)
    return Fraction(offered - within, offered) if offered else Fraction(0)


def exceeds(late: ExactOrBounds, limit: Exact) -> bool | None:
    """Whether a late share is over the limit, or None if its bounds lie on both sides of the limit."""
    least, most = late if isinstance(late, tuple) else (late, late)
    return least > limit if (least > limit) == (most > limit) else None
