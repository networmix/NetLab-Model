"""Project source places from equipment records retained by a model table."""

from dataclasses import fields, replace

import numpy as np

from ._columns import ValueColumn, immutable
from ._schema import field_steps
from ._tables import LinkTable, Table


class _EquipmentTable(Table):
    __slots__ = ()

    def _project_column(self, name: str, column: ValueColumn, path: tuple[str, ...]) -> ValueColumn:
        projected = super()._project_column(name, column, path)
        if column.entry_places is None or column.entries is None:
            return projected
        codes, entries = column.entries
        leaf_places = np.asarray([column.leaf_place(entry, path) for entry in entries], dtype=np.int64)
        marks = np.full(len(self), -1, dtype=np.int64)
        present = (codes >= 0) & (projected.codes >= 0)
        marks[present] = leaf_places[codes[present]]
        return replace(projected, place=immutable(marks, np.int64))

    def effective_at(self, name: str, row: int) -> tuple[object, tuple[int, ...]] | None:
        result = super().effective_at(name, row)
        if result is None or self.get_column(name) is not None or self.get_effective(name) is not None:
            return result
        head, *path = field_steps(name)
        root = self.get_column(head)
        if not isinstance(root, ValueColumn) or root.entry_places is None or root.entries is None:
            return result
        codes, entries = root.entries
        code = int(codes[row])
        if code < 0:
            return result
        mark = root.leaf_place(entries[code], path)
        if mark < 0:
            return result
        value, places = result
        parent = int(root.place[row])
        return value, tuple(dict.fromkeys((mark, *(place for place in places if place != parent))))


class _EquipmentLinkTable(_EquipmentTable, LinkTable):
    __slots__ = ()

    def effective_at(self, name: str, row: int) -> tuple[object, tuple[int, ...]] | None:
        (path,) = self._spelled(name, np.asarray([row], dtype=np.int64))
        return super().effective_at(path, row)


def with_equipment_places(table: Table) -> Table:
    if isinstance(table, _EquipmentTable):
        return table
    kind = _EquipmentLinkTable if isinstance(table, LinkTable) else _EquipmentTable
    return kind(**{item.name: getattr(table, item.name) for item in fields(table) if item.init})
