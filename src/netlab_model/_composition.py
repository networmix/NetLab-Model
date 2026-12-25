"""Put together the statements about family members before the insides of their blueprints are read."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace

from ._addressing import render
from ._blueprints import affects_population, blueprint_reference, family_shape, instance_body
from ._dependencies import declaration_sections, grouped
from ._grammar import HOLDS, blueprint_field_path, is_reference, member_key
from ._members import MemberPartition, PendingFamily, batches, check_expansion
from ._records import CompositionConflict, Entry, Place, Refusal, Refused, compose, fields, refuse
from ._resolution import held, join_address


def put(document: Entry, path: tuple[str, ...], item: Entry | None) -> Entry:
    body = fields(document, "declarations").copy()
    if len(path) == 1:
        if item is None:
            body.pop(path[0], None)
        else:
            body[path[0]] = item
    elif path[0] in body:
        body[path[0]] = put(body[path[0]], path[1:], item)
    return replace(document, value=body)


def put_many(
    document: Entry,
    changes: Mapping[tuple[str, ...], Entry | None],
    removed: dict[tuple[str, ...], Entry] | None = None,
    *,
    create: Mapping[tuple[str, ...], Entry] | None = None,
) -> Entry:
    def visit(
        entry: Entry, pending: Mapping[tuple[str, ...], Entry | None], prefix: tuple[str, ...]
    ) -> Entry:
        body = fields(entry, "declarations").copy()
        children: dict[str, dict[tuple[str, ...], Entry | None]] = defaultdict(dict)
        for path, value in pending.items():
            if len(path) > 1:
                children[path[0]][path[1:]] = value
        for name, points in children.items():
            path = (*prefix, name)
            child = body.get(name)
            if child is None and create is not None:
                child = create.get(path)
            if child is not None:
                body[name] = visit(child, points, path)
        for path, value in pending.items():
            if len(path) == 1:
                (name,) = path
                if value is None:
                    prior = body.pop(name, None)
                    if removed is not None and prior is not None:
                        removed[(*prefix, name)] = prior
                else:
                    body[name] = value
        return replace(entry, value=body)

    return visit(document, changes, ()) if changes else document


class Composition:
    def __init__(self, document: Entry, refusals: list[Refusal]) -> None:
        self.blueprints = held(fields(document, "document"), "blueprints")
        self.refusals = refusals
        self.next_partition = 0
        self.grouped_shapes = False

    def document(self, document: Entry) -> Entry:
        for kind, path, collection in declaration_sections(document):
            composed = self.collection(collection, kind, "")
            if composed is not collection:
                document = put(document, path, composed)
        return document

    def collection(
        self, collection: Entry, kind: str, parent: str, instance: tuple[str, Place] | None = None
    ) -> Entry:
        records = fields(collection, kind)
        keyed: dict[str, list[tuple[str, Entry]]] = {}
        for name, entry in records.items():
            base, index = member_key(name, entry)
            if index is not None:
                keyed.setdefault(base, []).append((name, entry))
        output: dict[str, Entry] = {}
        for name, entry in records.items():
            if member_key(name, entry)[1] is not None:
                continue
            address = join_address(parent, name)
            own_keys = keyed.pop(name, ())
            body = fields(entry, kind)
            try:
                count = body.get("count")
                if count is not None and count.value == "required" and blueprint_reference(body) is None:
                    holder, place = instance if instance is not None else (address, entry.place)
                    raise refuse(
                        "presence",
                        f"blueprint instance {holder!r} leaves required count on {name!r} unfilled",
                        place,
                        elements=(holder,),
                    )
                carries_children = any(
                    holding in body and not is_reference(body[holding], holding)
                    for holding in HOLDS.get(kind, ())
                )
                if (
                    not own_keys
                    and blueprint_reference(body) is None
                    and not (carries_children and "expand" in body)
                    and not (
                        kind == "physical"
                        and grouped(body.get("expand"))
                        or kind == "links"
                        and "circuits" in body
                        and "expand" in body
                    )
                ):
                    if not self.grouped_shapes:
                        self.grouped_shapes = bool(grouped(body.get("expand")))
                    if count is not None and count.value == 0:
                        output[name] = replace(entry, value={"count": count})
                        continue
                    parent_address = address if count is None else f"{address}[1]"
                    inside = self._inside(body, kind, parent_address, instance)
                    output[name] = entry if inside is body else replace(entry, value=inside)
                    continue
                shape = family_shape(entry, kind, address, self.blueprints)
                if (expansion := shape.get("expand")) is not None:
                    check_expansion(expansion, count=shape.get("count"), root=not parent)
                output.update(self.family(name, entry, own_keys, kind, parent, shape, instance))
            except Refused as error:
                self.refusals.extend(error.refusals)
        for keys in keyed.values():
            # Keys without a declared family are refused where batches are read.
            output.update(keys)
        if len(records) == len(output) and all(records.get(name) is item for name, item in output.items()):
            return collection
        return replace(collection, value=output)

    def family(
        self,
        name: str,
        record: Entry,
        keyed: Sequence[tuple[str, Entry]],
        kind: str,
        parent: str,
        shape: Mapping[str, Entry],
        instance: tuple[str, Place] | None = None,
    ) -> dict[str, Entry]:
        body = fields(record, kind)
        if not keyed and not shape:
            address = join_address(parent, name)
            inside = self._instance(record, kind, address, blueprint_reference(body), instance)
            return {name: replace(record, value=inside)}
        if grouped(shape.get("expand")):
            self.grouped_shapes = True
            declarations = self._declared_inside(kind, record, keyed)
            return {
                name: PendingFamily(
                    dict(shape),
                    record.place,
                    name=name,
                    record=record,
                    keyed=tuple(keyed),
                    instance=instance,
                    inside=tuple(sorted(declarations)),
                )
            }

        family = replace(record, value={**body, **shape})
        prepared: dict[str, Entry] = {}
        for batch in batches({name: family, **dict(keyed)}, self.refusals, kind):
            partition = MemberPartition.prepare(batch, self.next_partition)
            self.next_partition += 1
            inside: dict[str, Entry] = {}
            if batch.width:
                path = join_address(parent, render(((name, batch.width, batch.counted, batch.space),), 0))
                inside = self._instance(partition, kind, path, blueprint_reference(body), instance)
            key = f"/{partition.partition}" if keyed else name
            prepared[key] = replace(partition, value=inside)
        return prepared

    def _declared_inside(
        self,
        kind: str,
        record: Entry,
        keyed: Sequence[tuple[str, Entry]] = (),
        prefix: tuple[str, ...] = (),
    ) -> set[tuple[str, tuple[str, ...]]]:
        candidates = self._inside_candidates(kind, record, keyed, prefix)
        inside: set[tuple[str, tuple[str, ...]]] = set()
        address = "/".join(prefix)
        for candidate in candidates:
            body = fields(candidate, kind)
            reference = blueprint_reference(body)
            possible = [body]
            try:
                shape = family_shape(candidate, kind, address, self.blueprints)
                if (count := shape.get("count")) is not None and count.value == 0:
                    continue
                if reference is not None:
                    body, _ = instance_body(candidate, kind, address, self.blueprints, check_completed=False)
                    possible = [body]
            except Refused:
                # Which statements about members apply is known only after geometry. Until then the definition
                # stands for the body.
                if reference is not None and isinstance(reference.value, str):
                    if definition := self.blueprints.get(reference.value):
                        possible.append(fields(definition, "blueprint"))
            if prefix:
                inside.add((kind, prefix))
            for body in possible:
                for holding in HOLDS.get(kind, ()):
                    child = body.get(holding)
                    if child is None or is_reference(child, holding):
                        continue
                    records = fields(child, holding)
                    overlays: dict[str, list[tuple[str, Entry]]] = defaultdict(list)
                    for key, member in records.items():
                        name, index = member_key(key, member)
                        if index is not None:
                            overlays[name].append((key, member))
                    for name, family in records.items():
                        if member_key(name, family)[1] is None:
                            inside.update(
                                self._declared_inside(
                                    holding, family, overlays.get(name, ()), (*prefix, name)
                                )
                            )
        return inside

    def _inside_candidates(
        self, kind: str, record: Entry, keyed: Sequence[tuple[str, Entry]], prefix: tuple[str, ...]
    ) -> list[Entry]:
        def combined(overlays: Iterable[Entry], conflicts: list[CompositionConflict] | None = None) -> Entry:
            member = record
            refusals: list[Refusal] = []
            for overlay in overlays:
                member = compose(
                    member,
                    overlay,
                    prefix,
                    fill_required=blueprint_field_path,
                    refusals=refusals,
                    conflicts=conflicts,
                )
            return member

        def fallback() -> list[Entry]:
            return [record, *(combined((overlay,)) for _, overlay in keyed)]

        count = fields(record, kind).get("count")
        if not keyed or count is None or not isinstance(count.value, int) or count.value <= 0:
            return fallback()
        try:
            if "expand" in family_shape(record, kind, "/".join(prefix), self.blueprints):
                return fallback()
        except Refused:
            return fallback()

        boundaries: dict[int, list[tuple[int, bool]]] = {1: [], count.value + 1: []}
        for slot, (name, statement) in enumerate(keyed):
            _, index = member_key(name, statement)
            if isinstance(index, int):
                first = last = index
            elif isinstance(index, tuple) and len(index) == 1 and isinstance(index[0], tuple):
                first, last = index[0]
            else:
                return fallback()
            if not 1 <= first <= last <= count.value:
                return fallback()
            boundaries.setdefault(first, []).append((slot, True))
            boundaries.setdefault(last + 1, []).append((slot, False))

        active: set[int] = set()
        groups: dict[tuple[int, ...], Entry] = {}
        for point in sorted(boundaries):
            if point > count.value:
                break
            for slot, start in boundaries[point]:
                if start:
                    active.add(slot)
                else:
                    active.remove(slot)
            signature = tuple(sorted(active))
            if signature not in groups:
                conflicts: list[CompositionConflict] = []
                merged = groups[signature] = combined((keyed[slot][1] for slot in signature), conflicts)
                if any(
                    affects_population(
                        merged, kind, conflict.path[len(prefix) :], conflict.right, self.blueprints
                    )
                    for conflict in conflicts
                ):
                    return fallback()
        return list(groups.values())

    def _instance(
        self,
        record: Entry,
        kind: str,
        address: str,
        family_blueprint: Entry | None,
        instance: tuple[str, Place] | None,
    ) -> dict[str, Entry]:
        body = fields(record, kind)
        if body.keys() & {"count", "expand"}:
            body = {key: value for key, value in body.items() if key not in {"count", "expand"}}
            record = replace(record, value=body)
        name = family_blueprint.value if family_blueprint is not None else None
        merged, takes_blueprint = instance_body(
            record,
            kind,
            address,
            self.blueprints,
            family_blueprint=name if isinstance(name, str) else None,
            member=True,
            containing_instance=instance[1] if instance is not None else None,
        )
        if takes_blueprint:
            merged = {key: value for key, value in merged.items() if key != "blueprint"}
        return self._inside(merged, kind, address, (address, record.place) if takes_blueprint else instance)

    def _inside(
        self, body: dict[str, Entry], kind: str, address: str, instance: tuple[str, Place] | None
    ) -> dict[str, Entry]:
        children = {
            holding: after
            for holding in HOLDS.get(kind, ())
            if (child := body.get(holding)) is not None and not is_reference(child, holding)
            if (after := self.collection(child, holding, address, instance)) is not child
        }
        return {**body, **children} if children else body
