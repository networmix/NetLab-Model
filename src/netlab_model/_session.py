"""Group the builds of a recipe, and check some of them against a second build from the same inputs."""

from __future__ import annotations

import os
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from copy import copy
from dataclasses import fields, is_dataclass
from hashlib import sha256
from itertools import count
from typing import TYPE_CHECKING, Any, cast

import numpy as np
from numpy.typing import NDArray

from ._arrays import stored_field
from ._records import CompactSections, DocumentValue, RefusalOwner, Refused, write_compact_model

if TYPE_CHECKING:
    from ._model import Model

# A worker may process many recipes shorter than the sampling interval.
_builds = count(1)
_sections = ContextVar[CompactSections | None]("recipe", default=None)


class BuildMismatch(BaseException):
    """Two builds from the same inputs differ. Code that catches `Exception` for each job lets it through."""


@contextmanager
def build_session() -> Generator[None]:
    """Group the builds of a recipe, so that compact text is reused for sections that did not change.

    Every 32nd build made in the sessions of a process is checked against a second one, and every build with
    `NETLAB_CHECK_EVERY_BUILD=1`. A difference raises `BuildMismatch`.
    """
    token = _sections.set(CompactSections())
    try:
        yield
    finally:
        _sections.reset(token)


def compact_document(document: dict[str, DocumentValue]) -> str:
    sections = _sections.get()
    if sections is None:
        return write_compact_model(cast(DocumentValue, document))
    return sections.write(document)


def checking() -> bool:
    return _sections.get() is not None and (
        next(_builds) % 32 == 0 or os.environ.get("NETLAB_CHECK_EVERY_BUILD") == "1"
    )


def _same(a: Any, b: Any) -> bool:
    """Compare stored fields, retaining mapping order, numeric types and signed zero."""
    if a is b:
        return True
    if type(a) is not type(b):
        return False
    if isinstance(a, np.ndarray):
        array = cast(NDArray[Any], a)
        return array.dtype == b.dtype and array.shape == b.shape and array.tobytes() == b.tobytes()
    if isinstance(a, float):
        return a.hex() == b.hex()
    if isinstance(a, range):
        return (a.start, a.stop, a.step) == (b.start, b.stop, b.step)
    if isinstance(a, (tuple, list)):
        values = cast(tuple[object, ...] | list[object], a)
        return len(values) == len(b) and all(_same(x, y) for x, y in zip(values, b, strict=True))
    if isinstance(a, RefusalOwner):
        # A relation owner uses two id() values only while resolving a build.
        return _same(
            (a.kind, a.declaration, a.relation is not None, a.reference),
            (b.kind, b.declaration, b.relation is not None, b.reference),
        )
    if is_dataclass(a):
        from ._stored import _inventory  # pyright: ignore[reportPrivateUsage]

        # The storage schema identifies derived caches. Compare declarations
        # through their public bytes below, independent of Python object IDs.
        spec = _inventory()[0].get(type(a).__name__)
        names = (f.name for f in fields(a))
        return all(
            _same(stored_field(a, name), stored_field(b, name))
            for name in names
            if spec is None or (name not in spec.caches and name not in spec.snapshot)
        )
    if isinstance(a, Mapping):
        items = cast(Mapping[object, object], a).items()
        return len(items) == len(b) and all(
            _same(k, key) and _same(v, w) for (k, v), (key, w) in zip(items, b.items(), strict=True)
        )
    return a == b


def _outcome(operation: Callable[[], object]) -> object:
    try:
        return operation()
    except Refused as error:
        return error.refusals, error.context


def _compact(model: Model) -> tuple[bytes, bytes]:
    from ._model import write_model

    data = write_model(model, compact=True).encode()
    return data, sha256(data).digest()


def _statements(model: Model) -> object:
    # Compact bytes already compare the authored values of lazy physical runs.
    written = model._written_statements()  # pyright: ignore[reportPrivateUsage]
    return written.comparison, written.write_refusals


def _written(model: Model) -> tuple[str, str]:
    from ._model import write_model

    return write_model(model), model._answer_document_digest()  # pyright: ignore[reportPrivateUsage]


def _verify(candidate: Model, cold: Model) -> None:
    from ._view import view_digest

    if not _same(candidate, cold):
        raise BuildMismatch("model build mismatch in tables or places")
    for stage, read in (
        ("compact JSON and SHA-256", _compact),
        ("view digest", view_digest),
        ("written model", _written),
        ("statement comparison", _statements),
    ):
        actual = _outcome(lambda: read(candidate))
        token = _sections.set(None)
        try:
            expected = _outcome(lambda: read(cold))
        finally:
            _sections.reset(token)
        if not _same(actual, expected):
            raise BuildMismatch(f"model build mismatch in {stage}")


def checked_build(build: Callable[[], Model]) -> Model:
    """Return the built model after comparing it with a second build.

    `build` starts from inputs already read, so the second call repeats no step of the recipe and no I/O.
    """
    issues: object = None
    try:
        candidate = build()
    except Refused as error:
        candidate = None
        issues = error.refusals, error.context
    token = _sections.set(None)
    try:
        try:
            cold = build()
        except Refused as error:
            if candidate is not None or not _same(issues, (error.refusals, error.context)):
                raise BuildMismatch("model build mismatch in refusals") from error
            raise
        if candidate is None:
            raise BuildMismatch("model build mismatch in acceptance")
    finally:
        _sections.reset(token)
    # Reading a digest can materialize lazy declarations on the model.
    _verify(copy(candidate), cold)
    return candidate
