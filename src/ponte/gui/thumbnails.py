"""Serviço de miniaturas.

Diferenças em relação à v1.0 (que deixava tudo lento):
* conexão AFC **própria**: nunca disputa o cabo com a listagem nem com as transferências;
* só carrega o que está **visível** na tela (mais uma margem), na ordem de rolagem;
* JPEG: lê só os primeiros 128 KB e usa a miniatura EXIF (em vez de baixar ~3 MB);
* decodifica, gira e arredonda **fora** da thread da interface;
* atualiza a tela em lotes (a cada 60 ms), não item por item.
"""

from __future__ import annotations

import io
import logging
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QImage, QImageReader, QPainter, QPainterPath, QPixmap, QTransform

from ponte.core.backend import DeviceSession
from ponte.core.convert import heic_supported
from ponte.core.models import FileEntry
from ponte.core.thumbs import HEAD_BYTES, ORIENTATION_TRANSFORM, exif_thumbnail
from ponte.gui.workers import TaskRunner

log = logging.getLogger(__name__)

THUMB_PX = 192  # desenhado em 2x para telas HiDPI (exibido a 96 px)
FULL_READ_MAX = 8 * 1024 * 1024
HEIC_READ_MAX = 20 * 1024 * 1024
QT_FORMATS = {"jpg", "jpeg", "png", "gif", "bmp", "webp"}
HEIC_FORMATS = {"heic", "heif"}
CACHE_LIMIT = 4000


def can_thumbnail(entry: FileEntry) -> bool:
    if entry.is_dir or entry.size <= 0:
        return False
    ext = entry.extension
    if ext in ("jpg", "jpeg"):
        return True  # mesmo grandes: usamos a miniatura EXIF
    if ext in QT_FORMATS:
        return entry.size <= FULL_READ_MAX
    if ext in HEIC_FORMATS:
        return entry.size <= HEIC_READ_MAX and heic_supported()
    return False


def _rounded(image: QImage, px: int = THUMB_PX) -> QImage:
    scaled = image.scaled(px, px, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                          Qt.TransformationMode.SmoothTransformation)
    x = (scaled.width() - px) // 2
    y = (scaled.height() - px) // 2
    out = QImage(px, px, QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    clip = QPainterPath()
    clip.addRoundedRect(0, 0, px, px, 18, 18)
    p.setClipPath(clip)
    p.drawImage(-x, -y, scaled)
    p.end()
    out.setDevicePixelRatio(2.0)
    return out


def _decode_qt(data: bytes, auto_transform: bool) -> QImage:
    buf = QBuffer()
    buf.setData(QByteArray(data))
    buf.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buf)
    reader.setAutoTransform(auto_transform)
    size = reader.size()
    if size.isValid() and (size.width() > THUMB_PX * 2 or size.height() > THUMB_PX * 2):
        reader.setScaledSize(size.scaled(THUMB_PX * 2, THUMB_PX * 2, Qt.AspectRatioMode.KeepAspectRatioByExpanding))
    return reader.read()


def _decode_heic(data: bytes) -> QImage:
    from PIL import Image

    with Image.open(io.BytesIO(data)) as im:
        im.thumbnail((THUMB_PX * 2, THUMB_PX * 2))
        rgba = im.convert("RGBA")
        w, h = rgba.size
        raw = rgba.tobytes("raw", "RGBA")  # mantém o buffer vivo até a cópia (o QImage não copia sozinho)
        view = QImage(raw, w, h, w * 4, QImage.Format.Format_RGBA8888)
        image = view.copy()
        del view
        return image


def build_thumbnail(session: DeviceSession, entry: FileEntry) -> QImage | None:
    """Roda numa thread de trabalho. Retorna a miniatura pronta (arredondada) ou None."""
    ext = entry.extension
    image = QImage()
    if ext in ("jpg", "jpeg"):
        head = session.read_head(entry.path, HEAD_BYTES)
        thumb, orientation = exif_thumbnail(head)
        if thumb:
            image = QImage.fromData(thumb)
            degrees, mirror = ORIENTATION_TRANSFORM.get(orientation, (0, False))
            if not image.isNull() and (degrees or mirror):
                t = QTransform()
                if mirror:
                    t.scale(-1, 1)
                if degrees:
                    t.rotate(degrees)
                image = image.transformed(t, Qt.TransformationMode.SmoothTransformation)
        if image.isNull() and entry.size <= FULL_READ_MAX:
            data = head if len(head) >= entry.size else b"".join(session.read_chunks(entry.path, 512 * 1024))
            image = _decode_qt(data, auto_transform=True)
    elif ext in QT_FORMATS:
        image = _decode_qt(b"".join(session.read_chunks(entry.path, 512 * 1024)), auto_transform=True)
    elif ext in HEIC_FORMATS:
        image = _decode_heic(b"".join(session.read_chunks(entry.path, 1024 * 1024)))
    if image.isNull():
        return None
    return _rounded(image)


class _SessionHolder:
    """Conexão exclusiva das miniaturas, aberta só quando a primeira for pedida."""

    def __init__(self, factory: Callable[[], DeviceSession]) -> None:
        self._factory = factory
        self._session: DeviceSession | None = None
        self._lock = threading.Lock()
        self.closed = False

    def get(self) -> DeviceSession:
        with self._lock:
            if self.closed:
                raise RuntimeError("descartado")
            if self._session is None:
                self._session = self._factory()
            return self._session

    def drop(self) -> None:
        """Descarta a conexão (ex.: depois de um erro); a próxima miniatura abre outra."""
        with self._lock:
            s, self._session = self._session, None
        if s is not None:
            try:
                s.close()
            except Exception:  # noqa: BLE001
                pass

    def close(self) -> None:
        self.closed = True
        self.drop()


class ThumbnailService(QObject):
    updated = Signal(list)  # caminhos que ganharam miniatura

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.runner = TaskRunner(1, self)
        self._cache: OrderedDict[tuple[str, str], QIcon] = OrderedDict()
        self._key = ""
        self._holder: _SessionHolder | None = None
        self._gen = 0
        self._inflight: set[str] = set()
        self._failures = 0
        self._pending: list[str] = []
        self.enabled = True
        self.paused = False
        self._flush = QTimer(self)
        self._flush.setSingleShot(True)
        self._flush.setInterval(60)
        self._flush.timeout.connect(self._emit_updates)

    # -- controle -------------------------------------------------------------
    def reset(self, key: str, factory: Callable[[], DeviceSession] | None) -> None:
        """Troca de aparelho/local: descarta pedidos e a conexão anterior."""
        self._gen += 1
        self.runner.clear_pending()
        self._inflight.clear()
        self._failures = 0
        old = self._holder
        self._holder = _SessionHolder(factory) if factory else None
        self._key = key
        if old is not None:
            threading.Thread(target=old.close, name="ponte-thumb-close", daemon=True).start()

    def cancel_pending(self) -> None:
        """Ao mudar de pasta: o que ainda não começou não interessa mais."""
        self._gen += 1
        self.runner.clear_pending()
        self._inflight.clear()
        self._failures = 0

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        if paused:
            self.cancel_pending()

    def shutdown(self) -> None:
        self.reset("", None)
        self.runner.wait(1500)

    # -- consulta -------------------------------------------------------------
    def icon(self, path: str) -> QIcon | None:
        icon = self._cache.get((self._key, path))
        if icon is not None:
            self._cache.move_to_end((self._key, path))
        return icon

    def request(self, entries: Iterable[FileEntry]) -> None:
        if not self.enabled or self.paused or self._holder is None or self._failures >= 5:
            return
        holder, gen = self._holder, self._gen
        for entry in entries:
            key = (self._key, entry.path)
            if key in self._cache or entry.path in self._inflight or not can_thumbnail(entry):
                continue
            self._inflight.add(entry.path)
            self.runner.submit(self._job(holder, gen, entry),
                               lambda res, g=gen, p=entry.path: self._done(g, p, res),
                               lambda exc, g=gen, p=entry.path: self._failed(g, p, exc, holder))

    def _job(self, holder: _SessionHolder, gen: int, entry: FileEntry) -> Callable[[], QImage | None]:
        def work() -> QImage | None:
            if gen != self._gen or holder.closed:
                return None  # pedido antigo: nem toca no aparelho
            return build_thumbnail(holder.get(), entry)

        return work

    def _done(self, gen: int, path: str, image: QImage | None) -> None:
        self._inflight.discard(path)
        if image is None or gen != self._gen:
            return
        self._failures = 0
        self._cache[(self._key, path)] = QIcon(QPixmap.fromImage(image))
        while len(self._cache) > CACHE_LIMIT:
            self._cache.popitem(last=False)
        self._pending.append(path)
        if not self._flush.isActive():
            self._flush.start()

    def _failed(self, gen: int, path: str, exc: BaseException, holder: _SessionHolder) -> None:
        self._inflight.discard(path)
        if gen != self._gen:
            return
        self._failures += 1
        log.debug("Miniatura falhou (%s): %s", path, exc)
        if self._failures >= 2:
            threading.Thread(target=holder.drop, daemon=True).start()

    def _emit_updates(self) -> None:
        if self._pending:
            paths, self._pending = self._pending, []
            self.updated.emit(paths)
