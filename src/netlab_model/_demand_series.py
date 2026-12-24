"""Piecewise-constant demand inputs in exact model time."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

from ._integer_text import model_number
from ._random import Exact
from ._records import Number, RecordValue


@dataclass(frozen=True, slots=True)
class DemandSeries:
    values: tuple[Exact, ...]
    every: Exact
    start: Exact
    repeats: bool

    @classmethod
    def read(cls, value: Mapping[str, RecordValue]) -> "DemandSeries":
        return cls(
            tuple(map(model_number, cast(tuple[Number, ...], value["values"]))),
            model_number(cast(Number, value["every"])),
            model_number(cast(Number, value.get("start", 0))),
            "period" in value,
        )

    @property
    def end(self) -> Exact:
        return self.start + len(self.values) * self.every

    def covers(self, start: Exact, end: Exact | None = None, *, before: bool = False) -> bool:
        if self.repeats:
            return True
        if before:
            return self.start < start <= self.end
        return self.start <= start and (start < self.end if end is None else end <= self.end)

    def value(self, at: Exact, *, before: bool = False) -> Exact:
        return self.values[step_at(at - self.start, self.every, before=before) % len(self.values)]


def step_at(offset: Exact, every: Exact, *, before: bool = False) -> int:
    if not before:
        return offset // every
    index, remainder = divmod(offset, every)
    return index - (not remainder)
