"""Check that saved models reload with the same observations or report the damage to their archive."""

import dataclasses
import io
import json
import os
import zipfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast
from unittest import mock

import numpy as np
import pytest
import test_fields_cases as shared
from test_fields_cases import case_parameters, check_case

import netlab_model
from netlab_model import Model, Refused, view_digest, write_model

_SHARED_OBSERVATION = cast(Callable[..., None], shared._observation)  # pyright: ignore[reportPrivateUsage]
_CACHES = ("_forest", "_lookup", "_statements")


def _save(model: Model, path: Path) -> None:
    cast(Callable[[Model, Path], None], getattr(netlab_model, "save_model"))(model, path)


def _load(path: Path) -> Model:
    return cast(Callable[[Path], Model], getattr(netlab_model, "load_model"))(path)


def _members(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _write(path: Path, members: Mapping[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)


def _npy(array: np.ndarray[Any, Any], *, allow_pickle: bool = False) -> bytes:
    buffer = io.BytesIO()
    np.save(buffer, array, allow_pickle=allow_pickle)  # pyright: ignore[reportUnknownMemberType]
    return buffer.getvalue()


def _resize(members: dict[str, bytes], manifest: dict[str, Any]) -> None:
    """the manifest's size of the object table made to match it again, so that a later check refuses"""
    manifest["objects"]["size"] = len(members["objects.json"])
    members["manifest.json"] = json.dumps(manifest).encode()


def _flip(path: Path, name: str) -> None:
    """a byte of a member changed inside the archive, its CRC-32 as the ZIP records it left as it was"""
    with zipfile.ZipFile(path) as archive:
        info = archive.getinfo(name)
    data = bytearray(path.read_bytes())
    header = info.header_offset
    start = header + 30 + int.from_bytes(data[header + 26 : header + 28], "little")
    start += int.from_bytes(data[header + 28 : header + 30], "little")
    data[start + info.compress_size - 1] ^= 0xFF
    path.write_bytes(bytes(data))


@dataclasses.dataclass(frozen=True)
class _Altered:
    """what an alteration changed: the object's id, the member, and the values a refusal names"""

    object: int | None = None
    member: str | None = None
    names: tuple[str, ...] = ()


def _alter_object(
    objects: list[list[Any]],
    arrays: Mapping[str, np.ndarray[Any, Any]],
    members: dict[str, bytes],
    how: dict[str, Any],
) -> _Altered:
    cls = cast(str, how["class"])
    if "rename" in how:
        index = next(i for i, (name, _) in enumerate(objects) if name == cls)
        objects[index][0] = how["rename"]
        return _Altered(object=index)
    field = cast(str, how["field"])
    for index, (name, fields) in enumerate(objects):
        value = cast(dict[str, Any], fields).get(field) if name == cls else None
        member = f"arrays/{value[1]}.npy" if value and value[0] == "a" else ""
        if member in arrays and len(arrays[member]) > 0:
            changed = np.array(arrays[member], copy=True)
            changed.flat[0] = how["first"]
            members[member] = _npy(changed)
            return _Altered(object=index, member=member)
    raise AssertionError(f"no {cls} with an array member at {field}")


def _alter(path: Path, alter: dict[str, Any]) -> _Altered:
    """the alteration a case names, written into the file (`<first array>`: the manifest's first array)"""
    members = _members(path)
    manifest = cast(dict[str, Any], json.loads(members["manifest.json"]))
    objects = cast(list[list[Any]], json.loads(members["objects.json"])["objects"])
    names = [cast(str, entry["name"]) for entry in cast(list[dict[str, Any]], manifest["arrays"])]
    arrays = {name: np.load(io.BytesIO(members[name]), allow_pickle=False) for name in names}
    ((kind, value),) = alter.items()
    if value == "<first array>":
        value = names[0]
    altered = _Altered(member=value) if isinstance(value, str) else _Altered()
    if kind == "manifest":
        keys = cast(dict[str, Any], value)
        named = tuple(str(x) for key, stored in keys.items() for x in (stored, manifest[key]))
        altered = _Altered(names=named)
        manifest.update(keys)
        members["manifest.json"] = json.dumps(manifest).encode()
    elif kind == "drop":
        del members[value]
    elif kind == "add":
        members[value] = b"extra"
    elif kind == "flip":
        _flip(path, value)
        return altered
    elif kind == "reshape":
        longer = np.concatenate([arrays[value], arrays[value][:1]])  # pyright: ignore[reportUnknownMemberType]
        members[value] = _npy(longer)
        _resize(members, manifest)
    elif kind == "object_dtype":
        objects_array = np.asarray([None] * len(arrays[value]), dtype=object)
        members[value] = _npy(objects_array, allow_pickle=True)
        _resize(members, manifest)
    elif kind == "object":
        altered = _alter_object(objects, arrays, members, cast(dict[str, Any], value))
        table = {**json.loads(members["objects.json"]), "objects": objects}
        members["objects.json"] = json.dumps(table).encode()
        _resize(members, manifest)
    else:
        raise AssertionError(f"no alteration {kind}")
    _write(path, members)
    return altered


def _broadcast_kept(saved: object, loaded: object, memo: set[tuple[int, int]]) -> None:
    """every array broadcast in the saved model (a zero stride) is broadcast in the loaded one"""
    if (id(saved), id(loaded)) in memo:
        return
    memo.add((id(saved), id(loaded)))
    if isinstance(saved, np.ndarray):
        array = cast(np.ndarray[Any, Any], saved)
        if array.ndim == 1 and array.size > 1 and array.strides == (0,):
            assert isinstance(loaded, np.ndarray), loaded
            assert cast(np.ndarray[Any, Any], loaded).strides == (0,), "a broadcast array written out"
    elif dataclasses.is_dataclass(saved) and not isinstance(saved, type):
        for item in dataclasses.fields(saved):
            if item.name not in _CACHES:
                _broadcast_kept(getattr(saved, item.name), getattr(loaded, item.name), memo)
    elif isinstance(saved, (tuple, list)):
        pairs = zip(cast(Sequence[object], saved), cast(Sequence[object], loaded), strict=True)
        for left, right in pairs:
            _broadcast_kept(left, right, memo)
    elif isinstance(saved, (MappingProxyType, dict)):
        left_map = cast(Mapping[object, object], saved)
        right_map = cast(Mapping[object, object], loaded)
        for key in left_map:
            _broadcast_kept(left_map[key], right_map[key], memo)


def _digest(model: Model) -> object:
    try:
        return view_digest(model)
    except Refused as error:
        return ("not-specified", error.refusals[0].rule)


def _written(model: Model) -> object:
    try:
        return write_model(model)
    except Exception as error:  # noqa: BLE001 - the same refusal on both sides is what is compared
        return (type(error).__name__, str(error))


def _save_fails(model: Model, path: Path) -> None:
    _save(model, path)
    before = path.read_bytes()
    with mock.patch.object(os, "replace", side_effect=OSError("rename refused")), pytest.raises(OSError):
        _save(model, path)
    assert path.read_bytes() == before, "a failed save changed the earlier file"
    assert sorted(p.name for p in path.parent.iterdir() if p.name.startswith(path.name)) == [path.name]
    assert _load(path) == model


def _refused(path: Path, wanted: list[str], altered: _Altered) -> None:
    with pytest.raises(Refused) as error:
        _load(path)
    (refusal,) = error.value.refusals
    assert refusal.rule == "stored-form", refusal
    (place,) = refusal.places
    steps = {"<altered>": str(altered.object), "<member>": str(altered.member)}
    assert place.source == str(path), place
    expected = [steps.get(step, step) for step in wanted]
    assert [str(step) for step in place.key_path] == expected, place.key_path
    assert all(name in refusal.message for name in altered.names), (refusal.message, altered.names)


def _stored_observation(model: Model, spec: dict[str, Any], texts: Any, route: str) -> None:
    path = cast(Path, texts.directory) / "case.stored"
    if "save_fails" in spec:
        _save_fails(model, path)
        return
    _save(model, path)
    altered = _alter(path, cast(dict[str, Any], spec["alter"])) if "alter" in spec else _Altered()
    if "refused" in spec:
        _refused(path, cast(list[str], spec["refused"]), altered)
        return
    if spec.get("parse") == "forbidden":
        import yaml.reader

        refuse = AssertionError("text parsed on load")
        with mock.patch.object(yaml.reader.Reader, "__init__", side_effect=refuse):
            reloaded = _load(path)
    else:
        reloaded = _load(path)
    assert reloaded == model
    assert _digest(reloaded) == _digest(model)
    assert _written(reloaded) == _written(model)
    if spec.get("broadcast") == "kept":
        _broadcast_kept(model, reloaded, set())
    for observation in cast(list[dict[str, Any]], spec.get("then", [])):
        ((operation, inner),) = observation.items()
        _observation(reloaded, operation, inner, texts, route)


def _observation(model: Model, operation: str, spec: Any, *args: Any, **kwargs: Any) -> None:
    if operation == "stored":
        _stored_observation(model, cast(dict[str, Any], spec), *args)
        return
    _SHARED_OBSERVATION(model, operation, spec, *args, **kwargs)


@pytest.mark.parametrize("case", case_parameters("stored"))
def test_stored_case(case: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shared, "_observation", _observation)
    check_case(case, tmp_path)
