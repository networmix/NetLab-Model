"""Compare stored model fields by value in the input and round-trip tests."""

from __future__ import annotations

import marshal
from collections.abc import Mapping
from fractions import Fraction
from hashlib import sha256
from types import MappingProxyType
from typing import Any, cast

import numpy as np

import netlab_model as n
from netlab_model._columns import PlaceTable
from netlab_model._stored import _inventory  # pyright: ignore[reportPrivateUsage]


def digest(*parts: bytes) -> str:
    """Frame the parts so that changing a boundary also changes the hash."""
    result = sha256()
    for part in parts:
        result.update(len(part).to_bytes(8, "little"))
        result.update(part)
    return result.hexdigest()


class StoredValues:
    """Hash each field by value, independent of object sharing, with caches excluded."""

    def __init__(self) -> None:
        self.classes = _inventory()[0]
        self.memo: dict[int, str] = {}

    def fields(self, obj: object) -> dict[str, str]:
        spec = self.classes[type(obj).__name__]
        assert type(obj) is spec.cls
        result: dict[str, str] = {}
        for name in spec.values:
            if name in spec.snapshot:
                assert isinstance(obj, n.Model)
                item = obj._statement_snapshot()  # pyright: ignore[reportPrivateUsage]
            elif isinstance(obj, PlaceTable) and name == "paths":
                item = tuple(obj.paths)
            elif name == "_attr_bundles":
                item = tuple(getattr(obj, name))
            else:
                item = getattr(obj, name)
            if name == "data" and isinstance(item, bytes) and not getattr(obj, "producer", False):
                result[name] = digest(b"y", item)
            else:
                result[name] = self.value(item)
        return result

    def value(self, value: object) -> str:
        if value is None:
            return digest(b"n")
        if isinstance(value, str):
            return digest(b"s", value.encode())
        if isinstance(value, bool):
            return digest(b"b", b"1" if value else b"0")
        if isinstance(value, int):
            return digest(b"i", str(value).encode())
        if isinstance(value, float):
            return digest(b"f", repr(value).encode())
        if isinstance(value, Fraction):
            return digest(b"q", f"{value.numerator}/{value.denominator}".encode())
        if isinstance(value, bytes):
            # Producer sources and statement snapshots are marshalled. Reference
            # numbers in the encoding can differ for equal input values.
            return digest(b"Y", repr(marshal.loads(value)).encode())
        if isinstance(value, tuple):
            return digest(b"t", *(self.value(item).encode() for item in cast(tuple[object, ...], value)))
        if isinstance(value, range):
            return digest(b"r", repr((value.start, value.stop, value.step)).encode())
        if isinstance(value, (dict, MappingProxyType)):
            pairs = cast(Mapping[object, object], value).items()
            tag = b"d" if isinstance(value, dict) else b"m"
            return digest(
                tag, *(digest(self.value(k).encode(), self.value(v).encode()).encode() for k, v in pairs)
            )
        if isinstance(value, np.ndarray):
            # A column can issue temporary views whose object IDs are reused.
            array = cast(np.ndarray[Any, np.dtype[Any]], value)
            assert not array.dtype.hasobject
            return digest(b"a", array.dtype.str.encode(), repr(array.shape).encode(), array.tobytes())
        identity = id(value)
        if identity not in self.memo:
            parts = [b"o", type(value).__name__.encode()]
            for name, child in self.fields(value).items():
                parts.extend((name.encode(), child.encode()))
            self.memo[identity] = digest(*parts)
        return self.memo[identity]
