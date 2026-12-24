"""Records and exact arithmetic for placement delay bounds."""

from dataclasses import dataclass
from fractions import Fraction
from typing import Literal

from ._result_outputs import whole_count

Exact = int | Fraction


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
    """Why one demand prevents a count for the group, with its request position."""

    kind: Literal["ambiguous", "not-covered"]
    demand: int
    message: str


@dataclass(frozen=True, slots=True)
class DelayWithin:
    """The measured counts for one group, all in whole units of the answer's q."""

    key: int | None
    limit: Exact
    within: int
    delivered: int
    offered: int

    @property
    def share(self) -> Fraction | None:
        """The share within the bound, absent when there was no offer."""
        return Fraction(self.within, self.offered) if self.offered else None


def delay_counts(within: object, delivered: object, offered: object) -> tuple[int, int, int]:
    w, d, o = (
        whole_count(value, name)
        for name, value in (("within", within), ("delivered", delivered), ("offered", offered))
    )
    if not w <= d <= o:
        raise ValueError("delay counts need 0 <= within <= delivered <= offered")
    return w, d, o


def late_share(within: int, offered: int) -> Fraction:
    return Fraction(offered - within, offered) if offered else Fraction(0)
