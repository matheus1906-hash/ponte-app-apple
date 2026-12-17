"""Modelo de dados das listas de arquivos (compartilhado entre grade e lista)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QPersistentModelIndex,
    QSortFilterProxyModel,
    Qt,
)
from PySide6.QtGui import QIcon

from ponte.core.gallery import group_key
from ponte.core.models import FileEntry
from ponte.core.transfer import format_size
from ponte.gui.theme import KIND_LABEL, file_icon, kind_for

ENTRY_ROLE = Qt.ItemDataRole.UserRole + 1
SORT_ROLE = Qt.ItemDataRole.UserRole + 2

_Index = QModelIndex | QPersistentModelIndex
_ALIGN_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


def format_date(ts: float | None) -> str:
    if not ts:
        return ""
    dt = datetime.fromtimestamp(ts)
    if dt.date() == datetime.now().date():
        return f"Hoje, {dt:%H:%M}"
    return f"{dt:%d/%m/%Y %H:%M}"


def _signature(entries: list[FileEntry]) -> dict[str, tuple]:
    return {e.path: (e.size, e.mtime, e.is_dir) for e in entries}


class FileModel(QAbstractTableModel):
    COLUMNS = ("Nome", "Tamanho", "Criado", "Modificado", "Tipo")

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._entries: list[FileEntry] = []
        self._row_of: dict[str, int] = {}
        # Quem fornece as miniaturas (ThumbnailService.icon); None = só ícones de tipo.
        self.thumb_lookup: Callable[[str], QIcon | None] | None = None

    # -- dados -------------------------------------------------------------
    def set_entries(self, entries: list[FileEntry]) -> None:
        self.beginResetModel()
        self._entries = list(entries)
        self._row_of = {e.path: i for i, e in enumerate(self._entries)}
        self.endResetModel()

    def append_entries(self, batch: list[FileEntry]) -> None:
        batch = [e for e in batch if e.path not in self._row_of]
        if not batch:
            return
        first = len(self._entries)
        self.beginInsertRows(QModelIndex(), first, first + len(batch) - 1)
        for i, e in enumerate(batch, first):
            self._row_of[e.path] = i
        self._entries.extend(batch)
        self.endInsertRows()

    def same_as(self, entries: list[FileEntry]) -> bool:
        return _signature(self._entries) == _signature(entries)

    def entries(self) -> list[FileEntry]:
        return list(self._entries)

    def refresh_icons(self, paths: list[str]) -> None:
        rows = sorted(self._row_of[p] for p in paths if p in self._row_of)
        if not rows:
            return
        # agrupa linhas contíguas: menos sinais, menos redesenho
        start = prev = rows[0]
        for r in [*rows[1:], None]:
            if r is not None and r == prev + 1:
                prev = r
                continue
            self.dataChanged.emit(self.index(start, 0), self.index(prev, 0), [Qt.ItemDataRole.DecorationRole])
            if r is not None:
                start = prev = r

    # -- Qt ----------------------------------------------------------------
    def rowCount(self, parent: _Index = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._entries)

    def columnCount(self, parent: _Index = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self.COLUMNS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.COLUMNS[section]
        if role == Qt.ItemDataRole.TextAlignmentRole and section == 1:
            return _ALIGN_RIGHT
        return None

    def data(self, index: _Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        e = self._entries[index.row()]
        col = index.column()
        if role == ENTRY_ROLE:
            return e
        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                return e.name
            if col == 1:
                return "" if e.is_dir else format_size(e.size)
            if col == 2:
                return format_date(e.created)
            if col == 3:
                return format_date(e.mtime)
            kind = kind_for(e.name, e.is_dir)
            return KIND_LABEL[kind] + (f" {e.extension.upper()}" if e.extension and not e.is_dir else "")
        if role == Qt.ItemDataRole.DecorationRole and col == 0:
            if self.thumb_lookup and not e.is_dir:
                icon = self.thumb_lookup(e.path)
                if icon is not None:
                    return icon
            return file_icon(kind_for(e.name, e.is_dir))
        if role == Qt.ItemDataRole.ToolTipRole and col == 0:
            return e.name if e.is_dir else f"{e.name}\n{format_size(e.size)} · criado {format_date(e.created)}"
        if role == Qt.ItemDataRole.TextAlignmentRole and col == 1:
            return _ALIGN_RIGHT
        if role == SORT_ROLE:
            if col == 0:
                return e.name.casefold()
            if col == 1:
                return e.size
            if col == 2:
                return e.created or 0.0
            if col == 3:
                return e.mtime or 0.0
            return kind_for(e.name, e.is_dir) + e.extension
        return None

    def flags(self, index: _Index) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.ItemIsDropEnabled
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable


KIND_FILTERS = {
    "all": None,
    "photos": {"image"},
    "videos": {"video"},
    "other": {"audio", "doc", "archive", "file"},
}


class FileProxy(QSortFilterProxyModel):
    """Pastas sempre primeiro; busca por nome e filtro por tipo (Fotos/Vídeos/Outros)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setSortRole(SORT_ROLE)
        self._text = ""
        self._kinds: set[str] | None = None
        self._group: tuple[str, str] | None = None  # (modo, chave): ex. ("month", "2026-12")

    def _refilter(self, change) -> None:
        """Aplica uma mudança de filtro (API nova do Qt 6.10+, com alternativa para versões antigas)."""
        if hasattr(self, "beginFilterChange"):
            self.beginFilterChange()
            change()
            self.endFilterChange(QSortFilterProxyModel.Direction.Rows)
        else:
            change()
            self.invalidateFilter()

    def set_text(self, text: str) -> None:
        text = text.strip().casefold()
        if text != self._text:
            self._refilter(lambda: setattr(self, "_text", text))

    def set_kind(self, key: str) -> None:
        kinds = KIND_FILTERS.get(key)
        if kinds != self._kinds:
            self._refilter(lambda: setattr(self, "_kinds", kinds))

    def set_group(self, mode: str | None, key: str | None) -> None:
        group = (mode, key) if mode and key else None
        if group != self._group:
            self._refilter(lambda: setattr(self, "_group", group))

    @property
    def filtering(self) -> bool:
        return bool(self._text) or self._kinds is not None or self._group is not None

    def filterAcceptsRow(self, source_row: int, source_parent: _Index) -> bool:  # noqa: N802
        e: FileEntry = self.sourceModel().index(source_row, 0, source_parent).data(ENTRY_ROLE)
        if e is None:
            return False
        if self._text and self._text not in e.name.casefold():
            return False
        if self._kinds is not None and not e.is_dir and kind_for(e.name, False) not in self._kinds:
            return False
        if self._group is not None:
            if e.is_dir or group_key(e.created, self._group[0])[0] != self._group[1]:
                return False
        return True

    def lessThan(self, left: _Index, right: _Index) -> bool:  # noqa: N802
        a: FileEntry = left.data(ENTRY_ROLE)
        b: FileEntry = right.data(ENTRY_ROLE)
        ascending = self.sortOrder() == Qt.SortOrder.AscendingOrder
        if a.is_dir != b.is_dir:
            return a.is_dir if ascending else b.is_dir  # pastas no topo nas duas direções
        va, vb = left.data(SORT_ROLE), right.data(SORT_ROLE)
        if va == vb:
            return a.name.casefold() < b.name.casefold()
        return va < vb
