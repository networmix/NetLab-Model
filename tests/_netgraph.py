"""Answer recorded-table requests with NetGraph's replay, skipping where NetGraph is not installed."""

from collections.abc import Callable
from dataclasses import replace
from fractions import Fraction
from typing import cast

import pytest

from netlab_model import Request, Result, ResultStudy


def netgraph_replay(request: Request, q: int | Fraction | None = None) -> Result[ResultStudy]:
    """Replay at the request's quantum, or at a supplied power of two kept on the same token."""
    frontend = pytest.importorskip("ngraph.frontend")
    run = cast(Callable[[Request], Result[ResultStudy]], frontend.run)
    if q is not None:
        units = replace(request.network.units, resolution=Fraction(q))
        request = replace(request, network=replace(request.network, units=units))
    return run(request)
