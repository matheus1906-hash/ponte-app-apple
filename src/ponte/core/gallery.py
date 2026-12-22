"""Galeria: todas as fotos e vídeos do rolo da câmera numa visão só.

O iPhone divide o rolo em pastas (DCIM/100APPLE, 101APPLE, 102APPLE…), e a foto
mais nova pode estar em qualquer uma. A galeria junta tudo para a interface
ordenar pela data de criação, como no app Fotos. Leitura e exclusão são
repassadas à sessão de mídia original.
"""

from __future__ import annotations

import logging
import shutil
import sqlite3
import tempfile
from collections.abc import Iterable, Iterator
from datetime import datetime
from pathlib import Path

from ponte.core.backend import DEFAULT_CHUNK, DeviceSession, PermissionDeniedError, RemoteFileNotFoundError
from ponte.core.models import FileEntry
from ponte.core.paths import normalize_device_path

log = logging.getLogger(__name__)

MONTHS_SHORT = ("jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez")
MONTHS = ("Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho", "Agosto", "Setembro",
          "Outubro", "Novembro", "Dezembro")
WEEKDAYS = ("segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo")


MEDIA_EXTENSIONS = {
    "jpg", "jpeg", "heic", "heif", "png", "gif", "dng", "tif", "tiff", "webp", "avif",
    "mov", "mp4", "m4v", "hevc", "3gp",
}


def iter_media(session: DeviceSession, root: str, strict: bool = False) -> Iterator[FileEntry]:
    """Fotos e vídeos de `root` e subpastas, sem os ocultos.

    strict: uma subpasta proibida vira erro, para a importação não parecer completa sem estar.
    """
    stack = [root]
    while stack:
        folder = stack.pop()
        try:
            children = list(session.iter_listdir(folder))
        except RemoteFileNotFoundError:
            continue
        except PermissionDeniedError:
            if strict and folder != root:
                raise
            log.warning("Sem permissão para ler %s", folder)
            continue
        if any(e.name == ".nomedia" for e in children):
            continue  # é como o Android marca pastas que não devem aparecer na galeria
        for e in children:
            if e.name.startswith("."):
                continue  # .MISC, .thumbnails e arquivos internos
            if e.is_dir:
                stack.append(e.path)
            elif e.extension in MEDIA_EXTENSIONS:
                yield e


class GallerySession:
    """Expõe todas as fotos e vídeos guardados no aparelho como uma única pasta "/"."""

    def __init__(self, media: DeviceSession) -> None:
        self.media = media
        self.info = media.info
        self.root_label = "Galeria"
        self.home_path = self.root_path = "/"
        self.media_roots = media.media_roots
        self.counts: dict[str, int] = {}  # quantos arquivos vieram de cada raiz (diagnóstico)

    def iter_listdir(self, path: str) -> Iterator[FileEntry]:
        if normalize_device_path(path) != "/":
            raise RemoteFileNotFoundError("A galeria não tem subpastas.")
        self.counts = {}
        for root in self.media_roots:
            found = 0
            for e in iter_media(self.media, root):
                found += 1
                yield e  # o caminho real é mantido: baixar/abrir/excluir funcionam direto
            self.counts[root] = found
        log.info("Galeria: %s", ", ".join(f"{k} = {v}" for k, v in self.counts.items()))

    def listdir(self, path: str) -> list[FileEntry]:
        return list(self.iter_listdir(path))

    def stat(self, path: str) -> FileEntry:
        if normalize_device_path(path) == "/":
            return FileEntry("Galeria", "/", True)
        return self.media.stat(path)

    def exists(self, path: str) -> bool:
        return normalize_device_path(path) == "/" or self.media.exists(path)

    def read_chunks(self, path: str, chunk_size: int = DEFAULT_CHUNK) -> Iterator[bytes]:
        return self.media.read_chunks(path, chunk_size)

    def read_head(self, path: str, size: int) -> bytes:
        return self.media.read_head(path, size)

    def disk_usage(self) -> tuple[int, int] | None:
        return self.media.disk_usage()

    def remove(self, path: str) -> None:
        self.media.remove(path)

    def write_chunks(self, path: str, chunks: Iterable[bytes]) -> int:
        raise PermissionDeniedError("Para enviar arquivos, abra “Pastas (DCIM)”.")

    def mkdir(self, path: str) -> None:
        raise PermissionDeniedError("A galeria não tem pastas.")

    def rename(self, src: str, dst: str) -> None:
        self.media.rename(src, dst)

    def close(self) -> None:
        self.media.close()


def group_key(ts: float | None, mode: str) -> tuple[str, str]:
    """(chave ordenável, rótulo) do grupo de uma data. mode: day | month | year."""
    if not ts:
        return "0000", "Sem data"
    dt = datetime.fromtimestamp(ts)
    if mode == "year":
        return f"{dt:%Y}", f"{dt:%Y}"
    if mode == "month":
        return f"{dt:%Y-%m}", f"{MONTHS[dt.month - 1]} de {dt:%Y}"
    today = datetime.now().date()
    delta = (today - dt.date()).days
    if delta == 0:
        label = "Hoje"
    elif delta == 1:
        label = "Ontem"
    else:
        label = f"{WEEKDAYS[dt.weekday()]}, {dt.day} {MONTHS_SHORT[dt.month - 1]} {dt:%Y}"
    return f"{dt:%Y-%m-%d}", label


def build_groups(entries: Iterable[FileEntry], mode: str) -> list[tuple[str, str, int]]:
    """Lista (chave, rótulo, quantidade), do grupo mais recente para o mais antigo."""
    counts: dict[str, list] = {}
    for e in entries:
        if e.is_dir:
            continue
        key, label = group_key(e.created, mode)
        if key in counts:
            counts[key][1] += 1
        else:
            counts[key] = [label, 1]
    return [(k, v[0], v[1]) for k, v in sorted(counts.items(), reverse=True)]


# ---------------------------------------------------------------------------
# Quantas fotos a Fototeca diz ter (para avisar quando estão só no iCloud)
# ---------------------------------------------------------------------------
LIBRARY_DB = "/PhotoData/Photos.sqlite"
_COUNT_QUERIES = (
    "SELECT COUNT(*), SUM(CASE WHEN ZKIND = 1 THEN 1 ELSE 0 END) FROM ZASSET WHERE ZTRASHEDSTATE = 0",
    "SELECT COUNT(*), SUM(CASE WHEN ZKIND = 1 THEN 1 ELSE 0 END) FROM ZGENERICASSET WHERE ZTRASHEDSTATE = 0",
    "SELECT COUNT(*), 0 FROM ZASSET",
)


def library_counts(media: DeviceSession) -> tuple[int, int] | None:
    """(total de itens, vídeos) segundo o banco do app Fotos, ou None se não der para ler.

    Copia Photos.sqlite (e os arquivos -wal/-shm, que guardam mudanças recentes)
    para uma pasta temporária e consulta só a contagem. Nada é alterado no aparelho.
    """
    tmp = Path(tempfile.mkdtemp(prefix="ponte-fotos-"))
    try:
        for suffix in ("", "-wal", "-shm"):
            remote = LIBRARY_DB + suffix
            try:
                data = b"".join(media.read_chunks(remote))
            except Exception:  # noqa: BLE001 - -wal/-shm podem não existir; o principal pode estar bloqueado
                if suffix == "":
                    return None
                continue
            (tmp / f"Photos.sqlite{suffix}").write_bytes(data)
        db = sqlite3.connect(str(tmp / "Photos.sqlite"))
        try:
            for query in _COUNT_QUERIES:
                try:
                    total, videos = db.execute(query).fetchone()
                    if total is not None:
                        return int(total), int(videos or 0)
                except sqlite3.Error:
                    continue
        finally:
            db.close()
        return None
    except Exception as exc:  # noqa: BLE001 - informação extra; nunca derruba a galeria
        log.info("Fototeca não pôde ser lida: %s", exc)
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
