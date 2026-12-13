"""Written reference forms used by the detailed view."""

from __future__ import annotations

from ._grammar import address_parts, address_text
from ._records import Entry


def literal_address(entry: Entry, *, allow_variables: bool = False) -> str | None:
    """Return the canonical spelling of a literal address or family token."""
    if not isinstance(entry.value, str):
        return None
    _, steps = entry.address or address_parts(entry, "reference")
    for name, index in steps:
        if name in {"*", "**"} or (name.startswith("$") and not allow_variables):
            return None
        if isinstance(index, tuple) and any(
            not isinstance(term, (int, str))
            or term == "*"
            or isinstance(term, str)
            and term.startswith("$")
            and not allow_variables
            for term in index
        ):
            return None
    return address_text((False, steps))
