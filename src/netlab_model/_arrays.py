"""Store arrays so that no reader can change their data or their shape."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar, cast

import numpy as np
from numpy.typing import NDArray

_T = TypeVar("_T")
_Array = NDArray[Any]


def frozen_array(array: _Array) -> _Array:
    """Return the array itself if its data cannot change, and otherwise a copy that cannot."""
    base: object = array
    while isinstance(base, np.ndarray) and not base.flags.writeable:
        base = base.base
    if isinstance(base, bytes):
        return array
    return np.frombuffer(array.tobytes(), array.dtype).reshape(array.shape)  # pyright: ignore[reportUnknownMemberType]


class _ArraySlot(property):
    """A field of a slotted dataclass that returns a new view of its array on every read.

    The write flag protects the data, but NumPy lets a reader change the shape, strides and dtype of the array
    object itself, so that object stays in the slot. An entry pool is a pair of its array of codes and a
    tuple.
    """

    def __init__(self, slot: Any) -> None:
        self.slot = slot

        def read(instance: object) -> object:
            value = slot.__get__(instance)
            if isinstance(value, tuple):
                codes, pool = cast(tuple[_Array, object], value)
                return codes.view(), pool
            return None if value is None else value.view()

        super().__init__(read, slot.__set__)


def array_views(*names: str) -> Callable[[type[_T]], type[_T]]:
    def decorate(cls: type[_T]) -> type[_T]:
        for name in names:
            setattr(cls, name, _ArraySlot(vars(cls)[name]))
        return cls

    return decorate


def stored_field(record: object, name: str) -> object:
    """Return the array in the slot itself, so that the archive stores a shared array once."""
    slot = getattr(type(record), name, None)
    if isinstance(slot, _ArraySlot):
        return slot.slot.__get__(record, type(record))
    return getattr(record, name)
