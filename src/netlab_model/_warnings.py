"""Structured diagnostics from successful model builds."""

from dataclasses import dataclass, field

from ._records import Place


@dataclass(frozen=True, slots=True)
class UnpairedEnd:
    """Coverage of one written end across the instances affected at that end."""

    end: int
    unmatched: int
    total: int
    examples: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class UnpairedLinkEnds:
    """A written link's shared variables leave some selected nodes without a pair."""

    place: Place
    record: str
    variables: tuple[str, ...]
    instances: int
    ends: tuple[UnpairedEnd, ...]
    code: str = field(default="unpaired-link-ends", init=False)

    def __str__(self) -> str:
        variables = ", ".join(f"${name}" for name in self.variables)
        ends: list[str] = []
        for end in self.ends:
            examples = ", ".join(end.examples)
            remaining = end.unmatched - len(end.examples)
            if remaining:
                examples += f" and {remaining} more"
            verb = "has" if end.unmatched == 1 else "have"
            ends.append(
                f"{end.unmatched} of {end.total} nodes at end {end.end} of link {self.record!r} "
                f"{verb} no match for {variables}: {examples}"
            )
        instances = f" ({self.instances} affected instances)" if self.instances > 1 else ""
        return f"{self.place}: " + "; ".join(ends) + instances
