"""Importar só as fotos e vídeos novos, organizados por Ano/Mês.

Guarda um histórico por aparelho na pasta de destino. Na próxima importação,
o que já foi trazido é pulado sem ler nada do aparelho além da listagem, mesmo
que o usuário tenha renomeado ou movido os arquivos no computador.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ponte.core.backend import DeviceSession, PermissionDeniedError, RemoteFileNotFoundError
from ponte.core.models import FileEntry
from ponte.core.paths import safe_local_join, safe_local_name
from ponte.core.transfer import CancelToken, Direction, TransferItem, TransferResult

MONTHS = ("Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho",
          "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro")
MEDIA_EXTENSIONS = {
    "jpg", "jpeg", "heic", "heif", "png", "gif", "dng", "tif", "tiff", "webp", "avif",
    "mov", "mp4", "m4v", "hevc", "3gp",
}


@dataclass
class ImportPlan:
    items: list[TransferItem]
    found: int
    already_imported: int

    @property
    def total_bytes(self) -> int:
        return sum(i.size for i in self.items)


def date_folder(mtime: float | None) -> tuple[str, str]:
    dt = datetime.fromtimestamp(mtime) if mtime else datetime.now()
    return f"{dt:%Y}", f"{dt:%m} - {MONTHS[dt.month - 1]}"


class PhotoImporter:
    def __init__(self, session: DeviceSession, dest: Path, by_date: bool = True) -> None:
        self.session = session
        self.dest = Path(dest)
        self.by_date = by_date
        self.manifest_path = self.dest / f".ponte-importados-{safe_local_name(session.info.udid)}.json"
        self._done: dict[str, int] = self._load()

    # -- histórico ------------------------------------------------------------
    def _load(self) -> dict[str, int]:
        try:
            data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            files = data.get("files", {})
            return {str(k): int(v) for k, v in files.items()}
        except (OSError, ValueError, AttributeError, TypeError):
            return {}

    def _save(self) -> None:
        self.dest.mkdir(parents=True, exist_ok=True)
        tmp = self.manifest_path.with_name(f".ponte-{uuid.uuid4().hex[:8]}.part")
        tmp.write_text(json.dumps({"version": 1, "files": self._done}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.manifest_path)

    def is_imported(self, entry: FileEntry) -> bool:
        return self._done.get(entry.path) == entry.size

    # -- varredura ------------------------------------------------------------
    def scan(self, cancel: CancelToken | None = None,
             on_found: Callable[[int], None] | None = None) -> list[FileEntry]:
        found: list[FileEntry] = []
        stack = []
        for root in ("/DCIM", "/PhotoData/CPLAssets"):  # rolo da câmera + originais vindos do iCloud
            try:
                if self.session.stat(root).is_dir:
                    stack.append(root)
            except (RemoteFileNotFoundError, PermissionDeniedError):
                continue
        while stack:
            if cancel:
                cancel.check()
            folder = stack.pop()
            for entry in self.session.iter_listdir(folder):
                if entry.name.startswith("."):
                    continue
                if entry.is_dir:
                    stack.append(entry.path)
                elif entry.extension in MEDIA_EXTENSIONS:
                    found.append(entry)
                    if on_found and len(found) % 50 == 0:
                        on_found(len(found))
        found.sort(key=lambda e: (e.mtime or 0, e.name))
        return found

    def plan(self, cancel: CancelToken | None = None,
             on_found: Callable[[int], None] | None = None) -> ImportPlan:
        found = self.scan(cancel, on_found)
        items: list[TransferItem] = []
        already = 0
        for e in found:
            if self.is_imported(e):
                already += 1
                continue
            parts = (*date_folder(e.mtime), e.name) if self.by_date else (e.name,)
            local = safe_local_join(self.dest, *parts)
            items.append(TransferItem(Direction.DOWNLOAD, e.path, str(local), e.size, e.mtime))
        return ImportPlan(items, len(found), already)

    def record(self, plan: ImportPlan, result: TransferResult) -> None:
        """Marca como importado tudo o que foi copiado ou já existia igual no destino."""
        ok = set(result.done_sources)
        for item in plan.items:
            if item.source in ok:
                self._done[item.source] = item.size
        self._save()
