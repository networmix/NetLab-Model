"""Read and write prepared models as a ZIP archive of typed values and arrays."""

from __future__ import annotations

import json
import marshal
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction
from functools import cache
from hashlib import sha256
from importlib import import_module
from importlib.resources import files
from io import BytesIO
from pathlib import Path
from secrets import token_hex
from struct import error as StructError
from types import MappingProxyType
from typing import Any, cast
from zipfile import ZIP_STORED, BadZipFile, ZipFile, ZipInfo

import numpy as np
from numpy.typing import NDArray

from ._arrays import stored_field
from ._columns import PackedAttributes, PackedPaths, PlaceTable
from ._integer_text import decimal_integer, decimal_text
from ._model import Model, _Source, _StatementSnapshot  # pyright: ignore[reportPrivateUsage]
from ._records import SURROGATE_TEXT, FrozenMap, KeyPath, Place, Refused, has_surrogate, refuse
from ._schema import STATEMENT_SHA256
from ._stored_structure import InvalidStoredForm, check_structure
from ._version import __version__
from ._view import view_digest

_Array = NDArray[Any]
_Path = str | os.PathLike[str]
_JsonObject = dict[str, Any]
_MANIFEST = "manifest.json"
_OBJECTS = "objects.json"
_FORMAT = 1
_ARRAYS = "arrays"
_MAX_JSON_DEPTH = 512
_JSON_STRUCTURE = re.compile(rb'"[^"\\]*+(?:\\[\s\S][^"\\]*+)*+"?|[\[\]{}]')
_JSON_TOO_DEEP = "archive member nests deeper than a saved model does"
_SOURCE_FILENAMES = {(Place, "source"), (PlaceTable, "sources"), (_Source, "name")}
_REBUILD = "Rebuild the model from its source and save it again."
_CONTENT_ERRORS = (
    EOFError,
    TypeError,
    ValueError,
    LookupError,
    AttributeError,
    ArithmeticError,
    RecursionError,
    RuntimeError,
    OSError,
    MemoryError,
    SyntaxError,
    StructError,
)


@dataclass(frozen=True, slots=True)
class _Class:
    cls: type[object]
    values: tuple[str, ...]
    caches: tuple[str, ...]
    snapshot: tuple[str, ...]
    inline: bool


@cache
def _inventory() -> tuple[dict[str, _Class], dict[str, object]]:
    package = files("netlab_model")
    registry = package.joinpath("FIELDS.json").read_bytes()
    schema = package.joinpath("STORED.json").read_bytes()
    classes = cast(dict[str, _JsonObject], json.loads(schema)["classes"])
    specs: dict[str, _Class] = {}
    for name, spec in classes.items():
        homes = cast(dict[str, dict[str, str]], spec["fields"])
        stored = tuple(field for field, info in homes.items() if info["home"] != "cache")
        caches = tuple(field for field, info in homes.items() if info["home"] == "cache")
        snapshot = tuple(field for field, info in homes.items() if info["home"] == "snapshot")
        cls = cast(type[object], getattr(import_module(f".{spec['module']}", __package__), name))
        specs[name] = _Class(cls, stored, caches, snapshot, bool(spec.get("inline")))
    versions: dict[str, object] = {
        "format": _FORMAT,
        "module": __version__,
        "registry": "sha256:" + sha256(registry).hexdigest(),
        "schema": "sha256:" + sha256(schema).hexdigest(),
        "statement": STATEMENT_SHA256,
    }
    return specs, versions


def _json_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode()


def _array_name(index: int) -> str:
    return f"{_ARRAYS}/{index}.npy"


class _Encoder:
    def __init__(self, classes: dict[str, _Class]) -> None:
        self.classes = classes
        self.objects: list[tuple[str, dict[str, object]]] = []
        self.arrays: list[_Array] = []
        self.object_ids: dict[int, int] = {}
        self.array_ids: dict[int, int] = {}
        self.byte_ids: dict[int, int] = {}

    def array(self, value: _Array) -> int:
        index = self.array_ids.setdefault(id(value), len(self.arrays))
        if index == len(self.arrays):
            if value.dtype.hasobject:
                raise TypeError("Cannot store an array of objects")
            self.arrays.append(value)
        return index

    def record(self, value: object, *, key: bool) -> int:
        name = type(value).__name__
        spec = self.classes.get(name)
        if spec is None or type(value) is not spec.cls or (key and not spec.inline):
            raise TypeError(f"Cannot store {name}" + (" as a mapping key" if key else ""))
        index = self.object_ids.setdefault(id(value), len(self.objects))
        if index == len(self.objects):
            fields: dict[str, object] = {}
            self.objects.append((name, fields))
            for field in spec.values:
                if field in spec.snapshot:
                    item = cast(Model, value)._statement_snapshot()  # pyright: ignore[reportPrivateUsage]
                else:
                    item = stored_field(value, field)
                fields[field] = self.value(item)
        return index

    def value(self, value: object, *, key: bool = False) -> tuple[object, ...]:
        if value is None:
            return ("n",)
        if isinstance(value, str):
            return "s", value
        if isinstance(value, (tuple, PackedPaths, PackedAttributes)):
            return "t", [
                self.value(item, key=key)
                for item in cast(tuple[object, ...] | PackedPaths | PackedAttributes, value)
            ]
        if isinstance(value, bool):
            return "b", value
        if isinstance(value, int):
            return "i", decimal_text(value)
        if isinstance(value, float):
            return "f", repr(value)
        if isinstance(value, Fraction):
            return "q", f"{decimal_text(value.numerator)}/{decimal_text(value.denominator)}"
        if isinstance(value, bytes):
            index = self.byte_ids.get(id(value))
            if index is None:
                index = self.array(np.frombuffer(value, dtype=np.uint8))  # pyright: ignore[reportUnknownMemberType]
                self.byte_ids[id(value)] = index
            return "y", index
        if isinstance(value, np.ndarray) and not key:
            return "a", self.array(cast(_Array, value))
        if isinstance(value, range):
            return "r", value.start, value.stop, value.step
        if isinstance(value, (dict, MappingProxyType)) and not key:
            pairs = cast(Mapping[object, object], value).items()
            return ("d" if isinstance(value, dict) else "m"), [
                (self.value(name, key=True), self.value(item)) for name, item in pairs
            ]
        return "o", self.record(value, key=key)  # pyright: ignore[reportUnknownArgumentType]

    def write(self, archive: ZipFile, model: Model, provenance: dict[str, object]) -> None:
        root = self.record(model, key=False)
        objects = _json_bytes({"objects": self.objects})
        members: list[dict[str, object]] = []
        broadcasts: list[dict[str, object]] = []
        for index, array in enumerate(self.arrays):
            if array.ndim == 1 and array.size > 1 and array.strides[0] == 0:
                scalar = cast(np.generic, array[0])
                broadcasts.append(
                    {
                        "array": index,
                        "dtype": array.dtype.str,
                        "length": array.size,
                        "value": self.value(scalar.item()),
                    }
                )
            else:
                name = _array_name(index)
                members.append({"name": name, "dtype": array.dtype.str, "shape": array.shape})
                with archive.open(name, "w", force_zip64=array.nbytes >= 2**30) as entry:
                    np.save(entry, array, allow_pickle=False)  # pyright: ignore[reportUnknownMemberType]
        archive.writestr(_OBJECTS, objects)
        archive.writestr(
            _MANIFEST,
            _json_bytes(
                {
                    **provenance,
                    "root": root,
                    "objects": {"size": len(objects)},
                    "arrays": members,
                    "broadcast": broadcasts,
                }
            ),
        )


def _view_identity(model: Model) -> str | None:
    """The digest of the model's view, or `None` if a value in it has no form in a view."""
    try:
        return view_digest(model)
    except Refused as error:
        if any(issue.rule != "missing-rule" for issue in error.refusals):
            raise
        return None


def save_model(model: Model, path: _Path) -> None:
    """Save a prepared model in one file, replacing the destination after the save succeeds."""
    destination = Path(path)
    classes, versions = _inventory()
    provenance = {**versions, "view_digest": _view_identity(model)}
    while True:
        temporary = destination.parent / f"{destination.name}.{token_hex(8)}.tmp"
        try:
            stream = temporary.open("x+b")
        except FileExistsError:
            continue
        break
    try:
        with stream:
            with ZipFile(stream, "w", compression=ZIP_STORED) as archive:
                _Encoder(classes).write(archive, model, provenance)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _object(value: object, keys: set[str]) -> _JsonObject:
    if not isinstance(value, dict):
        raise InvalidStoredForm("expected a JSON object")
    result = cast(_JsonObject, value)
    if result.keys() != keys:
        raise InvalidStoredForm(f"found keys {list(result)!r}, expected {sorted(keys)!r}")
    return result


def _list(value: object) -> list[object]:
    if not isinstance(value, list):
        raise InvalidStoredForm("expected a JSON list")
    return cast(list[object], value)


def _pair(value: object, label: str) -> tuple[object, object]:
    items = _list(value)
    if len(items) != 2:
        raise InvalidStoredForm(f"{label} must contain two values")
    return items[0], items[1]


def _integer(value: object) -> int:
    if type(value) is not int:
        raise InvalidStoredForm("expected an integer")
    return value


def _string(value: object) -> str:
    if not isinstance(value, str):
        raise InvalidStoredForm("expected text")
    return value


def _decimal(value: object) -> int:
    text = _string(value)
    digits = text.removeprefix("-")
    if not (digits.isascii() and digits.isdecimal()):
        raise InvalidStoredForm("expected decimal integer text")
    return decimal_integer(text)


def _index(value: object, size: int) -> int:
    index = _integer(value)
    if not 0 <= index < size:
        raise InvalidStoredForm(f"index {index} is outside the {size} entries")
    return index


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise InvalidStoredForm("a JSON object repeats a key")
    return result


def _check_json_depth(blob: bytes) -> None:
    """Count arrays and objects outside strings. The JSON decoder checks syntax."""
    depth = 0
    for token in _JSON_STRUCTURE.finditer(blob):
        first = blob[token.start()]
        if first in b"[{":
            depth += 1
            if depth > _MAX_JSON_DEPTH:
                raise InvalidStoredForm(_JSON_TOO_DEEP)
        elif first in b"]}":
            depth -= 1


def _parse(blob: bytes) -> object:
    _check_json_depth(blob)
    try:
        return json.loads(blob.decode("utf-8"), object_pairs_hook=_unique_pairs)
    except InvalidStoredForm:
        raise
    except RecursionError:
        raise InvalidStoredForm(_JSON_TOO_DEEP) from None
    except ValueError:
        raise InvalidStoredForm("archive member must contain valid UTF-8 JSON") from None


class _StoredFile:
    def __init__(self, path: str) -> None:
        self.path = path
        self.at: KeyPath = ()

    def refusal(self, message: str) -> Refused:
        return refuse(
            "stored-form", f"Stored model: {message}. {_REBUILD}", Place(self.path, key_path=self.at)
        )

    def invalid_content(self) -> Refused:
        member = self.at[0] if self.at else None
        if member == _MANIFEST:
            return self.refusal("manifest entry has invalid data")
        if member == _OBJECTS:
            return self.refusal("object table entry has invalid data for this field")
        return self.refusal("archive contains invalid ZIP data")

    def read(self, archive: ZipFile, name: str) -> bytes:
        self.at = (name,)
        try:
            return archive.read(name)
        except BadZipFile:
            raise InvalidStoredForm("ZIP member is damaged or failed its CRC-32 check") from None
        except Exception:
            raise InvalidStoredForm("ZIP member could not be read") from None

    def check_version(self, key: str, stored: object, running: object) -> None:
        self.at = (_MANIFEST, key)
        if type(stored) is not type(running) or stored != running:
            raise InvalidStoredForm(f"{key} is {stored!r} in the file, expected {running!r}")

    def manifest(
        self, archive: ZipFile, versions: dict[str, object]
    ) -> tuple[_JsonObject, list[tuple[int, str, _JsonObject]], list[_JsonObject]]:
        members: dict[str, ZipInfo] = {}
        for info in archive.infolist():
            self.at = (info.filename,)
            if info.filename in members:
                raise InvalidStoredForm("archive repeats this member")
            members[info.filename] = info
        self.at = (_MANIFEST,)
        if _MANIFEST not in members:
            raise InvalidStoredForm("archive is missing this member")
        raw = _parse(self.read(archive, _MANIFEST))
        if not isinstance(raw, dict):
            raise InvalidStoredForm("expected a JSON object")
        manifest = cast(_JsonObject, raw)
        self.at = (_MANIFEST, "format")
        if "format" not in manifest:
            raise InvalidStoredForm("manifest is missing the format version")
        self.check_version("format", manifest["format"], versions["format"])
        self.at = (_MANIFEST,)
        manifest = _object(
            manifest,
            {*versions, "view_digest", "root", "objects", "arrays", "broadcast"},
        )
        self.at = (_OBJECTS,)
        if _OBJECTS not in members:
            raise InvalidStoredForm("archive is missing this member")
        arrays: list[tuple[int, str, _JsonObject]] = []
        expected = {_MANIFEST, _OBJECTS}
        self.at = (_MANIFEST, "arrays")
        for item in _list(manifest["arrays"]):
            entry = _object(item, {"name", "dtype", "shape"})
            name = _string(entry["name"])
            digits = name.removeprefix(f"{_ARRAYS}/").removesuffix(".npy")
            index = _decimal(digits)
            if index < 0 or name != _array_name(index) or (arrays and index <= arrays[-1][0]):
                raise InvalidStoredForm(f"invalid or out-of-order array name {name!r}")
            if name not in members:
                self.at = (name,)
                raise InvalidStoredForm("archive is missing this member")
            arrays.append((index, name, entry))
            expected.add(name)
        for name in members:
            if name not in expected:
                self.at = (name,)
                raise InvalidStoredForm("archive has an extra member")
        for key in ("module", "registry", "schema", "statement"):
            self.check_version(key, manifest[key], versions[key])
        self.at = (_MANIFEST, "broadcast")
        broadcasts = [
            _object(item, {"array", "dtype", "length", "value"}) for item in _list(manifest["broadcast"])
        ]
        return manifest, arrays, broadcasts

    def load(self, archive: ZipFile, classes: dict[str, _Class], versions: dict[str, object]) -> Model:
        manifest, members, broadcasts = self.manifest(archive, versions)
        objects = self.read(archive, _OBJECTS)
        size = _integer(_object(manifest["objects"], {"size"})["size"])
        if len(objects) != size:
            raise InvalidStoredForm(f"object table has {len(objects)} bytes, expected {size}")
        blobs = [self.read(archive, name) for _, name, _ in members]
        arrays: list[_Array | None] = [None] * (len(members) + len(broadcasts))
        for (index, name, entry), blob in zip(members, blobs, strict=True):
            self.at = (name,)
            if not 0 <= index < len(arrays):
                raise InvalidStoredForm("array index is outside the array table")
            try:
                arrays[index] = _load_array(blob, entry)
            except InvalidStoredForm:
                raise
            except _CONTENT_ERRORS:
                raise InvalidStoredForm(
                    "array member needs a valid NumPy header and payload with a non-object dtype"
                ) from None
        self.at = (_MANIFEST, "broadcast")
        for index, entry in enumerate(broadcasts):
            self.at = (_MANIFEST, "broadcast", index)
            slot = _index(entry["array"], len(arrays))
            if arrays[slot] is not None:
                raise InvalidStoredForm(f"array index {slot} is repeated")
            arrays[slot] = _broadcast(entry)
        self.at = (_OBJECTS,)
        table = _parse(objects)
        del objects
        decoder = _Decoder(self, classes, cast(list[_Array], arrays), table)
        del table
        decoder.fill()
        self.at = (_MANIFEST, "root")
        root = decoder.records[_index(manifest["root"], len(decoder.records))]
        if not isinstance(root, Model):
            self.at = (_OBJECTS, _integer(manifest["root"]))
            raise InvalidStoredForm(f"root has class {type(root).__name__}, expected Model")
        check_structure(root, decoder.records, self.structure_at)
        for index, record in enumerate(decoder.records):
            if isinstance(record, _Source) and record.producer:
                # Replay reads the original declarations before applying overrides.
                self.structure_at(index, "data")
                _check_statement_text(record.data)
        root._init_digest_cache()  # pyright: ignore[reportPrivateUsage]
        self.check_version("view_digest", manifest["view_digest"], _view_identity(root))
        return root

    def structure_at(self, index: int, field: str) -> None:
        self.at = (_OBJECTS, index, field)


def _load_array(blob: bytes, entry: _JsonObject) -> _Array:
    dtype = _string(entry["dtype"])
    shape = tuple(_integer(axis) for axis in _list(entry["shape"]))
    with BytesIO(blob) as stream:
        array = cast(
            NDArray[np.generic],
            np.lib.format.read_array(stream, allow_pickle=False),  # pyright: ignore[reportUnknownMemberType]
        )
        if stream.tell() != len(blob):
            raise InvalidStoredForm("array member has bytes beyond its NumPy array")
    if array.dtype.str != dtype or array.shape != shape:
        raise InvalidStoredForm(
            f"array header has dtype {array.dtype.str!r} and shape {array.shape}, "
            f"expected dtype {dtype!r} and shape {shape}"
        )
    order = "F" if array.flags.f_contiguous else "C"
    # NumPy has validated the payload. Reuse the immutable ZIP member bytes as its backing store.
    data = np.frombuffer(  # pyright: ignore[reportUnknownMemberType]
        blob, dtype=array.dtype, offset=len(blob) - array.nbytes
    )
    return data.reshape(array.shape, order=order)


def _broadcast(entry: _JsonObject) -> _Array:
    dtype = np.dtype(_string(entry["dtype"]))
    size = _integer(entry["length"])
    if dtype.hasobject or size <= 1:
        raise InvalidStoredForm("broadcast needs a non-object dtype and length greater than one")
    value = _scalar(_list(entry["value"]))
    if type(value) not in (bool, int, float):
        raise InvalidStoredForm("broadcast needs a numeric or boolean scalar")
    data = np.asarray(value, dtype=dtype).tobytes()
    return np.broadcast_to(np.frombuffer(data, dtype=dtype), (size,))  # pyright: ignore[reportUnknownMemberType]


def _scalar(value: list[object], *, filename: bool = False) -> object:
    match value:
        case ["n"]:
            return None
        case ["b", bool(item)]:
            return item
        case ["i", item]:
            return _decimal(item)
        case ["f", str(item)]:
            try:
                return float(item)
            except ValueError:
                raise InvalidStoredForm("floating-point value needs a number, nan, inf or -inf") from None
        case ["q", str(item)]:
            numerator, separator, denominator = item.partition("/")
            if not separator:
                raise InvalidStoredForm("fraction needs a numerator and denominator separated by /")
            top, bottom = _decimal(numerator), _decimal(denominator)
            if bottom == 0:
                raise InvalidStoredForm("fraction denominator must be nonzero")
            return Fraction(top, bottom)
        case ["s", str(item)]:
            if not filename and has_surrogate(item):
                raise InvalidStoredForm(SURROGATE_TEXT)
            return item
        case ["r", start, stop, step]:
            start, stop, step = _integer(start), _integer(stop), _integer(step)
            if step == 0:
                raise InvalidStoredForm("range step must be nonzero")
            return range(start, stop, step)
        case _:
            raise InvalidStoredForm("unrecognized typed value or invalid payload")


def _check_statement_text(data: bytes) -> None:
    # Stored declarations can hold text absent from the model's tables.
    pending = [cast(object, marshal.loads(data))]
    seen: set[int] = set()
    while pending:
        value = pending.pop()
        identity = id(value)
        if isinstance(value, str):
            if has_surrogate(value):
                raise InvalidStoredForm(SURROGATE_TEXT)
        elif isinstance(value, (dict, list, tuple)) and identity not in seen:
            seen.add(identity)
            if isinstance(value, dict):
                mapping = cast(dict[object, object], value)
                pending.extend(mapping)
                pending.extend(mapping.values())
            else:
                pending.extend(cast(list[object] | tuple[object, ...], value))


class _Decoder:
    def __init__(
        self, source: _StoredFile, classes: dict[str, _Class], arrays: list[_Array], table: object
    ) -> None:
        self.source = source
        self.arrays = arrays
        self.bytes: dict[int, bytes] = {}
        self.records: list[object] = []
        self.specs: list[_Class] = []
        self.fields: list[_JsonObject] = []
        self.filled: set[int] = set()
        self.filling: set[int] = set()
        for index, row in enumerate(_list(_object(table, {"objects"})["objects"])):
            self.source.at = (_OBJECTS, index)
            name, raw_fields = _pair(row, "object table entry")
            name = _string(name)
            if name not in classes:
                raise InvalidStoredForm(f"class {name!r} is absent from the stored schema")
            spec = classes[name]
            fields = _object(raw_fields, set(spec.values))
            self.records.append(object.__new__(spec.cls))
            self.specs.append(spec)
            self.fields.append(fields)

    def fill(self) -> None:
        for index, spec in enumerate(self.specs):
            if spec.inline:
                self.inline(index)
        for index, spec in enumerate(self.specs):
            if not spec.inline:
                self.record(index)

    def inline(self, index: int) -> None:
        if index in self.filled:
            return
        if index in self.filling:
            raise InvalidStoredForm("inline objects refer to themselves")
        self.filling.add(index)
        at = self.source.at
        self.record(index)
        self.source.at = at
        self.filling.remove(index)
        self.filled.add(index)

    def record(self, index: int) -> None:
        record, spec = self.records[index], self.specs[index]
        fields = self.fields[index]
        for field in spec.caches:
            object.__setattr__(record, field, None)
        for field in spec.values:
            self.source.at = (_OBJECTS, index, field)
            value = self.value(
                fields[field], inline=spec.inline, filename=(spec.cls, field) in _SOURCE_FILENAMES
            )
            if field in spec.snapshot and not isinstance(value, _StatementSnapshot):
                raise InvalidStoredForm("model statements must be a statement snapshot")
            if isinstance(record, _StatementSnapshot) and field == "authored":
                if not isinstance(value, bytes):
                    raise InvalidStoredForm("authored statements must be stored as bytes")
                _check_statement_text(value)
            object.__setattr__(record, field, value)
        fields.clear()

    def value(
        self, encoded: object, *, key: bool = False, inline: bool = False, filename: bool = False
    ) -> object:
        value = _list(encoded)
        match value:
            case ["a", item] if not key:
                return self.arrays[_index(item, len(self.arrays))]
            case ["y", item]:
                index = _index(item, len(self.arrays))
                data = self.bytes.get(index)
                if data is None:
                    array = self.arrays[index]
                    if array.ndim != 1 or array.dtype != np.dtype(np.uint8):
                        raise InvalidStoredForm("bytes must refer to a one-dimensional uint8 array")
                    data = self.bytes[index] = array.tobytes()
                return data
            case ["t", items]:
                return tuple(
                    self.value(item, key=key, inline=inline, filename=filename) for item in _list(items)
                )
            case ["m" | "d" as tag, items] if not key:
                mapping: dict[object, object] = {}
                for pair in _list(items):
                    name, item = _pair(pair, "mapping entry")
                    decoded = self.value(name, key=True, inline=inline)
                    if decoded in mapping:
                        raise InvalidStoredForm("typed mapping repeats a key")
                    mapping[decoded] = self.value(item, inline=inline)
                return FrozenMap(mapping) if tag == "d" else MappingProxyType(mapping)
            case ["o", item]:
                index = _index(item, len(self.records))
                spec = self.specs[index]
                if key and not spec.inline:
                    raise InvalidStoredForm(f"{spec.cls.__name__} cannot be a mapping key")
                if inline and spec.inline:
                    self.inline(index)
                return self.records[index]
            case _:
                return _scalar(value, filename=filename)


def load_model(path: _Path) -> Model:
    """Load a saved model without reading its source files."""
    classes, versions = _inventory()
    source = _StoredFile(str(path))
    try:
        stream = Path(path).open("rb")
    except OSError as error:
        raise refuse("read-error", f"cannot read stored model: {error}", Place(str(path), 1, 1)) from error
    with stream:
        try:
            with ZipFile(stream) as archive:
                return source.load(archive, classes, versions)
        except BadZipFile:
            raise source.refusal("file must contain a ZIP archive") from None
        except InvalidStoredForm as error:
            raise source.refusal(str(error)) from None
        except _CONTENT_ERRORS:
            raise source.invalid_content() from None
