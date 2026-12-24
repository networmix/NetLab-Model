"""Preserve structured diagnostics when exceptions cross process boundaries."""

import multiprocessing
import pickle
from concurrent.futures import ProcessPoolExecutor

import pytest

from netlab_model import Index, MissingInput, Place, Refusal, Refused

_REFUSALS = (
    Refusal(
        "missing-rule",
        "Write switchover",
        (Place("fabric.yaml", 3, 5, ("nodes", "s")),),
        ("s",),
        "switchover",
    ),
    Refusal(
        "not-implemented",
        "Sharing needs NetGraph replay",
        (Place("<records#1>", key_path=("results", "cut", "forwarding", Index(2))),),
        ("cut", "a", "b"),
    ),
)
_NAMES = ("most", "peak")
_MESSAGE = (
    "Write switchover (fabric.yaml:3:5)\n"
    "Sharing needs NetGraph replay (<records#1>/results/cut/forwarding/[2])"
)


def _fail(kind: type[Refused] | type[MissingInput]) -> None:
    if kind is Refused:
        raise Refused(_REFUSALS)
    raise MissingInput(_NAMES)


def _check(error: BaseException, kind: type[Refused] | type[MissingInput]) -> None:
    assert type(error) is kind
    if isinstance(error, Refused):
        assert error.refusals == _REFUSALS
        assert error.args == (_MESSAGE,)
        assert str(error) == _MESSAGE
    else:
        assert isinstance(error, MissingInput)
        assert error.names == _NAMES
        assert error.args == ("most, peak",)
        assert str(error) == "most, peak"


@pytest.mark.parametrize("kind", [Refused, MissingInput])
def test_pickled_worker_error(kind: type[Refused] | type[MissingInput]) -> None:
    with pytest.raises(kind) as original:
        _fail(kind)
    for protocol in (0, pickle.HIGHEST_PROTOCOL):
        _check(pickle.loads(pickle.dumps(original.value, protocol)), kind)


def test_spawned_worker_errors() -> None:
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as pool:
        for kind in (Refused, MissingInput):
            with pytest.raises(kind) as caught:
                pool.submit(_fail, kind).result(timeout=6)
            _check(caught.value, kind)
        assert pool.submit(pow, 2, 3).result(timeout=6) == 8
