"""Answer requests with NetGraph, skipping where it is not installed."""

from collections.abc import Callable
from dataclasses import replace
from fractions import Fraction
from typing import Any, cast

import pytest

from netlab_model import Model, Request, Result, ResultStudy, ask, attach, project_answers


def netgraph_replay(request: Request, q: int | Fraction | None = None) -> Result[ResultStudy]:
    """Replay at the request's quantum, or at a supplied power of two kept on the same token."""
    frontend = pytest.importorskip("ngraph.frontend")
    run = cast(Callable[[Request], Result[ResultStudy]], frontend.run)
    if q is not None:
        units = replace(request.network.units, resolution=Fraction(q))
        request = replace(request, network=replace(request.network, units=units))
    return run(request)


def netgraph_document(
    model: Model, question: str, *, worst_loads: bool = False, **outputs: bool
) -> dict[str, Any]:
    """The answers document of one question, as `ngraph run` publishes it."""
    ngraph = pytest.importorskip("ngraph")
    run = cast(Callable[..., Result[Any]], pytest.importorskip("ngraph.frontend").run)
    request = ask(model, question)
    result = run(request, outputs=ngraph.Outputs(**outputs), workers=1, evidence=True)
    versions = {"ngraph": "fixture", "netgraph-core": "fixture"}
    answers = [attach(model, request, result)]
    return project_answers(model, answers, versions=versions, worst_loads=worst_loads)
