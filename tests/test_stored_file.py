"""Exercise archive transport, permissions and refusals through the public calls."""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

import netlab_model
from netlab_model import (
    Model,
    Place,
    Refusal,
    Refused,
    Stated,
    _model,  # pyright: ignore[reportPrivateUsage]
    _records,  # pyright: ignore[reportPrivateUsage]
    build_model,
    load_model,
    read_model,
    save_model,
    write_model,
)


def test_missing_archive_is_a_read_error(tmp_path: Path) -> None:
    path = tmp_path / "missing.stored"
    with pytest.raises(Refused) as error:
        load_model(path)
    (issue,) = error.value.refusals
    assert issue.rule == "read-error"
    assert issue.places == (Place(str(path), 1, 1, ()),)
    assert issue.message.startswith("cannot read stored model: ")


def test_archive_manifest_records_the_statement_hash(tmp_path: Path) -> None:
    registry = Path(netlab_model.__file__).with_name("FIELDS.json")
    expected = json.loads(registry.read_bytes())["statement"]["sha256"]
    assert len(expected) == 64 and all(char in "0123456789abcdef" for char in expected)
    path = tmp_path / "model.stored"
    save_model(build_model({}), path)
    with ZipFile(path) as archive:
        assert json.loads(archive.read("manifest.json"))["statement"] == expected


def test_stored_units_must_be_resolved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "model.yaml"
    source.write_text("vars: {u: m}\nunits: {length: $u}\n", encoding="utf-8")
    valid = read_model(source)
    good = tmp_path / "good.stored"
    save_model(valid, good)
    source.unlink()
    assert load_model(good).units.length == Stated("m", Place(str(source), 2, 17, ("units", "length")))

    # Build the unresolved unit that an older producer could write.
    def legacy_unit_refusals(_: object) -> list[Refusal]:
        return []

    with monkeypatch.context() as legacy:
        legacy.setattr(_model, "unit_refusals", legacy_unit_refusals)
        invalid = build_model({"units": {"length": "$u"}})
    bad = tmp_path / "old.stored"
    save_model(invalid, bad)

    with pytest.raises(Refused) as caught:
        load_model(bad)
    (issue,) = caught.value.refusals
    assert issue.rule == "stored-form"
    assert issue.message == (
        "Stored model: units.length: unbound variable $u. Define it in `vars`. "
        "Rebuild the model from its source and save it again."
    )
    (place,) = issue.places
    assert place.source == str(bad)
    assert place.key_path[0] == "objects.json" and isinstance(place.key_path[1], int)
    assert place.key_path[2:] == ("length",)


@pytest.mark.parametrize("field", ["pool", "authored", "data"])
def test_old_archive_refuses_surrogate_model_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    def document(text: str) -> dict[str, object]:
        if field == "authored":
            return {"vars": {"note": text}}
        if field == "data":
            return {"vars": {"note": text}, "network": {"nodes": {"n": {"attrs.note": "$note"}}}}
        return {"network": {"nodes": {"n": {"attrs": {"note": text}}}}}

    path = tmp_path / "old.stored"
    valid = build_model(document("iface-🌐"))
    if field == "data":
        valid = valid.with_vars({"note": "green"})
    save_model(valid, path)
    restored = load_model(path)
    assert restored == valid
    assert write_model(restored) == write_model(valid)
    if field == "data":
        assert restored.nodes.column("attrs.note").decode([0]) == ["green"]
        replayed = restored.with_vars({"note": "new"})
        assert replayed.nodes.column("attrs.note").decode([0]) == ["new"]

    # Older producers accepted surrogate code points. Use the same archive
    # writer to reproduce those bytes without weakening today's reader.
    def legacy_text(text: str, _: Place) -> str:
        return text

    with monkeypatch.context() as legacy:
        legacy.setattr(_records, "_producer_text", legacy_text)
        invalid = build_model(document("iface-\udcff"))
        if field == "data":
            invalid = invalid.with_vars({"note": "green"})
            assert write_model(invalid) == write_model(valid)
        save_model(invalid, path)
    with pytest.raises(Refused) as error:
        load_model(path)
    (issue,) = error.value.refusals
    assert issue.rule == "stored-form"
    assert "text must contain Unicode scalar values, not surrogate code points" in issue.message
    (place,) = issue.places
    assert place.source == str(path)
    assert place.key_path[0] == "objects.json" and isinstance(place.key_path[1], int)
    assert place.key_path[2:] == (field,)


@pytest.mark.skipif(os.name != "posix", reason="POSIX supports a surrogate-escaped filename spelling")
def test_stored_file_preserves_both_spellings_of_a_source_filename(tmp_path: Path) -> None:
    source = tmp_path / "confirm-café.yaml"
    source.write_text(
        "vars: {label: green}\nnetwork: {nodes: {n: {attrs.label: $label}}}\n", encoding="utf-8"
    )
    alias = Path(os.fsencode(source).decode("ascii", "surrogateescape"))
    assert alias != source and alias.samefile(source)
    expected = write_model(read_model(source))
    archive = tmp_path / "model.stored"
    for path in (source, alias):
        model = read_model(path)
        save_model(model, archive)
        restored = load_model(archive)
        column = restored.nodes.column("attrs.label")
        place = restored.place(int(column.place[0]))
        assert place == Place(str(path), 2, 36, ("network", "nodes", "n", "attrs", "label"))
        assert column.decode([0]) == ["green"]
        assert write_model(restored) == expected
        replayed = restored.with_vars({"label": "new"})
        assert replayed.nodes.column("attrs.label").decode([0]) == ["new"]


def test_archive_objects_are_independent_of_hash_seed(tmp_path: Path) -> None:
    script = """
import sys
from netlab_model import build_model, save_model

model = build_model({
    "network": {
        "nodes": {"a": {}, "b": {}, "c": {}},
        "links": {"ab": {"ends": ["a", "b"], "capacity": 10},
                  "bc": {"ends": ["b", "c"], "capacity": 10}},
    },
    "physical": {"P": {}, "Q": {}, "f": {"ends": ["P", "Q"]}},
    "domains": {
        "d1": {"nodes": ["a", "b"], "links": "ab", "physical": "f", "transit": False},
        "d2": {"nodes": "c", "links": "bc", "transit": False},
    },
})
save_model(model, sys.argv[1])
"""
    payloads: list[bytes] = []
    for seed in ("0", "2"):
        path = tmp_path / f"model-{seed}.stored"
        env = {
            **os.environ,
            "PYTHONHASHSEED": seed,
            "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
        }
        subprocess.run([sys.executable, "-B", "-c", script, str(path)], check=True, env=env, timeout=8)
        with ZipFile(path) as archive:
            payloads.append(archive.read("objects.json"))
    assert payloads[0] == payloads[1]


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes use the process umask")
def test_save_uses_plain_file_permissions(tmp_path: Path) -> None:
    stored = tmp_path / "model.stored"
    plain = tmp_path / "plain"
    previous = os.umask(0o027)
    try:
        plain.write_bytes(b"")
        save_model(build_model({}), stored)
    finally:
        os.umask(previous)
    assert stat.S_IMODE(stored.stat().st_mode) == stat.S_IMODE(plain.stat().st_mode) == 0o640


def test_source_package_saves_without_distribution_metadata(tmp_path: Path) -> None:
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path
import sys
from unittest.mock import patch
from zipfile import ZipFile

try:
    expected = version("netlab-model")
except PackageNotFoundError:
    expected = None
error = PackageNotFoundError("netlab-model")
with patch("importlib.metadata.version", side_effect=error), patch(
    "importlib.metadata.distribution", side_effect=error
):
    import netlab_model as nm
    from netlab_model._version import __version__

    path = Path(sys.argv[1])
    model = nm.build_model({})
    nm.save_model(model, path)
    assert nm.load_model(path) == model
with ZipFile(path) as archive:
    stored_version = json.loads(archive.read("manifest.json"))["module"]
    assert stored_version == __version__
    if expected is not None:
        assert stored_version == expected
""",
            str(tmp_path / "source.stored"),
        ],
        check=True,
        timeout=8,
    )


def test_future_format_precedes_changed_manifest_and_members(tmp_path: Path) -> None:
    path = tmp_path / "future.stored"
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"format": 2, "new": []}))
        archive.writestr("values.json", "{}")

    with pytest.raises(Refused) as caught:
        load_model(path)

    (problem,) = caught.value.refusals
    assert problem.rule == "stored-form"
    assert problem.places == (Place(str(path), key_path=("manifest.json", "format")),)
    assert "format is 2 in the file, expected 1" in problem.message


def test_rezipped_members_are_checked_and_can_load(tmp_path: Path) -> None:
    model = build_model({"network": {"nodes": {"host": {}}}})
    stored = tmp_path / "model.stored"
    rezipped = tmp_path / "rezipped.stored"
    save_model(model, stored)
    with ZipFile(stored) as source, ZipFile(rezipped, "w", ZIP_DEFLATED) as archive:
        for name in source.namelist():
            archive.writestr(name, source.read(name))

    restored = load_model(rezipped)
    assert restored == model
    assert tuple(restored.nodes.addresses) == ("host",)

    damaged = tmp_path / "bad-array.stored"
    with ZipFile(stored) as source, ZipFile(damaged, "w", ZIP_DEFLATED) as archive:
        array = next(name for name in source.namelist() if name.startswith("arrays/"))
        for name in source.namelist():
            archive.writestr(name, b"invalid NumPy member" if name == array else source.read(name))

    with pytest.raises(Refused) as caught:
        load_model(damaged)
    (problem,) = caught.value.refusals
    assert problem.rule == "stored-form"
    assert problem.places == (Place(str(damaged), key_path=(array,)),)
    assert problem.message == (
        "Stored model: array member needs a valid NumPy header and payload with a non-object dtype. "
        "Rebuild the model from its source and save it again."
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("statement", {"bad": True}),
        ("statement", "0" * 64),
        ("view_digest", {"bad": True}),
        ("view_digest", "sha256:" + "0" * 64),
        ("view_digest", None),
    ],
)
def test_the_identity_in_the_manifest_belongs_to_the_model(field: str, value: object, tmp_path: Path) -> None:
    path = tmp_path / "model.stored"
    save_model(build_model({"network": {"nodes": {"a": {}}}}), path)
    with ZipFile(path) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(members["manifest.json"])
    manifest[field] = value
    with ZipFile(path, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, json.dumps(manifest) if name == "manifest.json" else data)
    with pytest.raises(Refused) as raised:
        load_model(path)
    (problem,) = raised.value.refusals
    assert problem.rule == "stored-form" and field in problem.message
    assert problem.places == (Place(str(path), key_path=("manifest.json", field)),)


def test_a_model_without_a_view_digest_is_saved_and_loaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_view(model: object) -> str:
        raise Refused([Refusal("missing-rule", "no view", (Place("m"),), missing_rule="no view")])

    model, path = build_model({"network": {"nodes": {"a": {}}}}), tmp_path / "model.stored"
    monkeypatch.setattr("netlab_model._stored.view_digest", no_view)
    save_model(model, path)
    with ZipFile(path) as archive:
        assert json.loads(archive.read("manifest.json"))["view_digest"] is None
    assert write_model(load_model(path)) == write_model(model)


def test_invalid_json_has_a_stored_form_diagnostic(tmp_path: Path) -> None:
    path = tmp_path / "bad-json.stored"
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", '{ "format": }')
        archive.writestr("objects.json", "{}")

    with pytest.raises(Refused) as caught:
        load_model(path)

    (problem,) = caught.value.refusals
    assert problem.rule == "stored-form"
    assert problem.places == (Place(str(path), key_path=("manifest.json",)),)
    assert problem.message == (
        "Stored model: archive member must contain valid UTF-8 JSON. "
        "Rebuild the model from its source and save it again."
    )


@pytest.mark.parametrize("depth", (513, 20_001))
def test_deep_json_has_a_stored_form_diagnostic(tmp_path: Path, depth: int) -> None:
    path = tmp_path / "deep-json.stored"
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", '{"table":' + "[" * (depth - 1) + "0" + "]" * (depth - 1) + "}")
        archive.writestr("objects.json", "{}")

    with pytest.raises(Refused) as caught:
        load_model(path)

    (problem,) = caught.value.refusals
    assert problem.rule == "stored-form"
    assert problem.places == (Place(str(path), key_path=("manifest.json",)),)
    assert problem.message == (
        "Stored model: archive member nests deeper than a saved model does. "
        "Rebuild the model from its source and save it again."
    )


@pytest.mark.parametrize("extra_level", (False, True))
def test_stored_object_table_at_the_depth_boundary(
    tmp_path: Path, extra_level: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "source.stored"
    path = tmp_path / "boundary.stored"
    model = build_model({"network": {"nodes": {"host": {"attrs": {"note": "nest-here"}}}}})
    save_model(model, source)

    text = '["\\' * 513 + "]}"
    value = '["s",' + json.dumps(text) + "]"
    # The attribute's typed string is at depth 10. Each typed tuple adds two containers.
    # Replacing one tuple by a typed mapping adds one further container.
    value = '["m",[[["s","inside"],' + value + "]]]" if extra_level else '["t",[' + value + "]]"
    value = '["t",[' * 250 + value + "]]" * 250
    with ZipFile(source) as original, ZipFile(path, "w") as archive:
        objects = original.read("objects.json")
        marker = b'["s","nest-here"]'
        assert objects.count(marker) == 1
        objects = objects.replace(marker, value.encode())
        manifest = json.loads(original.read("manifest.json"))
        manifest["objects"]["size"] = len(objects)
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("objects.json", objects)
        for name in original.namelist():
            if name.startswith("arrays/"):
                archive.writestr(name, original.read(name))

    if extra_level:
        with pytest.raises(Refused) as caught:
            load_model(path)
        (problem,) = caught.value.refusals
        assert problem.rule == "stored-form"
        assert problem.places == (Place(str(path), key_path=("objects.json",)),)
        assert problem.message == (
            "Stored model: archive member nests deeper than a saved model does. "
            "Rebuild the model from its source and save it again."
        )
    else:
        # The replaced value has another view digest than the one in the manifest.
        def recorded(_: Model) -> str:
            return manifest["view_digest"]

        with monkeypatch.context() as patch:
            patch.setattr("netlab_model._stored._view_identity", recorded)
            restored = load_model(path)
        expected: object = text
        for _ in range(251):
            expected = (expected,)
        assert restored.nodes.column("attrs").decode([0]) == [{"note": expected}]
        save_model(restored, source)
        assert load_model(source).nodes.column("attrs").decode([0]) == [{"note": expected}]
