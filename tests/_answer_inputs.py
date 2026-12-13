"""Small solver fixtures that report one leaf per demand, or all zeroes."""

import numpy as np
from numpy.typing import NDArray

from netlab_model import Request

_Counts = NDArray[np.int64]


def zero_deliveries(request: Request, cases: int) -> dict[str, _Counts]:
    empty = np.zeros((cases, len(request.leaves)), dtype=np.int64)
    return dict.fromkeys(("offered", "delivered", "lost_capacity", "lost_path", "excused"), empty)


def one_leaf_per_demand(request: Request, **amounts: _Counts) -> dict[str, _Counts]:
    if request.type != "placement":
        return {}
    positions = [leaf.demand for leaf in request.leaves]
    assert len(positions) == len(set(positions))
    return {name: counts[:, positions] for name, counts in amounts.items()}
