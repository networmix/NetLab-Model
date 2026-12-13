"""A model's unwritten cells and effective values take the state their registry position gives."""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

from netlab_model import Model, State
from netlab_model._schema import column_fields, kind_cells, mapping, read_field


def _positions(kind: str) -> tuple[str, ...]:
    typed_derived = (name for name in mapping(kind_cells(kind).get("derived", {})) if read_field(kind, name))
    return (*column_fields(kind), *typed_derived)


def _matches(states: NDArray[np.uint8], allowed: set[State]) -> bool:
    unexpected = states != State.STATED
    for state in allowed:
        unexpected &= states != state
    return not unexpected.any()


def check_unwritten_states(model: Model) -> None:
    """Columns expose only stated and absent cells."""
    for kind, table in model.tables().items():
        if not len(table):
            continue
        for name in _positions(kind):
            if (column := table.get_column(name)) is not None:
                assert _matches(column.state, {State.ABSENT}), (kind, name, "cell", column.state)
            if (effective := table.get_effective(name)) is not None:
                assert _matches(effective.value.state, {State.ABSENT}), (
                    kind,
                    name,
                    "effective",
                    effective.value.state,
                )
